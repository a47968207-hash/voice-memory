#!/usr/bin/env python3
"""
原音铁证秒切工具 (clip_audio.py)

用途：当对会议纪要里的某个数字、承诺或口径有争议时，传入归档原音路径（或 episode .md 文件）
与时间点（支持原音偏移秒数如 754.2，或当天墙上时间如 10:15:30），0.2 秒切出前后共 20 秒原音片段。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
from pathlib import Path

VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
CLIPS_DIR = VAULT_ROOT / "clips"
FFMPEG = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"


def _parse_frontmatter(md_path: Path) -> dict:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta


def _parse_time_to_offset(time_arg: str, recording_start_str: str | None) -> float:
    if re.match(r"^\d+(\.\d+)?$", time_arg):
        return float(time_arg)
    if ":" in time_arg and recording_start_str and len(time_arg.split(":")) == 3 and len(time_arg) <= 8:
        rec_dt = dt.datetime.strptime(recording_start_str, "%Y-%m-%d %H:%M:%S")
        target_dt = dt.datetime.strptime(f"{recording_start_str[:10]} {time_arg}", "%Y-%m-%d %H:%M:%S")
        diff = (target_dt - rec_dt).total_seconds()
        if diff < 0:
            diff += 86400
        return diff
    parts = [float(x) for x in time_arg.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    raise ValueError(f"无法解析时间参数: {time_arg}")


def _probe_audio_duration(audio_path: Path) -> Optional[float]:
    ffprobe = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", str(audio_path)],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            dur_s = (json.loads(proc.stdout).get("format") or {}).get("duration")
            if dur_s is not None:
                return float(dur_s)
    except Exception:
        pass
    return None


def cut_clip(source: Path, at: str, duration: float = 25.0, pre_pad: float = 5.0) -> Path:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    rec_start = None
    audio_path = source
    if source.suffix.lower() == ".md":
        meta = _parse_frontmatter(source)
        raw_p = meta.get("raw_audio_path")
        if not raw_p:
            raise FileNotFoundError(f"{source} 中未找到 raw_audio_path 元数据")
        audio_path = Path(raw_p)
        if not audio_path.is_absolute():
            audio_path = VAULT_ROOT / audio_path
        rec_start = meta.get("recording_wall_start")
    if not audio_path.exists():
        raise FileNotFoundError(f"原音文件不存在（可能已超过30天自动清理）: {audio_path}")

    center_offset = _parse_time_to_offset(at, rec_start)
    total_dur = _probe_audio_duration(audio_path)
    if total_dur is not None and center_offset > total_dur:
        raise ValueError(
            f"指定偏移时间 ({center_offset:.1f}s) 超出音频总时长 ({total_dur:.1f}s): {audio_path.name}"
        )
    start_sec = max(0.0, center_offset - pre_pad)
    out_name = f"clip_{audio_path.stem}_{int(start_sec)}s_{int(duration)}s.m4a"
    out_path = CLIPS_DIR / out_name

    cmd = [
        FFMPEG,
        "-y",
        "-ss",
        f"{start_sec:.2f}",
        "-i",
        str(audio_path),
        "-t",
        f"{duration:.2f}",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="按时间戳秒切 20 秒原音铁证")
    parser.add_argument("source", help="归档音频路径，或 episodes/*.md 文件路径")
    parser.add_argument("at", help="原音偏移秒数（如 625.0）、分:秒（10:25）或当天墙上时间（14:15:20）")
    parser.add_argument("--duration", type=float, default=25.0, help="切片总时长秒数（默认 25s）")
    parser.add_argument("--pre-pad", type=float, default=5.0, help="往前多留几秒上下文（默认 5s）")
    args = parser.parse_args()

    out = cut_clip(Path(args.source), args.at, duration=args.duration, pre_pad=args.pre_pad)
    print(json.dumps({"ok": True, "clip_path": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
