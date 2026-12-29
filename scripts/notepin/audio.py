"""NotePin S encrypted Opus CELT decryption, Ogg container wrapping, and full-stream FFmpeg verification.
Adapted from OpenPin (MIT License, Copyright (c) 2026 Ollie Bednal).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import struct
import subprocess
from typing import Any, List, Sequence, Tuple, Union

from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

FFMPEG = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"
FFPROBE = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"

CRC_LOOKUP: List[int] = [0] * 256
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7 if _r & 0x80000000 else _r << 1) & 0xFFFFFFFF
    CRC_LOOKUP[_i] = _r


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) ^ CRC_LOOKUP[((crc >> 24) & 0xFF) ^ b]) & 0xFFFFFFFF
    return crc


def wrap_opus_ogg(raw_data: bytes, frame_size: int = 80) -> bytes:
    """Wrap raw 80-byte Opus CELT frames into a standard Ogg Opus container."""
    frames = [raw_data[i : i + frame_size] for i in range(0, len(raw_data), frame_size)]
    serial = 1
    page_seq = [0]
    pages = bytearray()

    def make_page(segments: Sequence[bytes], bos: bool = False, eos: bool = False, granule: int = 0) -> bytes:
        flags = (0x02 if bos else 0) | (0x04 if eos else 0)
        seg_table = bytearray()
        for seg in segments:
            sz = len(seg)
            while sz >= 255:
                seg_table.append(255)
                sz -= 255
            seg_table.append(sz)
        body = b"".join(segments)
        hdr = bytearray(27)
        hdr[0:4] = b"OggS"
        hdr[5] = flags
        struct.pack_into("<Q", hdr, 6, granule)
        struct.pack_into("<I", hdr, 14, serial)
        struct.pack_into("<I", hdr, 18, page_seq[0])
        hdr[26] = len(seg_table)
        page = bytes(hdr) + bytes(seg_table) + body
        crc = _ogg_crc(page)
        page = page[:22] + struct.pack("<I", crc) + page[26:]
        page_seq[0] += 1
        return page

    head = bytearray(19)
    head[0:8] = b"OpusHead"
    head[8] = 1
    head[9] = 1
    struct.pack_into("<I", head, 12, 48000)
    pages.extend(make_page([bytes(head)], bos=True))
    vendor = b"voice-memory-notepin"
    tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
    pages.extend(make_page([tags]))
    granule = 0
    batch = 50
    for i in range(0, len(frames), batch):
        chunk = frames[i : i + batch]
        granule += len(chunk) * 960
        pages.extend(make_page(chunk, eos=(i + batch >= len(frames)), granule=granule))
    return bytes(pages)


class BleDecryptError(ValueError):
    """Raised when a NotePin S recording cannot be decrypted into valid Opus frames."""


def _looks_like_opus(frames: Union[bytes, bytearray], check_far_frame: bool = True) -> bool:
    if len(frames) < 160:
        return False
    toc = frames[0]
    if toc != frames[80] or (toc >> 3) & 0x1F not in range(16, 32):
        return False
    return not (check_far_frame and len(frames) >= 800 and frames[640] != toc)


def _decrypt_with_key(data: bytes, app_key: Any) -> bytes:
    nonce = data[0x84:0x90]
    rsa_blob = data[0x100:0x200]
    try:
        file_key = app_key.decrypt(rsa_blob, padding.PKCS1v15())
    except Exception as exc:
        raise BleDecryptError(f"RSA 文件密钥解密失败: {exc}") from exc
    if len(file_key) > 32:
        file_key = file_key[:32]
    if len(file_key) != 32:
        raise BleDecryptError(f"文件密钥长度异常 ({len(file_key)} bytes)")
    full_nonce = b"\x00\x00\x00\x00" + nonce
    audio = data[0x200:]

    cipher = Cipher(algorithms.ChaCha20(file_key, full_nonce), mode=None)
    keystream_80 = cipher.decryptor().update(b"\x00" * 80)
    decrypted_repeat = bytearray()
    for i in range(0, len(audio), 80):
        frame = audio[i : i + 80]
        decrypted_repeat.extend(bytes(a ^ b for a, b in zip(frame, keystream_80[: len(frame)])))
    if _looks_like_opus(decrypted_repeat):
        return bytes(decrypted_repeat)

    cipher2 = Cipher(algorithms.ChaCha20(file_key, full_nonce), mode=None)
    full_keystream = cipher2.decryptor().update(b"\x00" * len(audio))
    decrypted_continuous = bytes(a ^ b for a, b in zip(audio, full_keystream))
    if _looks_like_opus(decrypted_continuous, check_far_frame=False):
        return decrypted_continuous

    raise BleDecryptError("解密后的帧未通过 Opus CELT 校验（可能是其他客户端密钥加密的文件）")


def decrypt_ble_file(data: bytes, app_key: Any) -> bytes:
    if len(data) < 0x300:
        raise BleDecryptError(f"加密文件过小 ({len(data)} bytes)")
    if data[:8] != b"PLAUD.AI":
        raise BleDecryptError("缺少 PLAUD.AI 文件头")
    last_err: Exception = BleDecryptError("无可用 RSA 私钥")
    keys = app_key if isinstance(app_key, (list, tuple)) else [app_key]
    for key in keys:
        try:
            return _decrypt_with_key(data, key)
        except BleDecryptError as exc:
            last_err = exc
    raise last_err


class VerificationUnavailable(RuntimeError):
    """The local decoder could not run. Repeating the radio transfer cannot fix this."""


def verify_decoded_ogg(ogg_path: Path) -> Tuple[bool, float, str]:
    """Compare the container duration with the actual number of decoded samples."""
    if not ogg_path.exists() or ogg_path.stat().st_size < 128:
        return False, 0.0, "Ogg 文件为空或体积异常"
    try:
        # Some decoders silently stop at the last complete page of a truncated file.
        with ogg_path.open("rb") as stream:
            stream.seek(max(0, ogg_path.stat().st_size - 65307))
            tail = stream.read()
        end = tail.rfind(b"OggS\x00\x04")
        if end < 0 or end + 27 > len(tail):
            return False, 0.0, "缺少 Ogg 结束页"
        table_end = end + 27 + tail[end + 26]
        if table_end + sum(tail[end + 27:table_end]) != len(tail):
            return False, 0.0, "Ogg 结束页长度不符"
        pr = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(ogg_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if pr.returncode != 0 or not pr.stdout.strip():
            return False, 0.0, f"ffprobe 解析失败 (code={pr.returncode})"
        dur_raw = ((json.loads(pr.stdout).get("format") or {}).get("duration"))
        dur_sec = float(dur_raw) if dur_raw is not None else 0.0
        if not math.isfinite(dur_sec) or dur_sec <= 0.0:
            return False, 0.0, "ffprobe 返回时长为 0"
        dec = subprocess.run(
            [FFMPEG, "-nostdin", "-v", "error", "-xerror", "-progress", "pipe:1", "-nostats",
             "-i", str(ogg_path), "-map", "0:a:0", "-f", "s16le", "-ac", "1", "-ar", "48000",
             "-y", os.devnull],
            capture_output=True,
            text=True,
            timeout=max(60, min(600, dur_sec / 100)),
        )
        if dec.returncode != 0 or (dec.stderr or "").strip():
            err_tail = (dec.stderr or "").strip().splitlines()[:2]
            return False, dur_sec, f"ffmpeg 全流解码发现损坏: {'; '.join(err_tail)[:180]}"
        # FFmpeg counts the decoded PCM bytes even when the samples go to the null device.
        stats = dict(line.split("=", 1) for line in dec.stdout.splitlines() if "=" in line)
        if stats.get("progress") != "end" or not stats.get("total_size", "").isdigit():
            raise VerificationUnavailable("未取得完整的音频采样数")
        if int(stats["total_size"]) != round(dur_sec * 48000) * 2:
            return False, dur_sec, "实际解码长度与录音时长不符"
        return True, round(dur_sec, 3), ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VerificationUnavailable("本机音频校验程序不可用或超时") from exc
    except (ValueError, TypeError) as exc:
        return False, 0.0, f"音频解码校验异常: {exc}"
