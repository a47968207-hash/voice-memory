#!/usr/bin/env python3
"""
Apple Silicon 本地语音切片、中文声纹认人与 Qwen3-ASR 转写引擎 (transcribe_engine.py)

核心能力：
1. 保真墙上时间：从 metadata.json / 文件名 / ffprobe 解析精确开录时刻，Silero VAD 切掉静音空白，
   但每一句发言都严格锚定“开录起点 + 原音偏移秒数 = 真实墙上几点几分几秒”，绝不因去静音导致时间前移。
2. 抢话防粘连 + 跨场声纹预填：用中文 3D-Speaker CAM++ (192维) 检测说话人切换，场内聚类后比对本机熟人声纹库；
   仅在直接余弦相似度达标（>=0.64 且领先第二名 >=0.03）时才自动填真名，取消远场相对分兜底，宁留未标记也绝不误认陌生人。
3. 日程前置喂热词：先匹配本地日历日程缓存，把本场会议主题、已登记声纹的姓名与专业术语一并喂给 Qwen3-ASR-1.7B-8bit (MLX)。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

# 默认锁定 HuggingFace 纯离线无遥测模式，杜绝日常转写发起任何外部联网探测
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import numpy as np
import sherpa_onnx

import glossary

SH_TZ = ZoneInfo("Asia/Shanghai")
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
FFMPEG = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"
FFPROBE = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"
SAMPLE_RATE = 16000


@dataclass
class SpeechTurn:
    start_sec: float
    end_sec: float
    embedding: Optional[np.ndarray] = None
    cluster_id: int = 0
    speaker_label: str = "说话人1"
    text: str = ""
    max_self_sim: float = -1.0

    @property
    def duration(self) -> float:
        return max(0.0, self.end_sec - self.start_sec)


@dataclass
class EpisodeResult:
    index: int
    raw_start_sec: float
    raw_end_sec: float
    wall_start: dt.datetime
    wall_end: dt.datetime
    speech_seconds: float
    matched_event: Optional[Dict[str, Any]] = None
    calendar_status: str = "unmatched"
    turns: List[SpeechTurn] = field(default_factory=list)
    speakers_summary: List[str] = field(default_factory=list)
    pending_records: List[Dict[str, Any]] = field(default_factory=list)
    self_max_sim: float = -1.0
    self_speech_intervals: List[Tuple[float, float]] = field(default_factory=list)
    has_unverified_short_speech: bool = False
    near_calendar_overlap: bool = False


def _l2(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-8 else v


def _is_hotword_list_hallucination(txt: str, hotwords: List[str]) -> bool:
    """拦截静音/环境音乐块触发的 Qwen3-ASR 热词表原样复读幻觉（如连续逗号背诵 6+ 个热词）。"""
    if not txt or not hotwords:
        return False
    matched_hw = [hw for hw in hotwords if hw and hw in txt]
    if len(matched_hw) < 6:
        return False
    rem = txt
    for hw in sorted(matched_hw, key=len, reverse=True):
        rem = rem.replace(hw, "")
    rem = re.sub(r"[\s,，、;；。.!！?？:：·\-—/()（）【】\[\]\"'“”‘’]+", "", rem)
    return (len(rem) / max(1, len(txt))) < 0.20


def resolve_recording_start(audio_path: Path) -> Tuple[dt.datetime, str]:
    """按 伴随metadata.json -> 文件名时间戳 -> ffprobe creation_time -> macOS文件创建时间 解析开录起点。"""
    candidates_meta = [
        audio_path.with_suffix(".metadata.json"),
        audio_path.with_name(f"{audio_path.stem}_metadata.json"),
        audio_path.parent / "metadata.json",
    ]
    for mp in candidates_meta:
        if mp.exists():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                for key in ("start_time", "startTime", "record_start_time", "recorded_at", "created_at"):
                    val = m.get(key)
                    if val is not None:
                        if isinstance(val, (int, float)) or str(val).isdigit():
                            num = float(val)
                            ts = num / 1000.0 if num > 1e11 else num
                            return dt.datetime.fromtimestamp(ts, tz=SH_TZ), f"metadata:{mp.name}:{key}"
                        s = str(val).strip().replace("Z", "+00:00")
                        parsed = dt.datetime.fromisoformat(s)
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=SH_TZ)
                        return parsed.astimezone(SH_TZ), f"metadata:{mp.name}:{key}"
            except Exception:
                pass

    stem = audio_path.stem
    # 匹配 2026-12-21_09-05-12 / 2026-12-21 09:05:12 / 20261221_090512 / 2026-12-21_0905
    patterns = [
        (r"(20\d{2})[-_](\d{2})[-_](\d{2})[T _-](\d{2})[-_:](\d{2})[-_:](\d{2})", True),
        (r"(20\d{2})(\d{2})(\d{2})[T _-](\d{2})(\d{2})(\d{2})", True),
        (r"(20\d{2})[-_](\d{2})[-_](\d{2})[T _-](\d{2})[-_:]?(\d{2})", False),
    ]
    for pat, has_sec in patterns:
        m = re.search(pat, stem)
        if m:
            g = [int(x) for x in m.groups()]
            sec = g[5] if has_sec else 0
            try:
                return dt.datetime(g[0], g[1], g[2], g[3], g[4], sec, tzinfo=SH_TZ), "filename_pattern"
            except ValueError:
                continue

    try:
        proc = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(audio_path)],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            fmt = (json.loads(proc.stdout).get("format") or {})
            tags = fmt.get("tags") or {}
            ct = tags.get("creation_time") or tags.get("date")
            if ct:
                s = str(ct).strip().replace("Z", "+00:00")
                parsed = dt.datetime.fromisoformat(s)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=SH_TZ)
                return parsed.astimezone(SH_TZ), "ffprobe_creation_time"
    except Exception:
        pass

    st = audio_path.stat()
    birth = getattr(st, "st_birthtime", st.st_mtime)
    return dt.datetime.fromtimestamp(birth, tz=SH_TZ), "file_birthtime_fallback"


def decode_audio_16k_mono(audio_path: Path) -> np.ndarray:
    cmd = [
        FFMPEG,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "pipe:1",
    ]
    # 直接把解码结果追加到同一缓冲区，不在 communicate() 尾部再拼接整份音频。
    pcm = bytearray()
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=errors
    ) as proc:
        try:
            while block := proc.stdout.read(1024 * 1024):
                pcm.extend(block)
        except BaseException:
            proc.kill()
            raise
        if proc.wait():
            errors.seek(0)
            raise subprocess.CalledProcessError(proc.returncode, cmd, stderr=errors.read(8192))
    return np.frombuffer(memoryview(pcm).toreadonly(), dtype=np.float32)


def write_wav_16k(out_path: Path, samples: np.ndarray) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm16.tobytes())


def _speech_intervals(start: float, end: float, segments) -> List[Tuple[float, float]]:
    """Use speaker changes as boundaries while retaining the entire detected speech interval."""
    # 说话人分离可能漏掉开头、结尾或中间的语音。较长的遗漏区间单独识别说话人。
    anchors = []
    for segment in segments:
        a, b = max(start, start + segment.start), min(end, start + segment.end)
        if a >= b:
            continue
        if anchors and anchors[-1][2] == segment.speaker and a - anchors[-1][1] <= 1.2:
            anchors[-1] = (anchors[-1][0], max(b, anchors[-1][1]), segment.speaker)
        else:
            anchors.append((a, b, segment.speaker))

    cuts = [start]
    covered = start
    for a, b, _ in anchors:
        if b <= covered:
            continue
        if a - covered >= 0.45:
            cuts.extend((covered, a))
        elif covered > start:
            cuts.append((covered + a) / 2)
        covered = b
    cuts.append(covered)
    if covered == start:
        return []
    # 过短的区间并入相邻区间，保留所有语音，不重复转写交叠部分。
    edges = [start]
    for cut in cuts[1:]:
        if cut - edges[-1] >= 0.45 and end - cut >= 0.45:
            edges.append(cut)
    edges.append(end)
    return list(zip(edges, edges[1:]))


class LocalVoiceEngine:
    def __init__(self, settings: Dict[str, Any]) -> None:
        self.settings = settings
        self.vad_model_path = VAULT_ROOT / "models" / "silero_vad.onnx"
        self.spk_model_path = VAULT_ROOT / "models" / settings["speaker_voiceprint"]["embedding_model"]

        spk_cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.spk_model_path), num_threads=4
        )
        self.spk_extractor = sherpa_onnx.SpeakerEmbeddingExtractor(spk_cfg)
        self._asr_model = None
        self.last_skipped_short_speech = False

    @staticmethod
    def extract_self_protos(voiceprints_db: Dict[str, Any]) -> List[np.ndarray]:
        enrolled = (voiceprints_db.get("speakers") or {})
        self_protos: List[np.ndarray] = []
        for s_name, s_info in enrolled.items():
            if s_name == "我" or "（我）" in s_name:
                for pv in (s_info.get("prototypes") or [s_info.get("centroid")]):
                    if pv:
                        self_protos.append(_l2(np.asarray(pv, dtype=np.float32)))
        return self_protos

    def compute_self_sim_multiwindow(
        self, samples: np.ndarray, self_protos: Optional[List[np.ndarray]]
    ) -> float:
        """对 >8s 长段扫描首/中/尾（最多 6 个 8s 窗）取本人声纹最高值，防止开口在首尾被中间 8s 漏扫。"""
        if not self_protos or len(samples) < int(0.9 * SAMPLE_RATE):
            return -1.0
        win = 8 * SAMPLE_RATE
        n = len(samples)
        if n <= win:
            emb = self.compute_embedding(samples)
            if emb is None:
                return -1.0
            return max(float(np.dot(emb, sp)) for sp in self_protos)

        starts = [0, max(0, (n - win) // 2), max(0, n - win)]
        if n > 24 * SAMPLE_RATE:
            step = 6 * SAMPLE_RATE
            pos = step
            while pos + win < n and len(starts) < 6:
                if all(abs(pos - s0) >= 3 * SAMPLE_RATE for s0 in starts):
                    starts.append(pos)
                pos += step
        best = -1.0
        for st in starts[:6]:
            emb = self.compute_embedding(samples[st : st + win])
            if emb is not None:
                s_val = max(float(np.dot(emb, sp)) for sp in self_protos)
                if s_val > best:
                    best = s_val
        return best

    @property
    def asr_model(self):
        if self._asr_model is None:
            asr_cfg = self.settings.get("asr") or {}
            if asr_cfg.get("offline_only", True):
                os.environ["HF_HUB_OFFLINE"] = "1"
                os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
            from mlx_audio.stt.utils import load_model

            model_id = str(asr_cfg["model"]).strip()
            resolved_path: Optional[Path] = None
            cand = Path(model_id).expanduser()
            if cand.exists():
                resolved_path = cand.resolve()
            elif "/" in model_id:
                hub_dir = (
                    Path.home()
                    / ".cache"
                    / "huggingface"
                    / "hub"
                    / f"models--{model_id.replace('/', '--')}"
                    / "snapshots"
                )
                if hub_dir.exists():
                    snaps = sorted(
                        (p for p in hub_dir.iterdir() if p.is_dir() and (p / "config.json").exists()),
                        key=lambda x: x.stat().st_mtime,
                        reverse=True,
                    )
                    if snaps:
                        resolved_path = snaps[0]
            if asr_cfg.get("offline_only", True) and resolved_path is None:
                raise RuntimeError(
                    f"本地未找到离线语音模型快照 ({model_id})。请先执行 scripts/setup_models.sh 下载模型后再离线运行。"
                )
            self._asr_model = load_model(str(resolved_path or model_id))
        return self._asr_model

    def compute_embedding(self, samples: np.ndarray) -> Optional[np.ndarray]:
        if len(samples) < int(0.9 * SAMPLE_RATE):
            return None
        # 取中间最稳定的最多 8 秒语音提取声纹，既抗边缘杂音又让 3 小时长音频秒级跑完
        max_len = 8 * SAMPLE_RATE
        if len(samples) > max_len:
            mid = len(samples) // 2
            samples = samples[mid - max_len // 2 : mid + max_len // 2]
        stream = self.spk_extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples.tolist())
        stream.input_finished()
        if not self.spk_extractor.is_ready(stream):
            return None
        emb = np.asarray(self.spk_extractor.compute(stream), dtype=np.float32)
        return _l2(emb)

    @staticmethod
    def _prepare_vad_waveform(waveform: np.ndarray) -> np.ndarray:
        """
        为 Silero VAD 生成抗瞬态敲击的 3 秒滑窗 P95 分位数自动增益副本（不影响原波形声纹提取）：
        - 用 95% 分位数替代峰值测算增益，防止单声鼠标点击/咳嗽（占窗口 <5%）压死整段远场小音量人声放大；
        - 仅对 p95 >= 0.004 (-48 dBFS) 且 < 0.14 的微弱人声温和放大最多 8 倍 (+18 dB)，并用 tanh 软限幅防爆音。
        """
        if len(waveform) == 0:
            return waveform
        out = waveform.copy()
        block = 3 * SAMPLE_RATE
        for start in range(0, len(out), block):
            seg = out[start : start + block]
            if len(seg) == 0:
                continue
            p95 = float(np.percentile(np.abs(seg), 95))
            if 0.004 <= p95 < 0.14:
                gain = min(8.0, 0.14 / p95)
                out[start : start + block] = np.tanh(seg * gain).astype(np.float32)
        return out

    def run_vad(self, waveform: np.ndarray) -> List[Tuple[float, float]]:
        v_set = self.settings["vad_and_slicing"]
        vad_thresh = float(v_set.get("vad_threshold", 0.26))
        sil_cfg = sherpa_onnx.SileroVadModelConfig(
            model=str(self.vad_model_path),
            threshold=vad_thresh,
            min_silence_duration=0.35,
            min_speech_duration=float(v_set.get("min_speech_duration_sec", 0.45)),
            window_size=512,
            max_speech_duration=float(v_set.get("max_turn_duration_sec", 28.0)),
        )
        vad_cfg = sherpa_onnx.VadModelConfig(
            silero_vad=sil_cfg, sample_rate=SAMPLE_RATE, num_threads=2
        )
        vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=120)

        # 12 秒同时是 3 秒增益窗口和 512 采样点的整数倍。整段共用一个检测器。
        win = 512
        total = len(waveform)
        block = 12 * SAMPLE_RATE
        raw_segs: List[Tuple[float, float]] = []
        for idx in range(0, total, win):
            if idx % block == 0:
                vad_wav = self._prepare_vad_waveform(waveform[idx : idx + block])
            offset = idx % block
            chunk = vad_wav[offset : offset + win]
            if len(chunk) < win:
                chunk = np.pad(chunk, (0, win - len(chunk)))
            vad.accept_waveform(chunk.tolist())
            while not vad.empty():
                seg = vad.front
                s_sec = seg.start / SAMPLE_RATE
                e_sec = (seg.start + len(seg.samples)) / SAMPLE_RATE
                raw_segs.append((s_sec, min(e_sec, total / SAMPLE_RATE)))
                vad.pop()
        vad.flush()
        while not vad.empty():
            seg = vad.front
            s_sec = seg.start / SAMPLE_RATE
            e_sec = (seg.start + len(seg.samples)) / SAMPLE_RATE
            raw_segs.append((s_sec, min(e_sec, total / SAMPLE_RATE)))
            vad.pop()
        return raw_segs

    def split_turn_on_speaker_change(
        self, waveform: np.ndarray, s_sec: float, e_sec: float
    ) -> List[Tuple[float, float, Optional[np.ndarray]]]:
        """对 >3.0 秒的连续无静音语音块优先用 pyannote-segmentation-3-0 做 10ms 帧级零停顿换人切分（兼顾同桌快速接话与抗混响）。"""
        dur = e_sec - s_sec
        if dur <= 3.0:
            seg_audio = waveform[int(s_sec * SAMPLE_RATE) : int(e_sec * SAMPLE_RATE)]
            return [(s_sec, e_sec, self.compute_embedding(seg_audio))]

        pyannote_onnx = VAULT_ROOT / "models" / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
        if pyannote_onnx.exists() and dur <= 120.0:
            if not hasattr(self, "_pyannote_diarizer"):
                sd_cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
                    segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                        pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                            model=str(pyannote_onnx)
                        ),
                        num_threads=4,
                    ),
                    embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                        model=str(self.spk_model_path),
                        num_threads=4,
                    ),
                    clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=0.45),
                    min_duration_on=0.35,
                    min_duration_off=0.30,
                )
                self._pyannote_diarizer = sherpa_onnx.OfflineSpeakerDiarization(sd_cfg)

            sub_wav = waveform[int(s_sec * SAMPLE_RATE) : int(e_sec * SAMPLE_RATE)]
            segs = self._pyannote_diarizer.process(sub_wav).sort_by_start_time()
            if len(segs) >= 2:
                intervals = _speech_intervals(s_sec, e_sec, segs)
                if intervals:
                    return [
                        (a, b, self.compute_embedding(waveform[int(a * SAMPLE_RATE):int(b * SAMPLE_RATE)]))
                        for a, b in intervals
                    ]

        win_sec = 3.5
        step_sec = 1.75
        pts: List[Tuple[float, np.ndarray]] = []
        t = s_sec
        while t + win_sec <= e_sec + 0.2:
            w_end = min(e_sec, t + win_sec)
            if w_end - t < 1.6:
                break
            emb = self.compute_embedding(waveform[int(t * SAMPLE_RATE) : int(w_end * SAMPLE_RATE)])
            if emb is not None:
                pts.append((t + (w_end - t) * 0.5, emb))
            t += step_sec

        if len(pts) < 2:
            seg_audio = waveform[int(s_sec * SAMPLE_RATE) : int(e_sec * SAMPLE_RATE)]
            return [(s_sec, e_sec, self.compute_embedding(seg_audio))]

        cuts = [s_sec]
        anchor_emb = pts[0][1]
        for idx in range(1, len(pts)):
            mid_t, cur_emb = pts[idx]
            if float(np.dot(anchor_emb, cur_emb)) < 0.42:
                cut_t = round((pts[idx - 1][0] + mid_t) * 0.5, 2)
                if cut_t - cuts[-1] >= 1.8 and (e_sec - cut_t) >= 1.8:
                    cuts.append(cut_t)
                    anchor_emb = cur_emb
            else:
                anchor_emb = _l2(anchor_emb * 0.7 + cur_emb * 0.3)
        cuts.append(e_sec)

        out: List[Tuple[float, float, Optional[np.ndarray]]] = []
        for a, b in zip(cuts[:-1], cuts[1:]):
            seg_audio = waveform[int(a * SAMPLE_RATE) : int(b * SAMPLE_RATE)]
            out.append((a, b, self.compute_embedding(seg_audio)))
        return out

    def build_episodes(
        self,
        waveform: np.ndarray,
        rec_start: dt.datetime,
        raw_segs: List[Tuple[float, float]],
        self_protos: Optional[List[np.ndarray]] = None,
    ) -> List[EpisodeResult]:
        self.last_skipped_short_speech = False
        if not raw_segs:
            return []
        v_set = self.settings["vad_and_slicing"]
        ep_gap = float(v_set.get("episode_break_silence_sec", 300.0))
        turn_gap = float(v_set.get("turn_silence_gap_sec", 0.75))
        max_turn = float(v_set.get("max_turn_duration_sec", 28.0))
        min_ep_speech = float(v_set.get("min_episode_speech_sec", 1.2))
        soft_self_thresh = float((self.settings.get("tiering") or {}).get("self_soft_cosine_threshold", 0.56))

        # 1. 先按长静音（默认 5 分钟）切分场次 Episodes
        ep_groups: List[List[Tuple[float, float]]] = [[raw_segs[0]]]
        for seg in raw_segs[1:]:
            prev_end = ep_groups[-1][-1][1]
            if seg[0] - prev_end >= ep_gap:
                ep_groups.append([seg])
            else:
                ep_groups[-1].append(seg)

        episodes: List[EpisodeResult] = []
        ep_idx = 0
        for grp in ep_groups:
            speech_sum = sum(e - s for s, e in grp)
            if speech_sum < min_ep_speech:
                if speech_sum >= 0.45:
                    self.last_skipped_short_speech = True
                continue
            ep_idx += 1

            # 2. 先对长无静音块做零停顿换人切分；合并短句前先计算各自未冲淡的本人声纹最高分
            atomic_segs: List[Tuple[float, float, Optional[np.ndarray]]] = []
            for s, e in grp:
                atomic_segs.extend(self.split_turn_on_speaker_change(waveform, s, e))

            turns: List[SpeechTurn] = []
            for s, e, emb in atomic_segs:
                seg_samples = waveform[int(s * SAMPLE_RATE) : int(e * SAMPLE_RATE)]
                cur_self_sim = self.compute_self_sim_multiwindow(seg_samples, self_protos) if self_protos else -1.0
                if cur_self_sim < 0 and emb is not None and self_protos:
                    cur_self_sim = max(float(np.dot(emb, sp)) for sp in self_protos)

                if not turns:
                    turns.append(SpeechTurn(start_sec=s, end_sec=e, embedding=emb, max_self_sim=cur_self_sim))
                    continue
                prev = turns[-1]
                gap = s - prev.end_sec
                combined_dur = e - prev.start_sec
                # 缺失声纹的极短句禁止盲目并入另一说话人；有声纹才按 0.60 合并，且绝不冲淡本人最高分
                if prev.embedding is not None and emb is not None:
                    sim = float(np.dot(prev.embedding, emb))
                    same_voice = sim >= 0.60
                else:
                    same_voice = False
                if gap <= turn_gap and combined_dur <= max_turn and same_voice:
                    prev_dur = prev.duration
                    cur_dur = max(0.1, e - s)
                    prev.end_sec = max(prev.end_sec, e)
                    prev.max_self_sim = max(prev.max_self_sim, cur_self_sim)
                    prev.embedding = _l2(prev.embedding * prev_dur + emb * cur_dur)
                else:
                    turns.append(SpeechTurn(start_sec=s, end_sec=e, embedding=emb, max_self_sim=cur_self_sim))

            raw_s = turns[0].start_sec
            raw_e = turns[-1].end_sec
            ep_self_max = max((t.max_self_sim for t in turns), default=-1.0)
            ep_unverified = any(t.embedding is None for t in turns)
            ep_self_ivs = [(t.start_sec, t.end_sec) for t in turns if t.max_self_sim >= soft_self_thresh]
            episodes.append(
                EpisodeResult(
                    index=ep_idx,
                    raw_start_sec=raw_s,
                    raw_end_sec=raw_e,
                    wall_start=rec_start + dt.timedelta(seconds=raw_s),
                    wall_end=rec_start + dt.timedelta(seconds=raw_e),
                    speech_seconds=round(speech_sum, 1),
                    turns=turns,
                    self_max_sim=round(ep_self_max, 4) if ep_self_max > -1.0 else -1.0,
                    self_speech_intervals=ep_self_ivs,
                    has_unverified_short_speech=ep_unverified,
                )
            )
        return episodes

    def split_episodes_on_calendar_boundaries(
        self,
        episodes: List[EpisodeResult],
        schedule_record: Dict[str, Any],
        rec_start: dt.datetime,
    ) -> List[EpisodeResult]:
        """当两场会议背靠背连续召开（中间静音不足 5 分钟未切开）时，按日程交界点附近停顿自动拆成独立场次。"""
        events = schedule_record.get("events") or []
        if not episodes or not events:
            return episodes

        parsed_events: List[Tuple[dt.datetime, dt.datetime, Dict[str, Any]]] = []
        for ev in events:
            try:
                es = dt.datetime.strptime(ev["start_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
                ee = dt.datetime.strptime(ev["end_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
                parsed_events.append((es, ee, ev))
            except Exception:
                continue
        if len(parsed_events) < 2:
            return episodes

        out_eps: List[EpisodeResult] = []
        for ep in episodes:
            if len(ep.turns) < 2:
                out_eps.append(ep)
                continue
            overlapping = []
            for es, ee, ev in parsed_events:
                ov = (min(ep.wall_end, ee) - max(ep.wall_start, es)).total_seconds()
                if ov >= 120.0:
                    overlapping.append((es, ee, ev))
            if len(overlapping) < 2:
                out_eps.append(ep)
                continue

            overlapping.sort(key=lambda x: x[0])
            cut_indices = {0, len(ep.turns)}
            for idx_ev in range(len(overlapping) - 1):
                _, prev_end, _ = overlapping[idx_ev]
                next_start, _, _ = overlapping[idx_ev + 1]
                # 取前会结束与后会开始的交界点
                boundary_dt = next_start if next_start <= prev_end else prev_end + (next_start - prev_end) / 2
                target_off = (boundary_dt - rec_start).total_seconds()
                # 在交界点前后 10 分钟内找相邻 turns 的最大停顿间隙；无停顿则取最接近交界点的 turn 边界
                best_split_idx = None
                best_score = -1e9
                for ti in range(1, len(ep.turns)):
                    t_prev = ep.turns[ti - 1]
                    t_cur = ep.turns[ti]
                    gap = max(0.0, t_cur.start_sec - t_prev.end_sec)
                    mid = (t_prev.end_sec + t_cur.start_sec) * 0.5
                    dist = abs(mid - target_off)
                    if dist <= 600.0:
                        score = gap * 20.0 - dist * 0.05
                        if score > best_score:
                            best_score = score
                            best_split_idx = ti
                if best_split_idx is not None:
                    cut_indices.add(best_split_idx)

            sorted_cuts = sorted(cut_indices)
            if len(sorted_cuts) <= 2:
                out_eps.append(ep)
                continue
            soft_self_thresh = float((self.settings.get("tiering") or {}).get("self_soft_cosine_threshold", 0.56))
            for a_idx, b_idx in zip(sorted_cuts[:-1], sorted_cuts[1:]):
                sub_turns = ep.turns[a_idx:b_idx]
                if not sub_turns:
                    continue
                sub_speech = sum(t.duration for t in sub_turns)
                has_self_sub = any(t.max_self_sim >= soft_self_thresh for t in sub_turns)
                if sub_speech < 1.2 and not has_self_sub:
                    if sub_speech >= 0.45:
                        self.last_skipped_short_speech = True
                    continue
                raw_s = sub_turns[0].start_sec
                raw_e = sub_turns[-1].end_sec
                sub_self_max = max((t.max_self_sim for t in sub_turns), default=-1.0)
                out_eps.append(
                    EpisodeResult(
                        index=0,
                        raw_start_sec=raw_s,
                        raw_end_sec=raw_e,
                        wall_start=rec_start + dt.timedelta(seconds=raw_s),
                        wall_end=rec_start + dt.timedelta(seconds=raw_e),
                        speech_seconds=round(sub_speech, 1),
                        turns=sub_turns,
                        self_max_sim=round(sub_self_max, 4) if sub_self_max > -1.0 else -1.0,
                        self_speech_intervals=[(t.start_sec, t.end_sec) for t in sub_turns if t.max_self_sim >= soft_self_thresh],
                        has_unverified_short_speech=any(t.embedding is None for t in sub_turns),
                    )
                )

        for i, ep in enumerate(out_eps, 1):
            ep.index = i
        return out_eps

    def match_calendar(
        self, ep: EpisodeResult, schedule_record: Dict[str, Any]
    ) -> None:
        ep.near_calendar_overlap = False
        status = schedule_record.get("status", "offline_no_cache")
        events = schedule_record.get("events") or []
        if not events:
            ep.calendar_status = "pending_intranet" if status == "offline_no_cache" else "unmatched"
            return

        c_set = self.settings["calendar_matching"]
        near_cal_sec = float((self.settings.get("tiering") or {}).get("near_calendar_protect_sec", 15.0))
        early_grace = dt.timedelta(minutes=float(c_set.get("early_start_grace_minutes", 10.0)))
        over_grace = dt.timedelta(minutes=float(c_set.get("overtime_grace_minutes", 15.0)))
        min_ov_sec = float(c_set.get("min_overlap_minutes", 3.0)) * 60.0
        min_ratio = float(c_set.get("min_overlap_ratio", 0.25))

        best_ev = None
        best_score = 0.0
        ep_dur = max(1.0, (ep.wall_end - ep.wall_start).total_seconds())

        for ev in events:
            try:
                ev_s = dt.datetime.strptime(ev["start_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
                ev_e = dt.datetime.strptime(ev["end_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
            except Exception:
                continue
            direct_ov = max(0.0, (min(ep.wall_end, ev_e) - max(ep.wall_start, ev_s)).total_seconds())
            if direct_ov >= near_cal_sec:
                ep.near_calendar_overlap = True
            if direct_ov < 60.0:
                continue
            win_s = ev_s - early_grace
            win_e = ev_e + over_grace
            ov = (min(ep.wall_end, win_e) - max(ep.wall_start, win_s)).total_seconds()
            if ov > 0 and (ov >= min_ov_sec or (ov / ep_dur) >= min_ratio):
                # 优先取与真实排期直接重叠最多的会议
                score = direct_ov + ov * 0.1
                if score > best_score:
                    best_score = score
                    best_ev = ev

        if best_ev:
            ep.matched_event = best_ev
            ep.calendar_status = "matched"
        else:
            ep.calendar_status = "unmatched"

    def diarize_and_identify_speakers(
        self,
        ep: EpisodeResult,
        waveform: np.ndarray,
        voiceprints_db: Dict[str, Any],
        episode_tag: str,
    ) -> None:
        sp_set = self.settings["speaker_voiceprint"]
        cluster_thresh = float(sp_set.get("same_episode_cluster_threshold", 0.62))
        auto_thresh = float(sp_set.get("auto_fill_cosine_threshold", 0.64))
        margin_thresh = float(sp_set.get("auto_fill_margin_threshold", 0.03))
        hint_thresh = float(sp_set.get("hint_cosine_threshold", 0.48))
        enable_pending = bool(sp_set.get("enable_pending_samples", False))
        soft_self_thresh = float((self.settings.get("tiering") or {}).get("self_soft_cosine_threshold", 0.56))
        self_protos = self.extract_self_protos(voiceprints_db)

        # 1. 场内声纹聚类（仅 >=3.0s 的稳定发言可开辟新说话人簇，防止大讲堂1秒咳嗽/笑声碎成几十个假说话人）
        centroids: List[np.ndarray] = []
        weights: List[float] = []
        order = sorted(range(len(ep.turns)), key=lambda i: ep.turns[i].duration, reverse=True)
        assigned: Dict[int, int] = {}

        for idx in order:
            t = ep.turns[idx]
            if t.embedding is None:
                continue
            if not centroids:
                centroids.append(t.embedding.copy())
                weights.append(t.duration)
                assigned[idx] = 0
                continue
            sims = [float(np.dot(t.embedding, c)) for c in centroids]
            best_c = int(np.argmax(sims))
            if sims[best_c] >= cluster_thresh or t.duration < 3.0:
                if sims[best_c] >= 0.56:
                    assigned[idx] = best_c
                    if t.duration >= 2.0:
                        w_old = weights[best_c]
                        w_new = w_old + t.duration
                        centroids[best_c] = _l2((centroids[best_c] * w_old + t.embedding * t.duration) / w_new)
                        weights[best_c] = w_new
            else:
                new_cid = len(centroids)
                centroids.append(t.embedding.copy())
                weights.append(t.duration)
                assigned[idx] = new_cid

        # 极短句（如 "好"、"嗯"）跟随最近邻说话人
        for i, t in enumerate(ep.turns):
            if i in assigned:
                t.cluster_id = assigned[i]
            else:
                nearest_cid = 0
                best_dist = 1e9
                for j, other in enumerate(ep.turns):
                    if j in assigned:
                        dist = min(abs(t.start_sec - other.end_sec), abs(other.start_sec - t.end_sec))
                        if dist < best_dist:
                            best_dist = dist
                            nearest_cid = assigned[j]
                t.cluster_id = nearest_cid

        if not centroids:
            max_self = -1.0
            self_ivs: List[Tuple[float, float]] = []
            for t in ep.turns:
                t.speaker_label = "未标记说话人1"
                if t.max_self_sim > max_self:
                    max_self = t.max_self_sim
                if t.max_self_sim >= soft_self_thresh:
                    self_ivs.append((t.start_sec, t.end_sec))
            ep.speakers_summary = ["未标记说话人1"]
            ep.has_unverified_short_speech = True
            ep.self_max_sim = round(max_self, 4) if max_self > -1.0 else -1.0
            ep.self_speech_intervals = self_ivs
            return

        # 2. 严格直接余弦匹配（彻底取消 Z-Norm 相对拔高兜底，宁留未标记也绝不把陌生人误认成熟人）
        enrolled = (voiceprints_db.get("speakers") or {})
        calendar_people = (ep.matched_event or {}).get("participants") or []
        used_names = set()
        cluster_labels: Dict[int, str] = {}
        anon_idx = 0

        def _match_enrolled_strict(emb_vec: np.ndarray) -> Tuple[Optional[str], float, float]:
            scores: List[Tuple[str, float]] = []
            for name, info in enrolled.items():
                protos = info.get("prototypes") or [info.get("centroid")]
                name_sim = -1.0
                for pv in protos:
                    if not pv:
                        continue
                    sim = float(np.dot(emb_vec, _l2(np.asarray(pv, dtype=np.float32))))
                    if sim > name_sim:
                        name_sim = sim
                scores.append((name, name_sim))
            if not scores:
                return None, -1.0, -1.0
            scores.sort(key=lambda x: x[1], reverse=True)
            top_n, top_s = scores[0]
            sec_s = scores[1][1] if len(scores) > 1 else -1.0
            return top_n, top_s, sec_s

        for cid, cent in enumerate(centroids):
            top_sim_name, top_sim, sec_sim = _match_enrolled_strict(cent)
            chosen_name = None
            if top_sim_name and top_sim >= auto_thresh and (top_sim - sec_sim) >= margin_thresh:
                if top_sim_name not in used_names or top_sim >= (auto_thresh + 0.04):
                    chosen_name = top_sim_name

            if chosen_name:
                cluster_labels[cid] = chosen_name
                used_names.add(chosen_name)
            else:
                cid_turns = [t for t in ep.turns if t.cluster_id == cid]
                clean_secs = sum(t.duration for t in cid_turns if t.duration >= 1.5)
                if clean_secs < 8.0:
                    cluster_labels[cid] = "现场互动"
                    continue
                if not enable_pending:
                    anon_idx += 1
                    cluster_labels[cid] = f"未标记说话人{anon_idx}"
                    continue

                hints: List[str] = []
                if top_sim_name and top_sim >= hint_thresh:
                    hints.append(f"声纹近似:{top_sim_name}({top_sim:.2f})")
                unmatched_cal = [p for p in calendar_people if p not in used_names]
                if unmatched_cal and len(calendar_people) <= 12:
                    hints.append("日程参会:" + "/".join(unmatched_cal[:3]))
                pending_id = f"spk_{episode_tag}_{cid + 1:02d}"
                short_tag = f"{ep.wall_start.strftime('%H%M')}_{ep.index}号{cid + 1}"
                placeholder = f"[待确认:{short_tag}]"
                cluster_labels[cid] = placeholder

                longest = max(cid_turns, key=lambda x: x.duration)
                s_idx = max(0, int(longest.start_sec * SAMPLE_RATE))
                e_idx = min(len(waveform), int(min(longest.end_sec, longest.start_sec + 12.0) * SAMPLE_RATE))
                sample_wav = VAULT_ROOT / "config" / "speaker_samples" / f"{pending_id}.wav"
                write_wav_16k(sample_wav, waveform[s_idx:e_idx])

                ep.pending_records.append(
                    {
                        "id": pending_id,
                        "placeholder": placeholder,
                        "cluster_id": cid,
                        "episode_time": f"{ep.wall_start.strftime('%Y-%m-%d %H:%M')}–{ep.wall_end.strftime('%H:%M')}",
                        "meeting_title": (ep.matched_event or {}).get("title") or "非日程对话",
                        "candidate_hints": hints,
                        "clean_seconds": round(clean_secs, 1),
                        "embedding": cent.tolist(),
                        "sample_wav": str(sample_wav),
                        "sample_text": "",
                        "files": [],
                    }
                )

        # 3. 单句熟人直认校准 & 本人精确开口区间收集（绝不因大簇混合冲淡本人得分）
        max_self = float(getattr(ep, "self_max_sim", -1.0))
        self_ivs: List[Tuple[float, float]] = []
        has_unverified = False
        for t in ep.turns:
            turn_raw_self = float(getattr(t, "max_self_sim", -1.0))
            if t.embedding is None:
                has_unverified = True
            elif self_protos:
                dot_self = max(float(np.dot(t.embedding, sp)) for sp in self_protos)
                turn_raw_self = max(turn_raw_self, dot_self)
            t.max_self_sim = turn_raw_self
            if turn_raw_self > max_self:
                max_self = turn_raw_self

            base_label = cluster_labels.get(t.cluster_id, "未标记说话人1")
            if t.duration >= 1.8 and t.embedding is not None and enrolled:
                top_n, top_s, sec_s = _match_enrolled_strict(t.embedding)
                if top_n and top_s >= auto_thresh and (top_s - sec_s) >= margin_thresh:
                    t.speaker_label = top_n
                else:
                    t.speaker_label = base_label
            else:
                t.speaker_label = base_label

            if t.speaker_label == "我" or "（我）" in t.speaker_label or turn_raw_self >= soft_self_thresh:
                self_ivs.append((t.start_sec, t.end_sec))

        ep.self_max_sim = round(max_self, 4) if max_self > -1.0 else -1.0
        ep.self_speech_intervals = self_ivs
        ep.has_unverified_short_speech = ep.has_unverified_short_speech or has_unverified
        ep.speakers_summary = list(dict.fromkeys(t.speaker_label for t in ep.turns))

    def transcribe_episode(
        self,
        ep: EpisodeResult,
        waveform: np.ndarray,
        hotwords_cfg: Dict[str, Any],
    ) -> None:
        replacements: Dict[str, str] = dict(hotwords_cfg.get("replacements") or {})

        cal_title = (ep.matched_event or {}).get("title") or ""
        title_tokens = [w for w in re.split(r"[\s:：·\-—/()（）【】\[\]]+", cal_title) if len(w) >= 2]

        cal_people, merged_hotwords = glossary.prompt_words(hotwords_cfg, ep.matched_event or {}, title_tokens)

        ctx_parts = ["请将录音准确转写为带标点的标准简体中文。"]
        if cal_title:
            ctx_parts.append(f"当前会议主题：{cal_title}。")
        if cal_people:
            ctx_parts.append(f"参会人员：{'、'.join(cal_people)}。")
        sys_prompt = "".join(ctx_parts)

        model = self.asr_model
        lang = self.settings["asr"].get("language", "Chinese")
        max_tok = max(2048, int(self.settings["asr"].get("max_tokens", 2048)))
        total_len = len(waveform)

        # 将同一说话人连续发言（间隔 <= 4s、总长 <= 45s）聚合成紧凑片段（保证时间戳精准到 45 秒内，方便秒切原音铁证）
        coalesced: List[SpeechTurn] = []
        for t in ep.turns:
            if (
                coalesced
                and coalesced[-1].speaker_label == t.speaker_label
                and (t.start_sec - coalesced[-1].end_sec) <= 4.0
                and (t.end_sec - coalesced[-1].start_sec) <= 45.0
            ):
                coalesced[-1].end_sec = max(coalesced[-1].end_sec, t.end_sec)
            else:
                coalesced.append(
                    SpeechTurn(
                        start_sec=t.start_sec,
                        end_sec=t.end_sec,
                        embedding=t.embedding,
                        cluster_id=t.cluster_id,
                        speaker_label=t.speaker_label,
                    )
                )
        ep.turns = coalesced

        total_blocks = len(ep.turns)
        for b_idx, t in enumerate(ep.turns, 1):
            pad_s = max(0, int((t.start_sec - 0.15) * SAMPLE_RATE))
            pad_e = min(total_len, int((t.end_sec + 0.15) * SAMPLE_RATE))
            chunk = waveform[pad_s:pad_e]
            if len(chunk) < int(0.3 * SAMPLE_RATE):
                continue
            c_p95 = float(np.percentile(np.abs(chunk), 95))
            if 0.004 <= c_p95 < 0.14:
                chunk = np.tanh(chunk * min(8.0, 0.14 / c_p95)).astype(np.float32)
            if b_idx == 1 or b_idx % 10 == 0 or b_idx == total_blocks:
                print(
                    f"[ASR] Ep {ep.index}: block {b_idx}/{total_blocks} ({t.start_sec/60:.1f}m–{t.end_sec/60:.1f}m, {t.speaker_label})",
                    flush=True,
                )
            out = model.generate(
                chunk,
                language=lang,
                hotwords=merged_hotwords if merged_hotwords else None,
                system_prompt=sys_prompt,
                chunk_duration=60.0,
                batch_size=4,
                max_tokens=max_tok,
                temperature=0.0,
                verbose=False,
            )
            txt = (out.text if hasattr(out, "text") else str(out)).strip()
            if sys_prompt and sys_prompt in txt:
                txt = txt.replace(sys_prompt, "").strip()
            txt = re.sub(r"请将录音准确转写为带标点的标准简体中文。?(当前会议主题：[^。]+。)?(参会人员：[^。]+。)?", "", txt).strip()
            if _is_hotword_list_hallucination(txt, merged_hotwords):
                txt = ""
            for wrong, right in sorted(replacements.items(), key=lambda pair: -len(pair[0])):
                if wrong in txt:
                    txt = txt.replace(wrong, right)
            t.text = txt

        # 回填待确认说话人的代表原话预览，方便你一眼认出是谁
        for rec in ep.pending_records:
            cid = rec["cluster_id"]
            samples_txt = [t.text for t in ep.turns if t.cluster_id == cid and len(t.text) >= 4]
            rec["sample_text"] = " / ".join(samples_txt[:2])[:120]
