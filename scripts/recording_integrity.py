"""本机录音的完整性校验与剩余空间检查。无需安装控制台。"""
from functools import lru_cache
import hashlib
import json
import shutil


def device_id(serial):
    return hashlib.sha256(serial.encode()).hexdigest()[:24] if serial else ""


def enough_space(directory, size, copies=1):
    # 为断点、转换中的文件、归档和状态写入预留空间。
    return shutil.disk_usage(directory).free >= max(0, size) * copies + 128 * 1024**2


def require_space(directory, size, copies=1):
    if not enough_space(directory, size, copies):
        raise OSError(28, "本机空间不足，请释放空间后重试，原音与接收进度已保留")


def stamp(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns


@lru_cache(maxsize=512)
def digest(path, signature):
    with path.open("rb") as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
        return value.hexdigest()


def fingerprint(path):
    before = stamp(path)
    result = digest(path, before)
    if stamp(path) != before:
        raise OSError("校验期间录音发生了变化")
    return result


def receipt(directory, sid, size=None, tail="", device=""):
    """只信任本程序已经完成校验的文件。来源不明的同名文件另行导入。"""
    audio = directory / f"{sid}.ogg"
    marker = directory / f"{sid}.complete.json"
    meta = directory / f"{sid}.metadata.json"
    try:
        if any(p.is_symlink() for p in (audio, marker, meta)) or not audio.is_file():
            return {}
        record = json.loads(marker.read_text())
        if (record.get("verified") is not True or str(record.get("session_id", sid)) != str(sid)
                or record.get("bytes") != audio.stat().st_size):
            return {}
        if record.get("sha256") and record["sha256"] != fingerprint(audio):
            return {}
        if size is not None or tail or device:
            details = json.loads(meta.read_text()) if meta.exists() else {}
            if (size is not None and details.get("encrypted_bytes") != size
                    or tail and details.get("device_serial_tail") != tail
                    or device and record.get("device_id", device) != device):
                return {}
            if size is not None and record.get("duration_sec") != (size - 512) / 4000:
                return {}
        return record
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
