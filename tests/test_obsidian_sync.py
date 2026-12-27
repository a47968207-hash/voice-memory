from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import obsidian_sync


class VaultSync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source"
        self.vault = Path(tmp.name) / "notes"
        self.key = "ramblings/今天.md"
        self.note = self.source / self.key
        self.other = self.vault / self.key
        self.note.parent.mkdir(parents=True)
        self.note.write_text("原文")
        self.meeting = self.source / "meetings/讨论.md"
        self.meeting.parent.mkdir()
        self.meeting.write_text("会议稿")

    def sync(self, overview="目录"):
        return obsidian_sync.publish(self.source, self.vault, "index.md", overview)

    def test_new_repeat_and_regular_update(self):
        self.assertEqual(self.sync()["synced_files"], 3)
        self.assertEqual(self.sync()["synced_files"], 0)
        self.note.write_text("新版")
        self.assertEqual(self.sync()["synced_files"], 1)
        self.assertEqual(self.other.read_text(), "新版")

    def test_manual_notes_survive_idle_run(self):
        self.sync()
        for name in (self.key, "meetings/讨论.md", "index.md"):
            (self.vault / name).write_text("我的批注")
        result = self.sync()
        self.assertEqual(len(result["preserved"]), 3)
        self.assertEqual(result["synced_files"], 0)
        for name in result["preserved"]:
            self.assertEqual((self.vault / name).read_text(), "我的批注")

    def test_divergence_and_manual_resolution(self):
        self.sync()
        self.other.write_text("人工备注")
        self.note.write_text("新录音")
        result = self.sync()
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(self.other.read_text(), "人工备注")
        incoming = self.vault / result["conflicts"][0]["generated"]
        self.assertEqual(incoming.read_text(), "新录音")
        self.assertEqual(self.sync()["synced_files"], 0)
        incoming.write_text("待合并的文件也改过了")
        self.assertEqual(self.sync()["synced_files"], 1)
        self.assertEqual(incoming.read_text(), "待合并的文件也改过了")
        self.other.write_bytes(self.note.read_bytes())
        self.assertEqual(self.sync()["status"], "ok")
        self.note.write_text("再更新")
        self.assertEqual(self.sync()["synced_files"], 1)

    def test_existing_untracked_file_and_invalid_history(self):
        self.other.parent.mkdir(parents=True)
        self.other.write_text("旧版手写")
        self.assertEqual(self.sync()["status"], "conflict")
        self.assertEqual(self.other.read_text(), "旧版手写")
        next((self.source / "config").glob("*.json")).write_text("{")
        self.assertEqual(self.sync()["status"], "conflict")
        self.assertEqual(self.other.read_text(), "旧版手写")

    def test_changed_overview_and_meeting(self):
        self.sync()
        (self.vault / "index.md").write_text("目录批注")
        (self.vault / "meetings/讨论.md").write_text("注明来源")
        self.meeting.write_text("另一次讨论")
        self.assertEqual(len(self.sync("新目录")["conflicts"]), 2)
        self.assertEqual((self.vault / "index.md").read_text(), "目录批注")
        self.assertEqual((self.vault / "meetings/讨论.md").read_text(), "注明来源")

    def test_symbolic_link_is_not_followed(self):
        self.vault.mkdir()
        (self.vault / "ramblings").symlink_to(self.meeting.parent)
        self.assertEqual(self.sync()["status"], "error")
        self.assertFalse((self.meeting.parent / self.note.name).exists())

    def test_edit_while_staging(self):
        self.sync()
        self.note.write_text("新版")
        real = obsidian_sync._replace

        def edit(path, data, expected):
            path.write_text("临时补充")
            return real(path, data, expected)

        with patch.object(obsidian_sync, "_replace", side_effect=edit):
            self.assertEqual(self.sync()["status"], "conflict")
        self.assertEqual(self.other.read_text(), "临时补充")

    def test_reject_self(self):
        self.assertEqual(obsidian_sync.publish(self.source, self.source, "x", "a")["status"],
                         "invalid_target")

    def test_reject_nested_output(self):
        self.vault = self.source / "ramblings"
        self.assertEqual(self.sync()["status"], "invalid_target")
        self.assertEqual(self.note.read_text(), "原文")
