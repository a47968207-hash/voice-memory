#!/usr/bin/env python3
"""Receive finished NotePin S recordings and transcribe them without a desktop app."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description="自动接收 NotePin S 录音并在 Mac 上转写，按 Ctrl+C 结束。")
    parser.add_argument("--migrate-open-pin", action="store_true",
                        help="仅迁移本机 Open Pin 已有的配对信息，随后退出")
    args = parser.parse_args(argv)
    root = Path(os.environ.get("VOICE_MEMORY_HOME") or Path(__file__).resolve().parents[1]).expanduser()
    config = root / "config/settings.json"
    if not config.is_file():
        parser.error("请先运行 bash scripts/setup_models.sh --notepin")
    settings = json.loads(config.read_text())
    if not settings.get("notepin_driver", {}).get("enabled", True):
        parser.error("请先在 config/settings.json 中启用 notepin_driver.enabled")
    import sync_openpin
    os.environ["VOICE_MEMORY_NOTEPIN_DIR"] = str(sync_openpin._resolve_notepin_driver_dir(settings))
    try:
        import bleak  # noqa: F401
        from dashboard import autosync, scheduler
        from notepin import driver, migrate_from_openpin
    except ImportError as exc:
        parser.error(f"无法加载 {exc.name}，请运行 bash scripts/setup_models.sh --notepin")

    if args.migrate_open_pin:
        if not migrate_from_openpin().get("ok"):
            parser.error("没有可用的配对信息。请先在本机的 Open Pin 中完成设备配对。")
        print("已迁移配对信息。退出 Open Pin 后，去掉 --migrate-open-pin 参数即可开始接收。")
        return 0

    class Receiver(autosync.AutoSync):
        def update(self, phase, message):
            if (phase, message) != (self.phase, self.message):
                print(message, flush=True)
            super().update(phase, message)

    with scheduler.watcher_lock(root).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("此项目已经在接收录音。")
        if scheduler.console_running():
            parser.error("请先完全退出 Voice Memory 控制台，避免同时接收同一台设备。")
        state = driver.get_driver_status()
        if not state.get("has_pem_keys") or not state.get("serial_tail"):
            parser.error("请先使用 --migrate-open-pin 迁移本机已有的配对信息。")

        receiver = Receiver(root, lambda: False)
        # 只在当前进程接收录音，不改写桌面控制台的开关。
        receiver.enabled = True

        def stop(signum, frame):
            receiver.closing = True
            receiver.wake.set()

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            print("正在检查 NotePin S。按 Ctrl+C 可在当前操作完成后退出。", flush=True)
            receiver.loop()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            receiver.enabled = False
            receiver.update("off", "停止接收录音")
            driver.disconnect_notepin()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
