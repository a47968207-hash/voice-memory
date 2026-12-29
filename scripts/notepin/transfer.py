"""Store only the contiguous, encrypted portion of a transfer until verification."""
from __future__ import annotations

import hashlib
import os
import struct
import time
import zlib
from pathlib import Path

from .credentials import _atomic_write_json_0600

_CHUNK = 256 * 1024
_OVERLAP = 4096
_RECORD = struct.Struct("<II")


class ResumeFile:
    """Append complete blocks. A torn final write cannot invalidate earlier blocks."""

    def __init__(self, directory: Path, sid: int, size: int, device: str):
        self.path = directory / f"{sid}.resume"
        self.header = b"VMR1" + struct.pack("<II", sid, size) + hashlib.sha256(device.encode()).digest()
        self.size = size
        self.saved = 0
        self.position = 0
        self.last_save = time.monotonic()
        self.enabled = bool(device)

    def load(self) -> bytes:
        self.saved = self.position = 0
        if not self.enabled or self.path.is_symlink() or not self.path.is_file():
            return b""
        data = bytearray()
        with self.path.open("rb") as stream:
            if stream.read(len(self.header)) != self.header:
                return b""
            self.position = stream.tell()
            while len(data) < self.size:
                record = stream.read(_RECORD.size)
                if len(record) != _RECORD.size:
                    break
                length, checksum = _RECORD.unpack(record)
                if not 0 < length <= min(_CHUNK, self.size - len(data)):
                    break
                block = stream.read(length)
                if len(block) != length or zlib.crc32(block) != checksum:
                    break
                data.extend(block)
                self.position = stream.tell()
        self.saved = len(data)
        return bytes(data)

    def save(self, data: bytearray, force=False):
        now = time.monotonic()
        if not self.enabled or not self.saved < len(data) <= self.size:
            return
        if not force and len(data) - self.saved < _CHUNK and now - self.last_save < 10:
            return
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            stream.seek(self.position)
            stream.truncate()
            if not self.position:
                stream.write(self.header)
            for start in range(self.saved, len(data), _CHUNK):
                block = data[start:start + _CHUNK]
                stream.write(_RECORD.pack(len(block), zlib.crc32(block)))
                stream.write(block)
            stream.flush()
            os.fsync(fd)
            self.position = stream.tell()
        self.saved = len(data)
        self.last_save = now

    def clear(self):
        self.path.unlink(missing_ok=True)
        self.saved = self.position = 0


def resume_start(prefix: bytes, size: int) -> int:
    # Read the boundary twice. A complete but unverified pass needs a fresh full read.
    if len(prefix) >= size:
        return 0
    return max(0, (len(prefix) - _OVERLAP) // _OVERLAP * _OVERLAP)


def overlap_matches(prefix: bytes, current: bytearray, start: int) -> bool:
    end = min(len(current), len(prefix))
    return not start or current[start:end] == prefix[start:end]


class Progress:
    """Whole batch totals count only bytes actually received. Verification is separate."""

    def __init__(self, mode, items, publish):
        self.mode = mode
        self.publish = publish
        self.rows = {int(f["session_id"]): {"session_id": int(f["session_id"]), "size": int(f["size"]),
                                            "received": 0, "state": "waiting"} for f in items}
        self.sid = None
        self.samples = []
        self.last_change = self.last_emit = 0

    def update(self, sid, received, state="receiving", *, start=0, force=False):
        now = time.monotonic()
        row = self.rows[sid]
        received = min(max(0, received), row["size"])
        if self.sid != sid or received < row["received"]:
            self.sid, self.samples = sid, []
            self.last_change = now
        if received != row["received"]:
            self.last_change = now
        changed = row["state"] != state
        row.update(received=received, state=state, resume_from=start)
        if not force and not changed and now - self.last_emit < 1:
            return
        self.last_emit = now
        self.samples.append((now, received))
        self.samples = [(t, n) for t, n in self.samples if now - t <= 20]
        elapsed = now - self.samples[0][0]
        rate = int((received - self.samples[0][1]) / elapsed) if elapsed >= 2 else 0
        rows = [dict(item) for item in self.rows.values()]
        total = sum(item["size"] for item in rows)
        done = sum(item["received"] for item in rows)
        verified = sum(item["state"] == "verified" for item in rows)
        index = list(self.rows).index(sid) + 1
        percent = 100 if verified == len(rows) else min(99, int(100 * done / max(1, total)))
        stage = {"verified": "已校验", "verifying": "正在本机校验", "retry": "等待补传",
                 "restart": "准备补传"}.get(state, "正在补传" if row.get("retrying") else "正在接收")
        self.publish(dict(active=True, mode=self.mode, file_index=index, file_count=len(rows),
                          percent=percent, bytes_done=done, bytes_total=total, verified=verified,
                          speed=rate if state == "receiving" else 0, files=rows, updated_at=int(time.time()),
                          stalled=int(now - self.last_change) if state == "receiving" else 0,
                          message=f"{stage} · 第 {index}/{len(rows)} 份 · {percent}%"))


def publish_snapshot(directory, payload):
    try:
        _atomic_write_json_0600(directory / "progress.json", payload)
    except OSError:
        # The live UI still receives progress if this optional snapshot cannot be saved.
        pass
