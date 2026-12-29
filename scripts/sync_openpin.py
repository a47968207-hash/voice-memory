#!/usr/bin/env python3
"""导入本项目接收的 NotePin S 录音和 Open Pin 已保存在 Mac 上的音频。

本项目接收的录音需要通过传输校验。导入时忽略临时文件、剪辑备份和删除标记，
并从本机保存的录音信息中读取时间、标题和书签。直接接收设备录音可运行 watch_notepin.py。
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

from audio_history import was_deleted
from recording_integrity import receipt, require_space

SH_TZ = ZoneInfo("Asia/Shanghai")
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
STATE_PATH = VAULT_ROOT / "config" / "state.json"
SETTINGS_PATH = VAULT_ROOT / "config" / "settings.json"
INBOX_DIR = VAULT_ROOT / "inbox"
DEFAULT_NOTEPIN_DRIVER_DIR = Path.home() / "Library/Application Support/Voice Memory/notepin"
DEFAULT_OPENPIN_DATA_DIR = Path.home() / "Library/Application Support/Plaud V2"
FFPROBE = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"

OPENPIN_AUDIO_EXTS = {".ogg", ".opus", ".mp3", ".wav", ".m4a", ".flac", ".aac"}
AUXILIARY_SUFFIXES = ("_uncropped", "_crop_tmp", "_partial")


def _safe_read_state(path: Path) -> Dict[str, Any]:
    if not path.exists() or path.stat().st_size == 0:
        return {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    try:
        obj = json.loads(raw)
    except Exception as exc:
        raise RuntimeError(f"账本文件 {path} JSON 损坏，已拒绝覆盖写入以保护历史水线: {exc}") from exc
    if not isinstance(obj, dict):
        raise RuntimeError(f"账本文件 {path} 顶层结构异常（非对象），已停止写入。")
    return obj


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


def _resolve_notepin_driver_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    env_v = os.environ.get("VOICE_MEMORY_NOTEPIN_DIR", "").strip()
    if env_v:
        return Path(env_v).expanduser()
    if settings is None and SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            settings = {}
    drv_cfg = (settings or {}).get("notepin_driver") or {}
    cfg_dir = str(drv_cfg.get("app_support_dir") or "").strip()
    return Path(cfg_dir).expanduser() if cfg_dir else DEFAULT_NOTEPIN_DRIVER_DIR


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


def _read_builtin_driver_sidecars(rdir: Path, sid: str) -> Dict[str, Any]:
    """读取内置 NotePin S 驱动落盘的 <sid>.metadata.json 与 <sid>.complete.json。"""
    info: Dict[str, Any] = {"driver_verified": False}
    cobj = receipt(rdir, sid)
    if cobj:
        info["driver_verified"] = True
        info["digest"] = cobj.get("sha256")
        if isinstance(cobj.get("duration_sec"), (int, float)):
            info["verified_duration_sec"] = float(cobj["duration_sec"])
    meta_p = rdir / f"{sid}.metadata.json"
    if meta_p.exists():
        try:
            mobj = json.loads(meta_p.read_text(encoding="utf-8"))
            if isinstance(mobj, dict):
                info["custom_title"] = _clean_title(mobj.get("custom_title") or mobj.get("title") or "")
                if isinstance(mobj.get("tags"), list):
                    info["tags"] = mobj["tags"]
                if isinstance(mobj.get("pins_sec"), list):
                    info["pins_sec"] = [
                        round(float(x), 2)
                        for x in mobj["pins_sec"]
                        if isinstance(x, (int, float)) and float(x) >= 0.0
                    ]
                for k in ("device_serial_tail", "transfer_mode", "driver"):
                    if mobj.get(k):
                        info[k] = str(mobj[k])
                if isinstance(mobj.get("verified_duration_sec"), (int, float)):
                    info.setdefault("verified_duration_sec", float(mobj["verified_duration_sec"]))
        except Exception:
            pass
    return info


def discover_openpin_recordings(
    data_dir: Optional[Path] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[Dict[str, Any]], List[Path]]:
    explicit_env = any(os.environ.get(k, "").strip() for k in ("OPENPIN_DATA_DIR", "PLAUD_DATA_DIR"))
    candidate_bases: List[Tuple[Path, str]] = []
    if data_dir is not None or explicit_env:
        candidate_bases.append((data_dir or _resolve_openpin_data_dir(settings), "legacy_or_explicit"))
    else:
        drv_dir = _resolve_notepin_driver_dir(settings)
        leg_dir = _resolve_openpin_data_dir(settings)
        opts = settings or {}
        if opts.get("notepin_driver", {}).get("enabled", True):
            candidate_bases.append((drv_dir, "builtin_notepin"))
        if opts.get("openpin", {}).get("enabled", True) and (not candidate_bases or leg_dir != drv_dir):
            candidate_bases.append((leg_dir, "legacy_openpin"))

    existing_bases = [(b, kind) for b, kind in candidate_bases if b.exists()]
    if not existing_bases:
        return "dir_not_found", [], []

    rec_dirs: List[Path] = []
    dir_meta: List[Tuple[Path, Path, str, Dict[str, Any]]] = []
    seen_dirs: set[Path] = set()

    def _add_dir(cand: Optional[Path], owner_base: Path, kind: str, cfg_obj: Dict[str, Any]) -> None:
        if not cand:
            return
        try:
            rp = cand.expanduser().resolve()
        except Exception:
            rp = cand.expanduser()
        if rp.exists() and rp.is_dir() and rp not in seen_dirs:
            seen_dirs.add(rp)
            rec_dirs.append(rp)
            dir_meta.append((rp, owner_base, kind, cfg_obj))

    for bdir, kind in existing_bases:
        cfg = _load_openpin_config(bdir) if kind != "builtin_notepin" else {}
        custom_save = str(cfg.get("save_directory") or "").strip()
        if custom_save:
            _add_dir(Path(custom_save), bdir, kind, cfg)
        _add_dir(bdir / "recordings", bdir, kind, cfg)
        if kind != "builtin_notepin":
            _add_dir(bdir / "cloud_recordings_decoded", bdir, kind, cfg)
            for hd in (cfg.get("historical_directories") or []):
                if isinstance(hd, str) and hd.strip():
                    _add_dir(Path(hd.strip()), bdir, kind, cfg)

    if not rec_dirs:
        return "no_recordings_dir", [], []

    items_by_sid: Dict[str, Dict[str, Any]] = {}
    for rdir, owner_base, kind, cfg in dir_meta:
        deleted_ids = {str(x) for x in (cfg.get("deleted_ids") or [])}
        rec_names = cfg.get("recording_names") if isinstance(cfg.get("recording_names"), dict) else {}
        rec_tags = cfg.get("recording_tags") if isinstance(cfg.get("recording_tags"), dict) else {}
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
            drv_info = _read_builtin_driver_sidecars(rdir, sid)
            if kind == "builtin_notepin" and not drv_info["driver_verified"]:
                continue
            sidecar_title, pins_sec = _extract_transcript_sidecar_info(owner_base, sid)
            title = (
                drv_info.get("custom_title")
                or _clean_title(rec_names.get(sid) or "")
                or sidecar_title
            )
            tags = drv_info.get("tags") or (rec_tags.get(sid) if isinstance(rec_tags.get(sid), list) else [])
            merged_pins = sorted(set((pins_sec or []) + (drv_info.get("pins_sec") or [])))

            items_by_sid[sid] = {
                "sid": sid,
                "filename": f_p.name,
                "path": f_p,
                "start_ts": start_ts,
                "start_iso": start_dt.isoformat(timespec="seconds"),
                "time_source": time_src,
                "custom_title": title,
                "tags": tags,
                "pins_sec": merged_pins,
                "driver": drv_info.get("driver") or ("builtin_notepin" if kind == "builtin_notepin" else "legacy_openpin"),
                "digest": drv_info.get("digest") if kind == "builtin_notepin" else None,
                "driver_verified": bool(kind == "builtin_notepin" and drv_info.get("driver_verified")),
                "verified_duration_sec": drv_info.get("verified_duration_sec"),
                "device_serial_tail": drv_info.get("device_serial_tail", ""),
                "transfer_mode": drv_info.get("transfer_mode", ""),
            }

    ordered = sorted(items_by_sid.values(), key=lambda x: x["start_ts"], reverse=True)
    return "ok", ordered, rec_dirs


def _merge_openpin_state(
    newly_synced: Dict[str, Any],
    watermark_ts: Optional[float] = None,
) -> None:
    latest = _safe_read_state(STATE_PATH)
    if watermark_ts is not None and "openpin_watermark_ts" not in latest:
        latest["openpin_watermark_ts"] = round(float(watermark_ts), 3)
    if newly_synced:
        cur_map = latest.setdefault("openpin_synced", {})
        cur_map.update(newly_synced)
    if STATE_PATH.exists() and STATE_PATH.stat().st_size > 0:
        shutil.copy2(STATE_PATH, STATE_PATH.with_suffix(".json.bak"))
    _atomic_write_json(STATE_PATH, latest)


def already_imported(synced, sid, filename, digest):
    """同编号的兼容来源和另一台设备的不同原音不会覆盖本次导入。"""
    if sid not in synced and filename not in synced:
        return False
    previous = synced.get(sid, synced.get(filename))
    if not digest or not isinstance(previous, dict) or previous.get("skipped") == "user_deleted":
        return True
    return previous.get("digest") == digest or digest in previous.get("previous_digests", [])


def sync_new_openpin_recordings(
    latest_only: bool = False,
    since_date: Optional[str] = None,
    pull_latest_any: bool = False,
    settings: Optional[Dict[str, Any]] = None,
    verified_only: bool = False,
) -> Dict[str, Any]:
    if settings is None and SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            settings = {}

    op_cfg = (settings or {}).get("openpin") or {}
    drv_cfg = (settings or {}).get("notepin_driver") or {}
    if not op_cfg.get("enabled", True) and not drv_cfg.get("enabled", True):
        return {"status": "disabled", "imported": []}

    min_dur = float(op_cfg.get("min_duration_sec", 1.2))
    min_age = float(op_cfg.get("min_stable_age_sec", 5.0))
    lookback_hours = float(op_cfg.get("initial_lookback_hours", 24.0))
    base_dir = _resolve_openpin_data_dir(settings)
    drv_dir = _resolve_notepin_driver_dir(settings)

    st_code, items, rec_dirs = discover_openpin_recordings(settings=settings)
    if st_code != "ok":
        return {"status": st_code, "data_dir": str(drv_dir), "legacy_data_dir": str(base_dir), "imported": []}

    state = _safe_read_state(STATE_PATH)

    synced_map: Dict[str, Any] = dict(state.get("openpin_synced") or {})
    now_ts = time.time()

    # 首次启用默认回看最近 24 小时建立安全水线：确保新用户当天刚录并同步的测试录音首次运行即可导入，更早历史可随时用 --since 回溯
    if "openpin_watermark_ts" not in state and not since_date and not pull_latest_any:
        init_wm = max(0.0, now_ts - max(0.0, lookback_hours) * 3600.0)
        _merge_openpin_state({}, watermark_ts=init_wm)
        state["openpin_watermark_ts"] = init_wm

    if since_date:
        cutoff_dt = dt.datetime.strptime(since_date[:10], "%Y-%m-%d").replace(tzinfo=SH_TZ)
        cutoff_ts = cutoff_dt.timestamp()
    elif pull_latest_any:
        cutoff_ts = 0.0
    else:
        cutoff_ts = float(state.get("openpin_watermark_ts") or now_ts)

    wifi_lock = base_dir / "wifi_sync.lock"
    drv_wifi_lock = drv_dir / "wifi_sync.lock"
    wifi_sync_active = (
        (wifi_lock.exists() and (now_ts - wifi_lock.stat().st_mtime) < 120.0)
        or (drv_wifi_lock.exists() and (now_ts - drv_wifi_lock.stat().st_mtime) < 120.0)
    )
    effective_min_age = max(min_age, 12.0) if wifi_sync_active else min_age

    candidates: List[Dict[str, Any]] = []
    skipped_inflight = 0
    skipped_short = {}
    for it in items:
        if verified_only and not it.get("driver_verified"):
            continue
        sid = it["sid"]
        if already_imported(synced_map, sid, it["filename"], it.get("digest")):
            continue
        if it["start_ts"] < cutoff_ts:
            continue
        f_p: Path = it["path"]
        if not f_p.exists():
            continue
        f_stat = f_p.stat()
        is_verified = bool(it.get("driver_verified"))
        req_age = 0.0 if is_verified else effective_min_age
        if f_stat.st_size < 1024 or (now_ts - f_stat.st_mtime) < req_age:
            skipped_inflight += 1
            continue
        actual_dur = it.get("verified_duration_sec") if is_verified else None
        if not isinstance(actual_dur, (int, float)):
            actual_dur = _probe_audio_duration(f_p)
        if actual_dur is None or actual_dur < min_dur:
            if actual_dur is not None and actual_dur < min_dur and (is_verified or (now_ts - f_stat.st_mtime) > 60):
                skipped_short[sid] = {"skipped": "too_short", "filename": f_p.name, "digest": it.get("digest")}
            else:
                skipped_inflight += 1
            continue

        it["actual_duration_sec"] = round(float(actual_dur), 3)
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
        if was_deleted(src_p, state):
            newly_synced[sid] = {"skipped": "user_deleted", "original_filename": src_p.name}
            continue
        start_dt = dt.datetime.fromtimestamp(it["start_ts"], tz=SH_TZ)
        safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "", sid)[-10:] or "pin"
        previous = synced_map.get(sid, {})
        if it.get("digest") and (sid in synced_map or it["filename"] in synced_map):
            safe_sid += "_" + it["digest"][:12]
        title_part = f"_{it['custom_title']}" if it.get("custom_title") else ""
        dst_name = f"{start_dt.strftime('%Y-%m-%d_%H-%M-%S')}_pin_{safe_sid}{title_part}{src_p.suffix.lower()}"
        dst_audio = INBOX_DIR / dst_name
        tmp_audio = INBOX_DIR / f".{dst_name}.part"

        require_space(tmp_audio.parent, src_p.stat().st_size, 2)
        copy_mode = _clone_or_copy(src_p, tmp_audio)
        os.replace(tmp_audio, dst_audio)

        meta_obj: Dict[str, Any] = {
            "source": "openpin_notepin_s",
            "driver": it.get("driver") or "legacy_openpin",
            "transfer_mode": it.get("transfer_mode") or "",
            "device_serial_tail": it.get("device_serial_tail") or "",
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
        previous_digests = set(previous.get("previous_digests", [])) if isinstance(previous, dict) else set()
        if isinstance(previous, dict) and previous.get("digest"):
            previous_digests.add(previous["digest"])
        newly_synced[sid] = {
            "digest": it.get("digest"), "previous_digests": sorted(previous_digests),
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

    if newly_synced or skipped_short:
        _merge_openpin_state({**newly_synced, **skipped_short})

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
    ap.add_argument("--sync", action="store_true", help="将本机尚未导入的录音复制到 inbox/")
    ap.add_argument("--since", default=None, help="配合 --sync 导入指定日期以来的本机录音，格式为 YYYY-MM-DD")
    ap.add_argument("--latest", action="store_true", help="仅导入符合条件的最新一条录音")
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
