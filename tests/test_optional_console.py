"""Test the command line and schedule without a real device or user configuration."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dashboard import autosync, scheduler
from notepin import driver
import sync_openpin
import watch_notepin


class OptionalConsoleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "config").mkdir()
        self.job = self.root / "config/schedule_pending.json"
        (self.root / "config/settings.json").write_text("{}")
        self.app = self.root / "Example.app"
        for mock in (patch.object(scheduler, "APP", self.app),
                     patch.dict(os.environ, {"VOICE_MEMORY_HOME": str(self.root),
                                             "VOICE_MEMORY_NOTEPIN_DIR": str(self.root / "device"),
                                             "OPENPIN_DATA_DIR": "", "PLAUD_DATA_DIR": ""})):
            mock.start()
            self.addCleanup(mock.stop)

    def test_command_line_imports_without_optional_components(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        for entry, blocked in (
            ("import run_batch, speaker_cli, clip_audio", ["bleak", "cryptography", "notepin"]),
            ("import watch_notepin, dashboard.autosync, notepin.driver", []),
        ):
            with self.subTest(entry=entry):
                modules = blocked + ["CoreWLAN", "websockets", "dashboard.api", "dashboard.organize"]
                code = ("import sys\n"
                        f"sys.path.insert(0, {str(scripts)!r})\n"
                        f"sys.modules.update(dict.fromkeys({modules!r}))\n" + entry)
                proc = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_no_console_runs_batch_without_leaving_a_request(self):
        with patch.object(scheduler.subprocess, "run", return_value=MagicMock(returncode=0)) as call:
            self.assertEqual(scheduler.queue(self.root), 0)
            call.assert_called_once()
            self.assertIn(str(self.root / "scripts/run_batch.py"), call.call_args.args[0])
            self.assertFalse(self.job.exists())

    def test_other_checkout_does_not_launch_an_unrelated_console(self):
        info = self.app / "Contents/Resources/vault_root.txt"
        info.parent.mkdir(parents=True)
        info.write_text(str(self.root / "other"))
        self.assertFalse(scheduler.console_for(self.root))
        info.write_text(str(self.root) + "\n")
        with patch.object(scheduler, "console_running", return_value=True):
            self.assertEqual(scheduler.queue(self.root), 0)
        self.assertTrue(self.job.exists())

    def test_active_receiver_handles_schedule_without_starting_app(self):
        with scheduler.watcher_lock(self.root).open("a") as lock, patch.object(scheduler.subprocess, "run") as call:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(scheduler.watcher_running(self.root))
            self.assertEqual(scheduler.queue(self.root), 0)
            call.assert_not_called()
            self.assertIn("requested", json.loads(self.job.read_text()))
        self.assertFalse(scheduler.watcher_running(self.root))

    def test_receive_after_stop_without_console_or_changing_its_preferences(self):
        config = self.root / "config/auto_sync.json"
        config.write_text('{"enabled":false}')
        def tick(receiver):
            self.assertTrue(receiver.enabled)
            self.assertTrue(scheduler.watcher_running(self.root))
            receiver.check()
            receiver.check()
            receiver.check()
        with patch.dict(sys.modules, {"bleak": MagicMock()}), contextlib.redirect_stdout(io.StringIO()), \
             patch.object(autosync.AutoSync, "loop", tick), patch.object(autosync.AutoSync, "pending", return_value=False), \
             patch.object(autosync.AutoSync, "transcribe", return_value=True) as transcribe, \
             patch.object(driver, "get_driver_status", return_value={"has_pem_keys": True, "serial_tail": "0000"}), \
             patch.object(driver, "active_recording", side_effect=[12, 0, 0, 0]), \
             patch.object(driver, "connection_status", return_value={"connected": True}), \
             patch.object(driver, "disconnect_notepin"), \
             patch.object(driver, "list_notepin_files", return_value={"ok": True, "files": [
                 {"session_id": 12, "size": 9000}]}), \
             patch.object(driver, "sync_notepin_ble", return_value={"ok": True, "downloaded_count": 1,
                 "files": [{"session_id": 12, "status": "new"}]}) as receive:
            self.assertEqual(watch_notepin.main([]), 0)
            receive.assert_called_once_with(auto_delete_from_device=False, stable_files={12: 9000})
            transcribe.assert_called_once_with()
        self.assertFalse(json.loads(config.read_text())["enabled"])
        self.assertFalse(scheduler.watcher_running(self.root))

    def test_wifi_command_needs_manual_confirmation_and_processes_verified_audio(self):
        from notepin import wifi_transfer
        state = {"has_pem_keys": True, "serial_tail": "0000"}
        result = {"ok": True, "mode": "wifi_manual", "requested": {4: 50_149_632},
                  "files": [{"session_id": 4, "status": "new"}]}
        with patch.dict(sys.modules, {"bleak": MagicMock(), "websockets": MagicMock(),
                                     "websockets.asyncio": MagicMock(), "websockets.asyncio.server": MagicMock()}), \
                patch.object(driver, "get_driver_status", return_value=state), \
                patch.object(autosync.AutoSync, "pending", return_value=True), \
                patch.object(autosync.AutoSync, "process_local", return_value=True) as process, \
                patch.object(wifi_transfer, "sync_notepin_wifi_manual", return_value=result) as receive, \
                patch("builtins.input", side_effect=["", "yes", "Demo"]):
            self.assertEqual(watch_notepin.main(["--wifi-once"]), 0)
            receive.assert_not_called()
            self.assertEqual(watch_notepin.main(["--wifi-once"]), 0)
            self.assertEqual(receive.call_args.kwargs["return_ssid"], "Demo")
            process.assert_called_once()
            self.assertEqual(json.loads((self.root / "config/transfer_queue.json").read_text())["ready"], ["4"])

    def test_select_local_directories_independently(self):
        direct = self.root / "device/recordings"
        legacy = self.root / "openpin/recordings"
        for directory in (direct, legacy):
            directory.mkdir(parents=True)
        for enabled, expected in ((True, direct), (False, legacy)):
            settings = {"notepin_driver": {"enabled": enabled},
                        "openpin": {"enabled": not enabled, "data_dir": str(legacy.parent)}}
            _, _, paths = sync_openpin.discover_openpin_recordings(settings=settings)
            self.assertEqual(paths, [expected.resolve()])

    def test_local_schedule_can_skip_bluetooth(self):
        (self.root / "config/settings.json").write_text('{"notepin_driver":{"enabled":false}}')
        self.job.write_text("{}")
        receiver = autosync.AutoSync(self.root, lambda: False)
        with patch.object(autosync, "driver") as hardware, patch.object(receiver, "transcribe", return_value=True) as run:
            receiver.tick()
            run.assert_called_once_with(all_sources=True)
            hardware.connection_status.assert_not_called()
        self.assertFalse(self.job.exists())
