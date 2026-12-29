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
    parser.add_argument("--ble-max-mb", type=int, help="本次蓝牙接收的单份上限，0 表示不限大小")
    parser.add_argument("--wifi-once", action="store_true", help="确认后临时连接胶囊热点，接收未同步的录音并转写一次")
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
        last_wifi = None

        def select_ble(self, current):
            selected = super().select_ble(current)
            pending = len(current) - len(selected)
            if pending and pending != self.last_wifi:
                print(f"{pending} 份录音保留在胶囊。停止接收后可使用 --wifi-once 批量快传。", flush=True)
            self.last_wifi = pending
            return selected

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
        limit = args.ble_max_mb
        if limit is None and receiver.config.is_file():
            limit = json.loads(receiver.config.read_text()).get("ble_max_mb")
        if limit is not None:
            if type(limit) is not int or limit not in autosync.power.OPTIONS["ble_max_mb"]:
                parser.error("蓝牙单份上限可设为 5、10、20、50、100 MB，或 0 表示不限大小")
            receiver.options["ble_max_mb"] = limit

        if args.wifi_once:
            from notepin import wifi_transfer
            try:
                import websockets.asyncio.server  # noqa: F401
            except ImportError:
                parser.error("请先运行 .venv/bin/python -m pip install -r requirements-console.txt 安装快传依赖")
            try:
                if input("Mac 将暂时连接胶囊热点，可能需要手动恢复网络。输入 yes 开始快传，直接回车取消。").strip() != "yes":
                    return 0
                name = input("输入当前已保存的 Wi-Fi 名称，或按回车自动识别。")
            except (EOFError, KeyboardInterrupt):
                return 0
            result = wifi_transfer.sync_notepin_wifi_manual(
                on_progress=lambda message, percent: print(f"{percent}% {message}", flush=True), return_ssid=name)
            receiver.track_transfer(result.get("requested", {}), result)
            receiver.reconcile_transfer()
            processed = not receiver.pending() or receiver.process_local()
            if not result.get("ok"):
                print(result.get("error") or "快传未完成，请检查网络后重试", file=sys.stderr)
            if not processed:
                print("录音已接收，请检查本机转写状态", file=sys.stderr)
            return 0 if result.get("ok") and processed else 1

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
