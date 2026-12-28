#!/usr/bin/env python3
"""
熟人声纹防污染管理器 (speaker_cli.py)

核心原则（严防声纹库越用越脏）：
- 批处理脚本遇到不确定的声音绝不自动写进 voiceprints.json，而是放进 pending_speakers.json 并保存一段试听小音频。
- 只有你运行 `speaker_cli.py confirm <待确认编号> <真实姓名>`（或直接口头告诉 Agent 确认）后，
  才会把该段 192 维中文 CAM++ 声纹正式写入熟人档案，并自动把对应文稿里的占位符批量替换成真名！
- 也支持 `speaker_cli.py enroll <真实姓名> <干净音频路径>` 提前录入你本人（"我"）或核心同事的声音。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import sherpa_onnx
import glossary
import speaker_profile

SH_TZ = ZoneInfo("Asia/Shanghai")
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
VOICEPRINTS_PATH = VAULT_ROOT / "config" / "voiceprints.json"
PENDING_PATH = VAULT_ROOT / "config" / "pending_speakers.json"
HOTWORDS_PATH = VAULT_ROOT / "config" / "hotwords.json"
MODEL_PATH = VAULT_ROOT / "models" / "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
FFMPEG = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"


def _l2_norm(vec: List[float]) -> List[float]:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm < 1e-8:
        return arr.tolist()
    return (arr / norm).tolist()


def _load_wav_16k_mono(audio_path: Path) -> np.ndarray:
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
        "16000",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def extract_embedding_from_file(audio_path: Path) -> tuple[List[float], float]:
    samples = _load_wav_16k_mono(audio_path)
    dur = len(samples) / 16000.0
    if dur < 1.5:
        raise ValueError(f"音频太短 ({dur:.1f}s)，建议至少提供 4 秒以上清晰单人语音用于登记声纹。")
    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL_PATH), num_threads=2)
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    stream = extractor.create_stream()
    stream.accept_waveform(16000, samples.tolist())
    stream.input_finished()
    if not extractor.is_ready(stream):
        raise ValueError("音频有效语音不足以提取声纹向量。")
    emb = extractor.compute(stream)
    return _l2_norm(emb), dur


def _save_speaker_embedding(
    name: str,
    new_vec: List[float],
    duration_sec: float,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    *, remark=None, suggestion=None,
) -> Dict:
    db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8"))
    speakers = db.setdefault("speakers", {})
    name = glossary.canonical_name(name, speakers)
    now_s = dt.datetime.now(SH_TZ).isoformat(timespec="seconds")

    if name in speakers:
        entry = speakers[name]
        protos: List[List[float]] = entry.get("prototypes") or [entry["centroid"]]
        protos.append(_l2_norm(new_vec))
        if name != "我" and "（我）" not in name:
            protos = protos[-5:]
        mean_vec = _l2_norm(np.mean(np.asarray(protos, dtype=np.float32), axis=0).tolist())
        entry["centroid"] = mean_vec
        entry["prototypes"] = protos
        entry["samples_count"] = int(entry.get("samples_count", 1)) + 1
        entry["total_seconds"] = round(float(entry.get("total_seconds", 0.0)) + duration_sec, 1)
        if vip_alert is not None:
            entry["vip_alert"] = bool(vip_alert)
        elif "vip_alert" not in entry:
            entry["vip_alert"] = False
        entry["updated_at"] = now_s
    else:
        norm_v = _l2_norm(new_vec)
        speakers[name] = {
            "name": name,
            "centroid": norm_v,
            "prototypes": [norm_v],
            "samples_count": 1,
            "total_seconds": round(duration_sec, 1),
            "tag": "",
            "vip_alert": bool(vip_alert) if vip_alert is not None else False,
            "created_at": now_s,
            "updated_at": now_s,
        }

        suggestion = suggestion or speaker_profile.suggest(day=now_s, origin="音频文件登记")
        speaker_profile.update(speakers[name], suggestion=suggestion)
    speaker_profile.update(speakers[name], role=tag, remark=remark)
    VOICEPRINTS_PATH.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return speakers[name]


def _refresh_vip_text_in_md(path: Path, real_name: str) -> None:
    """当通过 confirm 写入了重点标记人物（VIP）时，同步补全该文件内的 VIP 顶栏与 [★重点标记]。"""
    db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8"))
    info = (db.get("speakers") or {}).get(real_name) or {}
    if not info.get("vip_alert"):
        return
    txt = path.read_text(encoding="utf-8")
    txt = re.sub(
        rf"(\*\*\[[^\]]+\] ){re.escape(real_name)}(?! \[★重点标记\])(\*\*：)",
        rf"\1{real_name} [★重点标记]\2",
        txt,
    )
    txt = re.sub(
        rf"(  - \*\*){re.escape(real_name)}(?! \[★重点标记\])(\*\*：)",
        rf"\1{real_name} [★重点标记]\2",
        txt,
    )
    if "vip_speakers:" in txt:
        def _upd_vip(m):
            arr = json.loads(m.group(1))
            if real_name not in arr:
                arr.append(real_name)
            return f"vip_speakers: {json.dumps(arr, ensure_ascii=False)}"
        txt = re.sub(r"^vip_speakers:\s*(\[.*\])\s*$", _upd_vip, txt, flags=re.M)
    path.write_text(txt, encoding="utf-8")


def _replace_placeholder_in_vault(placeholder: str, real_name: str, target_files: List[str]) -> List[str]:
    updated: List[str] = []
    candidates = [Path(p) for p in target_files if p]
    if not candidates:
        for folder in (VAULT_ROOT / "episodes", VAULT_ROOT / "meetings"):
            if folder.exists():
                candidates.extend(folder.glob("*.md"))
    seen = set()
    for path in candidates:
        p = path if path.is_absolute() else (VAULT_ROOT / path)
        if not p.exists() or p in seen:
            continue
        seen.add(p)
        txt = p.read_text(encoding="utf-8")
        if placeholder in txt:
            lines = [
                ln for ln in txt.splitlines()
                if not (placeholder in ln and "→ 确认命令：" in ln)
            ]
            cleaned = []
            for idx_l, ln in enumerate(lines):
                if ln.strip() == "- **⚠️ 待你 10 秒确认的新声音**：":
                    nxt = lines[idx_l + 1] if idx_l + 1 < len(lines) else ""
                    if "→ 确认命令：" not in nxt:
                        continue
                cleaned.append(ln)
            new_txt = "\n".join(cleaned).replace(placeholder, real_name) + "\n"
            p.write_text(new_txt, encoding="utf-8")
            _refresh_vip_text_in_md(p, real_name)
            updated.append(str(p))
    return updated


def cmd_list() -> int:
    db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8"))
    pend = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    out = {
        "enrolled_speakers": [
            {
                "name": k,
                "samples_count": v.get("samples_count", 1),
                "total_seconds": v.get("total_seconds", 0),
                "vip_alert": bool(v.get("vip_alert", False)),
                "tag": v.get("tag", ""),
                **speaker_profile.fields(v),
                "updated_at": v.get("updated_at"),
            }
            for k, v in (db.get("speakers") or {}).items()
        ],
        "pending_confirmations": [
            {
                "id": item["id"],
                "placeholder": item["placeholder"],
                "episode_time": item.get("episode_time"),
                "meeting_title": item.get("meeting_title"),
                "candidate_hints": item.get("candidate_hints"),
                "sample_text": item.get("sample_text"),
                "sample_wav": item.get("sample_wav"),
            }
            for item in (pend.get("pending") or [])
        ],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_enroll(
    name: str,
    audio_file: str,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    remark: Optional[str] = None,
) -> int:
    emb, dur = extract_embedding_from_file(Path(audio_file))
    entry = _save_speaker_embedding(name, emb, dur, tag=tag, vip_alert=vip_alert, remark=remark)
    try:
        import sys
        sys.path.insert(0, str(VAULT_ROOT / "scripts"))
        import run_batch
        run_batch.refresh_index_md()
    except Exception:
        pass
    print(
        json.dumps(
            {
                "ok": True,
                "enrolled": entry.get("name", name),
                "duration_sec": round(dur, 1),
                "samples_count": entry["samples_count"],
                "vip_alert": bool(entry.get("vip_alert", False)),
                "tag": entry.get("tag", ""),
                **speaker_profile.fields(entry),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_tag(
    name: str,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    remark: Optional[str] = None,
) -> int:
    db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8"))
    speakers = db.setdefault("speakers", {})
    if name not in speakers:
        raise KeyError(f"声纹库中未找到说话人: {name}")
    entry = speakers[name]
    speaker_profile.update(entry, role=tag, remark=remark)
    if vip_alert is not None:
        entry["vip_alert"] = bool(vip_alert)
    entry["updated_at"] = dt.datetime.now(SH_TZ).isoformat(timespec="seconds")
    VOICEPRINTS_PATH.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        import sys
        sys.path.insert(0, str(VAULT_ROOT / "scripts"))
        import run_batch
        run_batch.refresh_index_md()
    except Exception:
        pass

    print(
        json.dumps(
            {
                "ok": True,
                "name": name,
                "vip_alert": bool(entry.get("vip_alert", False)),
                "tag": entry.get("tag", ""),
                **speaker_profile.fields(entry),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_confirm(
    pending_id: str,
    real_name: str,
    skip_voiceprint: bool = False,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    remark: Optional[str] = None,
) -> int:
    real_name = glossary.canonical_name(real_name, json.loads(VOICEPRINTS_PATH.read_text()).get("speakers", {}))
    pend_data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    pending_list = pend_data.get("pending") or []
    target = None
    remaining = []
    for item in pending_list:
        if item.get("id") == pending_id or item.get("placeholder") == pending_id:
            target = item
        else:
            remaining.append(item)
    if not target:
        raise KeyError(f"未找到待确认编号: {pending_id}")

    enrolled_info = None
    if not skip_voiceprint and target.get("embedding") and float(target.get("clean_seconds", 0)) >= 3.0:
        enrolled_info = _save_speaker_embedding(
            real_name,
            target["embedding"],
            float(target.get("clean_seconds", 4.0)),
            tag=tag, remark=remark,
            suggestion=speaker_profile.suggest([target.get("sample_text")], target.get("meeting_title"),
                                               target.get("episode_time") or target.get("date")),
            vip_alert=vip_alert,
        )

    updated_files = _replace_placeholder_in_vault(
        target["placeholder"], real_name, target.get("files") or []
    )

    # 同日联动匹配（严禁跨天静默改名！）：同一天内余弦相似度 >= 0.65 自动联动回刷，跨天仅提示建议由人工核对
    auto_linked_ids: List[str] = []
    suggested_other_dates: List[Dict[str, Any]] = []
    target_date = (target.get("episode_time") or "")[:10]
    if not skip_voiceprint and target.get("embedding"):
        ref_vec = np.asarray(_l2_norm(target["embedding"]), dtype=np.float32)
        still_remaining = []
        for other in remaining:
            o_emb = other.get("embedding")
            o_date = (other.get("episode_time") or "")[:10]
            if o_emb:
                sim = float(np.dot(ref_vec, np.asarray(_l2_norm(o_emb), dtype=np.float32)))
                if sim >= 0.65 and target_date and o_date == target_date:
                    more_files = _replace_placeholder_in_vault(
                        other["placeholder"], real_name, other.get("files") or []
                    )
                    for mf in more_files:
                        if mf not in updated_files:
                            updated_files.append(mf)
                    auto_linked_ids.append(other["id"])
                    o_wav = other.get("sample_wav")
                    if o_wav and Path(o_wav).name.startswith("spk_"):
                        Path(o_wav).unlink(missing_ok=True)
                    continue
                if sim >= 0.65:
                    suggested_other_dates.append(
                        {
                            "id": other["id"],
                            "episode_time": other.get("episode_time"),
                            "similarity": round(sim, 3),
                        }
                    )
            still_remaining.append(other)
        remaining = still_remaining

    # 确认完毕后清理临时 spk_*.wav 试听碎片（保留 enrolled_*.wav 永久样本）
    t_wav = target.get("sample_wav")
    if t_wav and Path(t_wav).name.startswith("spk_"):
        Path(t_wav).unlink(missing_ok=True)

    pend_data["pending"] = remaining
    tmp_pend = PENDING_PATH.with_suffix(".json.tmp")
    tmp_pend.write_text(json.dumps(pend_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_pend, PENDING_PATH)

    # 顺手刷新 00-index.md 待确认提醒栏
    try:
        import sys
        sys.path.insert(0, str(VAULT_ROOT / "scripts"))
        import run_batch
        run_batch.refresh_index_md()
    except Exception:
        pass

    print(
        json.dumps(
            {
                "ok": True,
                "confirmed_id": target["id"],
                "auto_linked_same_date_ids": auto_linked_ids,
                "suggested_same_voice_other_dates": suggested_other_dates,
                "replaced_placeholder": target["placeholder"],
                "real_name": real_name,
                "voiceprint_saved": enrolled_info is not None,
                "vip_alert": bool(enrolled_info.get("vip_alert", False)) if enrolled_info else False,
                "tag": enrolled_info.get("tag", "") if enrolled_info else "",
                **speaker_profile.fields(enrolled_info or {}),
                "updated_files": updated_files,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="管理本机熟人声纹档案与待确认说话人")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出已记住的熟人声纹与待确认说话人")

    p_en = sub.add_parser("enroll", help="从一段干净单人录音直接登记熟人/本人声纹")
    p_en.add_argument("name", help="姓名（你自己的声音请填 '我' 或真名）")
    p_en.add_argument("audio", help="单人清晰语音文件路径（>=4秒）")
    p_en.add_argument("--vip", action="store_true", help="开启重点标记提醒（录音命中此人自动高亮）")

    p_cf = sub.add_parser("confirm", help="确认某场对话里的待确认说话人，写入声纹库并批量回刷文稿姓名")
    p_cf.add_argument("pending_id", help="待确认 ID（如 spk_20261221_1005_01）或占位符文本")
    p_cf.add_argument("name", help="真实姓名")
    p_cf.add_argument("--rename-only", action="store_true", help="仅改这篇文稿里的名字，不写入永久声纹库（如录音太吵时）")
    p_cf.add_argument("--vip", action="store_true", help="开启重点标记提醒（录音命中此人自动高亮）")

    p_tg = sub.add_parser("tag", help="为已入库说话人新增或修改额外标记与重点提醒开关")
    p_tg.add_argument("name", help="已入库说话人姓名")
    for command in (p_en, p_cf, p_tg):
        command.add_argument("--role", "--tag", dest="tag", help="角色职能")
        command.add_argument("--remark", help="档案备注，仅保存在本机")
    vip_grp = p_tg.add_mutually_exclusive_group()
    vip_grp.add_argument("--vip", dest="vip", action="store_true", default=None, help="开启重点标记提醒")
    vip_grp.add_argument("--no-vip", dest="vip", action="store_false", help="取消重点标记提醒")

    args = parser.parse_args()
    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "enroll":
        return cmd_enroll(args.name, args.audio, tag=args.tag, remark=args.remark, vip_alert=True if args.vip else None)
    if args.cmd == "confirm":
        return cmd_confirm(
            args.pending_id,
            args.name,
            skip_voiceprint=args.rename_only,
            tag=args.tag, remark=args.remark,
            vip_alert=True if args.vip else None,
        )
    if args.cmd == "tag":
        return cmd_tag(args.name, tag=args.tag, remark=args.remark, vip_alert=args.vip)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
