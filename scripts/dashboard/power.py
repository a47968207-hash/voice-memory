"""胶囊连接设置与定时传输。自动同步使用低功耗蓝牙。"""
import datetime as dt
import json
import time

import run_batch
from dashboard import scheduler


DEFAULT = {
    "enabled": False, "mode": "smart", "interval": 300,
    "disconnect": True, "ble_max_mb": 10,
    "threshold": 20, "night": False, "quiet_start": "23:00", "quiet_end": "07:00",
    "reconnect": True, "history": True, "idle_minutes": 0,
}
OPTIONS = {"mode": ("smart", "instant"), "interval": (30, 60, 120, 300),
           "ble_max_mb": (5, 10, 20, 50, 100, 0),
           "threshold": (0, 10, 15, 20, 30),
           "idle_minutes": (0, 15, 30, 60, 120)}


def preferences(base, patch):
    cfg = {**DEFAULT, **base}
    for key, value in patch.items():
        if key not in DEFAULT or type(DEFAULT[key]) is not type(value):
            raise ValueError("请检查胶囊连接设置")
        if key in OPTIONS and value not in OPTIONS[key]:
            raise ValueError("不支持该连接选项")
        cfg[key] = value
    hours = scheduler.validated([cfg["quiet_start"], cfg["quiet_end"]])
    if len(hours) != 2:
        raise ValueError("节能开始和结束时间不能相同")
    return cfg


def quiet(cfg, at=None):
    if not cfg["night"]:
        return False
    at = at or dt.datetime.now().strftime("%H:%M")
    start, end = cfg["quiet_start"], cfg["quiet_end"]
    return start <= at < end if start < end else at >= start or at < end


def low(cfg, state):
    level = state.get("battery")
    return bool(cfg["threshold"] and isinstance(level, int) and not state.get("charging")
                and 0 <= level <= cfg["threshold"])


def save_reading(root, state, history=True):
    level = state.get("battery")
    if type(level) is not int or not 0 <= level <= 100:
        return
    path = root / "config/device_readings.json"
    samples = readings(root)
    now = int(time.time())
    sample = {"at": now, "battery": level, "charging": bool(state.get("charging")),
              "find_my": state.get("find_my_enabled")}
    if samples and now - samples[-1]["at"] < 300:
        samples.pop()
    run_batch._atomic_write_json(path, (samples[-95:] if history else []) + [sample])


def readings(root):
    try:
        return json.loads((root / "config/device_readings.json").read_text())
    except (OSError, ValueError):
        return []
