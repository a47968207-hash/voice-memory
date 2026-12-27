"""Check the first import without requiring model weights or personal data."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_voice_memos as memos


class ImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = []
        for key, age in [("newer", 60), ("older", 180), ("history", 72 * 3600)]:
            path = self.root / f"{key}.m4a"
            path.write_bytes(key.encode() * 1024)
            start = time.time() - age
            os.utime(path, (start, start))
            self.files.append(dict(uid=key, filename=path.name, path=path, start_ts=start,
                                   start_iso=memos.dt.datetime.fromtimestamp(start).isoformat()))
        for mock in [patch.object(memos, "INBOX_DIR", self.root / "inbox"),
                     patch.object(memos, "STATE_PATH", self.root / "state.json"),
                     patch.object(memos, "discover_voice_memos", return_value=("ok", self.files)),
                     patch.object(memos, "_probe_audio_duration", return_value=15)]:
            mock.start()
            self.addCleanup(mock.stop)

    def imported(self, **kwargs):
        res = memos.sync_new_voice_memos(settings={}, **kwargs)
        return [entry["uid"] for entry in res["imported"]]

    def test_latest_then_remaining_and_explicit_history(self):
        self.assertEqual(self.imported(latest_only=True), ["newer"])
        self.assertEqual(self.imported(), ["older"])
        self.assertEqual(self.imported(), [])
        self.assertEqual(self.imported(since_date="2000-01-01"), ["history"])
        self.assertEqual(self.imported(since_date="2000-01-01"), [])
        self.assertEqual(len(list(self.root.glob("*.m4a"))), 3)

    def test_old_memo_requires_an_explicit_request(self):
        self.files[:] = self.files[-1:]
        self.assertEqual(self.imported(latest_only=True), [])
        self.assertEqual(self.imported(pull_latest_any=True), ["history"])

    def test_partial_file_not_marked_done(self):
        self.files[:] = self.files[:1]
        path = self.files[0]["path"]
        os.utime(path, None)
        self.assertEqual(self.imported(), [])
        os.utime(path, (time.time() - 30,) * 2)
        self.assertEqual(self.imported(), ["newer"])

    def test_read_check_does_not_import_older_files(self):
        import json
        request = self.root / "apple_read_check.request"
        request.touch()
        self.assertEqual(self.imported(), ["older", "newer"])
        report = json.loads((self.root / "apple_read_check.json").read_text())
        self.assertEqual(report["readable"], 3)
        self.assertEqual(report["before_start"], 1)
        self.assertEqual(report["before_start_seconds"], 15)
        self.assertFalse(request.exists())
        self.assertEqual(self.imported(), [])

    def test_same_audio_after_apple_database_update(self):
        self.assertEqual(self.imported(), ["older", "newer"])
        self.files[0]["uid"] = "updated-apple-uuid"
        self.assertEqual(self.imported(), [])

    def test_do_not_import_external_symlink(self):
        f = self.files[0]["path"]
        f.unlink()
        f.symlink_to(self.files[1]["path"])
        self.assertEqual(self.imported(), ["older"])
