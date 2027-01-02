"""在已授权的控制台进程中检查本地语音备忘录，只记录汇总结果。"""
import datetime as dt
from pathlib import Path
import re
import subprocess
import threading

import run_batch
import sync_voice_memos
from dashboard import scheduler


ACCESS_ERRORS = {"permission_denied", "dir_not_found", "database_error"}


def current_report(check, sources):
    """区分只读检查和定时同步，使用较新的读取结果，不改动同步记录。"""
    if check.get("status") == "running" or not sources.get("apple"):
        return check
    def timestamp(record):
        try:
            value = dt.datetime.fromisoformat(record["checked_at"])
            return value if value.tzinfo else None
        except (KeyError, ValueError, TypeError):
            return None

    latest = timestamp(sources)
    checked = timestamp(check)
    if latest is None:
        return check or {"status": sources["apple"]}
    if checked and checked >= latest:
        return check
    info = sources.get("apple_read_check") or {}
    return {"status": sources["apple"], "checked_at": sources["checked_at"], "source": "sync",
            **{k: info[k] for k in ("listed", "local", "waiting") if k in info}}


def open_access_settings(root):
    """只定位本项目的安装包。权限修改由用户在 macOS 中完成。"""
    if not scheduler.console_for(root):
        raise ValueError("请从应用程序中打开与当前项目对应的 Voice Memory。")
    subprocess.run(["/usr/bin/open", "-R", str(scheduler.APP)], check=True, timeout=10)
    subprocess.run(["/usr/bin/open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"],
                   check=True, timeout=10)
    return {"opened": True}


def decode_duration(ffmpeg, path):
    proc = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
         "-progress", "pipe:1", "-nostats", "-i", str(path),
         "-map", "0:a:0", "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=300,
    )
    timestamps = re.findall(r"^out_time_us=(\d+)$", proc.stdout, re.MULTILINE)
    if proc.returncode or not timestamps or "progress=end" not in proc.stdout:
        return 0
    return int(timestamps[-1]) / 1_000_000


def verify(settings, ffmpeg, progress):
    if not (settings.get("apple_voice_memos") or {}).get("enabled", True):
        return {"status": "disabled"}
    directory = sync_voice_memos._resolve_recordings_dir(settings)
    status, items = sync_voice_memos.discover_voice_memos(recordings_dir=directory, min_duration_sec=0)
    if status != "ok":
        return {"status": status, "stage": "index" if status == "database_error" else "directory"}
    local = [x for x in items if x["path"].parent == directory and not x["path"].is_symlink()
             and x["path"].is_file()]
    counts = dict(listed=len(items), local=len(local), checked=0, decoded=0, short=0)
    progress(counts)
    for memo in local:
        try:
            duration = decode_duration(ffmpeg, memo["path"])
        except subprocess.TimeoutExpired:
            duration = 0
        counts["checked"] += 1
        if duration > 0:
            counts["decoded"] += 1
            if duration < 0.95 * (memo.get("db_duration_sec") or 0):
                counts["short"] += 1
        progress(counts)
    return {"status": "ok" if counts["decoded"] == len(local) and not counts["short"] else "partial",
            **counts}


class AppleCheck:
    def __init__(self, root: Path, settings, ffmpeg):
        self.path = root / "config/apple_verify.json"
        self.settings = settings
        self.ffmpeg = ffmpeg
        self.lock = threading.Lock()
        try:
            self.report = run_batch._safe_read_state(self.path)
        except (OSError, RuntimeError):
            self.report = {"status": "error"}

    def status(self):
        with self.lock:
            return self.report.copy()

    def latest(self, sources):
        return current_report(self.status(), sources)

    def _progress(self, counts):
        with self.lock:
            self.report = {"status": "running", **counts}

    def _run(self):
        try:
            result = verify(self.settings(), self.ffmpeg, self._progress)
        except PermissionError:
            result = {"status": "permission_denied", "stage": "file"}
        except FileNotFoundError:
            result = {"status": "missing_file"}
        except Exception:
            result = {"status": "error"}
        result["checked_at"] = dt.datetime.now().astimezone().isoformat(timespec="milliseconds")
        try:
            run_batch._atomic_write_json(self.path, result)
        finally:
            with self.lock:
                self.report = result

    def start(self):
        with self.lock:
            if self.report.get("status") != "running":
                self.report = {"status": "running"}
                threading.Thread(target=self._run, name="Apple Voice Memos", daemon=True).start()
            return self.report.copy()

    def resume(self):
        request = self.path.with_suffix(".request")
        if request.is_file() and not request.is_symlink():
            request.unlink()
        else:
            try:
                sources = run_batch._safe_read_state(self.path.with_name("last_sources.json"))
            except (OSError, RuntimeError):
                sources = {}
            if self.latest(sources).get("status") not in ACCESS_ERRORS:
                return
        # 恢复权限后只复查一次。导入和转写继续遵守原有时间表。
        self.start()
