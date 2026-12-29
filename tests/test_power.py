"""使用临时目录和模拟设备检查通知、节能与断线恢复。"""
import asyncio
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dashboard import autosync, organize, power, scheduler
from notepin import driver, wifi_transfer


class BluetoothTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.auto = autosync.AutoSync(self.root, lambda: False)
        self.auto.configure(True)
        self.auto.pending = MagicMock(return_value=False)
        self.auto.transcribe = MagicMock(return_value=True)
        self.hw = self.enterContext(patch.object(autosync, "driver"))
        self.hw.connection_status.return_value = {"connected": True}
        self.hw.get_sync_progress.return_value = {"active": False}
        self.hw.active_recording.return_value = 0
        self.hw.list_notepin_files.return_value = {"ok": True, "files": []}
        self.hw.sync_notepin_ble.return_value = {"ok": True, "downloaded_count": 1,
                                               "files": [{"status": "new", "session_id": 41}]}
        self.enterContext(patch.object(driver, "_record_listener", self.auto.recording_changed))
        self.enterContext(patch.dict(driver._device_state, connected=True, expected_cmd_id=3))
        self.cmd = asyncio.Event()
        self.reply = [None]
        cipher = MagicMock()
        cipher.decrypt.side_effect = lambda _, raw, __: raw
        self.listener = driver._make_notify_handler(cipher, b"", b"", self.cmd, self.reply,
                                                     bytearray(), asyncio.Event(), {})

    def emit(self, command):
        self.listener(None, bytes(4) + struct.pack("<BH", 1, command) + bytes(10))

    def put_file(self, size=43232):
        self.hw.list_notepin_files.return_value = {"ok": True, "files": [{"session_id": 41, "size": size}]}

    def test_default_schedule_and_model(self):
        self.assertEqual(scheduler.DEFAULT, ["20:30"])
        self.assertEqual(organize.DEFAULT["model"], "gemini-4-carbon-high")
        self.assertEqual(self.auto.options["mode"], "smart")

    def test_record_buttons_wake_without_interfering_with_command(self):
        self.auto.wake.clear()
        self.assertEqual(self.auto.tick(), 300)
        self.emit(20)
        self.assertTrue(self.auto.wake.is_set())
        self.assertFalse(self.cmd.is_set())
        self.hw.active_recording.return_value = 41
        self.auto.tick()
        self.assertEqual(self.auto.phase, "recording")
        self.hw.active_recording.return_value = 0
        self.emit(23)
        self.assertFalse(self.cmd.is_set())
        self.put_file()
        self.assertEqual(self.auto.tick(), 4)
        self.auto.tick()
        self.hw.sync_notepin_ble.assert_called_once_with(auto_delete_from_device=False, stable_files={41: 43232})
        self.auto.transcribe.assert_called_once_with()
        self.emit(3)
        self.assertTrue(self.cmd.is_set())

    def test_short_recording_and_repeated_stop(self):
        self.auto.tick()
        self.put_file(2500)
        self.emit(23)
        self.emit(23)
        self.auto.tick()
        self.put_file()
        self.auto.tick()
        self.hw.sync_notepin_ble.assert_not_called()
        self.auto.tick()
        self.hw.sync_notepin_ble.assert_called_once()
        self.hw.list_notepin_files.return_value["files"][0]["already_on_mac"] = True
        self.emit(23)
        self.auto.tick()
        self.auto.transcribe.assert_called_once()

    def test_idle_traffic_and_dropped_notification(self):
        with patch.object(autosync.time, "monotonic") as clock:
            second = 1
            while second < 3601:
                clock.return_value = second
                second += self.auto.tick()
            self.assertEqual(self.hw.active_recording.call_count, 12)
            self.assertEqual(self.hw.list_notepin_files.call_count, 12)
            self.put_file()
            clock.return_value = second
            self.auto.tick()
            self.auto.tick()
            self.auto.transcribe.assert_called_once()

    def test_daily_check_skips_idle_delay_and_wifi(self):
        self.auto.tick()
        self.put_file()
        self.auto.request.write_text("{}")
        with patch.object(wifi_transfer, "sync_notepin_wifi_manual") as wifi:
            self.auto.tick()
            self.auto.tick()
            wifi.assert_not_called()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.hw.sync_notepin_ble.assert_called_once()
        self.hw.disconnect_notepin.assert_not_called()
        self.assertFalse(self.auto.request.exists())
        self.assertTrue(self.auto.enabled)

    def test_only_schedule_and_off_switch_disconnect(self):
        self.auto.configure(False)
        self.auto.tick()
        self.hw.disconnect_notepin.assert_called_once()
        self.hw.reset_mock()
        self.auto.tick()
        self.hw.connect_notepin.assert_not_called()
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.hw.disconnect_notepin.assert_called_once()
        self.auto.transcribe.assert_called_once_with(all_sources=True)

    def test_partial_delivery_after_local_run_and_restart(self):
        self.auto.configure(False)
        self.auto.request.write_text("{}")
        self.hw.connection_status.return_value = {"connected":False}
        self.hw.get_driver_status.return_value = {"has_pem_keys":True,"serial_tail":"1234"}
        self.hw.connect_notepin.return_value = {"connected":False}
        with patch.object(autosync, "permission_hint", return_value=""):
            self.auto.tick()
        self.assertTrue(self.auto.local_done)
        self.hw.connection_status.return_value = {"connected":True}
        (self.root / "config/state.json").write_text('{"openpin_synced":{"41":{}}}')
        self.hw.list_notepin_files.return_value = {"ok": True, "files":[
            {"session_id":41, "size":30000}, {"session_id":42, "size":40000}]}
        self.hw.sync_notepin_ble.return_value = {"ok":False,"downloaded_count":1,"files":[
            {"status":"new","session_id":41}, {"status":"partial","session_id":42}]}
        self.auto.tick()
        self.auto.tick()
        self.assertEqual(self.auto.transcribe.call_count, 2)
        self.assertEqual(self.auto.status()["transfer_pending"], 1)
        self.auto.deadline = time.time()-10
        self.auto.tick()
        self.assertFalse(self.auto.request.exists())
        restarted = autosync.AutoSync(self.root, lambda:False)
        self.assertEqual(restarted.status()["transfer_pending"], 1)
        restarted.track_transfer({42:40000},{"files":[{"status":"new","session_id":42}]})
        restored = autosync.AutoSync(self.root, lambda:False)
        self.assertEqual(restored.status()["transfer_ready"], 1)
        (self.root / "config/state.json").write_text('{"openpin_synced":{"41":{},"42":{}}}')
        with patch.object(restored,"transcribe",return_value=True) as process:
            restored.tick()
            process.assert_called_once_with()
        self.assertEqual(restored.status()["transfer_ready"], 0)
        self.assertEqual(restored.status()["transfer_pending"], 0)

    def test_pending_local_retry_never_connects_to_pin(self):
        self.auto.configure(False)
        (self.root/"archive_audio").mkdir()
        for name in ("a.wav", "b.wav"):
            (self.root/"archive_audio"/name).write_bytes(b"sample")
        (self.root/"config/state.json").write_text(json.dumps({"processed_files":{
            "a":{"status":"failed","archived_path":"archive_audio/a.wav","retry_at":0},
            "b":{"status":"failed","archived_path":"archive_audio/b.wav","retry_at":time.time()+600}}}))
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(retry_uid="a")
        self.hw.connect_notepin.assert_not_called()

    def test_restart_between_verified_receipt_and_driver_return(self):
        rec = self.root / "recordings"
        rec.mkdir()
        self.hw.get_recordings_dir.return_value = rec
        self.auto.track_transfer({41:4512,42:4512}, {})
        for sid in (41,42):
            (rec / f"{sid}.ogg").write_bytes(b"ogg")
            (rec / f"{sid}.metadata.json").write_text(json.dumps({"encrypted_bytes":4512}))
            (rec / f"{sid}.complete.json").write_text(json.dumps(
                {"verified":True,"duration_sec":1,"sha256":hashlib.sha256(b"ogg").hexdigest(),"bytes":3 if sid==41 else 4}))
        fresh = autosync.AutoSync(self.root, lambda:False)
        queue = fresh.reconcile_transfer()
        self.assertEqual(queue["ready"], ["41"])
        self.assertEqual(queue["waiting"], ["42"])
        with patch.object(fresh,"transcribe",return_value=False):
            fresh.tick()
            self.assertEqual(fresh.status()["transfer_ready"],1)
        self.hw.connect_notepin.assert_not_called()

    def test_offline_bounded_retry(self):
        self.auto.configure(False)
        self.hw.connection_status.return_value = {"connected": False}
        self.hw.get_driver_status.return_value = {"has_pem_keys": True, "serial_tail": "1234"}
        self.hw.connect_notepin.return_value = {"connected": False}
        self.auto.request.write_text("{}")
        with patch.object(autosync, "permission_hint", return_value=""):
            self.auto.tick()
            self.auto.deadline = time.time() - 1
            self.auto.tick()
            self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.hw.connect_notepin.assert_called_once()
        self.assertFalse(self.auto.request.exists())
        self.assertIn("补取", self.auto.last_report)

    def test_pairing_conflict_checks_local_files_then_recovers(self):
        self.hw.connection_status.return_value = {"connected": False}
        self.hw.get_driver_status.return_value = {"has_pem_keys": True, "serial_tail": "1234"}
        self.hw.connect_notepin.return_value = {"connected": False, "code": "other_app_key"}
        self.auto.request.write_text("{}")
        with patch.object(autosync, "permission_hint", return_value=""):
            self.assertEqual(self.auto.tick(), 300)
            self.assertTrue(self.auto.status()["pairing_conflict"])
            self.auto.transcribe.assert_called_once_with(all_sources=True)
            self.auto.deadline = time.time() - 1
            self.auto.tick()
            self.assertIn("配对", self.auto.last_report)
            self.assertFalse(self.auto.request.exists())
            self.hw.connect_notepin.return_value = {"connected": True}
            self.auto.tick()
            self.assertFalse(self.auto.status()["pairing_conflict"])
            self.hw.list_notepin_files.assert_called_once()

    def test_resume_only_pending_explicit_apple_check(self):
        self.auto.sources.write_text('{"apple":"permission_denied"}')
        self.auto.resume_read_check()
        self.assertFalse(self.auto.request.exists())
        (self.root / "config/apple_read_check.request").touch()
        self.auto.resume_read_check()
        self.assertEqual(json.loads(self.auto.request.read_text())["reason"], "apple_read_check")
        self.auto.request.write_text('{"requested":1}')
        self.auto.resume_read_check()
        self.assertEqual(json.loads(self.auto.request.read_text()), {"requested":1})

    def test_low_battery_and_scheduled_recovery(self):
        self.hw.connection_status.return_value = {"connected": True, "battery": 10}
        self.hw.refresh_battery.return_value = self.hw.connection_status.return_value
        self.auto.tick()
        self.hw.disconnect_notepin.assert_called_once()
        self.hw.list_notepin_files.assert_not_called()
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)

    def test_pause_for_iphone_and_automatic_reconnect(self):
        self.auto.for_phone(True)
        self.hw.disconnect_notepin.assert_called_once()
        self.auto.tick()
        self.hw.active_recording.assert_not_called()
        self.auto.phone_until = time.time()-1
        self.auto.tick()
        self.hw.list_notepin_files.assert_called_once()
        self.assertTrue(self.auto.enabled)

    def test_local_schedule_during_phone_pause(self):
        self.auto.for_phone(True)
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.hw.list_notepin_files.assert_not_called()
        self.assertTrue(self.auto.request.exists())
        self.assertEqual(self.auto.phase, "phone")
        self.auto.for_phone(False)
        self.auto.tick()
        self.hw.list_notepin_files.assert_called_once()
        self.assertEqual(self.auto.transcribe.call_count, 2)
        self.assertFalse(self.auto.request.exists())

    def test_no_interruption_while_receiving(self):
        self.hw.get_sync_progress.return_value = {"active": True}
        with self.assertRaises(RuntimeError):
            self.auto.for_phone(True)
        self.hw.disconnect_notepin.assert_not_called()

    def test_settings_validation_and_quiet_hours(self):
        self.auto.set_options({"night": True, "interval": 60})
        self.assertTrue(power.quiet(self.auto.options, "23:30"))
        self.assertTrue(power.quiet(self.auto.options, "01:00"))
        self.assertFalse(power.quiet(self.auto.options, "07:00"))
        for patch_data in ({"night": 1}, {"threshold": -1}, {"interval": 2}, {"quiet_end": "23:00"},
                           {"mode": "wifi"}, {"unknown": True}):
            with self.assertRaises(ValueError):
                self.auto.set_options(patch_data)
        self.assertEqual(json.loads(self.auto.config.read_text()), self.auto.options)

    def test_invalid_completion_marker_cannot_hide_a_recording(self):
        with patch.object(driver, "get_recordings_dir", return_value=self.root), patch.object(Path,"home",return_value=self.root):
            path = self.root / "41.ogg"
            path.write_bytes(b"a"*1200)
            marker = path.with_suffix(".complete.json")
            self.assertIsNone(driver._existing_local_ogg_paths(41))
            marker.write_text('{"verified":true,"bytes":4500}')
            self.assertIsNone(driver._existing_local_ogg_paths(41))
            marker.write_text('{"verified":true,"bytes":1200}')
            self.assertEqual(driver._existing_local_ogg_paths(41), path)

    def test_manual_wifi_does_not_replace_an_unknown_network(self):
        with patch.object(wifi_transfer, "_get_wifi_ip", return_value="192.168.0.10"), \
             patch.object(wifi_transfer, "_get_current_ssid", return_value=""), \
             patch.object(wifi_transfer, "_detect_wifi_interface", return_value="en0"), \
             patch.object(wifi_transfer, "get_notepin_dir", return_value=self.root), \
             patch.object(wifi_transfer, "disconnect_notepin") as release, \
             patch.dict(sys.modules,{"websockets": MagicMock(), "websockets.asyncio": MagicMock(),
                                    "websockets.asyncio.server": MagicMock(), "bleak": MagicMock()}):
            result = asyncio.run(wifi_transfer._run_wifi_transfer_async())
            self.assertFalse(result["ok"])
            release.assert_not_called()

    def test_wifi_truncation_is_not_saved(self):
        with patch.object(wifi_transfer, "finalize_verified_recording") as finalize:
            self.assertEqual(wifi_transfer._verified_payload(2, 100, bytes(50), [], "")["status"], "partial")
            finalize.assert_not_called()
