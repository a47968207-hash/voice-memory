"""Publish generated Markdown without replacing edits in the destination vault."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: Path):
    if path.is_symlink():
        raise ValueError("Refusing a symbolic link")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace(path: Path, data: bytes, expected: bytes) -> bool:
    """Recheck the original after staging the complete replacement."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if _read(path) != expected:
                return False
            os.replace(staged, path)
            return True
        finally:
            staged.unlink(missing_ok=True)


def _create(path: Path, data: bytes) -> bool:
    try:
        with path.open("xb") as out:
            out.write(data)
        return True
    except FileExistsError:
        return False


def _incoming(root: Path, key: str, data: bytes) -> tuple[str, bool]:
    folder = root / "待合并" / Path(key).parent
    _prepare(root, folder)
    # A separate name for each revision makes retries safe, even after an edit.
    stem = Path(key).stem[:48] + "-" + _digest(key.encode())[:10] + "-" + _digest(data)[:12]
    for index in range(1000):
        path = folder / (stem + (f"-{index}" if index else "") + ".md")
        if _create(path, data):
            return path.relative_to(root).as_posix(), True
        if _read(path) == data:
            return path.relative_to(root).as_posix(), False
    raise FileExistsError("Too many existing revisions")


def _prepare(root: Path, directory: Path) -> None:
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Refusing a linked subdirectory")
        current.mkdir(exist_ok=True)


def publish(
    source: Path,
    root: Path,
    overview_name: str,
    overview: str,
    extra_items: list[tuple[str, Path]] | None = None,
    *, selected=None,
) -> dict:
    """Run under the batch lock. Keep the last published hashes outside the vault."""
    root = root.resolve()
    source = source.resolve()
    if root == source or root in source.parents or source in root.parents:
        return {"status": "invalid_target", "synced_files": 0}
    root.mkdir(exist_ok=True)
    ledger = source / "config" / ("obsidian-" + _digest(os.fsencode(root)) + ".json")
    ledger.parent.mkdir(exist_ok=True)
    try:
        old = json.loads(ledger.read_bytes())
        if not isinstance(old, dict):
            old = {}
    except (FileNotFoundError, ValueError):
        old = {}
    saved = dict(old)
    result = {"status": "ok", "target": str(root), "synced_files": 0,
              "preserved": [], "conflicts": [], "errors": []}

    def items():
        for group in ("ramblings", "meetings"):
            for file in sorted((source / group).glob("*.md")):
                yield f"{group}/{file.name}", file
        for key, file in (extra_items or []):
            yield key, file
        yield overview_name, None

    for key, file in items():
        if selected is not None and key not in selected:
            continue
        path = root / key
        try:
            data = _read(file) if file else overview.encode("utf-8")
            if data is None:
                raise FileNotFoundError(key)
            new = _digest(data)
            _prepare(root, path.parent)
            current = _read(path)
            if current == data:
                saved[key] = new
                continue
            if current is None and _create(path, data):
                pass
            elif (current is not None and old.get(key) == _digest(current)
                  and _replace(path, data, current)):
                pass
            elif old.get(key) == new:
                result["preserved"].append(key)
                continue
            else:
                copy, written = _incoming(root, key, data)
                result["conflicts"].append({"original": key, "generated": copy})
                result["synced_files"] += int(written)
                continue
            saved[key] = new
            result["synced_files"] += 1
        except (ValueError, OSError) as error:
            result["errors"].append({"file": key, "reason": str(error)})
    if saved != old:
        encoded = json.dumps(saved, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=ledger.parent, delete=False) as out:
            out.write(encoded)
        os.replace(out.name, ledger)
    if result["errors"]:
        result["status"] = "error"
    elif result["conflicts"]:
        result["status"] = "conflict"
    return result


def retire_unedited(source: Path, root: Path, keys: list[str]) -> dict:
    """当人工改档移除某篇生成的会议草稿或逐字稿时：仅归档未手写修改过的副本，手写批注过的副本原地保留。"""
    root = root.resolve()
    source = source.resolve()
    if root == source or root in source.parents or source in root.parents or not root.exists():
        return {"archived": [], "preserved": []}
    ledger = source / "config" / ("obsidian-" + _digest(os.fsencode(root)) + ".json")
    try:
        old = json.loads(ledger.read_bytes()) if ledger.exists() else {}
        if not isinstance(old, dict):
            old = {}
    except ValueError:
        old = {}
    saved = dict(old)
    archived: list[str] = []
    preserved: list[str] = []
    for key in keys:
        target = root / key
        current = _read(target)
        if current is None:
            saved.pop(key, None)
            continue
        if old.get(key) and old.get(key) == _digest(current):
            arch_dst = root / "已归档旧稿" / key
            _prepare(root, arch_dst.parent)
            os.replace(target, arch_dst)
            saved.pop(key, None)
            archived.append(key)
        else:
            preserved.append(key)
    if saved != old and ledger.parent.exists():
        encoded = json.dumps(saved, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=ledger.parent, delete=False) as out:
            out.write(encoded)
        os.replace(out.name, ledger)
    return {"archived": archived, "preserved": preserved}
