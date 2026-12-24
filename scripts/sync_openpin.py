#!/usr/bin/env python3
"""
Plaud NotePin S (经由本机开源 OpenPin 蓝牙/Wi-Fi 直连解密) → voice-memory 零占盘增量接入器 (sync_openpin.py)

核心定位与分工：
- 为什么要有它：走路/户外把手机揣兜里时，衣领上的 NotePin S（距嘴 15cm）能清晰录下路上碎碎念；
  而通过手机 App 中转云端太慢且受登录态过期困扰。本机安装开源 `Open Pin.app` 后，一次配对即可把硬件密钥永久存入
  macOS Keychain，之后通过蓝牙/设备热点把录音直接解密落盘至 `~/Library/Application Support/Plaud V2/recordings/*.ogg`。
- 本脚本做什么：
  1. 只读扫描 OpenPin 数据目录（默认 `~/Library/Application Support/Plaud V2/recordings` 及 `.plaud_v2_config.json`
     中登记的 `save_directory` / `historical_directories` / `cloud_recordings_decoded`）；
  2. 自动过滤未传完分片 (`_partial.bin`)、裁剪备份 (`_uncropped` / `_crop_tmp`)、OpenPin 内已删除条目 (`deleted_ids` / `*.deleted`)
     以及仍在写入中的新文件（并检测 `wifi_sync.lock` 活跃状态防抢跑）；
  3. 从 NotePin S 硬件会话号（10 位 Unix 秒级开录时间戳，如 `1766541600.ogg`）一秒不差还原真实墙上开录时刻，
     同时提取 OpenPin 自定义标题 (`recording_names`)、标签 (`recording_tags`) 与书签打标；
  4. 使用 macOS APFS `/bin/cp -c` 写时复制克隆至 `inbox/`（同盘额外占空间 `0 MB`），绝不删改 OpenPin 原目录任何文件。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

SH_TZ = ZoneInfo("Asia/Shanghai")
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
STATE_PATH = VAULT_ROOT / "config" / "state.json"
SETTINGS_PATH = VAULT_ROOT / "config" / "settings.json"
INBOX_DIR = VAULT_ROOT / "inbox"
DEFAULT_OPENPIN_DATA_DIR = Path.home() / "Library/Application Support/Plaud V2"
FFPROBE = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"

OPENPIN_AUDIO_EXTS = {".ogg", ".opus", ".mp3", ".wav", ".m4a", ".flac", ".aac"}
AUXILIARY_SUFFIXES = ("_uncropped", "_crop_tmp", "_partial")


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _clone_or_copy(src: Path, dst: Path) -> str:
    """在 macOS APFS 同卷上优先使用写时复制克隆 (`cp -c`)，额外物理磁盘占用为 0 字节。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if Path("/bin/cp").exists():
        res = subprocess.run(["/bin/cp", "-c", str(src), str(dst)], capture_output=True)
        if res.returncode == 0 and dst.exists():
            return "apfs_clone"
    shutil.copy2(src, dst)
    return "copy2"


def _probe_audio_duration(path: Path) -> Optional[float]:
    try:
        proc = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        fmt = (json.loads(proc.stdout).get("format") or {})
        dur = fmt.get("duration")
        return float(dur) if dur is not None else None
    except Exception:
        return None


def _clean_title(raw_title: Any) -> str:
    s = str(raw_title or "").strip()
    if not s:
        return ""
    return re.sub(r"[\\/:*?\"<>|\r\n]+", "_", s).strip("._ ")[:48]


def _resolve_openpin_data_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    for env_k in ("OPENPIN_DATA_DIR", "PLAUD_DATA_DIR"):
        env_v = os.environ.get(env_k, "").strip()
        if env_v:
            return Path(env_v).expanduser()
    if settings is None and SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            settings = {}
    op_cfg = (settings or {}).get("openpin") or {}
    cfg_dir = str(op_cfg.get("data_dir") or "").strip()
    return Path(cfg_dir).expanduser() if cfg_dir else DEFAULT_OPENPIN_DATA_DIR


def _load_openpin_config(data_dir: Path) -> Dict[str, Any]:
    for name in (".plaud_v2_config.json", ".plaud_v2_config.json.bak"):
        p = data_dir / name
        if p.exists():
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    return {}


def _is_auxiliary_stem(stem: str) -> bool:
    return any(stem.endswith(sfx) for sfx in AUXILIARY_SUFFIXES)


def _extract_openpin_start(path: Path) -> Tuple[float, str]:
    """
    提取 NotePin S 真实开录时间：
    1. 硬件直传标准会话名：纯整数 Unix 秒级时间戳（1700000000 < ts < 2000000000，如 `1766541600.ogg`）
       或毫秒时间戳（1700000000000 < ts < 2000000000000）；
    2. OpenPin 云端解码名：`cloud_YYYY-MM-DD_HHMM_<title>`；
    3. 常规嵌入式日期时间文件名：`YYYY-MM-DD_HH-MM-SS` / `YYYYMMDD_HHMMSS`；
    4. ffprobe 容器 creation_time；
    5. 文件系统 st_birthtime 兜底。
    """
    stem = path.stem.strip()
    if stem.isdigit():
        ts_int = int(stem)
        if 1_700_000_000 < ts_int < 2_000_000_000:
            return float(ts_int), "openpin_session_epoch"
        if 1_700_000_000_000 < ts_int < 2_000_000_000_000:
            return float(ts_int) / 1000.0, "openpin_session_epoch_ms"

    m_cloud = re.match(r"^cloud_(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(?:[_-](\d{2}))?", stem)
    if m_cloud:
        sec_part = m_cloud.group(4) or "00"
        dt_obj = dt.datetime.strptime(
            f"{m_cloud.group(1)} {m_cloud.group(2)}:{m_cloud.group(3)}:{sec_part}",
            "%Y-%m-%d %H:%M:%S",
        ).replace(tzinfo=SH_TZ)
        return dt_obj.timestamp(), "openpin_cloud_stem"

    for pat, has_sec in (
        (r"(20\d{2})[-_](\d{2})[-_](\d{2})[T _-](\d{2})[-_:](\d{2})[-_:](\d{2})", True),
        (r"(20\d{2})(\d{2})(\d{2})[T _-](\d{2})(\d{2})(\d{2})", True),
    ):
        m = re.search(pat, stem)
        if m:
            g = [int(x) for x in m.groups()]
            dt_obj = dt.datetime(g[0], g[1], g[2], g[3], g[4], g[5] if has_sec else 0, tzinfo=SH_TZ)
            return dt_obj.timestamp(), "filename_pattern"

    try:
        proc = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            tags = ((json.loads(proc.stdout).get("format") or {}).get("tags")) or {}
            ct = tags.get("creation_time") or tags.get("date")
            if ct:
                s = str(ct).strip().replace("Z", "+00:00")
                parsed = dt.datetime.fromisoformat(s)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=SH_TZ)
                return parsed.astimezone(SH_TZ).timestamp(), "ffprobe_creation_time"
    except Exception:
        pass

    st = path.stat()
    birth = float(getattr(st, "st_birthtime", st.st_mtime))
    return birth, "file_birthtime_fallback"


def _extract_transcript_sidecar_info(data_dir: Path, sid: str) -> Tuple[str, List[float]]:
    """若 OpenPin transcripts/{sid}.json 存在，补充读取其中的 custom_name 与 highlights/pins 打标秒数。"""
    tp = data_dir / "transcripts" / f"{sid}.json"
    if not tp.exists():
        return "", []
    try:
        obj = json.loads(tp.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            return "", []
        cname = _clean_title(obj.get("custom_name") or obj.get("auto_title") or "")
        pins: List[float] = []
        for k in ("highlights", "pins", "bookmarks"):
            raw = obj.get(k)
            if isinstance(raw, list):
                for item in raw:
                    val = item.get("time", item.get("timestamp")) if isinstance(item, dict) else item
                    if isinstance(val, (int, float)) and float(val) >= 0.0:
                        pins.append(round(float(val), 2))
        return cname, sorted(set(pins))
    except Exception:
        return "", []


def discover_openpin_recordings(
    data_dir: Optional[Path] = None,
) -> Tuple[str, List[Dict[str, Any]], List[Path]]:
    base_dir = data_dir or _resolve_openpin_data_dir()
    if not base_dir.exists():
        return "dir_not_found", [], []

    cfg = _load_openpin_config(base_dir)
    rec_dirs: List[Path] = []
    seen_dirs: set[Path] = set()

    def _add_dir(cand: Optional[Path]) -> None:
        if not cand:
            return
        try:
            rp = cand.expanduser().resolve()
        except Exception:
            rp = cand.expanduser()
        if rp.exists() and rp.is_dir() and rp not in seen_dirs:
            seen_dirs.add(rp)
            rec_dirs.append(rp)

    custom_save = str(cfg.get("save_directory") or "").strip()
    if custom_save:
        _add_dir(Path(custom_save))
    _add_dir(base_dir / "recordings")
    _add_dir(base_dir / "cloud_recordings_decoded")
    for hd in (cfg.get("historical_directories") or []):
        if isinstance(hd, str) and hd.strip():
            _add_dir(Path(hd.strip()))

    if not rec_dirs:
        return "no_recordings_dir", [], []

    deleted_ids = {str(x) for x in (cfg.get("deleted_ids") or [])}
    rec_names = cfg.get("recording_names") if isinstance(cfg.get("recording_names"), dict) else {}
    rec_tags = cfg.get("recording_tags") if isinstance(cfg.get("recording_tags"), dict) else {}

    items_by_sid: Dict[str, Dict[str, Any]] = {}
    for rdir in rec_dirs:
        for marker in rdir.glob("*.deleted"):
            deleted_ids.add(marker.stem)
        for f_p in sorted(rdir.iterdir(), reverse=True):
            if not f_p.is_file() or f_p.name.startswith("."):
                continue
            if f_p.suffix.lower() not in OPENPIN_AUDIO_EXTS:
                continue
            sid = f_p.stem
            if _is_auxiliary_stem(sid) or sid in deleted_ids or sid in items_by_sid:
                continue
            if (rdir / f"{sid}.deleted").exists():
                continue

            start_ts, time_src = _extract_openpin_start(f_p)
            start_dt = dt.datetime.fromtimestamp(start_ts, tz=SH_TZ)
            sidecar_title, pins_sec = _extract_transcript_sidecar_info(base_dir, sid)
            title = _clean_title(rec_names.get(sid) or "") or sidecar_title
            tags = rec_tags.get(sid) if isinstance(rec_tags.get(sid), list) else []

            items_by_sid[sid] = {
                "sid": sid,
                "filename": f_p.name,
                "path": f_p,
                "start_ts": start_ts,
                "start_iso": start_dt.isoformat(timespec="seconds"),
                "time_source": time_src,
                "custom_title": title,
                "tags": tags,
                "pins_sec": pins_sec,
            }

    ordered = sorted(items_by_sid.values(), key=lambda x: x["start_ts"], reverse=True)
    return "ok", ordered, rec_dirs


def _merge_openpin_state(
    newly_synced: Dict[str, Any],
    watermark_ts: Optional[float] = None,
) -> None:
    latest: Dict[str, Any] = {}
    if STATE_PATH.exists():
        try:
            latest = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            latest = {}
    if watermark_ts is not None and "openpin_watermark_ts" not in latest:
        latest["openpin_watermark_ts"] = round(float(watermark_ts), 3)
    if newly_synced:
        cur_map = latest.setdefault("openpin_synced", {})
        cur_map.update(newly_synced)
    _atomic_write_json(STATE_PATH, latest)


def sync_new_openpin_recordings(
    latest_only: bool = False,
    since_date: Optional[str] = None,
    pull_latest_any: bool = False,
    settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if settings is None and SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            settings = {}

    op_cfg = (settings or {}).get("openpin") or {}
    if not op_cfg.get("enabled", True):
        return {"status": "disabled", "imported": []}

    min_dur = float(op_cfg.get("min_duration_sec", 1.2))
    min_age = float(op_cfg.get("min_stable_age_sec", 5.0))
    base_dir = _resolve_openpin_data_dir(settings)

    st_code, items, rec_dirs = discover_openpin_recordings(data_dir=base_dir)
    if st_code != "ok":
        return {"status": st_code, "data_dir": str(base_dir), "imported": []}

    state: Dict[str, Any] = {}
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    synced_map: Dict[str, Any] = dict(state.get("openpin_synced") or {})
    now_ts = time.time()

    # 首次启用水线：
    # - 若当前 OpenPin 目录尚无历史文件（刚装好待配对），将水线定在当前时刻，既拦截硬件闪存中旧日已导出过的陈年音频，又确保配对后每一条新录音自动入箱；
    # - 若用户先用 OpenPin 录了当天测试音频再首次运行本工具，自动放行最近 24 小时内的新录音（更早历史可随时用 --since 回溯）。
    if "openpin_watermark_ts" not in state and not since_date and not pull_latest_any:
        init_wm = now_ts if len(items) == 0 else (now_ts - 86400.0)
        _merge_openpin_state({}, watermark_ts=init_wm)
        state["openpin_watermark_ts"] = init_wm
        if len(items) == 0:
            return {
                "status": "initialized_watermark",
                "watermark_iso": dt.datetime.fromtimestamp(init_wm, tz=SH_TZ).isoformat(timespec="seconds"),
                "data_dir": str(base_dir),
                "imported": [],
            }

    if since_date:
        cutoff_dt = dt.datetime.strptime(since_date[:10], "%Y-%m-%d").replace(tzinfo=SH_TZ)
        cutoff_ts = cutoff_dt.timestamp()
    elif pull_latest_any:
        cutoff_ts = 0.0
    else:
        cutoff_ts = float(state.get("openpin_watermark_ts") or now_ts)

    wifi_lock = base_dir / "wifi_sync.lock"
    wifi_sync_active = wifi_lock.exists() and (now_ts - wifi_lock.stat().st_mtime) < 120.0
    effective_min_age = max(min_age, 12.0) if wifi_sync_active else min_age

    candidates: List[Dict[str, Any]] = []
    skipped_inflight = 0
    for it in items:
        sid = it["sid"]
        if sid in synced_map or it["filename"] in synced_map:
            continue
        if it["start_ts"] < cutoff_ts:
            continue
        f_p: Path = it["path"]
        if not f_p.exists():
            continue
        f_stat = f_p.stat()
        if f_stat.st_size < 1024 or (now_ts - f_stat.st_mtime) < effective_min_age:
            skipped_inflight += 1
            continue
        actual_dur = _probe_audio_duration(f_p)
        if actual_dur is None or actual_dur < min_dur:
            if actual_dur is not None and actual_dur < min_dur and (now_ts - f_stat.st_mtime) > 60:
                synced_map[sid] = {"skipped": "too_short", "filename": f_p.name}
            else:
                skipped_inflight += 1
            continue

        it["actual_duration_sec"] = round(actual_dur, 3)
        candidates.append(it)
        if pull_latest_any:
            break

    if latest_only and candidates:
        candidates = candidates[:1]

    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    imported: List[Dict[str, Any]] = []
    newly_synced: Dict[str, Any] = {}

    for it in reversed(candidates):
        sid = it["sid"]
        src_p: Path = it["path"]
        start_dt = dt.datetime.fromtimestamp(it["start_ts"], tz=SH_TZ)
        safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "", sid)[-10:] or "pin"
        title_part = f"_{it['custom_title']}" if it.get("custom_title") else ""
        dst_name = f"{start_dt.strftime('%Y-%m-%d_%H-%M-%S')}_pin_{safe_sid}{title_part}{src_p.suffix.lower()}"
        dst_audio = INBOX_DIR / dst_name
        tmp_audio = INBOX_DIR / f".{dst_name}.part"

        copy_mode = _clone_or_copy(src_p, tmp_audio)
        os.replace(tmp_audio, dst_audio)

        meta_obj: Dict[str, Any] = {
            "source": "openpin_notepin_s",
            "openpin_session_id": sid,
            "original_filename": src_p.name,
            "start_time": it["start_iso"],
            "time_anchor_hint": it["time_source"],
            "duration_ms": int(round(float(it["actual_duration_sec"]) * 1000)),
            "custom_title": it.get("custom_title") or "",
            "tags": it.get("tags") or [],
            "pins_sec": it.get("pins_sec") or [],
            "copy_mode": copy_mode,
            "synced_at": dt.datetime.now(SH_TZ).isoformat(timespec="seconds"),
        }
        dst_audio.with_suffix(".metadata.json").write_text(
            json.dumps(meta_obj, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        newly_synced[sid] = {
            "filename": dst_audio.name,
            "original_filename": src_p.name,
            "start_time": it["start_iso"],
            "duration_sec": it["actual_duration_sec"],
            "copy_mode": copy_mode,
            "synced_at": meta_obj["synced_at"],
        }
        imported.append(
            {
                "sid": sid,
                "file": str(dst_audio),
                "start_time": it["start_iso"],
                "duration_sec": it["actual_duration_sec"],
                "copy_mode": copy_mode,
                "custom_title": it.get("custom_title") or "",
            }
        )

    if newly_synced:
        _merge_openpin_state(newly_synced)

    return {
        "status": "ok",
        "data_dir": str(base_dir),
        "recordings_dirs": [str(p) for p in rec_dirs],
        "imported": imported,
        "skipped_inflight": skipped_inflight,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="从本机 OpenPin (Plaud NotePin S 蓝牙/热点直连目录) 增量零占盘同步新录音到 inbox/")
    ap.add_argument("--list", action="store_true", help="列出本机 OpenPin 已解密落盘的有效录音（已排除删除项与分片）")
    ap.add_argument("--sync", action="store_true", help="增量同步水线之后的新录音进 inbox/（使用 APFS 零额外占盘克隆）")
    ap.add_argument("--since", default=None, help="配合 --sync 指定起始日期（如 2026-12-24）回溯拉取硬件内旧录音")
    ap.add_argument("--latest", action="store_true", help="仅同步水线之后最新一条录音")
    ap.add_argument("--pull-latest-any", action="store_true", help="忽略初始水线，拉取最新一条尚未同步过的有效录音")
    ap.add_argument("--limit", type=int, default=30, help="--list 显示条数上限")
    args = ap.parse_args()

    if args.list:
        st, items, rec_dirs = discover_openpin_recordings()
        slim = [
            {
                "sid": x["sid"],
                "filename": x["filename"],
                "start_iso": x["start_iso"],
                "time_source": x["time_source"],
                "custom_title": x["custom_title"],
                "tags": x["tags"],
                "pins_count": len(x["pins_sec"]),
            }
            for x in items[: args.limit]
        ]
        print(
            json.dumps(
                {
                    "status": st,
                    "recordings_dirs": [str(p) for p in rec_dirs],
                    "total_visible": len(items),
                    "items": slim,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.sync or args.pull_latest_any:
        res = sync_new_openpin_recordings(
            latest_only=args.latest,
            since_date=args.since,
            pull_latest_any=args.pull_latest_any,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
