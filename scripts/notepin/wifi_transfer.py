"""NotePin S 手动快传。短暂连接胶囊热点，结束时核对网络恢复情况。"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import fcntl
import json
import ipaddress
import os
from pathlib import Path
import struct
from recording_integrity import enough_space
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .ble_proto import (
    BLE_NOTIFY_UUID as N,
    BLE_WRITE_UUID as W,
    HANDSHAKE_REJECTED,
    HANDSHAKE_REPLY_TIMEOUT_S,
    SN_SIG_REPLY_WAIT_S,
    SN_SIG_SEND_REPEATS,
    WIFI_CLOSE_REQUEST,
    WIFI_OPEN_REQUEST,
    bind_handshake,
)
from .credentials import (
    get_keys_dir,
    get_notepin_dir,
    get_staging_dir,
    list_paired_serials,
    load_device_credentials,
    load_device_state,
    serial_tail,
)
from .crypto import get_known_private_key_paths, get_public_key_full_pem, open_session_blob
from .transfer import Progress, ResumeFile, overlap_matches, publish_snapshot, resume_start
from .driver import (
    _acquire_process_ble_lock,
    _release_process_ble_lock,
    _existing_local_ogg_paths,
    _find_target_device_async,
    _fresh_ble_device,
    _keep_mac_awake,
    disconnect_notepin,
    finalize_verified_recording,
)

WS_PORT_CANDIDATES = (8081, 8082, 8083)


def _detect_wifi_interface() -> str:
    try:
        from CoreWLAN import CWWiFiClient

        iface = CWWiFiClient.sharedWiFiClient().interface()
        if iface and iface.interfaceName():
            return str(iface.interfaceName())
    except Exception:
        pass
    try:
        r = subprocess.run(["/usr/sbin/networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=5)
        port = None
        for line in (r.stdout or "").splitlines():
            s = line.strip()
            if s.startswith("Hardware Port:"):
                port = s.split(":", 1)[1].strip().lower()
            elif s.startswith("Device:") and port in ("wi-fi", "wifi", "airport"):
                dev = s.split(":", 1)[1].strip()
                if dev:
                    return dev
    except Exception:
        pass
    return "en0"


def _get_wifi_ip(iface: str) -> str:
    try:
        r = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=3)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _get_current_ssid(iface: str) -> str:
    try:
        from CoreWLAN import CWWiFiClient

        cw = CWWiFiClient.sharedWiFiClient().interface()
        if cw and cw.ssid() and cw.ssid() != "<redacted>":
            return str(cw.ssid())
    except Exception:
        pass
    try:
        r = subprocess.run(["/usr/sbin/networksetup", "-getairportnetwork", iface], capture_output=True, text=True, timeout=4)
        out = (r.stdout or "").strip()
        if out.startswith("Current Wi-Fi Network:") and "<redacted>" not in out:
            return out.split(":", 1)[1].strip()
    except Exception:
        pass
    return ""


def _build_wifi_packet(cmd_id: int, json_data: Dict[str, Any], protocol_version: int = 2) -> bytes:
    jb = json.dumps(json_data, separators=(",", ":")).encode("ascii")
    total_len = 8 + len(jb)
    hdr = bytearray(8)
    hdr[0] = total_len & 0xFF
    hdr[1] = (total_len >> 8) & 0xFF
    hdr[2] = (total_len >> 16) & 0xFF
    hdr[3] = protocol_version
    struct.pack_into("<H", hdr, 4, cmd_id)
    struct.pack_into("<H", hdr, 6, len(jb))
    return bytes(hdr) + jb


def _parse_wifi_packet(data: bytes):
    if len(data) < 8:
        return None, {}
    cid = struct.unpack_from("<H", data, 4)[0]
    jlen = struct.unpack_from("<H", data, 6)[0]
    try:
        jdata = json.loads(data[8 : 8 + jlen])
    except Exception:
        jdata = {}
    return cid, (jdata if isinstance(jdata, dict) else {})


async def _join_hotspot(iface: str, ssid: str, password: str, orig_ip: str, timeout: float = 40.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            await asyncio.to_thread(subprocess.run,
                                    ["/usr/sbin/networksetup", "-setairportnetwork", iface, ssid, password],
                                    capture_output=True, timeout=20)
        except subprocess.TimeoutExpired:
            pass
        for _ in range(7):
            ip = await asyncio.to_thread(_get_wifi_ip, iface)
            if ip.startswith("192.168.") and ip != orig_ip:
                return ip
            await asyncio.sleep(1)
    return ""


def _preferred(iface, ssid):
    try:
        r = subprocess.run(["/usr/sbin/networksetup", "-listpreferredwirelessnetworks", iface],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.startswith("Preferred networks on "):
            return any(name.lstrip("\t") == ssid for name in r.stdout.splitlines()[1:])
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def return_network(name=""):
    """Check the return route before pausing a live Bluetooth download."""
    iface = _detect_wifi_interface()
    ip, visible = _get_wifi_ip(iface), _get_current_ssid(iface)
    if visible and name and visible != name:
        raise ValueError("当前网络已变化，请重新确认")
    target = visible or name
    if ip and not target:
        raise ValueError("macOS 隐藏了网络名称，请填入当前已保存的 Wi-Fi 名称")
    if target and (len(target.encode()) > 32 or any(ord(c) < 32 for c in target)
                   or target.startswith("-") or _preferred(iface, target) is not True):
        raise ValueError("未能核实已保存的返回网络，已保留蓝牙连接")
    return iface, ip, target


def _restore_original_wifi(iface, hotspot_ssid, original_ssid, restore_record):
    record = json.loads(restore_record.read_text())
    original_ip = record.get("original_ip")
    hotspot_ip = record.get("hotspot_ip")
    def restored():
        ip = _get_wifi_ip(iface)
        if not ip or ip == hotspot_ip or ip.startswith("169.254."):
            return False
        ssid = _get_current_ssid(iface) if original_ssid else ""
        if ssid:
            return ssid == original_ssid
        # macOS 未提供无线网络名称时，仅在原地址恢复后确认。
        return bool(original_ip and ip == original_ip)

    def command(option, name):
        try:
            subprocess.run(["/usr/sbin/networksetup", option, iface, name],
                           capture_output=True, timeout=18)
        except (OSError, subprocess.SubprocessError):
            pass

    def can_rejoin():
        if not original_ssid or original_ssid == hotspot_ssid:
            return False
        current = _get_current_ssid(iface)
        if current:
            return current == hotspot_ssid
        ip = _get_wifi_ip(iface)
        # 已离开热点且取得其他地址时，保留用户或系统新选择的网络。
        return not ip or ip == hotspot_ip or ip.startswith("169.254.")

    if record.get("preferred") is False and _preferred(iface, hotspot_ssid) is True:
        command("-removepreferredwirelessnetwork", hotspot_ssid)
    if not restored() and can_rejoin():
        command("-setairportnetwork", original_ssid)
    ok = False
    for attempt in range(28):
        if restored():
            ok = True
            break
        if attempt in (7, 17) and can_rejoin():
            command("-setairportnetwork", original_ssid)
        if not original_ip and not original_ssid and _get_wifi_ip(iface) != hotspot_ip:
            ok = True
            break
        time.sleep(1)
    if ok:
        restore_record.unlink(missing_ok=True)
    return {"restored": ok}


def recover_network():
    """只在上次热点传输中断且仍在该热点时尝试恢复，避免干扰之后的网络选择。"""
    rec = get_notepin_dir() / "wifi_restore.json"
    if not rec.exists():
        return True
    saved = json.loads(rec.read_text())
    iface, hotspot = saved["interface"], saved["hotspot_ssid"]
    current, ip = _get_current_ssid(iface), _get_wifi_ip(iface)
    if (current and current != hotspot) or (ip and ip != saved.get("hotspot_ip") and
                                            (ip == saved.get("original_ip") or saved.get("hotspot_ip"))):
        rec.unlink(missing_ok=True)
        return True
    if current == hotspot or (ip and ip == saved.get("hotspot_ip")):
        return _restore_original_wifi(iface, hotspot, saved.get("original_ssid", ""), rec)["restored"]
    return False


def _checkpoint(path, payload):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(payload, stream)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def _valid_peer(local, remote, current, original):
    if not current or not current.startswith("192.168.") or current == original or local != current:
        return False
    try:
        ip = ipaddress.IPv4Address(current)
        return (ip.is_private and not ip.is_loopback and not ip.is_link_local and
                ipaddress.IPv4Address(remote) in ipaddress.IPv4Network(current + "/24", strict=False))
    except ValueError:
        return False


def _verified_payload(sid, size, raw, keys, tail, serial=None):
    if not sid or size <= 0 or len(raw) != size:
        return {"session_id": sid, "status": "partial", "expected": size, "received": len(raw)}
    return finalize_verified_recording(
        sid=sid, raw_encrypted=raw, app_rsa_keys=keys,
        transfer_mode="wifi_manual",
        serial_tail_str=tail, keep_encrypted=False, serial=serial,
        expected_duration=(size - 512) / 4000)


async def _connect_scanned(paired, emit):
    """macOS 上直接使用本轮扫描返回的外设。仅在连接失败时重新发现同一设备。"""
    from bleak import BleakClient

    selected = None
    for attempt in range(2):
        if attempt:
            emit("蓝牙连接未建立，正在重新查找胶囊", 6)
            await asyncio.sleep(1)
        scan = await _find_target_device_async()
        if not scan.get("found"):
            continue
        sn = scan.get("serial_number") or (paired[0] if len(paired) == 1 else None)
        if sn not in paired or (selected and sn != selected):
            continue
        selected = sn
        target = _fresh_ble_device(scan["address"])
        if target is None:
            continue
        emit("正在连接已找到的胶囊", 7)
        client = BleakClient(target, timeout=15.0)
        try:
            await asyncio.wait_for(client.connect(), timeout=20)
            await asyncio.sleep(0.6)
            if client.is_connected and client.services:
                return client, sn
        except Exception:
            pass
        try:
            await asyncio.wait_for(client.disconnect(), 5)
        except Exception:
            pass
    return None, selected


async def _run_wifi_transfer_async(on_progress=None, return_ssid="", on_bytes=None):
    import websockets.asyncio.server

    def _emit(msg: str, pct: int) -> None:
        if on_progress:
            on_progress(msg, pct)

    notepin_dir = get_notepin_dir()
    wifi_lock_path = notepin_dir / "wifi_sync.lock"
    restore_record = notepin_dir / "wifi_restore.json"

    lock_fh = wifi_lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return {"ok": False, "busy": True, "error": "已有另一项 Wi-Fi 快传任务正在执行"}

    cl = None
    owns_ble = False
    latest = {}

    def publish(payload):
        latest.update(payload)
        publish_snapshot(get_staging_dir(), payload)
        if on_bytes:
            on_bytes(payload)
        _emit(payload["message"], payload["percent"])

    try:
        try:
            iface, orig_ip, orig_ssid = return_network(return_ssid)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not recover_network():
            return {"ok": False, "error": "请检查 Mac 无线网络，暂缓热点快传"}
        # Release any existing BLE link first so we establish one fresh BLE+Wi-Fi crypto session
        try:
            disconnect_notepin()
        except Exception:
            return {"ok": False, "error": "蓝牙连接未释放，请稍后重试"}
        owns_ble = _acquire_process_ble_lock()
        if not owns_ble:
            return {"ok": False, "error": "另一个进程正在使用胶囊"}

        paired_sns = list_paired_serials()
        if not paired_sns:
            return {"ok": False, "error": "尚未配对 NotePin S，请先迁移或导入配对凭据"}

        _emit("正在通过蓝牙唤醒 NotePin S 准备热点快传…", 5)
        cl, sn = await _connect_scanned(paired_sns, _emit)
        if not cl:
            error = ("已找到胶囊，但蓝牙连接未建立。请退出手机上的 PLAUD 后重试"
                     if sn else "未找到已配对的胶囊，请靠近 Mac 后重试")
            return {"ok": False, "error": error + "。Mac 未切换网络"}
        cred = load_device_credentials(sn)
        if not cred:
            return {"ok": False, "error": "未找到该胶囊的配对信息"}
        _emit("正在确认配对与录音状态", 10)

        # BLE RSA + ChaCha20 handshake
        ack = asyncio.Event()
        rsa_chunks: Dict[int, bytes] = {}
        done = asyncio.Event()

        def pre_h(_s, d):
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

        await cl.start_notify(N, pre_h)
        sig = base64.b64decode(cred["sn_signature"])
        tc = (len(sig) + 99) // 100
        for _ in range(SN_SIG_SEND_REPEATS):
            for i in range(tc):
                await cl.write_gatt_char(
                    W, struct.pack("<H", 65040) + bytes([tc, i]) + sig[i * 100 : (i + 1) * 100], response=False
                )
                await asyncio.sleep(0.02)
        for _ in range(int(SN_SIG_REPLY_WAIT_S * 10)):
            await asyncio.sleep(0.1)
            if ack.is_set() or done.is_set():
                break
        if ack.is_set() and not done.is_set():
            pem = get_public_key_full_pem().encode("utf-8")
            pc = (len(pem) + 99) // 100
            for i in range(pc):
                await cl.write_gatt_char(
                    W, struct.pack("<H", 65042) + bytes([pc, i]) + pem[i * 100 : (i + 1) * 100], response=True
                )
                await asyncio.sleep(0.02)
            await asyncio.wait_for(done.wait(), timeout=15.0)
        opened = open_session_blob(b"".join(rsa_chunks[i] for i in sorted(rsa_chunks)))
        if not opened:
            await cl.disconnect()
            return {"ok": False, "error": "蓝牙会话密钥协商失败"}
        key, nonce, aad, key_path = opened
        await cl.stop_notify(N)

        cipher = ChaCha20Poly1305(key)
        seq = [0]
        cmd_evt = asyncio.Event()
        cmd_resp = [None]
        exp_cid = [None]

        def enc_h(_s, d):
            try:
                dd = cipher.decrypt(nonce, bytes(d), aad)[4:]
            except Exception:
                return
            if dd and dd[0] == 1 and len(dd) >= 3:
                cid = struct.unpack_from("<H", dd, 1)[0]
                if exp_cid[0] is None or cid == exp_cid[0] or (exp_cid[0] == 10 and cid in (10, 13)):
                    cmd_resp[0] = dd
                    cmd_evt.set()

        await cl.start_notify(N, enc_h)

        async def ble_send(pt: bytes, timeout: float = 3.0):
            seq[0] += 1
            exp_cid[0] = struct.unpack_from("<H", pt, 1)[0] if len(pt) >= 3 else None
            cmd_evt.clear()
            cmd_resp[0] = None
            ct = cipher.encrypt(nonce, struct.pack("<I", seq[0]) + pt, aad)
            await cl.write_gatt_char(W, ct, response=False)
            try:
                await asyncio.wait_for(cmd_evt.wait(), timeout=timeout)
            except TimeoutError:
                pass
            return cmd_resp[0]

        token32 = cred["bind_token"][:32].encode("ascii").ljust(32, b"\x00")
        verdict, _ = await bind_handshake(lambda pt: ble_send(pt, HANDSHAKE_REPLY_TIMEOUT_S), token32)
        if verdict == HANDSHAKE_REJECTED:
            await cl.disconnect()
            return {"ok": False, "error": "设备拒绝了蓝牙绑定令牌"}

        key_paths = [p for p in dict.fromkeys([key_path, *get_known_private_key_paths(get_keys_dir())]) if Path(p).exists()]
        app_rsa_keys = [load_pem_private_key(Path(p).read_bytes(), password=None) for p in key_paths]

        state = await ble_send(bytes([1, 3, 0]))
        if not state or len(state) < 15 or any(state[11:15]):
            return {"ok": False, "recording": True, "error": "等待录音结束并确认胶囊状态"}
        if return_network(orig_ssid) != (iface, orig_ip, orig_ssid):
            return {"ok": False, "error": "无线网络已变化，请重新确认"}
        hotspot_ssid = f"Plaud{sn[-4:]}"
        hotspot_pass = sn[-8:]
        sn_tail = serial_tail(sn)
        deleted_ids = {str(x) for x in (load_device_state().get("deleted_ids") or [])}

        if orig_ip and not orig_ssid:
            return {"ok": False, "error": "无线网络状态已变化，请使用蓝牙同步"}
        if orig_ssid == hotspot_ssid:
            return {"ok": False, "error": "请先退出胶囊热点"}
        all_done = asyncio.Event()
        last_data = [time.monotonic()]
        ws_results: List[Dict[str, Any]] = []
        active_ws = [None]
        requested = {}
        failed = asyncio.Event()
        peer_connected = False
        listing_received = False

        async def ws_handler(websocket):
            nonlocal peer_connected, listing_received
            local_ip = (getattr(websocket, "local_address", None) or ("",))[0]
            remote_ip = (getattr(websocket, "remote_address", None) or ("",))[0]
            cur_wifi_ip = await asyncio.to_thread(_get_wifi_ip, iface)
            if active_ws[0] is not None or not _valid_peer(local_ip, remote_ip, cur_wifi_ip, orig_ip):
                await websocket.close(1008, "hotspot peer only")
                return
            active_ws[0] = websocket
            peer_connected = True
            ws_seq = 0

            def ws_enc(payload: bytes) -> bytes:
                nonlocal ws_seq
                ws_seq += 1
                return cipher.encrypt(nonce, struct.pack("<I", ws_seq) + payload, aad)

            queue: List[Dict[str, Any]] = []
            buf = bytearray()
            cur = {"sid": 0, "size": 0, "idx": 0, "total": 0}
            meter = Progress("wifi_manual", [], publish)
            cache = None
            prefix = b""
            start = 0

            async def request_file():
                buf.clear()
                buf.extend(prefix[:start])
                meter.update(cur["sid"], start, start=start, force=True)
                req = _build_wifi_packet(12, {"session": cur["sid"], "scene": 0, "start": start, "end": cur["size"]})
                await websocket.send(ws_enc(req))
                last_data[0] = time.monotonic()

            async def next_dl():
                nonlocal prefix, start, cache
                cache = None
                buf.clear()
                cur["sid"] = 0
                while queue:
                    cand = queue.pop(0)
                    sid_c = int(cand["session_id"])
                    if str(sid_c) in deleted_ids:
                        continue
                    ex = _existing_local_ogg_paths(sid_c, int(cand["size"]), sn)
                    if ex is not None:
                        ws_results.append({"session_id": sid_c, "status": "exists", "ogg_path": str(ex)})
                        continue
                    if not enough_space(get_staging_dir(), int(cand["size"]), 5):
                        ws_results.append({"session_id": sid_c, "status": "storage_low", "reason": "storage_low"})
                        continue
                    cur["sid"] = sid_c
                    cur["size"] = int(cand["size"])
                    cur["idx"] += 1
                    cache = ResumeFile(get_staging_dir(), sid_c, cur["size"], sn)
                    prefix = cache.load()
                    start = resume_start(prefix, cur["size"])
                    if not start and cache.saved:
                        cache.clear()
                    await request_file()
                    return
                all_done.set()

            try:
                async for msg in websocket:
                    if not isinstance(msg, bytes):
                        continue
                    try:
                        dec = cipher.decrypt(nonce, msg, aad)[4:]
                    except Exception:
                        continue
                    cid, info = _parse_wifi_packet(dec)
                    if cid == 2:
                        await websocket.send(
                            ws_enc(_build_wifi_packet(1, {"token": cred["bind_token"], "stamp": int(time.time())}))
                        )
                    elif cid == 1:
                        await asyncio.sleep(0.2)
                        await websocket.send(
                            ws_enc(_build_wifi_packet(11, {"uid": int(time.time()), "start": 0, "single": 0}))
                        )
                    elif cid == 11:
                        if info.get("status") != 0:
                            await websocket.close(1008, "file list unavailable")
                            return
                        listing_received = True
                        if info.get("count", 0) > 0:
                            jlen = struct.unpack_from("<H", dec, 6)[0]
                            bdata = dec[8 + jlen :]
                            for off_i in range(0, len(bdata) - 9, 10):
                                sid_e = struct.unpack_from("<I", bdata, off_i)[0]
                                fsz_e = struct.unpack_from("<I", bdata, off_i + 4)[0]
                                if (fsz_e > 0 and sid_e != cur["sid"]
                                        and not any(q["session_id"] == sid_e for q in queue + ws_results)):
                                    queue.append({"session_id": sid_e, "size": fsz_e})
                                    if str(sid_e) not in deleted_ids and _existing_local_ogg_paths(sid_e, fsz_e, sn) is None:
                                        requested[sid_e] = fsz_e
                                        meter.rows[sid_e] = dict(session_id=sid_e, size=fsz_e, received=0, state="waiting")
                            cur["total"] = sum(
                                1
                                for q in queue
                                if str(q["session_id"]) not in deleted_ids
                                and _existing_local_ogg_paths(int(q["session_id"]), int(q["size"]), sn) is None
                            )
                        if not cur["sid"]:
                            await next_dl()
                    elif cid == 13 and cur["sid"]:
                        if "session" in info and str(info["session"]) != str(cur["sid"]):
                            await websocket.close(1008, "unexpected recording")
                            return
                        jlen = struct.unpack_from("<H", dec, 6)[0]
                        block = dec[8 + jlen :]
                        if len(buf) + len(block) > cur["size"]:
                            failed.set()
                            return
                        if block:
                            buf.extend(block)
                            last_data[0] = time.monotonic()
                        if not overlap_matches(prefix, buf, start):
                            # Ignore the rest of this response. Never combine two unmatched ranges.
                            cache = None
                            failed.set()
                            return
                        if len(buf) < cur["size"]:
                            cache.save(buf)
                        meter.update(cur["sid"], len(buf), start=start)
                        if info.get("last", 0):
                            meter.update(cur["sid"], len(buf), "verifying")
                            entry = await asyncio.to_thread(
                                _verified_payload, cur["sid"], cur["size"], bytes(buf), app_rsa_keys,
                                sn_tail, sn)
                            ws_results.append(entry)
                            verified = entry["status"] == "new"
                            if not verified:
                                cache.save(buf, force=True)
                            meter.update(cur["sid"], len(buf), "verified" if verified else "retry")
                            await next_dl()
                    elif cid == 3:
                        await websocket.send(ws_enc(_build_wifi_packet(16, {})))
            finally:
                if not all_done.is_set():
                    failed.set()
                if cache and len(buf) < cur["size"] and overlap_matches(prefix, buf, start):
                    cache.save(buf, force=True)
                active_ws[0] = None

        ws_server = None
        for port in WS_PORT_CANDIDATES:
            try:
                ws_server = await websockets.asyncio.server.serve(ws_handler, "0.0.0.0", port)
                break
            except OSError:
                continue
        if ws_server is None:
            await cl.disconnect()
            return {"ok": False, "error": "本地临时快传端口 (8081-8083) 均被占用"}

        response = {}
        checkpoint = {"interface": iface, "original_ssid": orig_ssid, "original_ip": orig_ip,
                      "hotspot_ssid": hotspot_ssid, "preferred": _preferred(iface, hotspot_ssid),
                      "started_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
        try:
            _checkpoint(restore_record, checkpoint)
            _emit("正在开启 NotePin S 临时热点…", 15)
            await ble_send(WIFI_OPEN_REQUEST, timeout=4.0)
            try:
                await cl.stop_notify(N)
            except Exception:
                pass
            _emit("正在连接胶囊热点…", 25)
            hip = await _join_hotspot(iface, hotspot_ssid, hotspot_pass, orig_ip, timeout=40.0)
            if not hip:
                response.update(ok=False, error="未能连接胶囊热点")
                return response
            checkpoint["hotspot_ip"] = hip
            _checkpoint(restore_record, checkpoint)
            _emit("已连接胶囊热点，正在接收录音", 35)
            last_data[0] = time.monotonic()
            while not all_done.is_set() and not failed.is_set() and time.monotonic() - last_data[0] < 55:
                await asyncio.sleep(0.5)
            received = {x["session_id"] for x in ws_results if x.get("status") in ("new", "exists")}
            ok = all_done.is_set() and not failed.is_set() and set(requested) <= received and len(received) == len(ws_results)
            response.update(ok=ok, mode="wifi_manual", requested=requested,
                            downloaded_count=sum(x["status"] == "new" for x in ws_results), files=ws_results)
            if not ok:
                if not peer_connected:
                    response["error"] = "已连接热点，胶囊未与 Mac 建立传输连接。请检查本地网络权限或防火墙设置"
                elif not listing_received:
                    response["error"] = "已连接胶囊，但没有收到有效录音清单"
                elif any(item.get("status") == "storage_low" for item in ws_results):
                    response["error"] = "空间不足，已保留胶囊上的原件和本机进度"
                else:
                    response["error"] = "Wi-Fi 接收或校验未完成，已保留可用进度"
            return response
        finally:
            _emit("正在关闭胶囊热点并恢复原网络", 99)
            ws_server.close()
            try:
                await asyncio.wait_for(ws_server.wait_closed(), timeout=15)
            except Exception:
                response.update(ok=False, error="正在关闭热点服务，请检查网络恢复情况")
            try:
                await cl.start_notify(N, enc_h)
                await ble_send(WIFI_CLOSE_REQUEST, timeout=3.0)
                await cl.stop_notify(N)
            except Exception:
                pass
            try:
                await cl.disconnect()
            except Exception:
                pass
            if restore_record.exists():
                try:
                    status = await asyncio.to_thread(_restore_original_wifi, iface, hotspot_ssid, orig_ssid, restore_record)
                except (OSError, ValueError, TypeError, AttributeError):
                    status = {"restored": False}
                response.update(status)
                if status["restored"]:
                    _emit("Mac 网络已恢复", 100 if response.get("ok") else 0)
                else:
                    # 网络恢复与录音校验分别报告，保留已接收的文件和实际的失败原因。
                    response["network_warning"] = "尚未确认原网络，请在 Mac 的 Wi-Fi 菜单检查"
                    prefix = "录音已校验。" if response.get("ok") else ""
                    _emit(prefix + response["network_warning"], 100 if response.get("ok") else 0)
    finally:
        if latest:
            publish_snapshot(get_staging_dir(), dict(latest, active=False, speed=0, finished_at=int(time.time())))
        if cl and cl.is_connected:
            try:
                await cl.disconnect()
            except Exception:
                pass
        if owns_ble:
            _release_process_ble_lock()
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


def sync_notepin_wifi_manual(on_progress: Optional[Callable[[str, int], None]] = None, *, return_ssid="", on_bytes=None) -> Dict[str, Any]:
    with _keep_mac_awake():
        return asyncio.run(_run_wifi_transfer_async(on_progress=on_progress, return_ssid=return_ssid, on_bytes=on_bytes))
