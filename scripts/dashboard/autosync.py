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
from dashboard import scheduler, power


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
        self.options = dict(power.DEFAULT)
        self.release_pending = False
        self.quiet_until = self.next_reading = 0
        self.was_connected = False
        self.idle_since = 0
        self.deadline = 0
        self.received = False
        self.notice = threading.Event()
        self.phone_until = 0
        self.pairing_conflict = False
        self.radio = threading.Lock()
        self.last_report = ""
        self.previous = {}
        settings = root / "config/settings.json"
        self.driver_enabled = (not settings.exists() or json.loads(settings.read_text())
                               .get("notepin_driver", {}).get("enabled", True))
        self.next_list = 0
        self.retry = 0
        self.ble_failures = {}
        self.change = 0
        self.message = "手动同步"
        self.last_run = ""
        self.phase = "off"
        self.in_batch = False
        self.request = root / "config/schedule_pending.json"
        self.queue = root / "config/transfer_queue.json"
        self.retry_block = 0
        self.retry_after = {}
        self.scheduled = False
        self.last_request = None
        self.paused_request = None
        self.local_done = False
        self.sources = root / 'config/last_sources.json'
        self.summary_mtime = self._mtime()
        self.lock = threading.RLock()

    def start(self):
        if self.driver_enabled and self.config.exists():
            self.options = power.preferences({}, json.loads(self.config.read_text()))
            self.enabled = self.options["enabled"]
        if self.state_file.exists():
            try:
                previous = json.loads(self.state_file.read_text())
                self.last_run = previous.get("last_run", "")
                self.last_report = previous.get("report", "")
                until = int(previous.get("phone_until", 0))
                if time.time() < until <= time.time() + 600 and self.driver_enabled:
                    self.phone_until = until
                    self.phase, self.message = "phone", "已为 iPhone 暂停连接"
                # 重连时通知前端重新读取会话和知识库标题。
                self.change = int(previous.get("change", 0)) + 1
            except (OSError, TypeError, ValueError):
                pass
        self.resume_read_check()
        threading.Thread(target=self.loop, daemon=True, name="NotePin-auto").start()

    def resume_read_check(self):
        """用户要求检查 Apple 录音并重新授权后，应用重启时继续未完成的检查。"""
        marker = self.root / "config/apple_read_check.request"
        if not marker.is_file() or marker.is_symlink() or self.request.exists():
            return
        if self.source_status().get("apple") != "permission_denied":
            return
        # 保留同时到达的定时任务。权限尚未恢复时仅在下一次启动或定时执行时检查。
        try:
            with self.request.open("x", encoding="utf-8") as stream:
                json.dump({"requested": time.time(), "reason": "apple_read_check"}, stream)
        except OSError:
            pass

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

    def display_sources(self):
        """显示最近一次权限核对结果，保留批处理原始记录供后续补录使用。"""
        last = self.source_status()
        if last.get("apple") not in {"permission_denied", "dir_not_found"}:
            return last
        try:
            report = json.loads((self.root / "config/apple_verify.json").read_text())
            if isinstance(report, dict) and report.get("status") == "ok":
                verified = dt.datetime.fromisoformat(report["checked_at"])
                attempted = dt.datetime.fromisoformat(last["checked_at"])
                if verified > attempted:
                    return {**last, "apple": "ok", "apple_verified_at": report["checked_at"]}
        except (KeyError, OSError, TypeError, ValueError):
            pass
        return last

    def status(self):
        with self.lock:
            stamp = self._mtime()
            if stamp != self.summary_mtime:
                self.change += 1
                self.summary_mtime = stamp
            sources = self.display_sources()
            message = self.message
            if self.phase == "idle" and sources.get("apple") == "permission_denied":
                message = "已连接 · Apple 录音未授权"
            elif self.phase == "idle" and sources.get("apple") == "dir_not_found":
                message = "已连接 · 未找到 Apple 录音目录"
            queue = run_batch._safe_read_state(self.queue)
            wifi = queue.get("wifi", {})
            return {"wifi_pending": [{"session_id": sid, "size": size} for sid, size in sorted(wifi.items())],
                    "transfer_pending": len(queue.get("waiting", [])), "transfer_waiting": queue.get("waiting", []),
                    "transfer_ready": len(queue.get("ready", [])), "options": self.options, "report": self.last_report,
                    "phone_until": self.phone_until, "readings": power.readings(self.root),
                    "pairing_conflict": self.pairing_conflict,
                    "enabled": self.enabled, "message": message, "sources": sources, "phase": self.phase,
                    "change": self.change, "last_run": self.last_run,
                    "scheduled": self.scheduled, "login": login_path().is_file(), "transcribing": self.in_batch}

    def update(self, phase, message):
        with self.lock:
            if not self.enabled and not self.scheduled and phase not in ("off", "transcribing", "phone"):
                phase, message = "off", "手动同步"
            self.message, self.phase = message, phase
            try:
                run_batch._atomic_write_json(self.state_file, {
                    **self.status(), "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
                })
            except OSError:
                pass

    def configure(self, enabled):
        return self.set_options({"enabled": enabled})

    def set_options(self, patch):
        with self.lock:
            return self._configure(patch)

    def _configure(self, patch):
        cfg = power.preferences(self.options, patch)
        enabled = cfg["enabled"]
        if enabled and not self.driver_enabled:
            raise ValueError("请先在设置文件中启用 notepin_driver.enabled 并重新启动应用")
        with self.lock:
            run_batch._atomic_write_json(self.config, cfg)
            if not cfg["history"]:
                run_batch._atomic_write_json(self.root / "config/device_readings.json",
                                             power.readings(self.root)[-1:])
            self.options = cfg
            if self.enabled and not enabled:
                self.release_pending = True
            self.quiet_until = self.idle_since = 0
            self.was_connected = False
            self.enabled = enabled
            self.retry = self.next_list = 0
            self.previous = {}
            if self.scheduled or self.phase == "receiving" or self.in_batch or self.phone_until:
                self.wake.set()
                return self.status()
            if enabled:
                self.release_pending = False
                self.update("waiting", "正在检查胶囊")
            else:
                self.update("off", "定时待机" if scheduler.PLIST.exists() else "手动同步")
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

    @property
    def ble_limit(self):
        return self.options["ble_max_mb"] * 1024 * 1024

    def select_ble(self, current):
        """只读取文件清单。超出上限的原音等用户确认 Wi-Fi 快传。"""
        limit = self.ble_limit
        small = {sid: size for sid, size in current.items() if not limit or size <= limit}
        deferred = {str(sid): size for sid, size in current.items() if sid not in small}
        queue = run_batch._safe_read_state(self.queue)
        if deferred != queue.get("wifi", {}):
            self.track_transfer({}, {"deferred": deferred})
        return small

    def track_transfer(self, requested, result, *, process=True):
        queue = run_batch._safe_read_state(self.queue)
        ready, waiting = set(queue.get("ready", [])), set(queue.get("waiting", []))
        wifi = {str(k): size for k, size in result.get("deferred", queue.get("wifi", {})).items()}
        if process:
            waiting.update(map(str, requested))
        if result.get("mode") == "wifi_manual" and self.ble_limit:
            wifi.update({str(k): v for k, v in requested.items() if v > self.ble_limit})
        waiting.difference_update(wifi)
        for entry in result.get("files", []):
            key = str(entry.get("session_id"))
            if entry.get("status") in ("new", "exists") and (key in waiting or key in wifi):
                waiting.discard(key)
                wifi.pop(key, None)
                if process:
                    ready.add(key)
        if ready:
            self.local_done = False
        queue.update(ready=sorted(ready), waiting=sorted(waiting))
        if wifi:
            queue["wifi"] = wifi
        else:
            queue.pop("wifi", None)
        run_batch._atomic_write_json(self.queue, queue)

    def reconcile_transfer(self):
        """接收中途退出后，以驱动写入的逐份校验记录为准。"""
        queue = run_batch._safe_read_state(self.queue)
        pending = set(queue.get("waiting", [])) | set(queue.get("wifi", {}))
        if pending:
            directory = driver.get_recordings_dir()
            found = [key for key in pending if str(key).isdigit() and
                     (directory / f"{key}.ogg").is_file() and
                     sync_openpin._read_builtin_driver_sidecars(directory, key)["driver_verified"]]
            if found:
                self.track_transfer([], {"files": [{"session_id": key, "status": "exists"} for key in found]})
                queue = run_batch._safe_read_state(self.queue)
        return queue

    def process_local(self, all_sources=False):
        success = self.transcribe(all_sources=True) if all_sources else self.transcribe()
        if self.queue.exists():
            queue = run_batch._safe_read_state(self.queue)
            if success:
                # 已导入的转写失败由单文件重试接管，未导入的正常副本继续排队。
                synced = run_batch._safe_read_state(self.root / "config/state.json").get("openpin_synced", {})
                directory = driver.get_recordings_dir()
                cutoff = run_batch._safe_read_state(self.root / "config/state.json").get("openpin_watermark_ts", 0)
                queue["ready"] = [key for key in queue.get("ready", []) if key not in synced and
                                  not (key.isdigit() and 1700000000 < int(key) < cutoff) and
                                  f"{key}.ogg" not in synced and (directory / f"{key}.ogg").is_file()
                                  and sync_openpin._read_builtin_driver_sidecars(directory, key)["driver_verified"]]
                if queue["ready"]:
                    queue["retry_at"] = time.time() + 300
            else:
                queue["retry_at"] = time.time() + 60
            run_batch._atomic_write_json(self.queue, queue)
        return success

    def transcribe(self, all_sources=False, retry_uid=None):
        self.in_batch = True
        self.update("transcribing", "正在本机转写")
        try:
            cmd = [str(self.root / ".venv/bin/python"), str(self.root / "scripts/run_batch.py"),
                   "--wait-lock-seconds", "60"]
            if retry_uid:
                cmd.extend(["--retry-audio", retry_uid])
            elif not all_sources:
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
        if not token and self.scheduled:
            self.release_pending = True
        self.scheduled = token is not None
        if token != self.last_request:
            self.last_request = token
            self.local_done = token is not None and token == self.paused_request
            self.paused_request = None
            self.previous = {}
            self.next_list = 0
            self.received = False
            if token:
                self.deadline = time.time() + 300

    def release(self):
        if driver.connection_status().get("connected"):
            driver.disconnect_notepin()
        self.release_pending = self.was_connected = False
        self.next_list = self.next_reading = self.idle_since = 0
        self.previous = {}

    def close_request(self, report):
        try:
            if self.request.read_bytes() == self.last_request:
                self.request.unlink()
        except FileNotFoundError:
            pass
        self.last_request = None
        self.scheduled = False
        self.last_report = dt.datetime.now().strftime("%m-%d %H:%M · ") + report
        self.update("waiting" if self.enabled else "off",
                    "正在检查胶囊" if self.enabled else "定时待机")

    def complete_schedule(self):
        if self.driver_enabled and self.options["disconnect"] and not self.enabled:
            self.release()
        if not self.process_local(all_sources=True):
            self.last_report = "本机处理未完成，将自动重试"
            return False
        message = "已检查本机和胶囊" if self.driver_enabled else "已检查本机"
        if self.received:
            message = "蓝牙接收完成，已检查本机录音"
        sources = self.source_status()
        if sources.get("apple") in {"permission_denied", "dir_not_found"}:
            message += " · Apple 录音待读取"
        if sources.get("apple_read_check", {}) and sources["apple_read_check"].get("waiting"):
            message += " · Apple 录音待下次补取"
        deferred = run_batch._safe_read_state(self.queue).get("wifi", {})
        if deferred:
            message += f" · {len(deferred)} 份待 Wi-Fi 快传"
        self.close_request(message)
        return True

    def pause(self, message, duration):
        self.release()
        self.quiet_until = time.monotonic() + duration
        self.update("saving", message)
        return duration

    def for_phone(self, pause):
        if type(pause) is not bool:
            raise ValueError("请指定是否暂停蓝牙连接")
        if not self.radio.acquire(blocking=False):
            raise RuntimeError("正在与胶囊通信，请稍后再试")
        try:
            if self.busy() or self.scheduled or driver.get_sync_progress().get("active"):
                raise RuntimeError("正在处理录音，请在完成后连接手机")
            if pause:
                self.release()
                self.phone_until = int(time.time()) + 600
                self.update("phone", "已为 iPhone 暂停连接")
            else:
                self.phone_until = self.retry = self.quiet_until = 0
                self.update("waiting" if self.enabled else "off", "正在恢复自动接收")
            self.wake.set()
            return self.status()
        finally:
            self.radio.release()

    def tick(self):
        with self.radio:
            return self._tick()

    def _tick(self):
        if self.phone_until:
            remaining = self.phone_until - time.time()
            if remaining > 0:
                # 手机占用蓝牙时仍按时处理本机录音，恢复连接后再核对胶囊。
                try:
                    requested = self.request.read_bytes()
                except FileNotFoundError:
                    requested = None
                if requested and requested != self.paused_request and not self.busy():
                    if self.transcribe(all_sources=True):
                        self.paused_request = requested
                    self.update("phone", "已为 iPhone 暂停连接")
                return min(30, remaining)
            self.phone_until = self.retry = self.quiet_until = 0
            self.update("waiting" if self.enabled else "off", "已结束 iPhone 配对等待")
        self.poll_request()
        if self.notice.is_set():
            self.notice.clear()
            self.next_list = 0
            self.previous = {}
            self.idle_since = 0
        if not self.driver_enabled and self.scheduled:
            return 10 if self.complete_schedule() else 60
        if self.busy() or driver.get_sync_progress().get("active"):
            return 5
        if not self.scheduled:
            # 只恢复已经接收的本机任务，不为重试转写而建立设备连接。
            queue = self.reconcile_transfer()
            if queue.get("ready") and time.time() >= queue.get("retry_at", 0):
                self.process_local()
                return 10
            if time.time() >= self.retry_block:
                self.retry_block = time.time() + 60
                for uid, row in run_batch._safe_read_state(self.root / "config/state.json").get("processed_files", {}).items():
                    if (row.get("status") in ("failed", "in_progress") and not row.get("user_deleted")
                            and max(row.get("retry_at", 0), self.retry_after.get(uid, 0)) <= time.time()):
                        if not any((self.root / row[key]).is_file() for key in ("archived_path", "inbox_path") if row.get(key)):
                            continue
                        if not self.transcribe(retry_uid=uid):
                            self.retry_after[uid] = time.time() + 300
                        return 10
            if self.release_pending:
                self.release()
            if not self.enabled:
                return 10
            if power.quiet(self.options):
                return self.pause("夜间节能中", 60)
            if self.quiet_until > time.monotonic():
                return 60
        elif time.time() >= self.deadline:
            # 一个定时任务只在短时间内尝试连接。未取回的原件留在胶囊中。
            if not self.enabled:
                self.release()
            queue = self.reconcile_transfer()
            local = (self.local_done and not self.pending() and not queue.get("ready")) or self.process_local(all_sources=True)
            report = "已检查本机，胶囊待下次补取" if local else "本机与胶囊均待重试"
            if local and self.source_status().get("apple") in {"permission_denied", "dir_not_found"}:
                report = "Apple 录音待读取，胶囊待下次补取"
            if self.pairing_conflict:
                report += " · 请检查配对"
            self.close_request(report)
            return 10
        try:
            delay = self.check()
        except Exception:
            if self.scheduled:
                self.update("waiting", "等待胶囊重连")
            raise
        finally:
            if self.scheduled and not self.busy() and self.phase in ("waiting", "connecting", "recording", "permission",
                                                  "pair", "warning", "saving"):
                phase, message = self.phase, self.message
                if not self.enabled and phase != "recording" and self.options["disconnect"]:
                    self.release()
                if not self.local_done:
                    self.local_done = self.process_local(all_sources=True)
                    if self.local_done:
                        self.update(phase, message)
        return delay

    def recording_changed(self, command):
        if command in (20, 23) and (self.enabled or self.scheduled):
            self.notice.set()
            self.wake.set()

    def check(self):
        if self.busy() or driver.get_sync_progress().get("active"):
            return 5
        if not self.scheduled and self.enabled and self.pending():
            # 即使本机转写尚未完成，也要接收后续录音。
            if not self.process_local():
                self.next_list = 0
        state = driver.connection_status()
        if not (self.enabled or self.scheduled):
            return 1
        cfg = self.options
        smart = cfg["mode"] == "smart"
        if not state.get("connected"):
            if (self.retry or self.was_connected) and not self.scheduled and not cfg["reconnect"]:
                self.update("waiting", "等待手动连接")
                return 30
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
                self.retry = min(5, self.retry + 1)
                if connection.get("code") == "other_app_key":
                    self.pairing_conflict = True
                message = {"not_found": "等待胶囊靠近", "busy_other_process": "蓝牙正被占用",
                           "other_app_key": "配对冲突，请查看「更多」",
                           "no_reply": "胶囊未响应，请检查手机连接",
                           "other_notepin": "等待已配对的胶囊靠近",
                           "session_decrypt_failed": "请检查胶囊配对状态",
                           "handshake_exception": "正在重试设备连接",
                           "missing_credentials": "请检查配对", "handshake_rejected": "请检查配对",
                           "ble_connect_failed": "等待重新连接"}.get(connection.get("code"))
                self.update("waiting", message or "等待胶囊连接")
                if connection.get("code") == "other_app_key":
                    # 配对冲突需要用户操作。定时任务仍检查本机文件，恢复后重新核对胶囊。
                    return 300
                return min(300, 10 * 2 ** self.retry)
            state = connection
            self.next_reading = time.monotonic() + 1800
            power.save_reading(self.root, state, cfg["history"])
        self.pairing_conflict = False
        if not (self.enabled or self.scheduled):
            return 1
        if time.monotonic() >= self.next_reading and type(state.get("battery")) is int:
            state = driver.refresh_battery()
            self.next_reading = time.monotonic() + 1800
            power.save_reading(self.root, state, cfg["history"])
        self.was_connected = True
        if power.low(cfg, state) and not self.scheduled:
            return self.pause("低电量保护中", 1800)
        if driver.active_recording():
            self.idle_since = 0
            self.previous = {}
            self.next_list = 0
            self.update("recording", "录音中")
            return min(cfg["interval"], 60) if smart else 5
        self.retry = 0
        if not self.scheduled and time.monotonic() < self.next_list:
            self.update("idle", "智能监听中" if smart else "即时监听中")
            return max(1, min(cfg["interval"] if smart else 10, self.next_list - time.monotonic()))
        snapshot = driver.list_notepin_files()
        if not snapshot.get("ok"):
            raise ConnectionError()
        current = {int(f["session_id"]): int(f["size"]) for f in snapshot["files"]
                   if not f.get("already_on_mac") and not f.get("excluded") and f["size"] > 0}
        current = self.select_ble(current)
        self.ble_failures = {k: v for k, v in self.ble_failures.items() if current.get(k[0]) == k[1]}
        now = time.monotonic()
        eligible = {sid: size for sid, size in current.items()
                    if self.ble_failures.get((sid, size), (0, 0))[1] <= now}
        stable = {sid: size for sid, size in eligible.items() if self.previous.get(sid) == size}
        self.previous = current
        if not current:
            if self.scheduled:
                self.next_list = time.monotonic() + (cfg["interval"] if smart else 30)
                return 10 if self.complete_schedule() else 60
            if not self.enabled:
                return 10
            now = time.monotonic()
            self.idle_since = self.idle_since or now
            idle = cfg["idle_minutes"] * 60
            if smart and idle and now - self.idle_since >= idle:
                return self.pause("空闲节能中", idle)
            self.next_list = now + (cfg["interval"] if smart else 30)
            self.update("idle", "智能监听中" if smart else "即时监听中")
            return cfg["interval"] if smart else 10
        self.idle_since = 0
        if not eligible:
            self.update("warning", "校验未通过，原音保留在胶囊，稍后补传")
            return max(1, min(300, min(v[1] for v in self.ble_failures.values()) - now))
        if not stable or (self.scheduled and len(stable) != len(eligible)):
            self.update("finishing", "等待录音保存")
            return 4
        if not (self.enabled or self.scheduled) or self.busy() or driver.active_recording():
            return 5
        self.update("receiving", "正在接收录音")
        if self.scheduled and not self.request.exists():
            return 1
        self.track_transfer(stable, {})
        try:
            result = driver.sync_notepin_ble(auto_delete_from_device=False, stable_files=stable)
        except Exception:
            self.reconcile_transfer()
            raise
        # 驱动只看到了选中的小文件，保留完整清单中的待快传项。
        self.track_transfer(stable, {"files": result.get("files", [])})
        self.received |= bool(result.get("downloaded_count"))
        self.previous = {}
        run_batch._atomic_write_json(self.root / "config/last_transfer.json", {
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "files": [{k: item[k] for k in ("session_id", "status", "received", "expected", "reason",
                      "flags", "duration", "size_mismatch", "verification", "attempts", "retry_reason", "resumed",
                      "end_code", "transfer_seconds", "verification_seconds") if k in item} for item in result.get("files", [])],
            "requested": stable, "mode": "ble",
        })
        if result.get("aborted") and self.busy():
            self.update("waiting", "已保存蓝牙进度，正在切换网络")
            return 5
        if result.get("downloaded_count"):
            self.change += 1
            if self.enabled and not self.scheduled and not self.process_local():
                return 60
        entries = result.get("files", [])
        finished = {entry["session_id"] for entry in entries if entry.get("status") in ("exists", "new")}
        if not result.get("ok") or result.get("aborted") or set(stable) - finished:
            # 驱动已尝试补传。只延迟有问题的文件，后续新录音仍能接收。
            for item in entries:
                sid = item.get("session_id")
                if (sid not in stable or sid in finished
                        or item.get("reason") in ("aborted", "disconnected", "stalled")):
                    continue
                key = (sid, stable[sid])
                count = min(5, self.ble_failures.get(key, (0, 0))[0] + 1)
                self.ble_failures[key] = (count, time.monotonic() + min(3600, 300 * 2 ** (count - 1)))
            self.update("warning", "传输未完成，稍后重试")
            return 45
        if self.scheduled and not (set(current) - set(stable)):
            return 5 if self.complete_schedule() else 60
        self.update("idle", "已连接")
        return 5

    def loop(self):
        driver.set_record_listener(self.recording_changed)
        try:
            self._run_loop()
        finally:
            driver.set_record_listener(None)

    def _run_loop(self):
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
            if not self.enabled and not self.scheduled and self.phase != "off" and not self.phone_until:
                self.update("off", "定时待机" if scheduler.PLIST.exists() else "手动同步")
            deadline = time.monotonic() + delay
            while not self.closing and time.monotonic() < deadline:
                if self.wake.wait(max(0, min(5, deadline - time.monotonic()))):
                    break
                if self.enabled and self.phase in ("idle", "recording") and not driver.connection_status().get("connected"):
                    break
                if not self.scheduled and self.request.exists() and (not self.phone_until or not self.paused_request):
                    break
            self.wake.clear()
