"""Run the macOS console with an isolated library and all device workers disabled."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos/VoiceMemory"

WORKER = """
from pathlib import Path
import sys
import threading
import time
sys.path.insert(0, str(Path.cwd() / 'scripts'))
from dashboard import backend as api

api._auto.start = lambda: None
api._review.loop = lambda: None
api._apple_check.resume = lambda: None
api._organizer.loop = lambda: None
api.disconnect_notepin = lambda: None

def receive():
    with Path("sample.part").open("wb", buffering=0) as output:
        while True:
            output.write(bytes(4096))
            time.sleep(0.1)

dispatch = api.dispatch_rpc
def test_call(method, params):
    if method == "test.progress":
        return Path("sample.part").stat().st_size
    return dispatch(method, params)

api.dispatch_rpc = test_call
Path("sample.part").touch()
threading.Thread(target=receive, daemon=True).start()
api.serve_stdio()
"""


def check():
    with tempfile.TemporaryDirectory() as temporary:
        lab = Path(temporary).resolve()
        source = (MAC / "main.swift").read_text().split("let app = NSApplication.shared")[0]
        (lab / "main.swift").write_text(source + Path(__file__).with_name("console_recovery.swift").read_text())
        shutil.copytree(MAC / "web", lab / "macos/VoiceMemory/web")
        shutil.copytree(ROOT / "scripts", lab / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (lab / "scripts/dashboard/api.py").rename(lab / "scripts/dashboard/backend.py")
        (lab / "scripts/dashboard/api.py").write_text(WORKER)
        (lab / "config").mkdir()
        for example in (ROOT / "config").glob("*.example.json"):
            shutil.copyfile(example, lab / "config" / example.name.replace(".example", ""))
        (lab / ".venv").symlink_to(Path(sys.prefix))
        binary = lab / "ConsoleRecoveryTest"
        subprocess.run(["swiftc", "-O", "-target", "arm64-apple-macos14.0", "-framework", "AppKit",
                        "-framework", "WebKit", "-framework", "AVFoundation", lab / "main.swift",
                        "-o", binary], check=True, cwd=lab)
        subprocess.run([binary, "--background"], env={**os.environ, "VOICE_MEMORY_HOME": str(lab), "HOME": str(lab)},
                       check=True, cwd=lab, timeout=100)


if __name__ == "__main__":
    check()
