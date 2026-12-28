"""仅在临时目录验证原音删除及重复同步。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dashboard import api, recording_delete
from notepin import credentials
import run_batch


class DeleteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pin = self.root / "pin"
        self.enterContext(patch.dict(os.environ, VOICE_MEMORY_NOTEPIN_DIR=str(self.pin)))
        for folder in ["config", "episodes", "inbox", "archive_audio/day", "pin/recordings", "pin/staging",
                       "meetings", "ramblings", "config/speaker_samples"]:
            (self.root / folder).mkdir(exist_ok=True, parents=True)
        self.enterContext(patch.object(api, "VAULT_ROOT", self.root))
        self.enterContext(patch.object(run_batch, "VAULT_ROOT", self.root))
        self.enterContext(patch.object(api, "_busy", return_value=False))
        self.enterContext(patch.object(api, "_auto", api.autosync.AutoSync(self.root, lambda: False)))
        self.sid = "1798881111"
        self.raw = self.root / "archive_audio/day/171300_12345678_test.ogg"
        self.raw.write_bytes(b"sample audio")
        self.uid = run_batch._sha256(self.raw)
        self.copy = self.pin / "recordings" / (self.sid + ".ogg")
        self.copy.write_bytes(self.raw.read_bytes())
        self.copy.with_suffix(".complete.json").write_text('{"verified":true}')
        self.part = self.pin / "staging" / (self.sid + "_encrypted.bin")
        self.part.write_bytes(b"retained")
        self.external = self.root / "Apple.m4a"
        self.external.write_bytes(self.raw.read_bytes())
        self.meta = self.raw.with_suffix(".metadata.json")
        self.meta.write_text(json.dumps({"source":"openpin_notepin_s", "openpin_session_id":self.sid}))
        self.state = self.root / "config/state.json"
        self.rel = str(self.raw.relative_to(self.root))
        self.state.write_text(json.dumps({"openpin_synced":{self.sid:{"filename":"test.ogg"}},
                "processed_files":{self.uid:{"status":"done", "archived_path":self.rel}}}))
        self.episodes = [self.root / "episodes" / f"2026-12-28_{i}.md" for i in range(2)]
        for i, ep in enumerate(self.episodes):
            uid = f'audio_uid: "{self.uid}"\n' if i else ""
            ep.write_text(f'---\n{uid}raw_audio_path: "{self.rel}"\ntier: "tier_pending_calendar"\n---\n原话')
        self.key = self.episodes[0].name
        self.other = self.root / "episodes/other.md"
        self.other.write_text('---\nraw_audio_path: "archive_audio/another.ogg"\n---\n原话')
        self.notes = self.root / "config/sessions.json"
        self.notes.write_text(json.dumps({p.name: {"title":p.stem} for p in self.episodes + [self.other]}))
        self.knowledge = self.root / "已整理的经验.md"
        self.knowledge.write_text("保留这份知识笔记")

    def preview(self):
        return api.dispatch_rpc("recordings.deletePreview", {"key": self.key})

    def commit(self, plan):
        return api.dispatch_rpc("recordings.delete", {"key":self.key, "token":plan["token"], "confirmed":True})

    def test_no_delete_without_matching_confirmation(self):
        self.assertEqual(len(self.preview()["sessions"]), 2)
        for args in ({"key":self.key}, {"key":self.key,"confirmed":True,"token":"old"},
                     {"key":self.key,"token":self.preview()["token"],"confirmed":"true"}):
            with self.assertRaises(ValueError):
                api.dispatch_rpc("recordings.delete",args)
        self.assertTrue(self.copy.exists() and self.raw.exists())
        self.assertFalse(credentials.load_device_state()["deleted_ids"])

    def test_stale_preview(self):
        plan = self.preview()
        self.episodes[1].write_text(self.episodes[1].read_text()+" 改动")
        with self.assertRaises(ValueError):
            self.commit(plan)
        self.assertTrue(self.raw.is_file())

    def test_path_and_digest_checks(self):
        for bad in ("../test.md", str(self.episodes[0]), "inbox::hello", ""):
            with self.assertRaises(ValueError):
                api.dispatch_rpc("recordings.deletePreview", {"key":bad})
        self.copy.write_bytes(b"different")
        with self.assertRaises(ValueError):
            self.preview()
        self.copy.unlink()
        self.copy.symlink_to(self.external)
        with self.assertRaises(ValueError):
            self.preview()
        self.assertTrue(self.external.is_file())
        self.assertTrue(self.raw.is_file())

    def test_rollback_after_write_failure(self):
        plan = self.preview()
        before = self.state.read_bytes()
        old = run_batch._atomic_write_json
        def fail(path, data):
            if path == self.state:
                raise OSError("磁盘空间不足")
            return old(path, data)
        with patch.object(run_batch, "_atomic_write_json",side_effect=fail), self.assertRaises(OSError):
            self.commit(plan)
        self.assertTrue(all(p.exists() for p in [self.raw,self.copy,self.part,self.meta,*self.episodes]))
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(credentials.load_device_state()["deleted_ids"])

    def test_interrupted_staging_recovers_files(self):
        plan = self.preview()
        original = Path.rename
        def stop(path, target):
            original(path, target)
            raise SystemExit()
        with patch.object(Path, "rename", stop), self.assertRaises(SystemExit):
            self.commit(plan)
        self.assertFalse(self.raw.exists())
        recording_delete.resume(self.root)
        self.assertTrue(self.raw.exists())
        self.assertFalse(recording_delete.journal(self.root).exists())
        self.assertTrue(all(p.exists() for p in self.episodes))

    def test_interrupted_state_update_recovers_records_and_files(self):
        state = json.loads(self.state.read_text())
        plan = self.preview()
        write = run_batch._atomic_write_json
        def stop(path, data):
            write(path, data)
            if path == self.state:
                raise SystemExit()
        with patch.object(run_batch, "_atomic_write_json", stop), self.assertRaises(SystemExit):
            self.commit(plan)
        self.assertFalse(self.raw.exists())
        recording_delete.resume(self.root)
        self.assertEqual(json.loads(self.state.read_text()), state)
        self.assertTrue(self.raw.exists() and self.copy.exists())
        self.assertFalse(credentials.load_device_state()["deleted_ids"])

    def test_interrupted_cleanup_is_retried_and_preserves_unrelated_files(self):
        plan = self.preview()
        unlink = Path.unlink
        def fail(path, *args, **kwargs):
            if ".deleting-" in path.name:
                raise PermissionError()
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail):
            result = self.commit(plan)
        self.assertTrue(result["warning"])
        self.assertFalse(result["ok"])
        self.assertTrue(recording_delete.journal(self.root).exists())
        self.assertTrue(list(self.root.rglob("*.deleting-*")))
        unrelated = self.raw.with_name(".different.deleting-unrelated")
        unrelated.write_bytes(b"separate")
        self.assertTrue(api.dispatch_rpc("recordings.recover")["ok"])
        self.assertFalse(recording_delete.journal(self.root).exists())
        self.assertEqual(list(self.root.rglob("*.deleting-*")), [unrelated])
        self.assertTrue(json.loads(self.state.read_text())["processed_files"][self.uid]["user_deleted"])
        self.assertTrue(self.other.exists() and self.knowledge.exists())

    def test_cleanup_stops_if_a_temporary_file_changes(self):
        plan = self.preview()
        with patch.object(Path, "unlink", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.commit(plan)
        temp = next(self.root.rglob("*.deleting-*"))
        temp.write_bytes(b"unrelated replacement")
        with self.assertRaises(ValueError):
            recording_delete.resume(self.root)
        self.assertEqual(temp.read_bytes(), b"unrelated replacement")

    def test_delete_all_segments_and_local_audio(self):
        self.part.with_name("unrelated.bin").write_bytes(b"unrelated")
        pending = self.root / "config/pending_speakers.json"
        wav = self.root / "config/speaker_samples/spk_sample.wav"
        wav.write_bytes(b"clip")
        pending.write_text(json.dumps({"pending":[{"id":"spk_sample","sample_wav":str(wav),
                                   "files":["episodes/"+self.key]}]}))
        plan = self.preview()
        result = self.commit(plan)
        self.assertTrue(result["ok"])
        self.assertFalse(result.get("warning"),result)
        for p in [self.raw,self.copy,self.meta,self.part,wav,*self.episodes]:
            self.assertFalse(p.exists())
        self.assertTrue(self.other.is_file())
        self.assertTrue(self.external.is_file())
        self.assertTrue(self.knowledge.is_file())
        self.assertTrue(self.part.with_name("unrelated.bin").exists())
        self.assertEqual(set(json.loads(self.notes.read_text())),{self.other.name})
        self.assertEqual(json.loads(pending.read_text())["pending"],[])
        self.assertIn(self.sid,credentials.load_device_state()["deleted_ids"])
        ledger = json.loads(self.state.read_text())
        self.assertTrue(ledger["processed_files"][self.uid]["user_deleted"])
        self.assertIn(self.sid,ledger["openpin_synced"])
        self.assertFalse(list(self.root.rglob("*.deleting-*")))

    def test_apple_keeps_external_source(self):
        self.meta.write_text(json.dumps({"source":"apple_voice_memos","voice_memo_uuid":"M01"}))
        state = json.loads(self.state.read_text())
        state["voice_memos_synced"] = {"M01":{"original_filename":"Apple.m4a"}}
        self.state.write_text(json.dumps(state))
        self.assertTrue(self.commit(self.preview())["ok"])
        self.assertTrue(self.external.is_file())
        self.assertTrue(self.copy.is_file())
        self.assertFalse(self.raw.is_file())
        self.assertIn("M01",json.loads(self.state.read_text())["voice_memos_synced"])
        self.assertEqual(credentials.load_device_state()["deleted_ids"],[])

    def test_busy_rejects_while_transcribing(self):
        plan = self.preview()
        with patch.object(api,"_busy",return_value=True), self.assertRaises(RuntimeError):
            self.commit(plan)
        self.assertTrue(self.raw.is_file())

    def test_no_matching_storage_entry(self):
        self.key = self.other.name
        with self.assertRaises(ValueError):
            self.preview()
        self.assertTrue(self.other.is_file())

    def test_keep_text_deletes_entire_audio_only(self):
        plan = self.preview()
        api.dispatch_rpc("recordings.delete",{"key":self.key, "token":plan["token"],
                                             "confirmed":True, "keep_text":True})
        self.assertTrue(all(f.is_file() for f in self.episodes))
        sessions = json.loads(self.notes.read_text())
        self.assertTrue(all(sessions[f.name]["audio_deleted"] for f in self.episodes))
        self.assertEqual(sessions[self.key]["title"], self.episodes[0].stem)
        self.assertFalse(self.raw.exists())
        self.assertFalse(self.copy.exists())

    def test_content_aware_reimport(self):
        from audio_history import was_deleted
        self.commit(self.preview())
        state = json.loads(self.state.read_text())
        self.assertTrue(was_deleted(self.external, state))
        self.external.write_bytes(b"sample video")
        self.assertFalse(was_deleted(self.external, state))

    def test_refuse_delete_during_organizer_write(self):
        import fcntl
        plan = self.preview()
        with (self.root / "config/organizer_jobs.lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            with self.assertRaises(RuntimeError):
                self.commit(plan)
        self.assertTrue(self.raw.exists())

    def test_repeated_sync_skips_identical_audio_under_new_identifier(self):
        import time
        import sync_voice_memos
        self.commit(self.preview())
        data = b"test recording" * 450
        self.external.write_bytes(data)
        os.utime(self.external, (time.time() - 20, time.time() - 20))
        ledger = json.loads(self.state.read_text())
        ledger["processed_files"][run_batch._sha256(self.external)] = {
            "status": "done", "user_deleted": True, "bytes": len(data)
        }
        self.state.write_text(json.dumps(ledger))
        source = {"uid":"new-id","filename":self.external.name,"path":self.external,
                  "start_ts":time.time()-60,"db_duration_sec":10}
        with patch.object(sync_voice_memos,"INBOX_DIR",self.root/"inbox"), \
             patch.object(sync_voice_memos,"STATE_PATH",self.state), \
             patch.object(sync_voice_memos,"_probe_audio_duration",return_value=10), \
             patch.object(sync_voice_memos,"discover_voice_memos",return_value=("ok",[source])):
            for _ in range(2):
                result = sync_voice_memos.sync_new_voice_memos(settings={})
                self.assertEqual(result["imported"],[])
        self.assertEqual(json.loads(self.state.read_text())["voice_memos_synced"]["new-id"]["skipped"],
                         "user_deleted")
        self.assertEqual(self.external.read_bytes(), data)
        self.assertFalse(list((self.root/"inbox").iterdir()))
