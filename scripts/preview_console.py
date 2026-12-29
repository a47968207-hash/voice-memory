"""在浏览器中预览控制台，使用虚构会话，无需安装语音模型。"""
import argparse
from pathlib import Path
import shutil
import webbrowser


def build_preview(root: Path) -> Path:
    web = root / "macos/VoiceMemory/web"
    output = root / "macos/build/preview"
    page = (web / "index.html").read_text(encoding="utf-8")
    script = '<script src="app.js"></script>'
    if page.count(script) != 1:
        raise ValueError("请检查控制台的 app.js 引用")
    output.mkdir(parents=True, exist_ok=True)
    for src in (web / "styles.css", web / "app.js", root / "docs/console-demo.js"):
        shutil.copyfile(src, output / src.name)
    path = output / "index.html"
    path.write_text(page.replace(script, '<script src="console-demo.js"></script>\n  ' + script),
                    encoding="utf-8")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-open", action="store_true", help="仅生成预览文件")
    args = parser.parse_args()
    url = build_preview(Path(__file__).resolve().parents[1]).as_uri()
    print(url)
    if not args.no_open:
        webbrowser.open(url)
