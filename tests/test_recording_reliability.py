"""使用模拟通知、本机文件和独立任务验证新录音去向。"""
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dashboard import autosync, organize, scheduler, api
from notepin import driver
from recording_integrity import device_id, fingerprint, receipt, require_space


class Reliability(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.auto = autosync.AutoSync(self.root, lambda: False)
        self.auto.configure(True)
        self.auto.pending = MagicMock(return_value=False)
        self.auto.transcribe = MagicMock(return_value=True)
        self.hw = self.enterContext(patch.object(autosync, "driver"))
        self.hw.get_sync_progress.return_value = {}
        self.hw.connection_status.return_value = {"connected": True}
        self.hw.get_recordings_dir.return_value = self.root
        self.hw.active_recording.return_value = 0
        self.hw.list_notepin_files.return_value = {"ok": True, "files": []}

    def list_files(self, *pairs, device="A"):
        return self.auto.observe({"device": device, "files": [
            {"session_id": key, "size": size} for key, size in pairs]})

    def test_external_name_is_not_a_verified_receipt(self):
        path = self.root / "Library/Application Support/Plaud V2/recordings/42.ogg"
        path.parent.mkdir(parents=True)
        path.write_bytes(bytes(257))
        with patch.object(Path, "home", return_value=self.root), patch.object(driver, "get_recordings_dir", return_value=self.root):
            self.assertIsNone(driver._existing_local_ogg_paths(42))
            self.assertIsNone(driver._existing_local_ogg_paths(42, 4512, "pin-A"))
        self.assertEqual(path.stat().st_size, 257)

    def test_wrong_device_size_or_same_length_corruption(self):
        audio = self.root / "42.ogg"
        audio.write_bytes(b"A" * 512)
        (self.root / "42.complete.json").write_text(json.dumps({
            "session_id":"42", "verified":True, "bytes":512, "duration_sec":1,
            "sha256":fingerprint(audio), "device_id":device_id("pin-A")}))
        (self.root / "42.metadata.json").write_text('{"encrypted_bytes":4512}')
        self.assertTrue(receipt(self.root, 42, 4512, device=device_id("pin-A")))
        self.assertFalse(receipt(self.root, 42, 4512, device=device_id("pin-B")))
        self.assertFalse(receipt(self.root, 42, 4592))
        audio.write_bytes(b"B" * 512)
        self.assertFalse(receipt(self.root, 42))

    def test_first_sighting_empty_inventory_restart_and_recovery(self):
        self.list_files((42, 22000000), (43, 4512))
        self.assertEqual(len(self.auto.status()["wifi_pending"]), 1)
        self.assertEqual(self.auto.status()["transfer_pending"], 1)
        self.list_files()
        self.auto = autosync.AutoSync(self.root, lambda: False)
        self.assertEqual(len(self.auto.status()["missing"]), 2)
        self.list_files((42, 22000000))
        self.assertEqual(len(self.auto.status()["missing"]), 1)
        self.auto.track_transfer({42:22000000}, {"mode":"wifi_manual","files":[{"session_id":42,"status":"new"}]})
        self.assertEqual(self.auto.status()["transfer_ready"], 1)
        self.assertEqual(self.auto.status()["wifi_pending"], [])
        self.assertEqual(len(self.auto.status()["missing"]), 1)
        self.list_files((43, 4512))
        self.assertFalse(self.auto.status()["missing"])

    def test_same_session_on_different_device_is_separate(self):
        self.list_files((42, 22000000))
        self.list_files((42, 4512), device="B")
        self.assertEqual(len(self.auto.status()["missing"]), 1)
        self.assertEqual(self.auto.status()["transfer_waiting"], ["42"])

    def test_schedule_reports_incomplete_work(self):
        self.list_files((42, 22000000), (43, 4512))
        self.list_files((43, 4512))
        self.auto.sources.write_text('{"failed":1,"apple_read_check":{"waiting":1}}')
        for token in ("源文件暂未找到", "待补传", "处理失败", "Apple"):
            self.assertIn(token, self.auto.report())

    def test_low_battery_blocks_scheduled_ble_then_charging_recovers(self):
        a, hw = self.auto, self.hw
        hw.connection_status.return_value.update(battery=12, charging=False)
        hw.refresh_battery.return_value = hw.connection_status.return_value
        a.request.write_text("{}")
        hw.list_notepin_files.return_value["files"] = [{"session_id":1,"size":4512}]
        hw.sync_notepin_ble.return_value = {"ok":True,"files":[{"status":"new","session_id":1}],"downloaded_count":1}
        a.tick()
        a.tick()
        hw.sync_notepin_ble.assert_not_called()
        a.transcribe.assert_called_once_with(all_sources=True)
        hw.connection_status.return_value["charging"] = True
        a.tick()
        a.tick()
        hw.sync_notepin_ble.assert_called_once()

    def test_schedule_while_recording_and_unknown_state(self):
        self.auto.request.write_text("{}")
        self.hw.active_recording.return_value = 42
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.hw.active_recording.return_value = None
        self.auto.tick()
        self.hw.sync_notepin_ble.assert_not_called()
        self.hw.list_notepin_files.assert_not_called()
        with patch.object(api, "_auto", self.auto):
            for mode in ("ble","wifi_manual"):
                with self.assertRaises(RuntimeError):
                    api.api_device_sync_start(mode)

    def test_scheduled_catch_up_once(self):
        now = dt.datetime.now() - dt.timedelta(minutes=3)
        plan = self.root / "plan.plist"
        plan.write_bytes(plistlib.dumps(scheduler.manifest(self.root, [now.strftime("%H:%M")])))
        marker = self.root / "config/schedule_checked.json"
        marker.write_text(json.dumps({"at":time.time()-600}))
        os.utime(plan, (time.time()-600, time.time()-600))
        with patch.object(scheduler,"PLIST",plan):
            scheduler.catch_up(self.root)
            original = self.auto.request.read_bytes()
            scheduler.catch_up(self.root)
            self.assertEqual(original, self.auto.request.read_bytes())
            self.auto.tick()
            scheduler.catch_up(self.root)
            self.assertFalse(self.auto.request.exists())

    def test_transcription_does_not_block_a_second_receipt(self):
        a, hw = self.auto, self.hw
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        batches = []
        def process():
            keys = json.loads(a.queue.read_text())["ready"]
            batches.append(keys)
            if len(batches) == 1:
                entered.set()
                release.wait(5)
            else:
                done.set()
            (self.root / "config/state.json").write_text(json.dumps({"openpin_synced":dict.fromkeys(keys,{})}))
            return True
        a.transcribe.side_effect = process
        a.worker = threading.Thread(target=a.local_loop,daemon=True)
        a.worker.start()
        try:
            for sid in (41,42):
                hw.list_notepin_files.return_value["files"] = [{"session_id":sid, "size":4512}]
                hw.sync_notepin_ble.return_value = {"ok":True,"downloaded_count":1,
                    "files":[{"session_id":sid,"status":"new"}]}
                a.recording_changed(23)
                a.tick()
                a.tick()
                self.assertTrue(entered.wait(1))
            self.assertEqual(hw.sync_notepin_ble.call_count, 2)
            self.assertEqual(len(batches), 1)
            release.set()
            self.assertTrue(done.wait(2))
        finally:
            release.set()
            a.closing = True
            a.work.set()
            a.worker.join(2)
        self.assertEqual(batches, [["41"], ["42"]])
        self.assertFalse(a.status()["transfer_ready"])
        self.assertFalse(a.local_path.exists())

    def test_repeated_citations_and_same_second(self):
        text = "第一次尝试后发现需要先核对时间"
        insight = dict(quote=text,situation="排队",lesson="先核对")
        turns = [dict(text=t,wall_time="11:30:01") for t in ["开场",text]]
        verified = organize.verify([insight],turns,{"turn_audio_ranges":[[0,0.3],[0.3,0.9]]},"test.md")
        self.assertEqual(verified[0]["turn_index"], 1)
        self.assertEqual(verified[0]["range"], [0.3,0.9])
        turns.append(dict(turns[-1]))
        self.assertEqual(organize.verify([insight],turns), [])

    def test_search_only_sends_context(self):
        value="甲"*500+"Test原话"+"乙"*500
        with patch.object(api,"_transcripts",{"sample.md":(value,value.lower())}):
            hit = api.dispatch_rpc("recordings.search",{"query":"test原话"})["sample.md"]
            self.assertLess(len(hit), 100)
            self.assertIn("Test原话", hit)
            self.assertFalse(api.search_transcripts("无此词"))

    def test_stopped_recording_absent_then_found(self):
        self.hw.active_recording.return_value = 91
        self.auto.tick()
        self.hw.active_recording.return_value = 0
        self.auto.recording_changed(23)
        self.assertEqual(self.auto.tick(), 4)
        self.assertEqual(len(self.auto.status()["missing"]), 1)
        self.hw.list_notepin_files.return_value["files"] = [{"session_id":91,"size":22000000}]
        self.auto.tick()
        self.assertEqual(self.auto.status()["missing"], [])
        self.assertEqual(len(self.auto.status()["wifi_pending"]), 1)

    def test_previous_import_of_different_audio_does_not_hide_new_copy(self):
        from sync_openpin import already_imported
        synced = {"42": {"digest":"abc"}}
        self.assertTrue(already_imported(synced, "42", "42.ogg", "abc"))
        self.assertFalse(already_imported(synced, "42", "42.ogg", "def"))
        self.assertTrue(already_imported({"42":{"skipped":"user_deleted"}}, "42", "42.ogg", "def"))

    def test_storage_failure_is_local_to_one_source(self):
        import run_batch
        self.assertEqual(run_batch._read_source(MagicMock(side_effect=OSError(28, "full")))["status"], "storage_low")

    def test_space_guard(self):
        with patch("recording_integrity.shutil.disk_usage") as disk:
            disk.return_value.free = 1024
            with self.assertRaises(OSError) as cm:
                require_space(self.root, 4096)
            self.assertEqual(cm.exception.errno, 28)
