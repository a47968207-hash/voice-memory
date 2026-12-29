"""在临时目录验证知识关联、词典和胶囊同步，不操作真实设备。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import glossary
import run_batch
from dashboard import api, autosync, library, organize, scheduler
from notepin import driver


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "config").mkdir()
        (self.root / "episodes").mkdir()
        self.ep = "2026-01-01_0800_活动.md"
        (self.root / "episodes" / self.ep).write_text(
            '---\nepisode_kind: "informal_chat"\nspeakers: ["甲"]\ntier: "tier_3_personal_chat"\n---\n'
            '## 分段带时间戳对话记录\n- **[08:00:00 · 原音+00:00] 甲**：天气真好。\n'
        )
        for obj, field, value in [
            (api, "VAULT_ROOT", self.root),
            (run_batch, "VAULT_ROOT", self.root),
            (api, "HOTWORDS_PATH", self.root / "config/hotwords.json"),
            (api, "SETTINGS_PATH", self.root / "config/settings.json"),
            (api, "STATE_PATH", self.root / "config/state.json"),
            (api, "_backup_config_file", MagicMock()),
            (api.sync_openpin, "discover_openpin_recordings", MagicMock(return_value=("ok", [], []))),
        ]:
            obj_patch = patch.object(obj, field, value)
            obj_patch.start()
            self.addCleanup(obj_patch.stop)

    def test_override_survives_a_second_summary(self):
        ep = self.root / "episodes" / self.ep
        before = ep.read_bytes()
        params = dict(episode_filename=self.ep, title="周末散步", category="生活相关", summary="去公园散步。")
        api.dispatch_rpc("sessions.summarize", params)
        session = api.api_recordings_list()["items"][0]
        self.assertEqual(session["category"], "生活相关")
        changes = dict(episode_filename=self.ep, title="散步计划", note="记得带伞", version=session["version"])
        api.dispatch_rpc("sessions.save", changes)
        with self.assertRaises(ValueError):
            api.dispatch_rpc("sessions.save", changes)
        api.dispatch_rpc("sessions.summarize", {**params, "summary": "周末去公园。"})
        result = api.api_episodes_get(self.ep)
        self.assertEqual((result["title"], result["summary"], result["note"]), ("散步计划", "周末去公园。", "记得带伞"))
        self.assertEqual(before, ep.read_bytes())
        self.assertEqual(api.dispatch_rpc("sessions.pending"), [])

    def test_old_transcript_and_meeting_can_be_checked_independently(self):
        target = self.root.parent / (self.root.name + "-notes")
        self.addCleanup(__import__("shutil").rmtree, target)
        (target / "meetings").mkdir(parents=True)
        (self.root / "meetings").mkdir()
        api.SETTINGS_PATH.write_text(json.dumps({"obsidian_sync":{"enabled":True,"voice_inbox_dir":str(target)}}))
        name = "2026-01-02_历史讲座.md"
        (self.root / "episodes" / name).write_text('---\ndate: "2026-01-02"\n---\n讲座正文')
        note = self.root / "meetings/a.md"
        note.write_text(f'---\nepisode_ref: "episodes/{name}"\n---\n原文')
        (target / "meetings/a.md").write_text("手写批注")
        item = next(x for x in api.api_recordings_list()["items"] if x["episode_filename"] == name)
        self.assertEqual(item["tier"], "tier_2a_lecture")
        self.assertEqual(item["obsidian_status"], "not_synced")
        key = "transcripts/" + name
        self.assertEqual(item["exports"][key], "not_synced")
        self.assertFalse((target / key).exists())
        with self.assertRaises(ValueError):
            api.dispatch_rpc("obsidian.supplement", {"keys":["../bad.md"]})
        self.assertFalse(api.dispatch_rpc("obsidian.supplement", {"keys":[key]})["remaining"])
        self.assertEqual((target / key).read_bytes(), (self.root / "episodes" / name).read_bytes())
        self.assertEqual((target / "meetings/a.md").read_text(), "手写批注")
        self.assertEqual(len(list(target.rglob("*.md"))), 2)

    def test_untracked_and_zero_turn_audio_has_controls(self):
        folder = self.root / "archive_audio"
        folder.mkdir()
        for i in (1, 2):
            (folder / f"2026-01-01_10000{i}.wav").write_bytes(bytes([i]))
        raw = folder / "2026-01-01_100001.wav"
        uid = run_batch._sha256(raw)
        api.STATE_PATH.write_text(json.dumps({"processed_files": {uid: {
            "status": "done", "archived_path": "archive_audio/" + raw.name, "episodes_count":0}}}))
        data = api.api_recordings_list()
        rows = [x for x in data["items"] if x["item_type"] == "processed_audio_only"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(x["raw_audio_exists"] and x["transcribe_status"] == "skipped" for x in rows))
        with patch.object(api, "api_batch_start") as start:
            api.dispatch_rpc("batch.start", {"retry": "audio::" + uid[:12]})
            self.assertEqual(start.call_args.kwargs["retry_uid"], uid)
        self.assertEqual(raw.read_bytes(), b"\x01")

    def test_category_validation_and_pending(self):
        self.assertEqual(api.dispatch_rpc("sessions.pending")[0]["episode_filename"], self.ep)
        with self.assertRaises(ValueError):
            api.dispatch_rpc("sessions.save", {"episode_filename": self.ep, "category": "其他", "version": library.version({})})
        with self.assertRaises(ValueError):
            api.dispatch_rpc("sessions.summarize", {"episode_filename": "../README.md"})

    def test_knowledge_links_only_for_references(self):
        for folder in library.FOLDERS:
            (self.root / folder).mkdir()
        (self.root / "meetings/会谈.md").write_text(f"[逐字稿](../../episodes/{self.ep}#L1)")
        (self.root / "tacit-knowledge/方法.md").write_text("[纪要](../meetings/会谈.md)")
        (self.root / "topics/其他.md").write_text("同一天 2026-01-01")
        (self.root / "topics/别名.md").symlink_to(self.root / "topics/其他.md")
        cfg = {"obsidian_sync": {"decision_vault_index": str(self.root / "INDEX.md")}}
        docs = library.catalog(cfg)
        self.assertEqual(len(docs), 3)
        item = {"episode_filename": self.ep, "manual_links": []}
        library.connect([item], docs)
        self.assertEqual(set(item["links"]), {"meetings/会谈.md", "tacit-knowledge/方法.md"})
        item["manual_links"].append("topics/其他.md")
        library.connect([item], docs)
        self.assertEqual(item["links"]["topics/其他.md"], "手动关联")
        self.assertEqual(library.catalog({}), [])

    def test_document_title_keeps_existing_link_keys(self):
        directory = self.root / "meetings"
        directory.mkdir()
        file = directory / "2026-01-01_旧方案.md"
        file.write_text('---\naliases:\n  - "资料查重"\n---\n# 资料查重｜按内容确认不同版本\n\n正文')
        cfg = {"obsidian_sync": {"decision_vault_index": str(self.root / "INDEX.md")}}
        doc, = library.catalog(cfg)
        self.assertEqual(doc["title"], "资料查重｜按内容确认不同版本")
        self.assertEqual(doc["key"], "meetings/" + file.name)
        item = {"episode_filename": self.ep, "manual_links": [doc["key"]]}
        library.connect([item], [doc])
        self.assertEqual(item["links"], {doc["key"]: "手动关联"})

    def test_document_title_fallback_and_markdown(self):
        self.assertEqual(library._document_title("## 小节\n正文", "2026-01-01_旧标题"), "旧标题")
        self.assertEqual(library._document_title("<!-- 备注 -->\n# 查找 A\\_B ###", "旧标题"), "查找 A_B")
        self.assertEqual(library._document_title("```sh\n# 示例\n```", "说明"), "说明")

    def test_voiceprint_only_and_custom_groups(self):
        speakers = {"我": {"centroid": [1]}, "甲": {"centroid": [1]}, "乙": {"tag": "未登记"}}
        (self.root / "config/voiceprints.json").write_text(json.dumps({"speakers": speakers}))
        api.HOTWORDS_PATH.write_text(json.dumps({"terms": ["甲", "自定义术语"], "people": ["甲", "乙", "丙"]}))
        before = api.api_hotwords_get()
        self.assertEqual(before["people"], ["甲"])
        self.assertEqual(before["terms"], ["自定义术语"])
        labels = {"groups": [*glossary.DEFAULT_GROUPS, "社团"],
                  "person_groups": {"甲": "生活相关"}, "term_groups": {"自定义术语": "社团"}}
        args = dict(terms=before["terms"], people=["甲","外来姓名"], replacements={}, grouping=labels,
                    expected_version_hash=before["version_hash"])
        with self.assertRaises(ValueError):
            api.dispatch_rpc("hotwords.save", args)
        api.dispatch_rpc("hotwords.save", {**args, "people": ["甲"]})
        self.assertEqual(api.api_hotwords_get()["term_groups"], {"自定义术语": "社团"})
        self.assertEqual(api.api_episodes_get(self.ep)["category"], "生活相关")
        self.assertNotIn("甲", run_batch._load_enrolled_colleagues())
        self.assertNotIn("自定义术语", run_batch._load_extra_work_terms())
        guests, words = glossary.prompt_words(before, {"participants": ["甲", "乙", "丙"]}, ["丙", "会议"])
        self.assertEqual(guests, ["甲"])
        self.assertEqual(words, ["甲", "会议", "自定义术语"])

    def test_waveform_silence(self):
        with patch.object(library.subprocess, "run", return_value=MagicMock(stdout=b"\0"*4000)):
            self.assertEqual(library.waveform("ffmpeg", "silence", 0, 0, 1), [0] * 128)


class OrganizerTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.wiki = self.root / "wiki"
        (self.root / "config").mkdir()
        (self.root / "episodes").mkdir()
        (self.wiki / "tacit-knowledge").mkdir(parents=True)
        (self.wiki / "INDEX.md").touch()
        self.settings = {"obsidian_sync":{"decision_vault_index":str(self.wiki / "INDEX.md")}}
        (self.root / "config/settings.json").write_text(json.dumps(self.settings))
        for obj, name, value in [
            (api, "VAULT_ROOT", self.root), (run_batch, "VAULT_ROOT", self.root),
            (api, "SETTINGS_PATH", self.root / "config/settings.json"),
            (api, "VOICEPRINTS_PATH", self.root / "config/voiceprints.json"),
            (api, "HOTWORDS_PATH", self.root / "config/hotwords.json"),
            (api, "_backup_config_file", MagicMock()), (run_batch, "refresh_daily_ramblings_md", MagicMock()),
            (run_batch, "refresh_index_md", MagicMock()), (run_batch, "sync_outputs_to_obsidian_inbox", MagicMock())
        ]:
            mocked = patch.object(obj, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.old = self.root / "episodes/old.md"
        self.old.write_text(self.source())
        self.org = organize.Organizer(self.root, api._parse_dialogue_turns, MagicMock())
        self.org.configure({"enabled": True})
        self.ep = self.root / "episodes/new.md"
        self.ep.write_text(self.source())
        self.ai = {"title":"检查批量导入", "category":"工作讨论","summary":"改用编号检查各个文件。",
                   "insights":[{"situation":"核对导入","lesson":"按编号检查",
                                "boundary":"","quote":"我按编号逐个核对导入结果"}]}
        self.db = {"speakers": {"小安（我）":{"samples_count":1,"centroid":[1,0]},
                                "小安":{"samples_count":1,"centroid":[0,1]}, "小吴":{"centroid":[0,1]}}}
        api.VOICEPRINTS_PATH.write_text(json.dumps(self.db))

    def source(self):
        return ('---\ncapture_source: "openpin_notepin_s"\ndate: "2026-12-27"\n'
                'speakers: ["小安"]\nvip_speakers: []\n---\n## 分段带时间戳对话记录\n'
                '- **[10:00:00 · 原音+00:00] 小安**：我按编号逐个核对导入结果。\n'
                '- **[10:00:12 · 原音+00:12] 小安**：刚才问了小安。\n')

    def test_pause_resume_and_source_selection(self):
        self.org.configure({"enabled":False})
        apple = self.root / "episodes/apple.md"
        apple.write_text(self.source().replace("openpin_notepin_s", "apple_voice_memos"))
        pin = self.root / "episodes/pin.md"
        pin.write_text(self.source())
        plan = self.org.preview()
        self.assertEqual(plan["sources"], {"apple":[apple.name], "pin":[pin.name]})
        with self.assertRaises(ValueError):
            self.org.configure({"enabled":True, "include":["pin"], "preview":"stale"})
        self.org.configure({"enabled":True, "include":["apple"], "preview":plan["version"]})
        with patch.object(organize, "ask", return_value=self.ai):
            self.org.sweep()
            data = library.load(self.root)
            self.assertIn(apple.name, data)
            self.assertNotIn(pin.name, data)
            self.assertNotIn(self.old.name, data)
            self.org.configure({"pin":False})
            later = pin.with_name("later.md")
            later.write_text(self.source())
            self.org.configure({"pin":True})
            self.org.sweep()
            self.assertNotIn(later.name, library.load(self.root))

    def test_one_time_external_grant_and_changes_to_the_transcript(self):
        self.ep.write_text(self.source().replace("openpin_notepin_s", "external_inbox"))
        self.org.configure({"enabled": False})
        turns = api._parse_dialogue_turns(run_batch._parse_frontmatter(self.ep)[1])
        args = {"signature": library.version({"turns":turns}), "confirmed":True}
        with patch.object(organize, "ask", return_value=self.ai) as ask:
            self.org.sweep()
            ask.assert_not_called()
            self.org.request(self.ep, args)
            self.org.sweep()
            self.org.sweep()
            ask.assert_called_once()
            self.ep.write_text(self.ep.read_text().replace("刚才", "昨天"))
            with self.assertRaises(ValueError):
                self.org.request(self.ep, args)
            self.org.sweep()
            ask.assert_called_once()

    def test_knowledge_disabled_reuses_summary_and_missing_page_is_reported(self):
        self.org.configure({"knowledge":False})
        with patch.object(organize, "ask", return_value=self.ai) as ask:
            self.org.sweep()
            def job():
                return json.loads(self.org.jobs.read_text())[self.ep.name]
            self.assertEqual(job()["knowledge"], "disabled")
            self.org.configure({"knowledge":True})
            self.org.sweep()
            self.assertEqual(job()["knowledge"], "written")
            (self.wiki / job()["page"]).unlink()
            with patch.object(api, "STATE_PATH", self.root / "config/state.json"), \
                    patch.object(api.sync_openpin, "discover_openpin_recordings",return_value=("ok",[],[])):
                item = next(x for x in api.api_recordings_list()["items"] if x["episode_filename"] == self.ep.name)
                self.assertEqual(item["progress"]["knowledge"], "missing")
                self.org.request(self.ep, dict(confirmed=True,publish_only=True,signature=item["signature"]))
            self.org.sweep()
            self.assertTrue((self.wiki / job()["page"]).is_file())
            ask.assert_called_once()

    def test_invalid_quote_and_small_talk_are_distinct(self):
        empty = self.ep.with_name("casual.md")
        empty.write_text(self.source())
        invalid = dict(self.ai, insights=[dict(self.ai["insights"][0], quote="原文没有提到这件事情")])
        with patch.object(organize, "ask", side_effect=[dict(self.ai, insights=[]), invalid]) as ask:
            self.org.sweep()
            self.org.sweep()
            self.assertEqual(ask.call_count, 2)
        jobs = json.loads(self.org.jobs.read_text())
        self.assertEqual(jobs[empty.name]["knowledge"], "none")
        self.assertEqual(jobs[self.ep.name]["citations"], "review")
        self.assertFalse(jobs[self.ep.name]["done"])
        self.assertEqual(library.catalog(self.settings), [])
        self.org.request(self.ep, dict(confirmed=True, dismiss_quote=True, signature=jobs[self.ep.name]["hash"]))
        self.assertEqual(json.loads(self.org.jobs.read_text())[self.ep.name]["citations"], "dismissed")

    def test_name_review_preserves_notes_and_only_changes_generated_summary_on_approval(self):
        self.ai["summary"] = "小安按编号逐个核对导入结果。"
        with patch.object(organize, "ask", return_value=self.ai) as ask:
            self.org.sweep()
            note = next((self.wiki / "tacit-knowledge").glob("*.md"))
            note.write_text(note.read_text()+"手写批注")
            before = note.read_text()
            entry = library.load(self.root)[self.ep.name]
            library.patch(self.root, self.ep.name, {"note":"本人笔记", "version":library.version(entry)}, [], MagicMock())
            api.api_speakers_rename_episode_only(self.ep.name, "小安", "小吴", 0)
            self.org.sweep()
            ask.assert_called_once()
            data = library.load(self.root)[self.ep.name]
            self.assertEqual(data["agent"]["summary"], self.ai["summary"])
            self.assertIn("小吴", data["speaker_review"][0]["after"])
            self.assertEqual(before, note.read_text())
            api.dispatch_rpc("sessions.reviewName", {"action":"apply","episode_filename":self.ep.name,
                                                    "version":library.version(data)})
            current = library.load(self.root)[self.ep.name]
            self.assertIn("小吴", current["agent"]["summary"])
            self.assertEqual(current["note"], "本人笔记")
            self.assertTrue(note.read_text().startswith(before))
            self.assertIn("小吴",note.read_text())
            self.assertNotIn("speaker_review", current)
            self.assertNotIn(self.old.name, library.load(self.root))

    def test_manual_summary_and_unrelated_utterance_are_not_edited(self):
        self.ai["summary"] = "小安按编号逐个核对导入结果。"
        with patch.object(organize, "ask", return_value=self.ai):
            self.org.sweep()
        entry = library.load(self.root)[self.ep.name]
        library.patch(self.root, self.ep.name, {"summary":"小安的手写摘要", "version":library.version(entry)}, [], MagicMock())
        api.api_speakers_rename_episode_only(self.ep.name, "小安", "小吴", 1)
        current = library.load(self.root)[self.ep.name]
        self.assertNotIn("speaker_review", current)
        self.assertEqual(current["summary"],"小安的手写摘要")

    def test_duplicate_can_be_separated(self):
        before = self.source().replace("date:", 'duplicate_of_episode: "other"\nauto_ignored_tier3: true\ndate:')
        self.ep.write_text(before)
        with patch.object(organize,"ask",return_value=self.ai) as ask:
            self.org.sweep()
            ask.assert_not_called()
            api.dispatch_rpc("sessions.separate", {"episode_filename":self.ep.name,"primary":"other"})
            self.org.sweep()
            ask.assert_called_once()
        self.assertIn("我按编号逐个核对", self.ep.read_text())

    def test_only_new_transcripts_and_verified_knowledge(self):
        self.ai["insights"].append(dict(self.ai["insights"][0], quote="此句根本不存在于逐字稿中"))
        with patch.object(organize, "ask", return_value=self.ai) as invoke:
            self.org.sweep()
            self.org.sweep()
            invoke.assert_called_once()
        docs = library.catalog(self.settings)
        self.assertEqual(len(docs),1)
        self.assertEqual(docs[0]["title"], self.ai["title"])
        self.assertNotIn("根本不存在", docs[0]["body"])
        self.assertIn("10:00:00", docs[0]["body"])
        item = {"episode_filename": self.ep.name, "manual_links":[]}
        library.connect([item],docs)
        self.assertTrue(item["links"])
        self.assertEqual(set(library.load(self.root)),{self.ep.name})

    def test_only_verified_insight_can_name_a_knowledge_page(self):
        verified = dict(self.ai["insights"][0], subject="文件导入", action="按编号逐项核对遗漏。")
        rejected = dict(verified, subject="错误主题", quote="逐字稿中完全没有提到的事情")
        self.ai["insights"] = [rejected, verified]
        with patch.object(organize, "ask", return_value=self.ai):
            self.org.sweep()
        doc, = library.catalog(self.settings)
        self.assertEqual(doc["title"], "文件导入｜按编号逐项核对遗漏")
        self.assertNotIn("错误主题", doc["body"])
        self.assertIn('  - "文件导入｜按编号逐项核对遗漏"', doc["body"])
        self.assertEqual(library.load(self.root)[self.ep.name]["agent"]["title"], self.ai["title"])

    def test_invalid_titles_do_not_override_the_session_title(self):
        for subject, action in (("经验分享", "相关讨论"), ("标题", "添加｜两个分隔符"),
                                ("资料", "插入[链接]"), (None, "不合法的主题")):
            self.assertEqual(organize._insight_title({"subject": subject, "action": action}), "")

    def test_retry_publish_does_not_rebill_or_overwrite(self):
        with patch.object(organize, "ask", return_value=self.ai) as invoke:
            with patch.object(organize, "publish",side_effect=OSError()):
                self.org.sweep()
            self.assertIn(self.ep.name, library.load(self.root))
            with patch.object(organize.time, "time",return_value=10**11):
                self.org.sweep()
            invoke.assert_called_once()
        doc = next((self.wiki/"tacit-knowledge").glob("*.md"))
        doc.write_text(doc.read_text()+"手写批注")
        organize.publish(self.settings, self.ep, {"date":"2026-12-27"}, self.ai)
        self.assertTrue(doc.read_text().endswith("手写批注"))

    def test_duplicate_empty_and_paused_are_not_sent(self):
        self.ep.write_text(self.source().replace("date:",'duplicate_of_episode: "other"\ndate:'))
        with patch.object(organize, "ask") as invoke:
            self.org.sweep()
            self.ep.write_text(self.source().split("##")[0])
            self.org.sweep()
            self.org.configure({"enabled":False})
            self.ep.write_text(self.source())
            self.org.sweep()
            invoke.assert_not_called()

    def test_voice_label_does_not_add_sample(self):
        original=api.VOICEPRINTS_PATH.read_bytes()
        for name in ("我", "小安", "小 安", "本人", "小安(我)"):
            self.assertEqual(glossary.canonical_name(name,self.db["speakers"]), "小安（我）")
        api.api_speakers_rename_episode_only(self.ep.name, "小安", "我", 0)
        self.assertIn("小安（我）**",self.ep.read_text())
        self.assertIn("小安**：刚才问了小安。",self.ep.read_text())
        self.assertEqual(original,api.VOICEPRINTS_PATH.read_bytes())

    def test_merge_and_delete_are_explicit(self):
        args={"name":"小安","version":library.version(self.db["speakers"]["小安"]),"target":"小安（我）"}
        with self.assertRaises(ValueError):
            api._merge_or_remove(args)
        api._merge_or_remove({**args,"confirmed":True})
        after=json.loads(api.VOICEPRINTS_PATH.read_text())["speakers"]
        self.assertNotIn("小安",after)
        self.assertEqual(after["小安（我）"],self.db["speakers"]["小安（我）"])
        self.assertIn("小安（我）**：刚才问了小安。",self.ep.read_text())
        before=self.ep.read_bytes()
        api._merge_or_remove({"name":"小吴","version":library.version(after["小吴"]),"confirmed":True})
        self.assertEqual(before,self.ep.read_bytes())
        self.assertNotIn("小吴",json.loads(api.VOICEPRINTS_PATH.read_text())["speakers"])

    def test_chunks_preserve_words_and_hide_speaker_tags(self):
        chunks = organize.split_dialogue([{"speaker":"小何","text":"天气"*50000}])
        self.assertTrue(len(chunks)>1)
        self.assertEqual("".join(t[1] for chunk in chunks for t in chunk),"天气"*50000)
        self.assertNotIn("小何",str(chunks))



class EndPacketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prev = Path(tmp.name) / "earlier.bin"
        self.raw = bytes(512) + b"x" * (80 * 732)
        self.flags = dict(end_error=160, end=True, tail=True, start_status=0,
                          sid_filter=True, offset_check=True, end_sid=42, tail_sid=42, start_sid=42)

    def test_160_requires_consistent_file_and_session_before_local_verification(self):
        size = len(self.raw)
        check = driver._ble_integrity_error
        self.assertIsNone(check(42, size, size, self.flags))
        self.assertIsNone(check(42, size, size, dict(self.flags, end_error=0)))
        self.assertIsNone(check(42, size, size, dict(self.flags, start=4096)))
        self.assertIsNotNone(check(42, size + 80, size, self.flags))
        self.assertIsNotNone(check(42, size - 1, size - 1, self.flags))
        for field, value in (("end_error", 5), ("end_sid", 41), ("tail_sid", 41),
                             ("start_sid", 41), ("tail", False), ("gap", (2, 1)),
                             ("end", False), ("invalid", "invalid_length"), ("sid_filter", False),
                             ("offset_check", False), ("start_status", 1), ("stray", 2)):
            with self.subTest(field=field):
                self.assertIsNotNone(check(42, size, size, {**self.flags, field: value}))

    def test_wrong_audio_duration_is_quarantined(self):
        root = self.prev.parent
        folders = [root / key for key in ("staging", "final", "quarantine")]
        for folder in folders:
            folder.mkdir()
        with patch.object(driver, "get_staging_dir", return_value=folders[0]), \
             patch.object(driver, "get_recordings_dir", return_value=folders[1]), \
             patch.object(driver, "get_quarantine_dir", return_value=folders[2]), \
             patch.object(driver, "decrypt_ble_file", return_value=self.raw[512:]), \
             patch.object(driver, "verify_decoded_ogg", return_value=(True, 7, "")):
            res = driver.finalize_verified_recording(42, self.raw, [], "ble", "", expected_duration=14.64)
        self.assertEqual(res["status"], "quarantined_corrupt")
        self.assertEqual(list(folders[1].iterdir()), [])



class PlaybackTests(unittest.TestCase):
    def test_new_transcript_keeps_exact_intervals_after_merging_sentences(self):
        import datetime as dt
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temp, patch.object(run_batch, "_load_voiceprints_db", return_value={}):
            root = Path(temp)
            (root / "episodes").mkdir()
            def turn(speaker, a, b):
                return SimpleNamespace(speaker_label=speaker, start_sec=a, end_sec=b, text="发言")

            t = dt.datetime(2026, 1, 2, 12)
            ep = run_batch.EpisodeResult(index=1, raw_start_sec=7.12, raw_end_sec=20.35,
                                        wall_start=t + dt.timedelta(seconds=7.12),
                                        wall_end=t + dt.timedelta(seconds=20.35), speech_seconds=5,
                                        turns=[turn("甲", 7.12, 7.9), turn("甲", 8.02, 10.55), turn("乙", 13, 20.35)])
            with patch.object(run_batch, "VAULT_ROOT", root):
                path = run_batch._write_episode_markdown(ep, t, "test", root / "sample.ogg", "test001", {},
                                                        precomputed_tier=("tier_1_decision", False, False))
            meta, body = run_batch._parse_frontmatter(path)
            self.assertEqual(meta["turn_audio_ranges"], [[7.12, 10.55], [13, 20.35]])
            self.assertEqual(api._playback_ranges(meta, api._parse_dialogue_turns(body), 25), meta["turn_audio_ranges"])


    def test_precise_clips_keep_the_two_turns_in_the_same_second_separate(self):
        turns = [{"offset_sec": n} for n in (7, 7, 22)]
        meta = {"raw_offset_start_sec": 7.12, "raw_offset_end_sec": 30,
                "turn_audio_ranges": [[7.12, 7.55], [7.69, 9.1], [22.1, 30.0]]}
        self.assertEqual(api._playback_ranges(meta, turns, 30), meta["turn_audio_ranges"])
        self.assertEqual(api._playback_ranges(meta, turns, 29.99)[-1], [22.1, 29.99])

    def test_legacy_clips_bound_silence_duplicates_and_the_last_turn(self):
        turns = [{"offset_sec": n} for n in (5, 5, 8, 212)]
        meta = {"raw_offset_start_sec": 5.12, "raw_offset_end_sec": 219, "turn_audio_ranges": [None]*4}
        self.assertEqual(api._playback_ranges(meta, turns, 218),
                         [[5.12, 6], [5.12, 8], [8, 54], [212, 218]])
        self.assertIsNone(api._playback_ranges({}, [{"offset_sec": 1}], 1)[0])
        self.assertIsNone(api._playback_ranges({}, [{"offset_sec": 0}], 0.04)[0])


class AutoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.auto = autosync.AutoSync(self.root, lambda: False)
        self.auto.configure(True)
        self.auto.pending = MagicMock(return_value=False)
        self.auto.transcribe = MagicMock(return_value=True)
        dev = patch.object(autosync, "driver")
        self.driver = dev.start()
        self.addCleanup(dev.stop)
        self.driver.connection_status.return_value = {"connected": True}
        self.driver.active_recording.return_value = 0
        self.driver.get_sync_progress.return_value = {"active": False}
        self.driver.sync_notepin_ble.return_value = {
            "ok": True, "downloaded_count": 1, "files": [{"session_id": 8, "status": "new"}]
        }
        self.files()

    def files(self, size=48000, existing=False):
        self.driver.list_notepin_files.return_value = {
            "ok": True, "files": [{"session_id": 8, "size": size, "already_on_mac": existing}]
        }

    def test_restart_refreshes_the_catalog_in_the_open_window(self):
        self.auto.state_file.write_text('{"change": 7}')
        with patch.object(autosync.threading, "Thread"):
            self.auto.start()
        self.assertGreater(self.auto.status()["change"], 7)

    def test_ble_limit_includes_boundary_and_preserves_waiting_wifi_across_restart(self):
        limit = 10 * 1024 * 1024
        self.files(limit)
        self.driver.list_notepin_files.return_value["files"].extend([
            {"session_id": 9, "size": limit + 1}, {"session_id": 10, "size": 2 * limit, "excluded": True},
            {"session_id": 11, "size": 2 * limit, "already_on_mac": True}])
        self.auto.track_transfer({9: limit + 1}, {})
        self.auto.check()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_once_with(auto_delete_from_device=False, stable_files={8: limit})
        restored = autosync.AutoSync(self.root, lambda: False)
        self.assertEqual(restored.status()["wifi_pending"], [{"session_id": "9", "size": limit + 1}])
        self.assertEqual(restored.status()["transfer_pending"], 0)
        self.auto.transcribe.assert_called_once()

    def test_wifi_only_does_not_block_apple_or_keep_schedule_open(self):
        self.auto.configure(False)
        self.files(50_149_632)
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.driver.sync_notepin_ble.assert_not_called()
        self.assertFalse(self.auto.request.exists())
        self.assertIn("1 份待 Wi-Fi", self.auto.last_report)
        self.assertEqual(self.auto.status()["wifi_pending"][0]["size"], 50_149_632)

    def test_change_ble_limit_and_refresh_device_inventory(self):
        self.files(17_305_312)
        self.auto.check()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_not_called()
        self.auto.set_options({"ble_max_mb": 20})
        self.auto.check()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_once()
        self.assertEqual(self.auto.status()["wifi_pending"], [])
        self.assertEqual(self.auto.select_ble({7: 30_000_000}), {})
        self.assertEqual(self.auto.select_ble({}), {})
        self.assertEqual(self.auto.status()["wifi_pending"], [])
        self.auto.set_options({"ble_max_mb": 0})
        self.assertEqual(self.auto.select_ble({7: 30_000_000}), {7: 30_000_000})
        with self.assertRaises(ValueError):
            self.auto.set_options({"ble_max_mb": -1})

    def test_wifi_only_clears_verified_files_and_never_schedules_large_ble_retry(self):
        files = {1: 17_305_312, 2: 50_149_632}
        self.assertFalse(self.auto.select_ble(files))
        self.auto.track_transfer(files, {"mode": "wifi_manual", "files": [
            {"session_id": 1, "status": "new"}, {"session_id": 2, "status": "partial"}]})
        state = self.auto.status()
        self.assertEqual(state["transfer_ready"], 1)
        self.assertEqual(state["transfer_pending"], 0)
        self.assertEqual(state["wifi_pending"], [{"session_id": "2", "size": files[2]}])
        self.auto.track_transfer({2: files[2]}, {"mode": "wifi_manual", "files": [
            {"session_id": 2, "status": "new"}]})
        self.assertEqual(self.auto.status()["wifi_pending"], [])
        self.assertEqual(self.auto.status()["transfer_ready"], 2)

    def test_recording_then_stop_waits_for_stable_file(self):
        self.driver.active_recording.return_value = 8
        self.auto.check()
        self.driver.list_notepin_files.assert_not_called()
        self.driver.active_recording.return_value = 0
        self.auto.check()
        self.files(70000)
        self.auto.check()
        self.driver.sync_notepin_ble.assert_not_called()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_once_with(auto_delete_from_device=False, stable_files={8: 70000})
        self.auto.transcribe.assert_called_once()
        self.files(existing=True)
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_once()

    def test_scheduled_transfer_is_independent_of_immediate_setting(self):
        self.auto.configure(False)
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.auto.transcribe.assert_not_called()
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.driver.sync_notepin_ble.assert_called_once()
        self.assertFalse(self.auto.request.exists())
        self.assertFalse(self.auto.enabled)

    def test_scheduled_offline_runs_locally_then_catches_up(self):
        self.driver.connection_status.return_value = {"connected": False}
        self.driver.get_driver_status.return_value = {"has_pem_keys": True, "serial_tail": "0000"}
        self.driver.connect_notepin.return_value = {"connected": False}
        self.auto.request.write_text("{}")
        with patch.object(autosync, "permission_hint", return_value=""):
            self.auto.tick()
            self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.assertTrue(self.auto.request.exists())
        self.driver.connection_status.return_value = {"connected": True}
        self.files(existing=True)
        self.auto.tick()
        self.assertEqual(self.auto.transcribe.call_count, 2)
        self.assertFalse(self.auto.request.exists())

    def test_apple_permission_recovery_waits_for_schedule(self):
        self.auto.sources.write_text('{"apple":"permission_denied"}')
        self.auto.update("idle", "已连接")
        self.assertIn("未授权", self.auto.status()["message"])
        self.files(existing=True)
        self.auto.tick()
        self.assertFalse(self.auto.request.exists())
        self.auto.transcribe.assert_not_called()
        self.auto.request.write_text("{}")
        self.auto.tick()
        self.auto.transcribe.assert_called_once_with(all_sources=True)

    def test_schedule_rejects_invalid_times(self):
        result = scheduler.manifest(self.root, ["23:42", "00:00", "23:42"])
        self.assertEqual(result["StartCalendarInterval"], [{"Hour": 0,"Minute": 0},{"Hour": 23,"Minute": 42}])
        for values in (["24:00"], ["7:09"], [], ["10:60"], "17:00"):
            with self.assertRaises(ValueError):
                scheduler.validated(values)


    def test_end_160_transcribes_after_local_verification(self):
        entry = dict(session_id=8, status="new", verification="local", end_code=160,
                     transfer_seconds=12.3, verification_seconds=0.25, attempts=1)
        self.driver.sync_notepin_ble.return_value = dict(ok=True, downloaded_count=1, files=[entry])
        self.auto.check()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_once()
        self.auto.transcribe.assert_called_once_with()
        self.assertEqual(json.loads((self.root/"config/last_transfer.json").read_text())["files"], [entry])

    def test_failed_file_waits_without_blocking_a_new_recording(self):
        self.driver.sync_notepin_ble.return_value = {
            "ok": True, "files": [{"session_id": 8, "status": "partial", "flags": {"end_error": 160},
                                   "expected": 48000, "received": 48000}]}
        self.auto.check()
        self.assertEqual(self.auto.check(), 45)
        self.assertGreater(self.auto.check(), 280)
        self.driver.sync_notepin_ble.assert_called_once()
        self.auto.transcribe.assert_not_called()
        self.driver.list_notepin_files.return_value["files"].append({"session_id": 9, "size": 81232})
        self.driver.sync_notepin_ble.return_value = dict(ok=True, downloaded_count=1,
                                                       files=[dict(session_id=9, status="new")])
        self.auto.check()
        self.auto.check()
        self.driver.sync_notepin_ble.assert_called_with(auto_delete_from_device=False, stable_files={9: 81232})
        self.auto.transcribe.assert_called_once_with()
        self.assertEqual(self.auto.status()["transfer_waiting"], ["8"])

    def test_missing_device_file_keeps_schedule_open(self):
        self.auto.configure(False)
        self.auto.request.write_text("{}")
        self.driver.sync_notepin_ble.return_value = {"ok": True, "files": []}
        self.auto.tick()
        self.auto.tick()
        self.assertTrue(self.auto.request.exists())
        self.assertEqual(self.auto.phase, "warning")
        self.auto.transcribe.assert_called_once_with(all_sources=True)
        self.files(existing=True)
        self.auto.tick()
        self.assertFalse(self.auto.request.exists())

    def test_reconnect_and_resume(self):
        self.driver.connection_status.return_value = {"connected": False}
        self.driver.get_driver_status.return_value = {"has_pem_keys": True, "serial_tail": "0000"}
        self.driver.connect_notepin.side_effect = [{"connected": False}, {"connected": True}]
        with patch.object(autosync, "permission_hint", return_value=""):
            self.assertGreaterEqual(self.auto.check(), 10)
            self.auto.check()
        self.driver.connection_status.return_value = {"connected": True}
        self.auto.check()
        self.auto.transcribe.assert_called_once()

    def test_block_partial_and_busy(self):
        self.driver.get_sync_progress.return_value = {"active": True}
        self.auto.check()
        self.driver.active_recording.assert_not_called()
        self.driver.get_sync_progress.return_value = {"active": False}
        self.driver.sync_notepin_ble.return_value = {"ok": True, "files": [{"status": "partial"}]}
        self.auto.check()
        self.auto.check()
        self.auto.transcribe.assert_not_called()
        self.assertEqual(self.auto.phase, "warning")

    def test_restart_recovers_pending_before_device_connects(self):
        self.auto.pending.return_value = True
        self.driver.connection_status.return_value = {"connected": False}
        self.driver.get_driver_status.return_value = {"has_pem_keys": False}
        self.auto.check()
        self.auto.transcribe.assert_called_once()
        self.driver.connect_notepin.assert_not_called()

    def test_paused_auto_leaves_new_recordings_on_device(self):
        self.auto.configure(False)
        self.auto.check()
        self.driver.active_recording.assert_not_called()
        self.driver.sync_notepin_ble.assert_not_called()


class DeviceChecks(unittest.IsolatedAsyncioTestCase):
    async def test_missing_list_is_not_an_empty_list(self):
        with patch.dict(driver._device_state), patch.object(driver, "_send_cmd_async", return_value=None):
            with self.assertRaises(ConnectionError):
                await driver._list_files_async()

    async def test_valid_empty_list(self):
        async def empty(*args, **kwargs):
            packet = bytes(11)
            driver._device_state["file_list_packets"].append(packet)
            return packet
        with patch.dict(driver._device_state), patch.object(driver, "_send_cmd_async", side_effect=empty):
            self.assertEqual(await driver._list_files_async(), [])

    async def test_short_reply_never_means_idle(self):
        with patch.object(driver, "_send_cmd_async", new=AsyncMock(return_value=bytes(8))):
            with self.assertRaises(ConnectionError):
                await driver._active_recording_async()

    async def test_active_session(self):
        with patch.dict(driver._device_state), patch.object(driver, "_send_cmd_async",
                new=AsyncMock(return_value=bytes(11) + (123).to_bytes(4, "little"))):
            self.assertEqual(await driver._active_recording_async(), 123)


class DailySummaryTests(unittest.TestCase):
    def test_automatic_summary_in_daily_and_link_to_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "project"
            inbox = base / "inbox"
            wiki = base / "wiki"
            (root / "config").mkdir(parents=True)
            (root / "episodes").mkdir()
            (wiki / "tacit-knowledge").mkdir(parents=True)
            (wiki / "INDEX.md").touch()
            cfg = {"obsidian_sync": {"enabled": True, "voice_inbox_dir": str(inbox),
                                      "decision_vault_index": str(wiki / "INDEX.md")}}
            (root / "config/settings.json").write_text(json.dumps(cfg))
            org = organize.Organizer(root, api._parse_dialogue_turns, MagicMock())
            org.configure({"enabled": True})
            episode = root / "episodes/new.md"
            episode.write_text('---\ncapture_source: "openpin_notepin_s"\ndate: "2026-12-27"\n'
                               'tier: "tier_3_personal_chat"\nwall_start: "2026-12-27T10:00:00"\n'
                               'speakers: ["我"]\n---\n## 分段带时间戳对话记录\n'
                               '- **[10:00:00 · 原音+00:00] 我**：我按编号逐个核对导入结果。\n')
            ai = {"title": "核对文件", "summary": "按编号检查遗漏。", "category": "工作讨论",
                  "insights": [{"situation": "检查遗漏", "lesson": "逐项核对", "boundary": "",
                                "quote": "我按编号逐个核对导入结果"}]}
            with patch.object(run_batch, "VAULT_ROOT", root), patch.object(organize, "ask", return_value=ai) as ask:
                org.sweep()
                org.sweep()
                ask.assert_called_once()
                day = next((inbox / "ramblings").glob("*.md"))
                self.assertIn(ai["summary"], day.read_text())
                self.assertIn("核对文件", day.read_text())
                self.assertIn("工作讨论", day.read_text())
                docs = library.catalog(cfg)
                self.assertEqual(len(docs), 1)
                self.assertTrue(docs[0]["key"].startswith("experiences/"))
                self.assertEqual(docs[0]["kind"], "录音经验")
                self.assertEqual(list((wiki / "tacit-knowledge").glob("*.md")), [])
                self.assertEqual(len(list((inbox / "experiences").glob("*.md"))), 1)
                self.assertIn("#^voice-" + run_batch.recording_id(episode.name), docs[0]["body"])
                self.assertNotIn("file://", docs[0]["body"])
                item = {"episode_filename": episode.name, "manual_links": []}
                library.connect([item], docs)
                self.assertIn(docs[0]["key"], item["links"])
                day.write_text(day.read_text() + "保留批注")
                run_batch.refresh_daily_ramblings_md()
                run_batch.sync_outputs_to_obsidian_inbox(cfg)
                self.assertTrue(day.read_text().endswith("保留批注"))
