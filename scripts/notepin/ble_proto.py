"""BLE protocol packet builders and parsers for Plaud NotePin S.
Adapted from OpenPin (MIT License, Copyright (c) 2026 Ollie Bednal).
"""
from __future__ import annotations

import logging
import struct
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

BLE_SERVICE_UUID = "00001910-0000-1000-8000-00805f9b34fb"
BLE_WRITE_UUID = "00002bb1-0000-1000-8000-00805f9b34fb"
BLE_NOTIFY_UUID = "00002bb0-0000-1000-8000-00805f9b34fb"

SN_SIG_SEND_REPEATS = 3
SN_SIG_REPLY_WAIT_S = 10

HANDSHAKE_REJECTED_ERROR = "NotePin S 拒绝了本机配对握手，请确认手机端 Plaud App 未连接该设备后重试。"
_HANDSHAKE_STATUS_ERRORS = {
    1: "NotePin S 未接受当前配对令牌（可能曾绑定到其他账号或客户端）。请先迁移本机已有配对或导入有效配对文件。",
    2: "NotePin S 当前正在录音，录音期间无法建立新配对握手，请先结束录音后重试。",
    3: "NotePin S 拒绝连接。请重试；若持续出现，可长按设备按键约 12 秒重启后再连。",
    4: "NotePin S 无法校验本机配对凭据，请检查已迁移的配对令牌或重新导入配对文件。",
    255: "NotePin S 当前未就绪。若手机端 Plaud App 仍连着胶囊，请关闭手机蓝牙或退出手机端 App 后重试。",
}

FAIL_ON_HANDSHAKE_REJECTED = True
HANDSHAKE_REPLY_TIMEOUT_S = 1.5
SHORT_TOKEN_BELOW_PORT_VERSION = 9
SHORT_TOKEN_LEN = 16
HANDSHAKE_STATUS_TOKEN_MISMATCH = 1
LEGACY_BIND_TOKEN = b"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpX"

HANDSHAKE_OK = "ok"
HANDSHAKE_REJECTED = "rejected"
HANDSHAKE_NO_REPLY = "no_reply"

WIFI_OPEN_REQUEST = bytes([1, 10, 0])
WIFI_CLOSE_REQUEST = bytes([1, 10, 0, 0])
WIFI_CLOSE_REPLY_IDS = (10, 13)

FILE_LIST_HEADER = 11
FILE_LIST_MAX_SIZE = 500_000_000


def cmd_id_of(pt: Optional[bytes]) -> Optional[int]:
    if pt is None or len(pt) < 3:
        return None
    return struct.unpack_from("<H", pt, 1)[0]


def reply_matches(reply: Optional[bytes], expected: Any) -> bool:
    if reply is None or len(reply) < 3 or reply[0] != 1:
        return False
    cid = cmd_id_of(reply)
    if isinstance(expected, int):
        return cid == expected
    return cid in expected


def handshake_rejected_error(statuses: Optional[List[Optional[int]]]) -> str:
    status = next((s for s in (statuses or []) if s), None)
    return _HANDSHAKE_STATUS_ERRORS.get(status, HANDSHAKE_REJECTED_ERROR)


def handshake_request(token32: bytes, flag: int) -> bytes:
    return bytes([1, 1, 0, 2, 0, flag]) + token32


def parse_handshake_reply(reply: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if reply is None or len(reply) < 4 or cmd_id_of(reply) != 1:
        return None
    info: Dict[str, Any] = {"status": reply[3], "raw": bytes(reply).hex()}
    if len(reply) >= 6:
        info["port_version"] = struct.unpack_from("<H", reply, 4)[0]
    if len(reply) >= 7:
        info["tz_hours"] = struct.unpack_from("<b", reply, 6)[0]
    if len(reply) >= 8:
        info["tz_minutes"] = struct.unpack_from("<b", reply, 7)[0]
    if len(reply) >= 10:
        info["wifi_supported"] = reply[9] == 1
    return info


def handshake_verdict(replies: List[Optional[Dict[str, Any]]], device_answers: bool) -> str:
    parsed = [r for r in replies if r is not None]
    if device_answers:
        return HANDSHAKE_OK
    if any(r["status"] != 0 for r in parsed):
        return HANDSHAKE_REJECTED
    if not parsed:
        return HANDSHAKE_NO_REPLY
    return HANDSHAKE_OK


def local_utc_offset_minutes(at: Optional[float] = None) -> int:
    lt = time.localtime(time.time() if at is None else at)
    return int(lt.tm_gmtoff // 60)


def split_utc_offset(offset_minutes: int) -> Tuple[int, int]:
    sign = -1 if offset_minutes < 0 else 1
    h, m = divmod(abs(int(offset_minutes)), 60)
    return sign * h, sign * m


def time_sync_request(now: Optional[float] = None, utc_offset_minutes: Optional[int] = None) -> bytes:
    t = int(time.time() if now is None else now) & 0xFFFFFFFF
    if utc_offset_minutes is None:
        utc_offset_minutes = local_utc_offset_minutes(t)
    hours, minutes = split_utc_offset(utc_offset_minutes)
    return bytes([1, 4, 0]) + struct.pack("<Ibb", t, hours, minutes)


def parse_time_sync_reply(reply: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if reply is None or len(reply) < 8 or cmd_id_of(reply) != 4:
        return None
    return {"time": struct.unpack_from("<I", reply, 3)[0], "tz_hours": struct.unpack_from("<b", reply, 7)[0]}


async def bind_handshake(
    send: Callable[[bytes], Any],
    token32: bytes,
    log: Optional[Callable[[str], None]] = None,
    now: Optional[float] = None,
    utc_offset_minutes: Optional[int] = None,
) -> Tuple[str, Dict[str, Any]]:
    log_fn = log or logging.info

    async def attempt(token: bytes):
        r1 = await send(handshake_request(token, 0))
        r2 = await send(handshake_request(token, 1))
        hs = [parse_handshake_reply(r1), parse_handshake_reply(r2)]
        port = next((h["port_version"] for h in reversed(hs) if h and "port_version" in h), None)
        log_fn(
            f"[NotePin BLE] Handshake replies (port={port if port is not None else 'unknown'}, token_len={len(token)})"
        )
        r4 = await send(time_sync_request(now, utc_offset_minutes))
        answers = r4 is not None
        clean = all(h is not None and h["status"] == 0 for h in hs)
        if not answers and not clean:
            answers = await send(bytes([1, 3, 0])) is not None
        return handshake_verdict(hs, answers), hs, port, r4

    token = token32
    verdict, hs, port_version, r4 = await attempt(token)
    if (
        verdict == HANDSHAKE_REJECTED
        and port_version is not None
        and port_version < SHORT_TOKEN_BELOW_PORT_VERSION
        and len(token32) > SHORT_TOKEN_LEN
    ):
        token = token32[:SHORT_TOKEN_LEN]
        verdict, hs, port_version, r4 = await attempt(token)

    mismatch = any(h is not None and h["status"] == HANDSHAKE_STATUS_TOKEN_MISMATCH for h in hs)
    if verdict == HANDSHAKE_REJECTED and mismatch and token32 != LEGACY_BIND_TOKEN:
        token = LEGACY_BIND_TOKEN
        verdict, hs, port_version, r4 = await attempt(token)

    return verdict, {
        "hs": hs,
        "port_version": port_version,
        "time_sync_reply": r4,
        "token_len": len(token),
        "accepted_token": token if verdict == HANDSHAKE_OK and token != token32 else None,
    }


def file_list_entry_width(port_version: Optional[int]) -> int:
    if port_version == 1:
        return 8
    if port_version is not None and 2 <= port_version <= 6:
        return 9
    return 10


class FileListAssembler:
    """Reassembles multi-notification cmd 26 file list responses."""

    def __init__(self, port_version: Optional[int] = None):
        self.widths = [10]
        alt = file_list_entry_width(port_version)
        if alt not in self.widths:
            self.widths.append(alt)
        self.width: Optional[int] = None
        self.total: Optional[int] = None
        self.count = 0
        self.records: List[Dict[str, Any]] = []
        self.problems: List[str] = []
        self._pending: Dict[int, bytes] = {}
        self._seen: set[int] = set()

    @property
    def complete(self) -> bool:
        return self.total is not None and self.count >= self.total

    def add(self, pkt: bytes) -> bool:
        if len(pkt) < FILE_LIST_HEADER:
            self.problems.append(f"short packet ({len(pkt)} bytes)")
            return False
        total = struct.unpack_from("<H", pkt, 7)[0]
        start = struct.unpack_from("<H", pkt, 9)[0]
        body = bytes(pkt[FILE_LIST_HEADER:])
        if self.total is None:
            self.total = total
        elif total != self.total:
            self.problems.append(f"total changed from {self.total} to {total}")
            return False
        if body:
            width = self.width or next((w for w in self.widths if len(body) % w == 0), self.widths[0])
            whole = len(body) // width * width
            if not whole:
                self.problems.append(f"{len(body)} bytes < {width}")
                return False
            if whole < len(body):
                body = body[:whole]
            if self.width is None:
                self.width = width
        if start > self.count:
            self._pending[start] = body
            return True
        self._take(start, body)
        while self.count in self._pending:
            self._take(self.count, self._pending.pop(self.count))
        return True

    def _take(self, start: int, body: bytes) -> None:
        width = self.width or 10
        n = len(body) // width
        skip = self.count - start
        for i in range(max(skip, 0), n):
            entry = body[i * width : (i + 1) * width]
            sid, fsize = struct.unpack_from("<II", entry, 0)
            self.count += 1
            if not (0 < fsize < FILE_LIST_MAX_SIZE and sid > 0) or sid in self._seen:
                continue
            self._seen.add(sid)
            duration_est = (fsize - 512) / 80 * 0.02 if fsize > 512 else 0.0
            self.records.append({"session_id": sid, "size": fsize, "duration_est": round(duration_est, 1)})
