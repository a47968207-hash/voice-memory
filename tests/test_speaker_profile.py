"""使用临时声纹库检查资料建议、人工修改和声音复查。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dashboard import api, voice_review
import run_batch
import speaker_cli
import speaker_profile


class ProfileTests(unittest.TestCase):
    def test_only_explicit_self_descriptions(self):
        suggest = speaker_profile.suggest
        self.assertEqual(suggest(["我是一名产品经理，我主要负责搜索体验。"], "搜索调研"),
                         {"role": "产品经理", "remark": "负责搜索体验，参与「搜索调研」讨论"})
        self.assertEqual(suggest(["我负责前端开发。"])["role"], "负责前端开发")
        for texts in (["他是产品经理。"], ["我是产品经理吗？"], ["我不是产品经理。"],
                      ["如果我是产品经理。"], ["我负责的不是产品。"], ["我是产品经理。", "我是设计师。"]):
            self.assertEqual(suggest(texts, "设计师培训")["role"], "")

    def test_legacy_fields(self):
        for old, role, remark in [("技术负责人 · 参与东区项目", "技术负责人", "参与东区项目"),
                                  ("外部协作 / 复盘时联系", "", "外部协作 / 复盘时联系"),
                                  ("研发经理", "研发经理", "")]:
            entry = {"tag": old}
            self.assertEqual(speaker_profile.fields(entry), dict(role=role, remark=remark, profile_pending=False))
            self.assertEqual(entry, {"tag": old})
            speaker_profile.update(entry, role="项目经理")
            self.assertEqual(entry.get("remark", ""), remark)
            self.assertEqual(speaker_profile.index_role(entry), "项目经理")

    def test_partial_confirmation_and_blank(self):
        info = {}
        speaker_profile.update(info, suggestion=speaker_profile.suggest(["我是总监。"], "评审"))
        self.assertFalse(speaker_profile.index_role(info))
        speaker_profile.update(info, remark="")
        self.assertEqual(speaker_profile.fields(info), {"remark": "", "role": "总监", "profile_pending": True})
        speaker_profile.update(info, role="")
        self.assertEqual(speaker_profile.fields(info, {"role": "主管", "remark": "旧会话"}),
                         {"remark": "", "role": "", "profile_pending": False})


class ProfileApiTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        (self.root / "config").mkdir()
        (self.root / "episodes").mkdir()
        self.db = self.root / "config/voiceprints.json"
        self.db.write_text(json.dumps({"speakers": {"我": {"centroid": [1., 0.]}}}))
        self.queue = voice_review.ReviewQueue(self.root, api._compare_voices, lambda: False)
        for mod, attrs in [
            (api, dict(VAULT_ROOT=self.root, VOICEPRINTS_PATH=self.db, STATE_PATH=self.root / "config/state.json",
                       SETTINGS_PATH=self.root / "config/settings.json", _review=self.queue, _backup_config_file=Mock(),
                       _extract_speaker_waveform_from_episode=Mock(return_value=[]),
                       _validate_clean_speech_and_extract_embedding=Mock(return_value=([0., 1.], 8.0)))),
            (speaker_cli, dict(VOICEPRINTS_PATH=self.db)),
            (run_batch, dict(VAULT_ROOT=self.root, refresh_index_md=Mock(), sync_outputs_to_obsidian_inbox=Mock()))]:
            ctx = patch.multiple(mod, **attrs)
            ctx.start()
            self.addCleanup(ctx.stop)
        (self.root / "episodes/session.md").write_text(
            '---\ndate: "2026-12-12"\nspeakers: ["说话人1", "我"]\n---\n## 分段带时间戳对话记录\n'
            '- **[10:00:00 · 原音+00:00] 说话人1**：大家好，我是研发经理。\n'
            '- **[10:00:08 · 原音+00:08] 我**：我是设计师。\n'
            '- **[10:00:14 · 原音+00:14] 说话人1**：我主要负责后台维护。\n')
        (self.root / "config/sessions.json").write_text(json.dumps({"session.md": {"agent": {"title": "项目交接"}}}))
        self.enroll = dict(episode_filename="session.md", placeholder="说话人1", real_name="小林",
                           mode="new", confirmed_consent=True)

    def profile(self, name="小林"):
        return next(s for s in api.api_speakers_list()["enrolled_speakers"] if s["name"] == name)

    def test_preview_consent_creation_edit_and_more_samples(self):
        before = self.db.read_bytes()
        data = api.api_speakers_list()
        self.assertEqual(self.profile("我")["role"], "设计师")
        suggestion = data["anonymous_clusters"][0]["profile_suggestion"]
        self.assertEqual(suggestion, {"role": "研发经理", "remark": "负责后台维护，参与「项目交接」讨论"})
        with self.assertRaises(ValueError):
            api.dispatch_rpc("speakers.enrollFromEpisode", dict(self.enroll, confirmed_consent=False))
        self.assertEqual(before, self.db.read_bytes())
        api.dispatch_rpc("speakers.enrollFromEpisode", self.enroll)
        profile = self.profile()
        self.assertTrue(profile["profile_pending"])
        self.assertEqual(profile["tag"], "")
        self.assertEqual(profile["role"], suggestion["role"])
        self.assertEqual(profile["remark"], suggestion["remark"])
        params = dict(name="小林", role="技术主管", remark="协助设计评审\n周一联系", vip_alert=True, version=profile["version"])
        saved = api.dispatch_rpc("speakers.updateMeta", params)
        self.assertFalse(saved["profile_pending"])
        self.assertEqual(run_batch._load_vip_map(), {"小林": "技术主管"})
        with self.assertRaisesRegex(ValueError, "已更新"):
            api.dispatch_rpc("speakers.updateMeta", dict(params, remark="旧窗口"))
        api._save_voiceprint_with_backup("小林", [0., 1.], 9.)
        self.assertEqual(self.profile()["samples_count"], 2)
        for key in ("role", "remark", "vip_alert"):
            self.assertEqual(self.profile()[key], params[key])

    def test_new_person_manual_input_and_clearing(self):
        api.dispatch_rpc("speakers.enrollFromEpisode", dict(self.enroll, role="技术主管", remark=""))
        self.assertFalse(self.profile()["profile_pending"])
        self.assertEqual(self.profile()["remark"], "")
        api.dispatch_rpc("speakers.updateMeta", dict(name="小林", role="", remark=""))
        self.assertEqual(self.profile()["role"], "")
        self.assertEqual(self.profile()["remark"], "")
        self.assertFalse(self.profile()["profile_pending"])

    def test_edit_keeps_voice_review_and_skips_index_when_only_note_changed(self):
        before = self.queue._stamp()
        self.queue.result = api._compare_voices()
        old = self.queue.result["profile"]
        api.dispatch_rpc("speakers.updateMeta", dict(name="我", remark="周五联系"))
        self.assertEqual(self.queue._stamp(), before)
        self.assertEqual(api._compare_voices()["profile"], old)
        run_batch.refresh_index_md.assert_not_called()
        api._save_voiceprint_with_backup("我", [0.6, 0.8], 9.)
        self.assertNotEqual(self.queue._stamp(), before)
        self.assertNotEqual(api._compare_voices()["profile"], old)

    def test_cli_and_validation(self):
        entry = speaker_cli._save_speaker_embedding("小林", [0., 1.], 8.0, tag="设计师", remark="先看方案")
        self.assertEqual(entry["role"], "设计师")
        self.assertEqual(self.profile()["remark"], "先看方案")
        before = self.db.read_bytes()
        for args in (dict(remark="x"*501), dict(role="a\nb"), dict(role="a"*65)):
            with self.assertRaises(ValueError):
                api.dispatch_rpc("speakers.updateMeta", dict(name="小林", **args))
        self.assertEqual(before, self.db.read_bytes())
