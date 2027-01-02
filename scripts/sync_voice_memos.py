#!/usr/bin/env python3
"""只读查询 Mac 上的语音备忘录，将已下载且保存稳定的录音导入 inbox/。

首次自动导入默认检查最近 24 小时，可用 --sync --since YYYY-MM-DD 指定起始日期。
跳过已删除或尚未下载完成的录音，保留 Apple 语音备忘录中的原件。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
from recording_integrity import require_space
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from audio_history import was_deleted

SH_TZ = ZoneInfo("Asia/Shanghai")
APPLE_EPOCH_OFFSET = 978307200.0  # 2001-01-01 00:00:00 UTC
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
STATE_PATH = VAULT_ROOT / "config" / "state.json"
SETTINGS_PATH = VAULT_ROOT / "config" / "settings.json"
INBOX_DIR = VAULT_ROOT / "inbox"
DEFAULT_VOICE_MEMOS_DIR = Path.home() / "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"
FFPROBE = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"

_ISO_LABEL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_DEFAULT_LABEL_RE = re.compile(r"^(新录音|New Recording)(\s*\d+)?$", re.I)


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


def _clean_custom_title(label_sort: Any, label_raw: Any) -> str:
    for cand in (label_sort, label_raw):
        s = str(cand or "").strip()
        if not s or _ISO_LABEL_RE.match(s) or _DEFAULT_LABEL_RE.match(s):
            continue
        return re.sub(r"[\\/:*?\"<>|\r\n]+", "_", s).strip("._ ")[:48]
    return ""


def _resolve_recordings_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    env_dir = os.environ.get("VOICE_MEMOS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    if settings is None and SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            settings = {}
    vm_cfg = (settings or {}).get("apple_voice_memos") or {}
    cfg_dir = str(vm_cfg.get("recordings_dir") or "").strip()
    return Path(cfg_dir).expanduser() if cfg_dir else DEFAULT_VOICE_MEMOS_DIR


def discover_voice_memos(
    recordings_dir: Optional[Path] = None,
    min_duration_sec: float = 1.2,
) -> Tuple[str, List[Dict[str, Any]]]:
    rec_dir = recordings_dir or _resolve_recordings_dir()
    try:
        # 直接列举目录，避免把系统拒绝访问误报为目录不存在。
        entries = list(rec_dir.iterdir())
    except PermissionError:
        return "permission_denied", []
    except (FileNotFoundError, NotADirectoryError):
        return "dir_not_found", []

    db_path = rec_dir / "CloudRecordings.db"
    items_by_filename: Dict[str, Dict[str, Any]] = {}
    trashed_filenames: set[str] = set()

    if db_path.exists():
        conn = None
        try:
            conn = sqlite3.connect(db_path.absolute().as_uri() + "?mode=ro", uri=True)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(ZCLOUDRECORDING)").fetchall()}
            sel_uuid = "ZUNIQUEID" if "ZUNIQUEID" in cols else "''"
            sel_lsort = "ZCUSTOMLABELFORSORTING" if "ZCUSTOMLABELFORSORTING" in cols else "''"
            sel_lraw = "ZCUSTOMLABEL" if "ZCUSTOMLABEL" in cols else "''"
            sel_evict = "ZEVICTIONDATE" if "ZEVICTIONDATE" in cols else "NULL"
            query = (
                f"SELECT {sel_uuid}, ZDATE, ZDURATION, ZPATH, {sel_lsort}, {sel_lraw}, {sel_evict} "
                "FROM ZCLOUDRECORDING"
            )
            for zuuid, zdate, zdur, zpath, zlsort, zlraw, zevict in conn.execute(query).fetchall():
                if not zpath or Path(str(zpath)).name in {"", ".", ".."}:
                    continue
                fname = Path(str(zpath)).name
                if zevict is not None:
                    trashed_filenames.add(fname)
                    continue
                if not isinstance(zdate, (int, float)):
                    continue
                try:
                    dur_f = float(zdur or 0.0)
                    start_ts = float(zdate) + APPLE_EPOCH_OFFSET
                    start_dt = dt.datetime.fromtimestamp(start_ts, tz=SH_TZ)
                except (TypeError, ValueError, OverflowError, OSError):
                    continue
                if 0.0 < dur_f < min_duration_sec:
                    continue
                f_p = rec_dir / fname
                uid = str(zuuid or "").strip() or fname
                items_by_filename[fname] = {
                    "uid": uid,
                    "filename": fname,
                    "path": f_p,
                    "start_ts": start_ts,
                    "start_iso": start_dt.isoformat(timespec="seconds"),
                    "db_duration_sec": round(dur_f, 3),
                    "custom_title": _clean_custom_title(zlsort, zlraw),
                    "from_db": True,
                }
        except sqlite3.Error:
            # 索引暂时不可读时保留原件，避免把已删除的录音当作新文件导入。
            return "database_error", []
        finally:
            if conn is not None:
                conn.close()

    for f_p in sorted(entries):
        if f_p.suffix.lower() != ".m4a" or f_p.is_symlink() or not f_p.is_file():
            continue
        if f_p.name in trashed_filenames or f_p.name in items_by_filename:
            continue
        m_fn = re.match(r"^(20\d{6})\s+(\d{6})(?:-([A-Za-z0-9]+))?", f_p.stem)
        if m_fn:
            try:
                dt_obj = dt.datetime.strptime(m_fn.group(1) + m_fn.group(2), "%Y%m%d%H%M%S").replace(tzinfo=SH_TZ)
            except ValueError:
                m_fn = None
        if m_fn:
            start_ts = dt_obj.timestamp()
            uid = m_fn.group(3) or f_p.name
        else:
            st = f_p.stat()
            start_ts = float(getattr(st, "st_birthtime", st.st_mtime))
            dt_obj = dt.datetime.fromtimestamp(start_ts, tz=SH_TZ)
            uid = f_p.name
        items_by_filename[f_p.name] = {
            "uid": uid,
            "filename": f_p.name,
            "path": f_p,
            "start_ts": start_ts,
            "start_iso": dt_obj.isoformat(timespec="seconds"),
            "db_duration_sec": 0.0,
            "custom_title": "",
            "from_db": False,
        }

    ordered = sorted(items_by_filename.values(), key=lambda x: x["start_ts"], reverse=True)
    return "ok", ordered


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


def _merge_voice_memo_state(
    newly_synced: Dict[str, Any],
    watermark_ts: Optional[float] = None,
) -> None:
    latest = _safe_read_state(STATE_PATH)
    if watermark_ts is not None and "voice_memos_watermark_ts" not in latest:
        latest["voice_memos_watermark_ts"] = round(float(watermark_ts), 3)
    if newly_synced:
        cur_map = latest.setdefault("voice_memos_synced", {})
        cur_map.update(newly_synced)
    if STATE_PATH.exists() and STATE_PATH.stat().st_size > 0:
        shutil.copy2(STATE_PATH, STATE_PATH.with_suffix(".json.bak"))
    _atomic_write_json(STATE_PATH, latest)


def sync_new_voice_memos(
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

    vm_cfg = (settings or {}).get("apple_voice_memos") or {}
    if not vm_cfg.get("enabled", True):
        return {"status": "disabled", "imported": []}

    min_dur = float(vm_cfg.get("min_duration_sec", 1.2))
    min_age = float(vm_cfg.get("min_stable_age_sec", 8.0))
    lookback_hours = float(vm_cfg.get("initial_lookback_hours", 24.0))
    rec_dir = _resolve_recordings_dir(settings)

    st_code, items = discover_voice_memos(recordings_dir=rec_dir, min_duration_sec=min_dur)
    if st_code != "ok":
        return {"status": st_code, "recordings_dir": str(rec_dir), "imported": []}

    state = _safe_read_state(STATE_PATH)

    synced_map: Dict[str, Any] = dict(state.get("voice_memos_synced") or {})
    now_ts = time.time()

    # 首次启用时默认回看最近 24 小时建立安全水线：
    # 既保证新用户刚录完的测试音频在第一次运行 run_batch.py 时就能直接导入出稿，又避免把手机里早年几百条陈旧录音一次性灌入
    if "voice_memos_watermark_ts" not in state and not since_date and not pull_latest_any:
        init_wm = max(0.0, now_ts - max(0.0, lookback_hours) * 3600.0)
        _merge_voice_memo_state({}, watermark_ts=init_wm)
        state["voice_memos_watermark_ts"] = init_wm

    if since_date:
        cutoff_dt = dt.datetime.strptime(since_date[:10], "%Y-%m-%d").replace(tzinfo=SH_TZ)
        cutoff_ts = cutoff_dt.timestamp()
    elif pull_latest_any:
        cutoff_ts = 0.0
    else:
        cutoff_ts = float(state.get("voice_memos_watermark_ts") or now_ts)

    # 同一文件可能在数据库同步完成前按文件名导入，完成后按 Apple 的标识符出现。
    filenames = {v.get("original_filename") for v in synced_map.values() if isinstance(v, dict)}

    def tracked(item):
        return (item["uid"] in synced_map or item["filename"] in synced_map
                or item["filename"] in filenames)

    visible = [x for x in items if x["path"].is_file() and not x["path"].is_symlink()]
    known = [x for x in visible if tracked(x)]
    older = [x for x in visible if x["start_ts"] < cutoff_ts and not tracked(x)]
    sample = next(iter(known), None)
    info = {
        "listed": len(items), "local": len(visible), "tracked": len(known),
        "before_start": len(older),
        "known_audio_seconds": _probe_audio_duration(sample["path"]) if sample else None,
    }
    # 仅在请求检查时逐个读取音频头。检查结果只保留统计信息。
    request = STATE_PATH.with_name("apple_read_check.request")
    if request.is_file():
        durations = {x["path"]: _probe_audio_duration(x["path"]) for x in visible}
        report = {
            **info, "checked_at": dt.datetime.now(SH_TZ).isoformat(timespec="seconds"),
            "readable": sum(bool(d and d > 0) for d in durations.values()),
            "shorter_than_expected": sum(
                0 < (durations[x["path"]] or 0) < 0.95 * (x.get("db_duration_sec") or 0)
                for x in visible),
            "before_start_seconds": round(sum(durations[x["path"]] or 0 for x in older), 2),
        }
        _atomic_write_json(STATE_PATH.with_name("apple_read_check.json"), report)
        request.unlink(missing_ok=True)
    ignored = {}
    candidates: List[Dict[str, Any]] = []
    skipped_inflight = 0
    for it in items:
        uid = it["uid"]
        if tracked(it):
            continue
        if it["start_ts"] < cutoff_ts:
            continue
        f_p: Path = it["path"]
        if not f_p.is_file() or f_p.is_symlink():
            # iCloud 尚未把该音频实体同步落盘，留待下一轮
            skipped_inflight += 1
            continue
        f_stat = f_p.stat()
        db_dur = float(it.get("db_duration_sec") or 0.0)
        # 若数据库已写入明确时长，只需 1.5s 静置防写盘尾帧；若数据库尚未刷新则按完整 min_age 等待 iCloud 落盘
        required_age = 1.5 if db_dur >= min_dur else min_age
        if f_stat.st_size < 4096 or (now_ts - f_stat.st_mtime) < required_age:
            skipped_inflight += 1
            continue
        actual_dur = _probe_audio_duration(f_p)
        if actual_dur is None or actual_dur < min_dur:
            if actual_dur is not None and actual_dur < min_dur and (now_ts - f_stat.st_mtime) > 60:
                # 确认为极短空白废片，记入已忽略不再反复探测
                ignored[uid] = {"skipped": "too_short", "original_filename": f_p.name}
            else:
                skipped_inflight += 1
            continue
        if db_dur > 2.0 and actual_dur < db_dur * 0.95:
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

    # 按时间正序导入 inbox
    for it in reversed(candidates):
        uid = it["uid"]
        src_p: Path = it["path"]
        if was_deleted(src_p, state):
            newly_synced[uid] = {"skipped": "user_deleted", "original_filename": src_p.name}
            continue
        start_dt = dt.datetime.fromtimestamp(it["start_ts"], tz=SH_TZ)
        title_part = f"_{it['custom_title']}" if it.get("custom_title") else ""
        dst_name = f"{start_dt.strftime('%Y-%m-%d_%H-%M-%S')}_vm_{uid[:8]}{title_part}{src_p.suffix.lower()}"
        dst_audio = INBOX_DIR / dst_name
        tmp_audio = INBOX_DIR / f".{dst_name}.part"

        require_space(tmp_audio.parent, src_p.stat().st_size, 2)
        copy_mode = _clone_or_copy(src_p, tmp_audio)
        os.replace(tmp_audio, dst_audio)

        meta_obj = {
            "source": "apple_voice_memos",
            "voice_memo_uuid": uid,
            "original_filename": src_p.name,
            "start_time": it["start_iso"],
            "duration_ms": int(round(float(it["actual_duration_sec"]) * 1000)),
            "custom_title": it.get("custom_title") or "",
            "copy_mode": copy_mode,
            "synced_at": dt.datetime.now(SH_TZ).isoformat(timespec="seconds"),
        }
        dst_audio.with_suffix(".metadata.json").write_text(
            json.dumps(meta_obj, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        newly_synced[uid] = {
            "filename": dst_audio.name,
            "original_filename": src_p.name,
            "start_time": it["start_iso"],
            "duration_sec": it["actual_duration_sec"],
            "copy_mode": copy_mode,
            "synced_at": meta_obj["synced_at"],
        }
        imported.append(
            {
                "uid": uid,
                "file": str(dst_audio),
                "start_time": it["start_iso"],
                "duration_sec": it["actual_duration_sec"],
                "copy_mode": copy_mode,
                "custom_title": it.get("custom_title") or "",
            }
        )

    if newly_synced or ignored:
        _merge_voice_memo_state({**newly_synced, **ignored})

    return {
        "status": "ok",
        "recordings_dir": str(rec_dir),
        "imported": imported,
        "skipped_inflight": skipped_inflight,
        "read_check": {**info, "imported": len(imported), "waiting": skipped_inflight},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="从 macOS 苹果语音备忘录增量零冗余同步新录音到 inbox/")
    ap.add_argument("--list", action="store_true", help="列出本机语音备忘录可见的有效录音（已排除回收站）")
    ap.add_argument("--sync", action="store_true", help="将本机尚未导入的录音复制到 inbox/")
    ap.add_argument("--since", default=None, help="配合 --sync 导入指定日期以来的本机录音，格式为 YYYY-MM-DD")
    ap.add_argument("--latest", action="store_true", help="仅导入符合条件的最新一条录音")
    ap.add_argument("--pull-latest-any", action="store_true", help="忽略初始时间水线，拉取最新一条尚未同步过的有效录音")
    ap.add_argument("--limit", type=int, default=30, help="--list 显示条数上限")
    args = ap.parse_args()

    if args.list:
        st, items = discover_voice_memos()
        slim = [
            {
                "uid": x["uid"],
                "filename": x["filename"],
                "start_iso": x["start_iso"],
                "db_duration_sec": x["db_duration_sec"],
                "custom_title": x["custom_title"],
                "exists_locally": x["path"].exists(),
            }
            for x in items[: args.limit]
        ]
        print(json.dumps({"status": st, "total_visible": len(items), "items": slim}, ensure_ascii=False, indent=2))
        return 0
    if args.sync or args.pull_latest_any:
        res = sync_new_voice_memos(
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
