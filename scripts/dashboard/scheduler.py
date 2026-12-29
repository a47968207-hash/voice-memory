"""优先交给当前接收程序处理，未安装控制台时直接转写本地文件。"""
import fcntl
import datetime as dt
from pathlib import Path
import json
import os
import plistlib
import re
import subprocess
import sys
import time

LABEL = "com.antigravity.voice-memory.batch"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
DEFAULT = ["20:30"]


def validated(times):
    if not isinstance(times, list) or not times or any(
        not isinstance(t, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in times
    ):
        raise ValueError("请保留至少一个有效时间")
    return sorted(set(times))


def manifest(root, times):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(root / ".venv/bin/python"), str(root / "scripts/dashboard/scheduler.py"), "queue"],
        "WorkingDirectory": str(root), "ProcessType": "Background",
        "EnvironmentVariables": {"VOICE_MEMORY_HOME": str(root),
                                 "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin"},
        "StartCalendarInterval": [{"Hour": int(t[:2]), "Minute": int(t[3:])} for t in validated(times)],
        "StandardOutPath": str(root / "logs/batch.out.log"), "StandardErrorPath": str(root / "logs/batch.err.log")
    }


def install(root, enabled, times):
    import run_batch
    times = validated(times)
    cfg = root / "config/settings.json"
    settings = json.loads(cfg.read_text())
    settings["batch_schedule_times"] = times
    (root / "logs").mkdir(exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    old = PLIST.read_bytes() if PLIST.exists() else None
    gui = f"gui/{os.getuid()}"
    def ctl(*args):
        return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=10)
    def start(payload):
        temp = PLIST.with_suffix(".plist.tmp")
        temp.write_bytes(payload)
        temp.replace(PLIST)
        ctl("bootstrap", gui, str(PLIST)).check_returncode()
    current = ctl("print", gui + "/" + LABEL)
    if not current.returncode:
        if b"state = running" in current.stdout:
            raise RuntimeError("正在启动定时任务，请稍后保存")
        ctl("bootout", gui + "/" + LABEL).check_returncode()
    try:
        if enabled:
            start(plistlib.dumps(manifest(root, times)))
        else:
            PLIST.unlink(missing_ok=True)
            (root / "config/schedule_pending.json").unlink(missing_ok=True)
        run_batch._atomic_write_json(cfg, settings)
    except Exception:
        ctl("bootout", gui + "/" + LABEL)
        if old:
            start(old)
        else:
            PLIST.unlink(missing_ok=True)
        raise


APP = Path("/Applications/Voice Memory.app")


def watcher_lock(root):
    return root / "config/.notepin-watcher.lock"


def watcher_running(root):
    try:
        with watcher_lock(root).open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def console_running():
    return APP.exists() and subprocess.run(
        ["/usr/bin/pgrep", "-x", "VoiceMemory"], capture_output=True
    ).returncode == 0


def console_for(root):
    try:
        path = (APP / "Contents/Resources/vault_root.txt").read_text().strip()
        return bool(path) and Path(path).resolve() == root.resolve()
    except (OSError, UnicodeError):
        return False


def finished(root):
    import run_batch
    run_batch._atomic_write_json(root / "config/schedule_checked.json", {"at": time.time()})


def catch_up(root):
    """只补查此版本启用后错过的最近一次计划，不回查旧录音。"""
    marker = root / "config/schedule_checked.json"
    request = root / "config/schedule_pending.json"
    if not PLIST.is_file() or request.exists():
        return
    try:
        plan = plistlib.loads(PLIST.read_bytes())
        if plan["WorkingDirectory"] != str(root):
            return
        now = dt.datetime.now()
        if not marker.is_file():
            finished(root)
            return
        since = max(PLIST.stat().st_mtime, float(json.loads(marker.read_text())["at"]))
        slots = [now.replace(hour=t["Hour"], minute=t["Minute"], second=0, microsecond=0)
                 for t in plan["StartCalendarInterval"]]
        last = max((slot if slot <= now else slot - dt.timedelta(days=1)).timestamp() for slot in slots)
        if since < last <= now.timestamp() - 60:
            with request.open("x") as stream:
                json.dump({"requested": time.time(), "reason": "resume", "slot": last}, stream)
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        return


def queue(root):
    watching = watcher_running(root)
    if watching or console_for(root):
        jobs = root / "config/schedule_pending.json"
        tmp = jobs.with_suffix(f".{os.getpid()}.new")
        token = json.dumps({"requested": time.time()})
        tmp.write_text(token)
        tmp.replace(jobs)
        if watching or console_running():
            return 0
        if subprocess.run(["/usr/bin/open", "-gj", str(APP), "--args", "--background"]).returncode == 0:
            return 0
        if jobs.exists() and jobs.read_text() == token:
            jobs.unlink(missing_ok=True)
    return subprocess.run([sys.executable, str(root / "scripts/run_batch.py"), "--wait-lock-seconds", "60"],
                          cwd=root).returncode


if __name__ == "__main__":
    root = Path(os.getenv("VOICE_MEMORY_HOME", Path(__file__).resolve().parents[2]))
    sys.path.insert(0, str(root / "scripts"))
    action = sys.argv[1]
    if action == "queue":
        raise SystemExit(queue(root))
    import run_batch
    with run_batch._batch_lock(wait_seconds=10):
        times = json.loads((root / "config/settings.json").read_text()).get("batch_schedule_times", DEFAULT)
        if action in ("install", "uninstall"):
            install(root, action == "install", times)
        print(("已启用定时转写，每天 " + "、".join(times)) if PLIST.exists() else "定时转写已关闭")
