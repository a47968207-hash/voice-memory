"""在应用后台检测 NotePin S 录音结束，取回完整文件并调用现有转写程序。"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import plistlib
import subprocess
import threading
import time
import sys

from notepin import driver
import run_batch
import sync_openpin
import sync_voice_memos
from dashboard import scheduler


def login_path():
    return Path.home() / "Library/LaunchAgents/com.antigravity.voice-memory.login.plist"


def set_login(enabled):
    file = login_path()
    if enabled:
        file.parent.mkdir(parents=True, exist_ok=True)
        content = {
            "Label": file.stem,
            "RunAtLoad": True,
            "ProgramArguments": ["/usr/bin/open", "-gj", "/Applications/Voice Memory.app",
                                 "--args", "--background"],
        }
        tmp = file.with_suffix(".tmp")
        tmp.write_bytes(plistlib.dumps(content))
        tmp.replace(file)
    else:
        file.unlink(missing_ok=True)
    return file.exists()


def permission_hint():
    if sys.platform != "darwin":
        return ""
    try:
        from CoreBluetooth import CBManager
        code = CBManager.authorization()
        return {0: "等待蓝牙授权", 1: "蓝牙访问受限", 2: "请允许蓝牙访问"}.get(code, "")
    except (AttributeError, ImportError):
        return ""


class AutoSync:
    def __init__(self, root: Path, busy):
        self.root = root
        self.busy = busy
        self.config = root / "config/auto_sync.json"
        self.state_file = root / "config/auto_status.json"
        self.wake = threading.Event()
        self.closing = False
        self.enabled = False
        self.previous = {}
        settings = root / "config/settings.json"
        self.driver_enabled = (not settings.exists() or json.loads(settings.read_text())
                               .get("notepin_driver", {}).get("enabled", True))
        self.next_list = 0
        self.retry = 0
        self.rechecking = set()
        self.change = 0
        self.message = "手动同步"
        self.last_run = ""
        self.phase = "off"
        self.in_batch = False
        self.request = root / "config/schedule_pending.json"
        self.scheduled = False
        self.last_request = None
        self.local_done = False
        self.sources = root / 'config/last_sources.json'
        self.next_access_check = 0
        self.summary_mtime = self._mtime()
        self.lock = threading.RLock()

    def start(self):
        if self.driver_enabled and self.config.exists():
            self.enabled = json.loads(self.config.read_text()).get("enabled") is True
        if self.state_file.exists():
            try:
                self.last_run = json.loads(self.state_file.read_text()).get("last_run", "")
            except (OSError, ValueError):
                pass
        threading.Thread(target=self.loop, daemon=True, name="NotePin-auto").start()

    def _mtime(self):
        try:
            return (self.root / "config/sessions.json").stat().st_mtime_ns
        except OSError:
            return 0

    def source_status(self):
        try:
            return json.loads(self.sources.read_text())
        except (OSError, ValueError):
            return {}

    def resume_apple(self):
        if time.monotonic() < self.next_access_check or self.request.exists():
            return
        self.next_access_check = time.monotonic() + 30
        if self.source_status().get("apple") not in {"permission_denied", "dir_not_found"}:
            return
        if not scheduler.PLIST.is_file():
            return
        try:
            settings = json.loads((self.root / "config/settings.json").read_text())
            if not settings.get("apple_voice_memos", {}).get("enabled", True):
                return
            next(sync_voice_memos._resolve_recordings_dir(settings).iterdir(), None)
        except (OSError, ValueError):
            return
        run_batch._atomic_write_json(self.request, {"requested": time.time()})

    def status(self):
        with self.lock:
            stamp = self._mtime()
            if stamp != self.summary_mtime:
                self.change += 1
                self.summary_mtime = stamp
            sources = self.source_status()
            message = self.message
            if self.phase == "idle" and sources.get("apple") == "permission_denied":
                message = "已连接 · Apple 录音未授权"
            elif self.phase == "idle" and sources.get("apple") == "dir_not_found":
                message = "已连接 · 未找到 Apple 录音目录"
            return {"enabled": self.enabled, "message": message, "sources": sources, "phase": self.phase,
                    "change": self.change, "last_run": self.last_run,
                    "scheduled": self.scheduled, "login": login_path().is_file(), "transcribing": self.in_batch}

    def update(self, phase, message):
        with self.lock:
            if not self.enabled and not self.scheduled and phase not in ("off", "transcribing"):
                phase, message = "off", "手动同步"
            self.message, self.phase = message, phase
            try:
                run_batch._atomic_write_json(self.state_file, {
                    **self.status(), "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
                })
            except OSError:
                pass

    def configure(self, enabled):
        if enabled and not self.driver_enabled:
            raise ValueError("请先在设置文件中启用 notepin_driver.enabled 并重新启动应用")
        with self.lock:
            run_batch._atomic_write_json(self.config, {"enabled": enabled})
            self.enabled = enabled
            self.retry = self.next_list = 0
            self.previous = {}
            if enabled:
                self.update("waiting", "正在检查胶囊")
            else:
                self.update("off", "手动同步")
            self.wake.set()
            return self.status()

    def pending(self):
        state = run_batch._safe_read_state(self.root / "config/state.json")
        if any("_pin_" in p.name and p.suffix.lower() in run_batch.AUDIO_EXTS for p in (self.root / "inbox").glob("*")):
            return True
        if any(v.get("status") == "in_progress" and "_pin_" in str(v.get("archived_path"))
               for v in state.get("processed_files", {}).values()):
            return True
        synced = state.get("openpin_synced", {})
        cutoff = state.get("openpin_watermark_ts", 0)
        for marker in (driver.get_recordings_dir()).glob("*.complete.json"):
            sid = marker.name.split(".")[0]
            if sid in synced or f"{sid}.ogg" in synced:
                continue
            if sid.isdigit() and 1700000000 < int(sid) < cutoff:
                continue
            audio = marker.parent / f"{sid}.ogg"
            if audio.is_file() and not (marker.parent / f"{sid}.deleted").exists():
                if sync_openpin._read_builtin_driver_sidecars(marker.parent, sid)["driver_verified"]:
                    return True
        return False

    def transcribe(self, all_sources=False):
        self.in_batch = True
        self.update("transcribing", "正在本机转写")
        try:
            cmd = [str(self.root / ".venv/bin/python"), str(self.root / "scripts/run_batch.py"),
                   "--wait-lock-seconds", "60"]
            if not all_sources:
                cmd.append("--notepin-only")
            try:
                res = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=10800)
            except (subprocess.SubprocessError, OSError):
                self.update("warning", "转写稍后重试")
                return False
            if res.returncode:
                if not self.pending():
                    self.update("warning", "请检查笔记同步")
                else:
                    self.update("warning", "转写稍后重试")
                return False
            self.last_run = dt.datetime.now().isoformat(timespec="seconds")
            return True
        finally:
            self.change += 1
            self.in_batch = False

    def poll_request(self):
        try:
            token = self.request.read_bytes()
        except FileNotFoundError:
            token = None
        self.scheduled = token is not None
        if token != self.last_request:
            self.last_request = token
            self.local_done = False
            self.next_list = 0

    def complete_schedule(self):
        if not self.transcribe(all_sources=True):
            return False
        try:
            if self.request.read_bytes() == self.last_request:
                self.request.unlink()
        except FileNotFoundError:
            pass
        self.scheduled = False
        return True

    def tick(self):
        self.resume_apple()
        self.poll_request()
        if not self.driver_enabled and self.scheduled:
            if not self.complete_schedule():
                return 60
            self.update("off", "本机录音已处理")
            return 10
        if not self.enabled and not self.scheduled:
            return 10
        if self.busy() or driver.get_sync_progress().get("active"):
            return 5
        try:
            delay = self.check()
        except Exception:
            if self.scheduled:
                self.update("waiting", "等待胶囊重连")
            raise
        finally:
            if self.scheduled and not self.local_done and self.phase in (
                "waiting", "connecting", "recording", "permission", "pair", "warning"
            ):
                phase, message = self.phase, self.message
                self.local_done = self.transcribe(all_sources=True)
                if self.local_done:
                    self.update(phase, message)
        return delay

    def check(self):
        if self.busy() or driver.get_sync_progress().get("active"):
            return 5
        if not self.scheduled and self.pending() and not self.transcribe():
            return 60
        state = driver.connection_status()
        if not (self.enabled or self.scheduled):
            return 1
        if not state.get("connected"):
            state = driver.get_driver_status()
            self.previous = {}
            self.next_list = 0
            if not state.get("has_pem_keys") or not state.get("serial_tail"):
                self.update("pair", "请先配对胶囊")
                return 60
            hint = permission_hint()
            if hint in ("请允许蓝牙访问", "蓝牙访问受限"):
                self.update("permission", hint)
                return 30
            self.update("connecting", hint or "正在连接")
            connection = driver.connect_notepin()
            if not connection.get("connected"):
                self.retry = min(4, self.retry + 1)
                message = {"not_found": "等待胶囊靠近", "busy_other_process": "蓝牙正被占用",
                           "missing_credentials": "请检查配对", "handshake_rejected": "请检查配对",
                           "ble_connect_failed": "等待重新连接"}.get(connection.get("code"))
                self.update("waiting", message or "等待胶囊连接")
                return min(120, 10 * 2 ** self.retry)
        if not (self.enabled or self.scheduled):
            return 1
        if driver.active_recording():
            self.previous = {}
            self.next_list = 0
            self.update("recording", "录音中")
            return 5
        self.retry = 0
        if time.monotonic() < self.next_list:
            self.update("idle", "已连接")
            return 10
        snapshot = driver.list_notepin_files()
        if not snapshot.get("ok"):
            raise ConnectionError()
        current = {int(f["session_id"]): int(f["size"]) for f in snapshot["files"]
                   if not f.get("already_on_mac") and not f.get("excluded") and f["size"] > 0}
        self.rechecking.intersection_update(current.items())
        stable = {sid: size for sid, size in current.items() if self.previous.get(sid) == size}
        self.previous = current
        if not current:
            if self.scheduled and not self.complete_schedule():
                return 60
            self.next_list = time.monotonic() + 30
            self.update("idle", "已连接")
            return 10
        if not stable:
            self.update("finishing", "等待录音保存")
            return 4
        if not (self.enabled or self.scheduled) or self.busy() or driver.active_recording():
            return 5
        self.update("receiving", "正在接收录音")
        result = driver.sync_notepin_ble(auto_delete_from_device=False, stable_files=stable)
        self.previous = {}
        run_batch._atomic_write_json(self.root / "config/last_transfer.json", {
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "files": [{k: item[k] for k in ("session_id", "status", "received", "expected", "reason",
                      "flags", "duration", "size_mismatch", "verified_repeat") if k in item} for item in result.get("files", [])],
            "requested": stable,
        })
        if result.get("downloaded_count"):
            self.change += 1
            if self.enabled and not self.scheduled and not self.transcribe():
                return 60
        entries = result.get("files", [])
        finished = {entry["session_id"] for entry in entries if entry.get("status") in ("exists", "new")}
        if not result.get("ok") or result.get("aborted") or set(stable) - finished:
            # 每个文件只立即复核一次。持续异常时留出重试间隔，避免长时间连续传输。
            needs_repeat = {(f.get("session_id"), f.get("expected")) for f in entries
                            if f.get("flags", {}).get("end_error") == 160
                            and f.get("status") == "partial" and f.get("received") == f.get("expected")}
            check_again = bool(needs_repeat - self.rechecking)
            self.rechecking.update(needs_repeat)
            self.update("warning", "正在复核录音" if check_again else "传输稍后重试")
            return 3 if check_again else 45
        if self.scheduled and not (set(current) - set(stable)) and not self.complete_schedule():
            return 60
        self.update("idle", "已连接")
        return 5

    def loop(self):
        while not self.closing:
            try:
                delay = self.tick()
            except Exception as exc:
                message = permission_hint() or "等待重新连接"
                if getattr(getattr(exc, "reason", None), "name", "") == "POWERED_OFF":
                    message = "请打开蓝牙"
                self.update("waiting", message)
                self.retry += 1
                if self.retry >= 2 and not self.busy() and not driver.get_sync_progress().get("active"):
                    try:
                        driver.disconnect_notepin()
                    except Exception:
                        pass
                delay = 30
            if not self.enabled and not self.scheduled and self.phase != "off":
                self.update("off", "手动同步")
            deadline = time.monotonic() + delay
            while not self.closing and time.monotonic() < deadline:
                if self.wake.wait(max(0, min(5, deadline - time.monotonic()))):
                    break
                if not self.scheduled and self.request.exists():
                    break
            self.wake.clear()
