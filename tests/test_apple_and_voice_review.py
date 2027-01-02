"""在临时项目里验证读取权限检查、复查建议和声纹写入范围。"""
import json
import os
import shutil
import time
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_batch
from dashboard import api, apple_check, autosync, voice_review


class AppleTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg")
    def test_recovered_access_decodes_then_imports_once_at_sync(self):
        memos = apple_check.sync_voice_memos
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config"
            config.mkdir()
            recordings = root / "Recordings"
            recordings.mkdir()
            audio = recordings / "sample.m4a"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "anoisesrc=duration=3:sample_rate=16000", "-c:a", "aac", str(audio)],
                           check=True, timeout=10)
            now = time.time()
            os.utime(audio, (now - 60, now - 60))
            db = sqlite3.connect(recordings / "CloudRecordings.db")
            try:
                with db:
                    db.execute("CREATE TABLE ZCLOUDRECORDING (ZDATE, ZDURATION, ZPATH, ZEVICTIONDATE)")
                    db.execute("INSERT INTO ZCLOUDRECORDING VALUES (?,3,?,NULL)",
                               (now - memos.APPLE_EPOCH_OFFSET - 60, audio.name))
            finally:
                db.close()
            source = config / "last_sources.json"
            original = {"apple": "permission_denied", "checked_at": "2026-01-01T20:30:00+08:00"}
            source.write_text(json.dumps(original))
            settings = {"apple_voice_memos": {"enabled": True, "recordings_dir": str(recordings)}}
            check = apple_check.AppleCheck(root, lambda: settings, "ffmpeg")
            inbox = root / "inbox"
            state = config / "state.json"
            with patch.dict(os.environ, VOICE_MEMOS_DIR=str(recordings)), \
                    patch.object(memos, "STATE_PATH", state), patch.object(memos, "INBOX_DIR", inbox):
                check.resume()
                end = time.monotonic() + 10
                while check.status().get("status") == "running" and time.monotonic() < end:
                    time.sleep(0.02)
                result = check.latest(original)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["decoded"], 1)
                self.assertFalse(state.exists())
                self.assertFalse(inbox.exists())
                self.assertEqual(json.loads(source.read_text()), original)
                first = memos.sync_new_voice_memos(settings=settings)
                self.assertEqual(len(first["imported"]), 1)
                self.assertEqual(Path(first["imported"][0]["file"]).read_bytes(), audio.read_bytes())
                self.assertEqual(memos.sync_new_voice_memos(settings=settings)["imported"], [])

    def test_authorized_restart_rechecks_only_after_access_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            check = apple_check.AppleCheck(root, lambda: {}, "ffmpeg")
            sources = root / "config/last_sources.json"
            sources.write_text(json.dumps({"apple":"permission_denied", "checked_at":"2027-01-01T20:30:00+08:00"}))
            with patch.object(check, "start") as start:
                check.resume()
                start.assert_called_once_with()
                start.reset_mock()
                check.report = {"status":"ok", "checked_at":"2027-01-02T11:00:00+08:00"}
                check.resume()
                start.assert_not_called()
                self.assertFalse((root / "config/schedule_pending.json").exists())
                self.assertFalse((root / "inbox").exists())
                marker = root / "config/apple_verify.request"
                marker.touch()
                check.resume()
                start.assert_called_once_with()
                self.assertFalse(marker.exists())

    def test_newer_sync_replaces_stale_warning_without_claiming_full_decode(self):
        old = {"status":"permission_denied", "checked_at":"2027-01-02T12:00:00+08:00"}
        sync = {"apple":"ok", "checked_at":"2027-01-02T04:00:10+00:00",
                "apple_read_check":{"listed":4,"local":3,"waiting":1}}
        latest = apple_check.current_report(old, sync)
        self.assertEqual(latest["source"], "sync")
        self.assertEqual(latest["status"], "ok")
        self.assertEqual(latest["local"], 3)
        self.assertNotIn("decoded", latest)
        self.assertEqual(apple_check.current_report({"status":"running"}, sync), {"status":"running"})
        newer = {**old, "checked_at":"2027-01-02T12:00:11+08:00"}
        self.assertEqual(apple_check.current_report(newer, sync), newer)

    def test_manual_denial_visible_after_successful_schedule(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            auto = autosync.AutoSync(root, lambda: False)
            original = {"apple":"ok","checked_at":"2027-01-01T20:30:00+08:00","pin":"ok"}
            auto.sources.write_text(json.dumps(original))
            (root / "config/apple_verify.json").write_text(json.dumps(
                {"status":"permission_denied","checked_at":"2027-01-02T11:00:00+08:00"}))
            self.assertEqual(auto.display_sources()["apple"], "permission_denied")
            self.assertEqual(auto.source_status(), original)

    def test_access_button_only_opens_settings_for_current_install(self):
        with patch.object(apple_check.scheduler,"console_for", return_value=False) as valid, \
             patch.object(subprocess,"run") as run:
            with self.assertRaises(ValueError):
                apple_check.open_access_settings(Path("/elsewhere"))
            run.assert_not_called()
            valid.return_value = True
            apple_check.open_access_settings(Path("/current"))
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args_list[0].args[0][1:], ["-R", str(apple_check.scheduler.APP)])
            self.assertTrue(run.call_args.args[0][-1].endswith("?Privacy_AllFiles"))

    def test_directory_permission_error_is_distinct_from_missing_directory(self):
        memos = apple_check.sync_voice_memos
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(memos.discover_voice_memos(root / "missing"), ("dir_not_found", []))
            with patch.object(Path, "iterdir", side_effect=PermissionError):
                self.assertEqual(memos.discover_voice_memos(root), ("permission_denied", []))

    def test_read_only_database_uri_and_deleted_files(self):
        memos = apple_check.sync_voice_memos
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "Memo #1?"
            root.mkdir()
            db = root / "CloudRecordings.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE ZCLOUDRECORDING (ZDATE, ZDURATION, ZPATH, ZEVICTIONDATE)")
            con.executemany("INSERT INTO ZCLOUDRECORDING VALUES (?,?,?,?)",
                            [(800000000, 12, "gone.m4a", 1), (800000001, 10, "kept.m4a", None)])
            con.commit()
            con.close()
            for name in ("gone.m4a","kept.m4a"):
                (root / name).touch()
            status, items = memos.discover_voice_memos(root)
            self.assertEqual(status, "ok")
            self.assertEqual([r["filename"] for r in items], ["kept.m4a"])
            self.assertTrue(items[0]["from_db"])
            db.write_bytes(b"invalid sqlite header")
            self.assertEqual(memos.discover_voice_memos(root), ("database_error", []))

    def test_newer_permission_check_only_changes_display(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            auto = autosync.AutoSync(root, lambda: False)
            original = {"apple": "permission_denied", "checked_at": "2026-12-01T16:00:00+08:00"}
            auto.sources.write_text(json.dumps(original))
            check = root / "config/apple_verify.json"
            self.assertEqual(auto.display_sources(), original)
            for status, stamp in [("ok", "07:59:59"), ("permission_denied", "08:01:00"),
                                  ("partial", "08:01:00"), ("ok", "invalid")]:
                check.write_text(json.dumps({"status": status, "checked_at": "2026-12-01T" + stamp + "+00:00"}))
                self.assertEqual(auto.display_sources(), original)
            check.write_text(json.dumps({"status": "ok", "checked_at": "2026-12-01T08:01:00+00:00"}))
            self.assertEqual(auto.display_sources()["apple"], "ok")
            self.assertEqual(auto.source_status(), original)

    def test_read_only_and_skipped_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rows = [{"path": root / f"{i}.m4a", "db_duration_sec": 100} for i in range(5)]
            for row in rows[:3]:
                row["path"].touch()
            rows[3]["path"].symlink_to(rows[0]["path"])
            with patch.object(apple_check.sync_voice_memos, "_resolve_recordings_dir", return_value=root), \
                    patch.object(apple_check.sync_voice_memos, "discover_voice_memos", return_value=("ok", rows)), \
                    patch.object(apple_check, "decode_duration", side_effect=[101, 21, 0]) as decode:
                result = apple_check.verify({}, "ffmpeg", lambda counts: None)
            self.assertEqual(result, dict(status="partial", listed=5, local=3, decoded=2, checked=3, short=1))
            self.assertEqual(decode.call_count, 3)
            self.assertFalse((root / "config").exists())

    def test_access_denied_and_disabled(self):
        with patch.object(apple_check.sync_voice_memos, "discover_voice_memos",
                          return_value=("permission_denied", [])) as discover:
            self.assertEqual(apple_check.verify({"apple_voice_memos":{"enabled":False}},
                                               "ffmpeg", None)["status"], "disabled")
            discover.assert_not_called()
            self.assertEqual(apple_check.verify({}, "ffmpeg", None)["status"], "permission_denied")

    def test_decode_requires_successful_completion(self):
        def proc(code, end):
            return subprocess.CompletedProcess([], code, stdout=f"out_time_us=1200000\nprogress={end}\n")
        with patch.object(subprocess, "run", side_effect=[proc(0, "end"), proc(1, "end"), proc(0, "continue")]):
            self.assertEqual(apple_check.decode_duration("ffmpeg", "sample"), 1.2)
            self.assertEqual(apple_check.decode_duration("ffmpeg", "sample"), 0)
            self.assertEqual(apple_check.decode_duration("ffmpeg", "sample"), 0)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        for name in ("config", "episodes", "archive_audio"):
            (self.root / name).mkdir()
        self.profile = self.root / "config/voiceprints.json"
        self.people = {"我": {"prototypes": [[1., 0., 0.]] * 5, "samples_count": 5},
                       "小安": {"centroid": [0., 0., 1.]}}
        self.profile.write_text(json.dumps({"speakers":self.people}))
        self.orig = self.profile.read_bytes()
        self.queue = voice_review.ReviewQueue(self.root, api._compare_voices, lambda: False)
        for target, fields in [
            (api, {"VAULT_ROOT":self.root, "VOICEPRINTS_PATH": self.profile,
                   "STATE_PATH":self.root / "config/state.json", "SETTINGS_PATH":self.root / "config/settings.json",
                   "_review":self.queue, "_backup_config_file": Mock(),
                   "_review_embedding":Mock(return_value=([0.6, 0.8, 0.], 8.))}),
            (run_batch, {"VAULT_ROOT":self.root, "LocalVoiceEngine":Mock(),
                         "refresh_index_md":Mock(), "refresh_daily_ramblings_md":Mock(),
                         "sync_outputs_to_obsidian_inbox":Mock()})]:
            ctx = patch.multiple(target, **fields)
            ctx.start()
            self.addCleanup(ctx.stop)

    def mark(self, names=("a","b")):
        for key in names:
            (self.root / f"archive_audio/{key}.ogg").write_bytes(b"audio")
            episode = self.root / f"episodes/{key}.md"
            episode.write_text(f'---\nraw_audio_path: "archive_audio/{key}.ogg"\n'
                               'speakers: ["说话人1"]\n---\n## 分段带时间戳对话记录\n'
                               '- **[10:00:00 · 原音+00:00] 说话人1**：一段发言。\n'
                               '- **[10:00:09 · 原音+00:09] 说话人2**：另一段发言。\n')
            api.dispatch_rpc("speakers.renameEpisodeOnly", {
                "episode_filename":episode.name,"placeholder":"说话人1","real_name":"我"})
        self.assertEqual(self.queue.status()["state"], "waiting")
        self.assertEqual(self.orig, self.profile.read_bytes())
        self.queue.result = api._compare_voices()
        self.queue.state = "done"
        return api.api_speakers_list()

    def test_confirm_only_one_sample_preserving_all_originals(self):
        info = self.mark()
        self.assertEqual(len(info["candidates"]), 1)
        self.assertTrue(all(x["suggestion"] == "我" for x in info["anonymous_clusters"]))
        args = dict(action="save", key=info["candidates"][0]["key"], revision=info["review"]["revision"])
        with self.assertRaises(ValueError):
            api.dispatch_rpc("speakers.reviewAction",args)
        self.assertEqual(self.orig, self.profile.read_bytes())
        args["confirmed"] = True
        api.dispatch_rpc("speakers.reviewAction", args)
        with self.assertRaises(ValueError):
            api.dispatch_rpc("speakers.reviewAction", args)
        result = json.loads(self.profile.read_text())["speakers"]
        self.assertEqual(result["我"]["prototypes"][:5], self.people["我"]["prototypes"])
        self.assertEqual(len(result["我"]["prototypes"]), 6)
        self.assertEqual(result["小安"], self.people["小安"])
        for ep in (self.root / "episodes").glob("*.md"):
            self.assertIn("说话人2**", ep.read_text())

    def test_dismissed_and_stale_samples(self):
        info = self.mark()
        candidate = info["candidates"][0]
        params = dict(action="dismiss", confirmed=True, key=candidate["key"], revision=info["review"]["revision"])
        api.dispatch_rpc("speakers.reviewAction", params)
        self.assertEqual(len(api._speaker_catalog()[1]), 1)
        self.assertEqual(self.orig, self.profile.read_bytes())
        self.assertFalse(api._compare_voices()["candidates"])

    def test_edited_label_invalidates_approval(self):
        info = self.mark()
        candidate = info["candidates"][0]
        path = self.root / "episodes" / candidate["episode_filename"]
        path.write_text(path.read_text().replace("我**", "小安**"))
        with self.assertRaises(ValueError):
            api.dispatch_rpc("speakers.reviewAction", dict(action="save", confirmed=True,
                key=candidate["key"], revision=info["review"]["revision"]))
        self.assertEqual(self.orig, self.profile.read_bytes())

    def test_do_not_use_same_recording_or_ambiguous_matches(self):
        info = self.mark(("a",))
        self.assertFalse(info["candidates"])
        self.assertIsNone(info["anonymous_clusters"][0]["suggestion"])
        self.people["小安"] = {"centroid":[0.999,0.01,0]}
        pending = [{"key":"voice", "source":"abc", "raw_audio_exists":True}]
        result = voice_review.compare(self.people,"我",[],pending,lambda item: ([1,0,0],5),{})
        self.assertEqual(result["suggestions"], {})

    def test_insufficient_audio_does_not_interrupt_other_suggestions(self):
        pending = [{"key":str(i), "source":"x", "raw_audio_exists":True} for i in range(2)]
        embed = Mock(side_effect=[ValueError("录音太短"), ([0,0,1],6)])
        result = voice_review.compare(self.people,"我",[],pending,embed,{})
        self.assertEqual(result["suggestions"], {"1":"小安"})
        self.assertEqual(result["checked"], 1)

    def test_repeat_clicks_postpone_one_review(self):
        with patch.object(voice_review.time,"monotonic",side_effect=[1.,7.,9.]):
            for _ in range(3):
                self.queue.schedule()
        self.assertEqual(self.queue.deadline,39.)
        self.assertEqual(self.queue.state,"waiting")
