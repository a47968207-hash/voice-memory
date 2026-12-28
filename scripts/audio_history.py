"""识别已经由用户明确删除、随后又由其他来源提供的相同音频。"""
from __future__ import annotations

import hashlib
from pathlib import Path


def was_deleted(path: Path, state: dict) -> bool:
    size = path.stat().st_size
    keys = {uid for uid, item in state.get("processed_files", {}).items()
            if item.get("user_deleted") and item.get("bytes") == size}
    if not keys:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() in keys
