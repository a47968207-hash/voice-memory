"""Verify that the browser demo uses the real UI and only synthetic inputs."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from preview_console import build_preview


class PreviewTest(unittest.TestCase):
    def test_offline_preview_loads_without_local_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            web = Path("macos/VoiceMemory/web")
            shutil.copytree(ROOT / web, root / web)
            (root / "docs").mkdir()
            shutil.copyfile(ROOT / "docs/console-demo.js", root / "docs/console-demo.js")
            original = (root / web / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("console-demo.js", original)
            page = build_preview(root)
            html = page.read_text(encoding="utf-8")
            self.assertLess(html.index('src="console-demo.js"'), html.index('src="app.js"'))
            self.assertIn("connect-src 'none'", html)
            self.assertEqual({p.name for p in page.parent.iterdir()},
                             {"index.html", "app.js", "styles.css", "console-demo.js"})
            for name in ("app.js", "styles.css"):
                self.assertEqual((page.parent / name).read_bytes(), (root / web / name).read_bytes())
            self.assertEqual((root / web / "index.html").read_text(encoding="utf-8"), original)
            css = root / web / "styles.css"
            css.write_text(".turn-body { font-size: 17px; }", encoding="utf-8")
            self.assertEqual((build_preview(root).parent / css.name).read_bytes(), css.read_bytes())
