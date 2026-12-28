"""在临时项目里验证读取权限检查、复查建议和声纹写入范围。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_batch
from dashboard import api, apple_check, autosync, voice_review


class AppleTests(unittest.TestCase):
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
