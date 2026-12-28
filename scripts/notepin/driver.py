"""Self-contained offline BLE driver for Plaud NotePin S inside Voice Memory.
Adapted from OpenPin (MIT License, Copyright (c) 2026 Ollie Bednal).

Transfer behavior:
1. Bluetooth transfers use local pairing credentials without contacting Plaud Cloud.
2. Concurrent Connect Guard: Reuses an already verified live BLE session instead of tearing down an active link.
3. Cross-Process File Lock (`.notepin.lock`): Prevents multiple processes from fighting over the single BLE peripheral.
4. Staging + Full-Stream FFmpeg Verification: Downloads to `staging/`, decrypts Opus, runs `ffprobe` + full `ffmpeg`
   stream decode check, and atomically promotes `<sid>.ogg` + `<sid>.metadata.json` + `<sid>.complete.json` to `recordings/`.
5. Non-Destructive Default: Never auto-deletes recordings from NotePin S hardware unless explicitly requested.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import datetime as dt
import fcntl
import inspect
import json
import logging
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .audio import BleDecryptError, decrypt_ble_file, verify_decoded_ogg, wrap_opus_ogg
from .ble_proto import (
    BLE_NOTIFY_UUID as N,
    BLE_SERVICE_UUID,
    BLE_WRITE_UUID as W,
    FAIL_ON_HANDSHAKE_REJECTED,
    HANDSHAKE_REJECTED,
    HANDSHAKE_REPLY_TIMEOUT_S,
    SN_SIG_REPLY_WAIT_S,
    SN_SIG_SEND_REPEATS,
    FileListAssembler,
    bind_handshake,
    handshake_rejected_error,
)
from .credentials import (
    _atomic_write_json_0600,
    get_keys_dir,
    get_notepin_dir,
    get_quarantine_dir,
    get_recordings_dir,
    get_staging_dir,
    has_required_pem_keys,
    list_paired_devices,
    list_paired_serials,
    load_device_credentials,
    load_device_state,
    migrate_from_openpin,
    paired_serial_for_address,
    remember_connected_device,
    save_device_credentials,
    serial_tail,
)
from .crypto import (
    get_known_private_key_paths,
    get_public_key_full_pem,
    open_session_blob,
)
from .scanner import parse_manufacturer_data

_END_OFFSET = 0xFFFFFFFF
_RECV_POLL_S = 2.0
_STALL_TIMEOUT_S = 60.0
_TAIL_WAIT_S = 1.5
_REFUSED_GRACE_S = 5.0
RECENT_DEVICE_MAX_AGE_S = 60.0

_ble_lock = threading.Lock()
_sync_lock = threading.Lock()
_sync_abort = False
_loop: Optional[asyncio.AbstractEventLoop] = None
_loop_thread: Optional[threading.Thread] = None
_proc_lock_fh = None

_device_state: Dict[str, Any] = {
    "connected": False,
    "handshaking": False,
    "device_name": None,
    "device_address": None,
    "serial_number": None,
    "port_version": None,
    "battery": None,
    "charging": False,
    "rssi": None,
    "firmware_version": None,
    "is_recording": False,
    "scene_name": None,
    "find_my_enabled": None,
    "storage_total_bytes": None,
    "storage_used_bytes": None,
    "storage_remaining_hours": None,
    "client": None,
    "session_keys": None,
    "key_path": None,
    "cipher": None,
    "seq": 0,
    "expected_cmd_id": None,
    "cmd_evt": None,
    "cmd_resp": None,
    "file_data": None,
    "file_done": None,
    "file_meta": None,
    "file_list_packets": [],
    "last_error": None,
    "last_connected_at": None,
}

_sync_progress: Dict[str, Any] = {
    "active": False,
    "mode": "ble",
    "message": "",
    "percent": 0,
    "file_index": 0,
    "file_count": 0,
    "bytes_done": 0,
    "bytes_total": 0,
}

_recent_ble_devices: Dict[str, Tuple[Any, float]] = {}
_orphaned_clients: List[Any] = []


@contextmanager
def _keep_mac_awake():
    proc = None
    if Path("/usr/bin/caffeinate").exists():
        try:
            proc = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            proc = None
    try:
        yield
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                pass


def _acquire_process_ble_lock() -> bool:
    global _proc_lock_fh
    if _proc_lock_fh is not None:
        return True
    lock_p = get_notepin_dir() / ".notepin.lock"
    fh = lock_p.open("a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        _proc_lock_fh = fh
        return True
    except BlockingIOError:
        fh.close()
        return False


def _release_process_ble_lock() -> None:
    global _proc_lock_fh
    if _proc_lock_fh is not None:
        try:
            fcntl.flock(_proc_lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            _proc_lock_fh.close()
        except Exception:
            pass
        _proc_lock_fh = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop, _loop_thread
    if _loop is not None and _loop.is_running():
        return _loop
    _loop = asyncio.new_event_loop()

    def _run():
        asyncio.set_event_loop(_loop)
        _loop.run_forever()

    _loop_thread = threading.Thread(target=_run, name="notepin-ble-loop", daemon=True)
    _loop_thread.start()
    return _loop


def _run_async(coro, timeout: float = 120.0, lock_timeout: Optional[float] = None):
    def wait():
        task = asyncio.run_coroutine_threadsafe(coro, _get_loop())
        try:
            return task.result(timeout=timeout)
        except TimeoutError:
            task.cancel()
            raise

    if lock_timeout is not None:
        if not _ble_lock.acquire(timeout=lock_timeout):
            coro.close()
            raise TimeoutError("蓝牙通道正忙（正在同步或握手）")
        try:
            return wait()
        finally:
            _ble_lock.release()
    with _ble_lock:
        return wait()


def _reset_state() -> None:
    for k in (
        "connected",
        "handshaking",
    ):
        _device_state[k] = False
    for k in (
        "port_version",
        "client",
        "session_keys",
        "key_path",
        "cipher",
        "battery",
        "rssi",
        "firmware_version",
        "scene_name",
        "find_my_enabled",
        "storage_total_bytes",
        "storage_used_bytes",
        "storage_remaining_hours",
        "expected_cmd_id",
        "cmd_evt",
        "cmd_resp",
        "file_data",
        "file_done",
        "file_meta",
    ):
        _device_state[k] = None
    _device_state["charging"] = False
    _device_state["is_recording"] = False
    _device_state["seq"] = 0
    _device_state["file_list_packets"] = []


def _on_disconnect(client) -> None:
    if client is not _device_state.get("client"):
        return
    logging.warning("[NotePin BLE] 设备蓝牙连接已断开")
    _reset_state()
    _release_process_ble_lock()


def _cancel_link(cl) -> bool:
    backend = getattr(cl, "_backend", None)
    peripheral = getattr(backend, "_peripheral", None)
    manager = getattr(backend, "_central_manager_delegate", None)
    central = getattr(manager, "central_manager", None)
    if peripheral is None or central is None:
        return False
    try:
        central.cancelPeripheralConnection_(peripheral)
        return True
    except Exception:
        return False


def _orphan(cl) -> None:
    if cl is not None and cl not in _orphaned_clients:
        _orphaned_clients.append(cl)
        del _orphaned_clients[:-8]


def _release_orphaned_links() -> int:
    sent = sum(1 for cl in list(_orphaned_clients) if _cancel_link(cl))
    _orphaned_clients.clear()
    return sent


async def _disconnect_quietly(cl, timeout: float = 5.0) -> None:
    try:
        await asyncio.wait_for(cl.stop_notify(N), timeout=timeout)
    except Exception:
        pass
    try:
        await asyncio.wait_for(cl.disconnect(), timeout=timeout)
    except Exception:
        pass
    _cancel_link(cl)
    _orphan(cl)


def _remember_ble_device(device) -> None:
    _recent_ble_devices[device.address] = (device, time.monotonic())


def _fresh_ble_device(address: Optional[str], max_age: float = RECENT_DEVICE_MAX_AGE_S):
    seen = _recent_ble_devices.get(address or "") if address else None
    if seen and (time.monotonic() - seen[1]) <= max_age:
        return seen[0]
    return None


async def _system_connected_notepins() -> List[Any]:
    if sys.platform != "darwin":
        return []
    try:
        from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate
        from bleak.backends.device import BLEDevice
        from CoreBluetooth import CBUUID

        manager = CentralManagerDelegate()
        await asyncio.wait_for(manager.wait_until_ready(), timeout=5)
        peripherals = manager.central_manager.retrieveConnectedPeripheralsWithServices_(
            [CBUUID.UUIDWithString_(BLE_SERVICE_UUID)]
        )
        return [
            BLEDevice(p.identifier().UUIDString(), p.name() or "Plaud NotePin S", (p, manager))
            for p in (peripherals or [])
        ]
    except Exception:
        return []


async def _scan_devices_async(scan_duration: float = 5.0) -> List[Dict[str, Any]]:
    from bleak import BleakScanner

    found: List[Dict[str, Any]] = []
    by_address: Dict[str, Dict[str, Any]] = {}

    def callback(device, adv):
        name = device.name or adv.local_name or ""
        is_plaud = any(p in name.upper() for p in ("PLAUD", "IZYREC", "NOTEPIN"))
        mfr_info = parse_manufacturer_data(adv.manufacturer_data) if adv.manufacturer_data else None
        if is_plaud or mfr_info or (0x5D in (adv.manufacturer_data or {})):
            _remember_ble_device(device)
            info = by_address.get(device.address)
            if info is None:
                info = dict(mfr_info or {})
                info["name"] = name or "Plaud NotePin S"
                info["address"] = device.address
                info["rssi"] = adv.rssi
                by_address[device.address] = info
                found.append(info)
                return
            if mfr_info and not info.get("serial_number"):
                for k, v in mfr_info.items():
                    info.setdefault(k, v)
                info["serial_number"] = mfr_info.get("serial_number")
            if name and info.get("name") == "Plaud NotePin S":
                info["name"] = name
            if adv.rssi is not None:
                info["rssi"] = adv.rssi

    scanner = BleakScanner(detection_callback=callback)
    await asyncio.wait_for(scanner.start(), timeout=18)
    try:
        await asyncio.sleep(scan_duration)
    finally:
        await scanner.stop()

    if not found and not _device_state["connected"]:
        sys_devs = await _system_connected_notepins()
        if sys_devs:
            _release_orphaned_links()
            for dev in sys_devs:
                _remember_ble_device(dev)
                found.append({"name": dev.name, "address": dev.address, "connected_to_mac": True, "rssi": -55})

    found.sort(key=lambda d: d.get("rssi") or -100, reverse=True)
    return found


async def _find_target_device_async() -> Dict[str, Any]:
    known_sns = set(list_paired_serials())
    for attempt in range(2):
        devices = await _scan_devices_async(4.0 if known_sns else 5.0)
        if devices:
            if known_sns:
                for d in devices:
                    sn = d.get("serial_number") or ""
                    if sn and sn in known_sns:
                        return {"found": True, **d, "serial_number": sn}
                for d in devices:
                    sn = d.get("serial_number") or paired_serial_for_address(d["address"])
                    if sn and sn in known_sns:
                        return {"found": True, **d, "serial_number": sn}
                others = sorted({d["serial_number"][-4:] for d in devices if d.get("serial_number")})
                unlabelled = [d for d in devices if not d.get("serial_number")]
                if unlabelled and len(known_sns) == 1 and len(unlabelled) == 1 and not others:
                    return {"found": True, **unlabelled[0], "serial_number": next(iter(known_sns))}
                if others and not unlabelled:
                    return {"found": False, "reason": "other_notepin", "others": others}
            else:
                return {"found": True, **devices[0]}
        if attempt == 0:
            await asyncio.sleep(1.0)
    return {"found": False}


def _session_ok(psid: int, want: Optional[int], file_meta: Dict[str, Any], first_data: bool) -> bool:
    if want is not None and psid == want:
        if first_data and "sid_filter" not in file_meta:
            file_meta["sid_filter"] = True
        return True
    if want is None:
        return False
    state = file_meta.get("sid_filter")
    if state is None and first_data:
        file_meta["sid_filter"] = False
        return True
    return state is False


def _offsets_checked(off: int, have: int, file_meta: Dict[str, Any]) -> bool:
    state = file_meta.get("offset_check")
    if state is not None:
        return bool(state)
    samples = file_meta.setdefault("offset_samples", [])
    samples.append((off, have))
    if off != have:
        file_meta["offset_check"] = False
    elif len(samples) >= 2:
        file_meta["offset_check"] = True
    return False


def _on_file_data(dd: bytes, file_data: bytearray, file_done: asyncio.Event, file_meta: Dict[str, Any]) -> None:
    psid, off = struct.unpack_from("<II", dd, 1)
    want = file_meta.get("sid")
    if not _session_ok(psid, want, file_meta, first_data=(off != _END_OFFSET)):
        file_meta["stray"] = file_meta.get("stray", 0) + 1
        return
    if off == _END_OFFSET:
        file_meta["end"] = True
        file_meta["end_error"] = dd[9]
        file_meta["end_packet_size"] = len(dd)
        file_meta["end_sid"] = psid
        file_done.set()
        return
    if file_meta.get("gap"):
        return
    payload = dd[10 : 10 + dd[9]]
    have = len(file_data)
    if not _offsets_checked(off, have, file_meta) or off == have:
        file_data.extend(payload)
    elif off < have:
        file_meta["duplicates"] = file_meta.get("duplicates", 0) + 1
        file_data.extend(payload[have - off :])
    else:
        file_meta["gap"] = (off, have)
        file_done.set()


# 未经请求的通知只用于唤醒接收器。录音状态和文件是否完整仍由设备回读确认。
_record_listener = None


def set_record_listener(callback):
    global _record_listener
    _record_listener = callback


def _make_notify_handler(cipher, nonce: bytes, aad: bytes, cmd_evt: asyncio.Event, cmd_resp: list, file_data: bytearray, file_done: asyncio.Event, file_meta: Dict[str, Any]):
    def handler(_sender, data):
        try:
            dd = cipher.decrypt(nonce, bytes(data), aad)[4:]
        except Exception:
            return
        if not dd:
            return
        if dd[0] == 2 and len(dd) >= 10:
            _on_file_data(dd, file_data, file_done, file_meta)
        elif dd[0] == 1:
            cid = struct.unpack_from("<H", dd, 1)[0] if len(dd) >= 3 else 0
            if cid == 29:
                tail_sid = struct.unpack_from("<I", dd, 3)[0] if len(dd) >= 7 else None
                if _session_ok(tail_sid or 0, file_meta.get("sid"), file_meta, first_data=False):
                    file_meta["tail"] = True
                    file_meta["tail_sid"] = tail_sid
                    if len(dd) >= 9:
                        file_meta["tail_crc"] = struct.unpack_from("<H", dd, 7)[0]
                    file_done.set()
            elif cid == 28 and len(dd) >= 8:
                file_meta["start_status"] = dd[7]
                file_meta["start_sid"] = struct.unpack_from("<I", dd, 3)[0]
            if cid == 26:
                _device_state.setdefault("file_list_packets", []).append(bytes(dd))
            expected = _device_state.get("expected_cmd_id")
            # NotePin S 固件 1.2.7 的实体按键事件分别为 20（开始）和 23（停止）。
            listener = _record_listener
            if listener and _device_state.get("connected") and cid in (20, 23) and cid != expected:
                listener(cid)
            if cid == expected:
                cmd_resp[0] = dd
                cmd_evt.set()

    return handler


async def _send_cmd_async(pt: bytes, timeout: float = 5.0) -> Optional[bytes]:
    cl = _device_state.get("client")
    if not cl or not (_device_state["connected"] or _device_state.get("handshaking")):
        return None
    cipher = _device_state.get("cipher")
    skeys = _device_state.get("session_keys")
    cmd_evt = _device_state.get("cmd_evt")
    cmd_resp = _device_state.get("cmd_resp")
    if not cipher or not skeys or cmd_evt is None or cmd_resp is None:
        return None
    _key, nonce, aad = skeys
    _device_state["seq"] += 1
    _device_state["expected_cmd_id"] = struct.unpack_from("<H", pt, 1)[0] if len(pt) >= 3 else None
    ct = cipher.encrypt(nonce, struct.pack("<I", _device_state["seq"]) + pt, aad)
    cmd_evt.clear()
    cmd_resp[0] = None
    try:
        await cl.write_gatt_char(W, ct, response=False)
    except Exception:
        _reset_state()
        return None
    try:
        await asyncio.wait_for(cmd_evt.wait(), timeout=timeout)
    except TimeoutError:
        pass
    finally:
        _device_state["expected_cmd_id"] = None
    return cmd_resp[0]


async def _verify_connection_async() -> bool:
    if not _device_state.get("connected"):
        return False
    try:
        r = await _send_cmd_async(bytes([1, 3, 0]), timeout=3.5)
        if r and len(r) >= 4:
            return True
    except Exception:
        pass
    old = _device_state.get("client")
    _reset_state()
    if old is not None:
        await _disconnect_quietly(old)
    return False


async def _active_recording_async() -> int:
    reply = await _send_cmd_async(bytes([1, 3, 0]), timeout=3.0)
    if not reply or len(reply) < 15:
        raise ConnectionError("没有读取到胶囊录音状态")
    sid = struct.unpack_from("<I", reply, 11)[0]
    _device_state["is_recording"] = sid != 0
    return sid


def active_recording() -> int:
    return _run_async(_active_recording_async(), timeout=8.0, lock_timeout=0.5)


async def _query_device_info_async() -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    if not _device_state.get("connected"):
        return info

    # cmd 2: firmware
    try:
        r2 = await _send_cmd_async(bytes([1, 2, 0]), timeout=3.0)
        if r2 and len(r2) >= 63:
            fw = f"{r2[62]}.{r2[61]}.{r2[60]}"
            info["firmware_version"] = fw
            _device_state["firmware_version"] = fw
    except Exception:
        pass

    # cmd 3: state & Find My
    try:
        r3 = await _send_cmd_async(bytes([1, 3, 0]), timeout=3.0)
        if r3 and len(r3) >= 8:
            sid_active = struct.unpack_from("<I", r3, 11)[0] if len(r3) >= 15 else 0
            info["active_session_id"] = sid_active
            info["is_recording"] = sid_active != 0
            _device_state["is_recording"] = info["is_recording"]
            if len(r3) >= 11:
                scene = r3[10]
                scene_names = {0: "待机", 1: "录音中", 2: "会议模式", 3: "通话模式", 4: "讲座模式"}
                info["scene_name"] = scene_names.get(scene, f"模式 {scene}")
                _device_state["scene_name"] = info["scene_name"]
            if len(r3) >= 16:
                fmy = r3[15] > 0
                info["find_my_enabled"] = fmy
                _device_state["find_my_enabled"] = fmy
    except Exception:
        pass

    # cmd 6: storage
    try:
        r6 = await _send_cmd_async(bytes([1, 6, 0]), timeout=3.0)
        if r6 and len(r6) >= 19:
            free_b = struct.unpack_from("<Q", r6, 3)[0]
            tot_b = struct.unpack_from("<Q", r6, 11)[0]
            used_b = max(0, tot_b - free_b)
            rem_h = round(free_b / 4000 / 3600, 1)
            info["storage_total_bytes"] = tot_b
            info["storage_used_bytes"] = used_b
            info["storage_used_pct"] = round(used_b / tot_b * 100, 1) if tot_b > 0 else 0.0
            info["storage_remaining_hours"] = rem_h
            _device_state["storage_total_bytes"] = tot_b
            _device_state["storage_used_bytes"] = used_b
            _device_state["storage_remaining_hours"] = rem_h
    except Exception:
        pass

    # cmd 9: battery
    try:
        r9 = await _send_cmd_async(bytes([1, 9, 0]), timeout=3.0)
        if r9 and len(r9) >= 5:
            chg = bool(r9[3])
            lvl = int(r9[4])
            info["battery"] = lvl
            info["charging"] = chg
            _device_state["battery"] = lvl
            _device_state["charging"] = chg
    except Exception:
        pass

    return info


async def _list_files_async() -> List[Dict[str, Any]]:
    lst = FileListAssembler(_device_state.get("port_version"))
    _device_state["file_list_packets"] = []
    r = await _send_cmd_async(bytes([1, 26, 0]), timeout=10.0)
    consumed = 0

    def _consume():
        nonlocal consumed
        packets = list(_device_state.get("file_list_packets") or [])
        for pkt in packets[consumed:]:
            lst.add(pkt)
        consumed = len(packets)

    _consume()
    if r is not None and not lst.complete:
        for _ in range(30):
            await asyncio.sleep(0.1)
            _consume()
            if lst.complete:
                break
    if not lst.complete:
        raise ConnectionError("胶囊录音列表没有接收完整")
    return lst.records


async def _connect_async(address: Optional[str] = None, serial_override: Optional[str] = None) -> Dict[str, Any]:
    # Concurrent connect guard: reuse live verified BLE link instead of disconnecting it!
    if _device_state.get("connected") and _device_state.get("client"):
        if await _verify_connection_async():
            info = await _query_device_info_async()
            return {"ok": True, "connected": True, "reused": True, **get_driver_status(), **info}

    if not _acquire_process_ble_lock():
        return {
            "ok": False,
            "connected": False,
            "code": "busy_other_process",
            "error": "另一进程正在占用 NotePin S 蓝牙通道（如后台同步或旧版 Open Pin 未退出）。请先关闭 Open Pin.app 后再连接。",
        }

    # Auto-migrate from local Open Pin Keychain/bundle on first run if needed
    if not has_required_pem_keys() or not list_paired_serials():
        migrate_from_openpin()

    if not has_required_pem_keys():
        _release_process_ble_lock()
        return {
            "ok": False,
            "connected": False,
            "code": "missing_pem_keys",
            "error": "未找到本地硬件解密公钥/私钥 (.pem)，请先从本机 Open Pin 执行配对迁移。",
        }

    if _device_state.get("client"):
        await _disconnect_quietly(_device_state["client"])
        _reset_state()

    if serial_override:
        _device_state["serial_number"] = serial_override.strip().upper()

    if not address:
        scan_res = await _find_target_device_async()
        if not scan_res.get("found"):
            _release_process_ble_lock()
            if scan_res.get("reason") == "other_notepin":
                return {
                    "ok": False,
                    "connected": False,
                    "code": "other_notepin",
                    "error": f"附近仅扫描到未在本机配对的 NotePin（尾号 {', '.join(scan_res.get('others') or [])}）。",
                }
            return {
                "ok": False,
                "connected": False,
                "code": "not_found",
                "error": "未在附近发现 NotePin S。请确认胶囊电量充足并靠近 Mac，且已退出 Open Pin.app 与手机端 Plaud App。",
            }
        address = scan_res["address"]
        _device_state["device_name"] = scan_res.get("name") or "Plaud NotePin S"
        _device_state["rssi"] = scan_res.get("rssi")
        if scan_res.get("serial_number"):
            _device_state["serial_number"] = scan_res["serial_number"]

    _device_state["device_address"] = address
    if not _device_state.get("serial_number"):
        sn_guess = paired_serial_for_address(address)
        if not sn_guess:
            paired_all = list_paired_serials()
            if len(paired_all) == 1:
                sn_guess = paired_all[0]
        if sn_guess:
            _device_state["serial_number"] = sn_guess

    sn = _device_state.get("serial_number") or ""
    cred = load_device_credentials(sn) if sn else None
    if not cred:
        _release_process_ble_lock()
        tail_msg = f"（尾号 {serial_tail(sn)}）" if sn else ""
        return {
            "ok": False,
            "connected": False,
            "code": "missing_credentials",
            "error": f"本机尚未导入这枚 NotePin S{tail_msg} 的配对凭据。请点击「从 Open Pin 迁移配对」或导入离线配对文件。",
        }

    from bleak import BleakClient

    def _has_services(client) -> bool:
        try:
            return bool(client.services)
        except Exception:
            return False

    cl = None
    for attempt in range(3):
        try:
            target = _fresh_ble_device(address) or address
            cl = BleakClient(target, timeout=25.0, disconnected_callback=_on_disconnect)
            await cl.connect()
            await asyncio.sleep(0.8)
            if _has_services(cl):
                break
            await _disconnect_quietly(cl)
            cl = None
            await asyncio.sleep(1.5 + attempt)
        except Exception as exc:
            if cl:
                await _disconnect_quietly(cl)
                cl = None
            if attempt == 2:
                _release_process_ble_lock()
                return {
                    "ok": False,
                    "connected": False,
                    "code": "ble_connect_failed",
                    "error": f"蓝牙连接失败：{exc}（请确认 Open Pin.app 或手机蓝牙未同时占用该胶囊）",
                }
            await asyncio.sleep(1.5 + attempt)

    if not cl or not _has_services(cl):
        if cl:
            await _disconnect_quietly(cl)
        _release_process_ble_lock()
        return {
            "ok": False,
            "connected": False,
            "code": "service_discovery_failed",
            "error": "蓝牙服务发现失败，请将 NotePin S 靠近 Mac 后重试。",
        }

    _device_state["client"] = cl

    # Phase 1: SN_SIG + RSA session key exchange (65040 / 65041 / 65042)
    try:
        ack = asyncio.Event()
        rsa_chunks: Dict[int, bytes] = {}
        done = asyncio.Event()

        def pre_handler(_s, d):
            raw = bytes(d)
            cid = struct.unpack_from("<H", raw, 0)[0] if len(raw) >= 2 else 0
            if cid == 65041:
                ack.set()
            elif cid == 65042 and len(raw) >= 4:
                idx = raw[3]
                if idx not in rsa_chunks:
                    rsa_chunks[idx] = raw[4:]
                if len(rsa_chunks) >= raw[2]:
                    done.set()

        await cl.start_notify(N, pre_handler)
        sig = base64.b64decode(cred["sn_signature"])
        tc = (len(sig) + 99) // 100
        for _ in range(SN_SIG_SEND_REPEATS):
            for i in range(tc):
                await cl.write_gatt_char(
                    W,
                    struct.pack("<H", 65040) + bytes([tc, i]) + sig[i * 100 : (i + 1) * 100],
                    response=False,
                )
                await asyncio.sleep(0.02)

        for _ in range(int(SN_SIG_REPLY_WAIT_S * 10)):
            await asyncio.sleep(0.1)
            if ack.is_set() or done.is_set():
                break

        cached_key = done.is_set() and not ack.is_set()
        if ack.is_set() and not done.is_set():
            pem = get_public_key_full_pem().encode("utf-8")
            pc = (len(pem) + 99) // 100
            for i in range(pc):
                await cl.write_gatt_char(
                    W,
                    struct.pack("<H", 65042) + bytes([pc, i]) + pem[i * 100 : (i + 1) * 100],
                    response=True,
                )
                await asyncio.sleep(0.02)
            await asyncio.wait_for(done.wait(), timeout=15.0)
        elif not done.is_set():
            await _disconnect_quietly(cl)
            _reset_state()
            _release_process_ble_lock()
            return {
                "ok": False,
                "connected": False,
                "code": "no_reply",
                "error": "NotePin S 未响应握手请求，请确认其他 App 未占用连接并靠近 Mac 重试。",
            }

        blob = b"".join(rsa_chunks[i] for i in sorted(rsa_chunks))
        opened = open_session_blob(blob)
        if not opened:
            await _disconnect_quietly(cl)
            _reset_state()
            _release_process_ble_lock()
            if cached_key:
                return {
                    "ok": False,
                    "connected": False,
                    "code": "other_app_key",
                    "error": "胶囊仍保留其他客户端的配对信息。请在「更多 → NotePin S」查看配对说明。重新绑定前需先备份所有录音。",
                }
            return {
                "ok": False,
                "connected": False,
                "code": "session_decrypt_failed",
                "error": "无法解密 NotePin S 会话握手包，请重试。",
            }

        key, nonce, aad, key_path = opened
        _device_state["key_path"] = key_path
        try:
            await cl.stop_notify(N)
        except Exception:
            pass
    except Exception as exc:
        await _disconnect_quietly(cl)
        _reset_state()
        _release_process_ble_lock()
        return {
            "ok": False,
            "connected": False,
            "code": "handshake_exception",
            "error": f"蓝牙安全握手中断：{exc}",
        }

    # Phase 2: ChaCha20-Poly1305 encrypted channel + cmd 1 BIND_TOKEN + cmd 4 time sync
    cipher = ChaCha20Poly1305(key)
    _device_state["session_keys"] = (key, nonce, aad)
    _device_state["cipher"] = cipher
    _device_state["seq"] = 0

    cmd_evt = asyncio.Event()
    cmd_resp = [None]
    file_data = bytearray()
    file_done = asyncio.Event()
    file_meta: Dict[str, Any] = {}

    await cl.start_notify(
        N, _make_notify_handler(cipher, nonce, aad, cmd_evt, cmd_resp, file_data, file_done, file_meta)
    )
    _device_state["cmd_evt"] = cmd_evt
    _device_state["cmd_resp"] = cmd_resp
    _device_state["file_data"] = file_data
    _device_state["file_done"] = file_done
    _device_state["file_meta"] = file_meta
    _device_state["handshaking"] = True

    token32 = cred["bind_token"][:32].encode("ascii").ljust(32, b"\x00")
    verdict, hs_info = await bind_handshake(
        lambda pt: _send_cmd_async(pt, timeout=HANDSHAKE_REPLY_TIMEOUT_S),
        token32,
    )
    statuses = [h["status"] for h in (hs_info.get("hs") or []) if h is not None]
    if hs_info.get("accepted_token") and sn:
        try:
            acc_tok = hs_info["accepted_token"].rstrip(b"\x00").decode("ascii")
            save_device_credentials(sn, cred["sn_signature"], acc_tok, name=cred.get("name", "Plaud NotePin S"), last_address=address)
        except Exception:
            pass

    if verdict == HANDSHAKE_REJECTED and FAIL_ON_HANDSHAKE_REJECTED:
        await _disconnect_quietly(cl)
        _reset_state()
        _release_process_ble_lock()
        return {
            "ok": False,
            "connected": False,
            "code": "handshake_rejected",
            "error": handshake_rejected_error(statuses),
        }

    _device_state["port_version"] = hs_info.get("port_version")
    _device_state["handshaking"] = False
    _device_state["connected"] = True
    _device_state["last_error"] = None
    _device_state["last_connected_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    remember_connected_device(
        serial=sn,
        address=address,
        name=_device_state.get("device_name") or cred.get("name"),
        port_version=hs_info.get("port_version"),
    )
    info = await _query_device_info_async()
    return {"ok": True, "connected": True, **get_driver_status(), **info}


def finalize_verified_recording(
    sid: int,
    raw_encrypted: bytes,
    app_rsa_keys: List[Any],
    transfer_mode: str,
    serial_tail_str: str,
    keep_encrypted: bool = False,
    expected_duration: Optional[float] = None,
) -> Dict[str, Any]:
    """Decrypt in staging/, verify full-stream FFmpeg decode, and atomically commit to recordings/."""
    staging_dir = get_staging_dir()
    rec_dir = get_recordings_dir()
    quar_dir = get_quarantine_dir()

    enc_path = staging_dir / f"{sid}_encrypted.bin"
    tmp_ogg = staging_dir / f"{sid}.ogg.tmp"
    partial_path = staging_dir / f"{sid}_partial.bin"

    try:
        enc_path.write_bytes(raw_encrypted)
        os.chmod(enc_path, 0o600)
    except OSError as exc:
        return {"session_id": sid, "status": "write_failed", "error": str(exc)}

    partial_path.unlink(missing_ok=True)
    try:
        opus_frames = decrypt_ble_file(raw_encrypted, app_rsa_keys)
    except BleDecryptError as exc:
        q_enc = quar_dir / f"{sid}_decrypt_failed.bin"
        shutil.move(str(enc_path), str(q_enc))
        return {
            "session_id": sid,
            "status": "decrypt_failed",
            "error": str(exc),
            "quarantined_path": str(q_enc),
        }

    try:
        tmp_ogg.write_bytes(wrap_opus_ogg(opus_frames))
    except OSError as exc:
        return {"session_id": sid, "status": "write_failed", "error": str(exc)}

    dec_ok, verified_dur, dec_err = verify_decoded_ogg(tmp_ogg)
    if expected_duration is not None and abs(verified_dur - expected_duration) > 0.025:
        dec_ok, dec_err = False, "录音时长与音频帧数不一致"
    if not dec_ok:
        q_ogg = quar_dir / f"{sid}_corrupt.ogg"
        q_enc = quar_dir / f"{sid}_corrupt_encrypted.bin"
        shutil.move(str(tmp_ogg), str(q_ogg))
        if enc_path.exists():
            shutil.move(str(enc_path), str(q_enc))
        return {
            "session_id": sid,
            "status": "quarantined_corrupt",
            "error": dec_err,
            "quarantined_path": str(q_ogg),
        }

    final_ogg = rec_dir / f"{sid}.ogg"
    if final_ogg.exists():
        # 校验标记缺失或损坏时保留旧录音，重新获取的版本通过解码检查后才写入。
        suffix = time.time_ns()
        for old in (final_ogg, rec_dir / f"{sid}.metadata.json", rec_dir / f"{sid}.complete.json"):
            if old.exists():
                if old.is_symlink():
                    raise OSError("请检查本地录音路径")
                shutil.copy2(old, quar_dir / f"{suffix}_{old.name}")
        (rec_dir / f"{sid}.complete.json").unlink(missing_ok=True)
    os.replace(tmp_ogg, final_ogg)

    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    meta_payload = {
        "session_id": str(sid),
        "driver": "builtin_notepin",
        "transfer_mode": transfer_mode,
        "device_serial_tail": serial_tail_str,
        "verified_duration_sec": verified_dur,
        "encrypted_bytes": len(raw_encrypted),
        "saved_at": now_iso,
    }
    complete_payload = {
        "session_id": str(sid),
        "verified": True,
        "duration_sec": verified_dur,
        "bytes": final_ogg.stat().st_size,
        "completed_at": now_iso,
    }
    _atomic_write_json_0600(rec_dir / f"{sid}.metadata.json", meta_payload)
    _atomic_write_json_0600(rec_dir / f"{sid}.complete.json", complete_payload)

    if len(raw_encrypted) <= 500_000 and not keep_encrypted:
        enc_path.unlink(missing_ok=True)

    return {
        "session_id": sid,
        "status": "new",
        "ogg_path": str(final_ogg),
        "duration": verified_dur,
    }


def _existing_local_ogg_paths(sid: int) -> Optional[Path]:
    cand_dirs = [
        get_recordings_dir(),
        Path.home() / "Library/Application Support/Plaud V2/recordings",
    ]
    for d in cand_dirs:
        p = d / f"{sid}.ogg"
        if not p.is_file() or p.is_symlink() or p.stat().st_size <= 256:
            continue
        if d == cand_dirs[0]:
            try:
                receipt = json.loads((d / f"{sid}.complete.json").read_text())
                if (not isinstance(receipt, dict) or receipt.get("verified") is not True
                        or str(receipt.get("session_id", sid)) != str(sid)
                        or receipt.get("bytes", p.stat().st_size) != p.stat().st_size):
                    continue
            except (OSError, ValueError):
                continue
        return p
    return None


def _confirmed_end_160(sid: int, size: int, raw: bytes, meta: dict, previous: Path) -> bool:
    """部分 NotePin S 返回 160。仅在同一录音连续两次收到完全相同的完整文件时尝试解码。"""
    if not (meta.get("end_error") == 160 and meta.get("end") and meta.get("tail")
            and meta.get("start_status") == 0 and meta.get("sid_filter") and meta.get("offset_check")
            and meta.get("end_sid") == sid and meta.get("tail_sid") == sid and meta.get("start_sid") == sid
            and not meta.get("gap") and not meta.get("stray")
            and size > 512 and (size - 512) % 80 == 0 and len(raw) == size):
        return False
    if not previous.is_file() or previous.is_symlink() or previous.stat().st_size != size:
        return False
    with previous.open("rb") as f:
        for start in range(0, size, 65536):
            if f.read(65536) != raw[start:start+65536]:
                return False
    return True


async def _sync_ble_files_async(auto_delete_from_device: bool = False, stable_files: Optional[Dict[int, int]] = None) -> Dict[str, Any]:
    global _sync_abort
    if not _device_state.get("connected"):
        conn_res = await _connect_async()
        if not conn_res.get("connected"):
            return conn_res

    first = [_device_state["key_path"]] if _device_state.get("key_path") else []
    key_paths = [p for p in dict.fromkeys([*first, *get_known_private_key_paths(get_keys_dir())]) if p and Path(p).exists()]
    if not key_paths:
        return {"ok": False, "error": "缺少 RSA 私钥文件，无法解密硬件录音"}
    app_rsa_keys = [load_pem_private_key(Path(p).read_bytes(), password=None) for p in key_paths]

    _sync_progress.update(
        {
            "active": True,
            "mode": "ble",
            "message": "正在读取 NotePin S 硬件内的录音清单…",
            "percent": 2,
            "file_index": 0,
            "file_count": 0,
            "bytes_done": 0,
            "bytes_total": 0,
        }
    )

    files = await _list_files_async()
    if not files:
        return {"ok": True, "files": [], "downloaded_count": 0, "message": "胶囊硬件内当前没有录音文件"}

    deleted_ids = {str(x) for x in (load_device_state().get("deleted_ids") or [])}
    results: List[Dict[str, Any]] = []
    to_download: List[Dict[str, Any]] = []

    for f in files:
        sid = int(f["session_id"])
        if str(sid) in deleted_ids:
            continue
        if stable_files is not None and stable_files.get(sid) != int(f["size"]):
            continue
        existing = _existing_local_ogg_paths(sid)
        if existing is not None:
            results.append(
                {
                    "session_id": sid,
                    "status": "exists",
                    "ogg_path": str(existing),
                    "duration": f["duration_est"],
                }
            )
            continue
        to_download.append(f)

    count = len(to_download)
    total_bytes = sum(max(0, int(x["size"])) for x in to_download)
    done_bytes = 0
    sn_tail = serial_tail(_device_state.get("serial_number"))

    if count == 0:
        _sync_progress.update({"message": "所有硬件录音均已同步到本机", "percent": 100})
        return {"ok": True, "files": results, "downloaded_count": 0, "already_present_count": len(results)}

    def _report(idx: int, cur_recv: int) -> None:
        bd = min(done_bytes + cur_recv, total_bytes)
        pct = round((bd / total_bytes) * 100) if total_bytes > 0 else round((idx / count) * 100)
        _sync_progress.update(
            {
                "active": True,
                "mode": "ble",
                "message": f"正在通过蓝牙同步第 {idx}/{count} 条录音（{bd // 1024} / {max(1, total_bytes // 1024)} KB）…",
                "percent": max(3, min(99, pct)),
                "file_index": idx,
                "file_count": count,
                "bytes_done": bd,
                "bytes_total": total_bytes,
            }
        )

    verified_exact_sids: List[int] = []
    aborted = False

    for i, f in enumerate(to_download):
        if i > 0:
            done_bytes += max(0, int(to_download[i - 1]["size"]))
        if _sync_abort:
            aborted = True
            break

        sid = int(f["session_id"])
        fsize = int(f["size"])
        if stable_files is not None and await _active_recording_async():
            break
        _report(i + 1, 0)

        cl = _device_state.get("client")
        file_data: Optional[bytearray] = _device_state.get("file_data")
        file_done: Optional[asyncio.Event] = _device_state.get("file_done")
        file_meta: Optional[Dict[str, Any]] = _device_state.get("file_meta")
        cipher = _device_state.get("cipher")
        skeys = _device_state.get("session_keys")
        if not (cl and file_data is not None and file_done is not None and file_meta is not None and cipher and skeys):
            break

        file_data.clear()
        file_done.clear()
        file_meta.clear()
        file_meta["sid"] = sid

        _k, nonce, aad = skeys
        _device_state["seq"] += 1
        sync_cmd = bytes([1, 28, 0]) + struct.pack("<I", sid) + struct.pack("<I", 0) + struct.pack("<I", fsize)
        ct = cipher.encrypt(nonce, struct.pack("<I", _device_state["seq"]) + sync_cmd, aad)
        try:
            await cl.write_gatt_char(W, ct, response=False)
        except Exception:
            _reset_state()
            break

        interrupted: Optional[str] = None
        last_len = 0
        last_ts = time.time()
        req_ts = last_ts

        while not file_done.is_set():
            if _sync_abort:
                interrupted = "aborted"
                break
            try:
                await asyncio.wait_for(file_done.wait(), timeout=_RECV_POLL_S)
            except TimeoutError:
                now = time.time()
                if not _device_state.get("connected") or _device_state.get("file_data") is not file_data:
                    interrupted = "disconnected"
                    break
                st_code = file_meta.get("start_status")
                if st_code not in (None, 0) and len(file_data) == 0 and (now - req_ts) >= _REFUSED_GRACE_S:
                    interrupted = f"device_refused_status_{st_code}"
                    break
                cur_len = len(file_data)
                if cur_len > last_len:
                    last_len = cur_len
                    last_ts = now
                    _report(i + 1, min(cur_len, max(0, fsize)))
                elif (now - last_ts) > _STALL_TIMEOUT_S:
                    interrupted = "stalled_60s"
                    break

        if interrupted is None and file_meta.get("gap"):
            interrupted = f"data_gap_{file_meta['gap']}"
        if interrupted is None and file_meta.get("end") and not file_meta.get("tail"):
            for _ in range(int(_TAIL_WAIT_S / 0.1)):
                if file_meta.get("tail") or not _device_state.get("connected"):
                    break
                await asyncio.sleep(0.1)

        raw_bytes = bytes(file_data)
        meta_snap = dict(file_meta)
        file_meta["sid"] = None

        if interrupted is not None and interrupted != "disconnected" and _device_state.get("connected"):
            try:
                await _send_cmd_async(bytes([1, 30, 0]), timeout=2.0)
            except Exception:
                pass

        part_p = get_staging_dir() / f"{sid}_partial.bin"
        confirmed_160 = interrupted is None and _confirmed_end_160(sid, fsize, raw_bytes, meta_snap, part_p)
        is_clean_end = (
            interrupted is None
            and not meta_snap.get("gap")
            and (meta_snap.get("end") or meta_snap.get("tail"))
            and (confirmed_160 or not (meta_snap.get("end") and meta_snap.get("end_error")))
        )
        if stable_files is not None and len(raw_bytes) != fsize:
            is_clean_end = False
        if not is_clean_end:
            if raw_bytes and (not part_p.exists() or part_p.stat().st_size <= len(raw_bytes)):
                part_p.write_bytes(raw_bytes)
                part_p.chmod(0o600)
            results.append(
                {
                    "session_id": sid,
                    "status": "partial",
                    "received": len(raw_bytes),
                    "expected": fsize,
                    "reason": interrupted or "incomplete_transfer",
                    "flags": {k: meta_snap[k] for k in ("sid_filter","offset_check","offset_samples",
                              "end", "end_error", "tail", "start_status", "gap", "duplicates", "stray",
                              "end_sid", "tail_sid", "start_sid", "end_packet_size")
                              if k in meta_snap},
                }
            )
            if interrupted == "aborted" or not _device_state.get("connected"):
                aborted = interrupted == "aborted"
                break
            continue

        exact_size = len(raw_bytes) == fsize
        entry = finalize_verified_recording(
            sid=sid,
            raw_encrypted=raw_bytes,
            app_rsa_keys=app_rsa_keys,
            transfer_mode="ble",
            serial_tail_str=sn_tail,
            keep_encrypted=not exact_size,
            expected_duration=(fsize - 512) / 4000 if confirmed_160 else None,
        )
        if confirmed_160:
            entry["verified_repeat"] = True
        if not exact_size and entry.get("status") == "new":
            entry["size_mismatch"] = {"received": len(raw_bytes), "expected": fsize}
        results.append(entry)
        if entry.get("status") == "new" and exact_size and not confirmed_160:
            verified_exact_sids.append(sid)

    deleted_from_device: List[int] = []
    if auto_delete_from_device and verified_exact_sids:
        for sid in verified_exact_sids:
            if not _device_state.get("connected"):
                break
            r_del = await _send_cmd_async(bytes([1, 31, 0]) + struct.pack("<I", sid), timeout=5.0)
            if r_del and len(r_del) >= 8 and struct.unpack_from("<I", r_del, 3)[0] == sid and r_del[7] == 0:
                deleted_from_device.append(sid)

    new_cnt = sum(1 for r in results if r.get("status") == "new")
    return {
        "ok": True,
        "aborted": aborted,
        "downloaded_count": new_cnt,
        "files": results,
        "deleted_from_device": deleted_from_device,
    }


def refresh_battery():
    async def read():
        r = await _send_cmd_async(bytes([1, 9, 0]), timeout=3)
        if r and len(r) >= 5 and r[4] <= 100:
            _device_state.update(battery=int(r[4]), charging=bool(r[3]))
        return connection_status()

    return _run_async(read(), timeout=6, lock_timeout=0.5)


def connection_status():
    """轮询只读取内存中的连接状态，避免重复请求钥匙串。"""
    return {key: _device_state.get(key) for key in (
        "connected", "is_recording", "battery", "charging", "firmware_version", "find_my_enabled",
    )}


def get_driver_status(live_probe: bool = False) -> Dict[str, Any]:
    if live_probe and _device_state.get("connected"):
        try:
            _run_async(_query_device_info_async(), timeout=8.0, lock_timeout=0.5)
        except TimeoutError:
            pass
        except Exception:
            pass
    sn = _device_state.get("serial_number") or ""
    paired = list_paired_devices()
    return {
        "connected": bool(_device_state.get("connected")),
        "device_name": _device_state.get("device_name") or (paired[0]["name"] if paired else "Plaud NotePin S"),
        "serial_tail": serial_tail(sn) if sn else (paired[0]["serial_tail"] if paired else ""),
        "battery": _device_state.get("battery"),
        "charging": bool(_device_state.get("charging")),
        "rssi": _device_state.get("rssi"),
        "firmware_version": _device_state.get("firmware_version"),
        "is_recording": bool(_device_state.get("is_recording")),
        "scene_name": _device_state.get("scene_name"),
        "find_my_enabled": _device_state.get("find_my_enabled"),
        "storage_total_bytes": _device_state.get("storage_total_bytes"),
        "storage_used_bytes": _device_state.get("storage_used_bytes"),
        "storage_remaining_hours": _device_state.get("storage_remaining_hours"),
        "has_pem_keys": has_required_pem_keys(),
        "paired_devices": paired,
        "recordings_dir": str(get_recordings_dir()),
        "sync_progress": dict(_sync_progress),
        "last_connected_at": _device_state.get("last_connected_at"),
    }


def get_sync_progress() -> Dict[str, Any]:
    return dict(_sync_progress)


def scan_notepin_devices(duration: float = 5.0) -> Dict[str, Any]:
    if _device_state.get("connected"):
        return {"ok": True, "already_connected": True, "devices": [], "status": get_driver_status()}
    devs = _run_async(_scan_devices_async(duration), timeout=duration + 12.0)
    safe_devs = [
        {
            "name": d.get("name"),
            "address": d.get("address"),
            "rssi": d.get("rssi"),
            "model": d.get("model"),
            "serial_tail": serial_tail(d["serial_number"]) if d.get("serial_number") else "",
            "connected_to_mac": bool(d.get("connected_to_mac")),
        }
        for d in devs
    ]
    return {"ok": True, "devices": safe_devs}


def connect_notepin(address: Optional[str] = None, serial_override: Optional[str] = None) -> Dict[str, Any]:
    async def connect():
        try:
            return await _connect_async(address=address, serial_override=serial_override)
        finally:
            if not _device_state.get("connected"):
                _release_process_ble_lock()
    return _run_async(connect(), timeout=95.0)


def disconnect_notepin() -> Dict[str, Any]:
    async def _disc():
        cl = _device_state.get("client")
        if cl:
            await _disconnect_quietly(cl)
        _reset_state()
        _release_process_ble_lock()
        return {"ok": True, "disconnected": True}

    return _run_async(_disc(), timeout=15.0)


def list_notepin_files() -> Dict[str, Any]:
    async def _go():
        if not _device_state.get("connected"):
            c = await _connect_async()
            if not c.get("connected"):
                return c
        recs = await _list_files_async()
        deleted_ids = {str(x) for x in (load_device_state().get("deleted_ids") or [])}
        out = []
        for r in recs:
            sid = int(r["session_id"])
            out.append(
                {
                    **r,
                    "already_on_mac": _existing_local_ogg_paths(sid) is not None,
                    "excluded": str(sid) in deleted_ids,
                }
            )
        return {"ok": True, "files": out}

    return _run_async(_go(), timeout=90.0)


def set_notepin_find_my(enabled: bool) -> Dict[str, Any]:
    async def _go():
        if not _device_state.get("connected"):
            c = await _connect_async()
            if not c.get("connected"):
                return c
        await _send_cmd_async(bytes([1, 109, 0, 1 if enabled else 0]), timeout=4.0)
        r3 = await _send_cmd_async(bytes([1, 3, 0]), timeout=4.0)
        kept = (r3[15] > 0) if (r3 and len(r3) >= 16) else None
        _device_state["find_my_enabled"] = kept
        return {"ok": True, "requested": bool(enabled), "find_my_enabled": kept}

    return _run_async(_go(), timeout=60.0)


def abort_ble_sync() -> Dict[str, Any]:
    global _sync_abort
    if not _sync_lock.locked():
        return {"ok": True, "aborted": False, "message": "当前没有正在运行的蓝牙同步"}
    _sync_abort = True
    return {"ok": True, "aborted": True}


def sync_notepin_ble(auto_delete_from_device: bool = False, timeout: float = 1800.0,
                     stable_files: Optional[Dict[int, int]] = None) -> Dict[str, Any]:
    global _sync_abort
    if not _sync_lock.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "已有 NotePin S 同步任务正在运行"}
    _sync_abort = False
    coro = _sync_ble_files_async(auto_delete_from_device=auto_delete_from_device, stable_files=stable_files)
    try:
        with _keep_mac_awake():
            return _run_async(coro, timeout=timeout)
    except BaseException:
        if inspect.getcoroutinestate(coro) == inspect.CORO_CREATED:
            coro.close()
        raise
    finally:
        _sync_progress.update(
            {
                "active": False,
                "message": "",
                "percent": 0,
                "file_index": 0,
                "file_count": 0,
                "bytes_done": 0,
                "bytes_total": 0,
            }
        )
        _sync_lock.release()
