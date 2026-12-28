"""按原音确定删除范围。请求只接受已有会话标识，所有文件位置均由本机记录确定。"""
from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from pathlib import Path
import re

import run_batch
from dashboard import library
from notepin import credentials


def _checked(base: Path, path: Path) -> Path:
    """限定到指定目录中的普通文件，拒绝经过符号链接或上级目录的路径。"""
    relative = path.relative_to(base)
    if ".." in relative.parts or not relative.parts or base.is_symlink():
        raise ValueError("请检查原音目录")
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("不能删除符号链接，请先检查录音位置")
    if path.exists() and not path.is_file():
        raise ValueError("录音文件类型异常")
    return path


def _recording(root, key, state):
    records = state.get("processed_files", {})
    if re.fullmatch(r"audio::[0-9a-f]{12}", key):
        matches = [h for h in records if h.startswith(key[7:])]
    else:
        if not key or Path(key).name != key or not key.endswith(".md") or "\\" in key:
            raise ValueError("请选择已经导入的会话")
        path = _checked(root / "episodes", root / "episodes" / key)
        if not path.is_file():
            raise ValueError("会话已变化，请刷新列表")
        meta, _ = run_batch._parse_frontmatter(path)
        raw = meta.get("raw_audio_path")
        matches = [uid for uid, record in records.items() if raw and record.get("archived_path") == raw
                   and (not meta.get("audio_uid") or meta["audio_uid"] == uid)]
    if len(matches) != 1 or not re.fullmatch(r"[a-f0-9]{64}", matches[0]):
        raise ValueError("无法唯一确定原音，已取消删除")
    uid = matches[0]
    row = records[uid]
    if row.get("status") != "done":
        raise ValueError("请等录音处理完成后再删除")
    raw = root / row["archived_path"]
    path = _checked(root / "archive_audio", raw)
    if path.suffix.lower() not in run_batch.AUDIO_EXTS or not path.is_file():
        raise ValueError("原音不存在或文件类型异常，请刷新会话")
    return uid, row, path


def _group(root, uid, row):
    sessions = library.load(root)
    group = {}
    for path in sorted((root / "episodes").glob("*.md")):
        if path.is_symlink():
            continue
        meta, _ = run_batch._parse_frontmatter(path)
        if meta.get("raw_audio_path") != row["archived_path"]:
            if meta.get("audio_uid") == uid:
                raise ValueError("同一录音指向多个归档位置，请先核对原音")
            continue
        if meta.get("audio_uid") and meta["audio_uid"] != uid:
            raise ValueError("原音与会话记录不一致，已取消删除")
        title = library.describe(meta, [], sessions.get(path.name, {}))["title"]
        group[path.name] = {"title": title, "date": str(meta.get("wall_start") or path.name[:10]),
                            "tier": meta.get("tier")}
    return group


def _copies(root, raw, uid, state):
    files = [raw]
    metadata = _checked(root / "archive_audio", raw.with_suffix(".metadata.json"))
    sidecar = json.loads(metadata.read_text()) if metadata.exists() else {}
    if metadata.is_file():
        files.append(metadata)
    sid = str(sidecar.get("openpin_session_id") or "")
    if sid and (not re.fullmatch(r"[0-9]{1,10}", sid) or sidecar.get("source") != "openpin_notepin_s"):
        raise ValueError("无法确认胶囊录音编号")
    if sid:
        device = credentials.get_notepin_dir()
        copy = _checked(device, device / "recordings" / f"{sid}.ogg")
        synced = state.get("openpin_synced", {}).get(sid, {})
        if not synced.get("filename") or not raw.name.endswith("_" + synced["filename"]):
            raise ValueError("胶囊来源与本机导入记录不一致，已取消删除")
        if copy.is_file() and run_batch._sha256(copy) != uid:
            raise ValueError("胶囊副本与原音内容不同，已取消删除")
        for suffix in (".ogg", ".metadata.json", ".complete.json"):
            files.append(_checked(device, device / "recordings" / f"{sid}{suffix}"))
        for suffix in ("_encrypted.bin", "_partial.bin", ".ogg.tmp"):
            files.append(_checked(device, device / "staging" / f"{sid}{suffix}"))
        for suffix in ("_decrypt_failed.bin", "_corrupt.ogg", "_corrupt_encrypted.bin"):
            files.append(_checked(device, device / "quarantine" / f"{sid}{suffix}"))
        for old in (device / "quarantine").glob(f"*_{sid}.ogg"):
            if re.fullmatch(r"[0-9]+_" + sid + r"\.ogg", old.name):
                files.append(_checked(device, old))
    for item in (root / "inbox").glob("*"):
        if item.suffix.lower() in run_batch.AUDIO_EXTS and not item.is_symlink() and item.is_file():
            if item.stat().st_size == raw.stat().st_size and run_batch._sha256(_checked(root / "inbox", item)) == uid:
                files.extend((item, _checked(root / "inbox", item.with_suffix(".metadata.json"))))
    return [p for p in files if p.is_file()], sid, sidecar


def _samples(root, group):
    """移除由这些会话截取的待确认试听样本，不修改已经登记的声纹。"""
    selected = {"episodes/" + name for name in group}
    path = root / "config/pending_speakers.json"
    data = run_batch._safe_read_state(path)
    keep, remove, samples = [], [], []
    for item in data.get("pending", []):
        refs = set(item.get("files", []))
        if not selected.intersection(refs):
            keep.append(item)
            continue
        if any(k.startswith("episodes/") and k not in selected for k in refs):
            raise ValueError("试听样本还关联其他录音，请先检查关联会话")
        if item.get("sample_wav"):
            folder = root / "config/speaker_samples"
            sample = _checked(folder, root / item["sample_wav"])
            if sample.name != str(item.get("id")) + ".wav":
                raise ValueError("无法确定试听样本的来源")
            if sample.exists():
                samples.append(sample)
        remove.append(item)
    if {p.name for p in samples} & {Path(x.get("sample_wav") or "").name for x in keep}:
        raise ValueError("试听样本还关联其他录音")
    return samples, {path: {**data, "pending": keep}} if remove else {}


def _prepare(root, key):
    state = run_batch._safe_read_state(root / "config/state.json")
    uid, row, raw = _recording(root, key, state)
    if run_batch._sha256(raw) != uid:
        raise ValueError("原音内容已变化，请先检查归档文件")
    group = _group(root, uid, row)
    files, sid, metadata = _copies(root, raw, uid, state)
    samples, updates = _samples(root, group)
    files.extend(samples)
    preview = {
        "sessions": [{"key": k, "title": x["title"], "date": x["date"]} for k, x in group.items()],
        "bytes": raw.stat().st_size,
        "source": metadata.get("source") or run_batch._read_sidecar_capture_source(raw),
        "start": row.get("recording_start", ""),
    }
    return preview, uid, state, files, updates, sid, group


def _snapshot(files):
    result = {}
    for p in files:
        st = p.stat()
        result[str(p)] = (st.st_ino, st.st_size, st.st_mtime_ns)
    return result


def _write_changes(edits, files):
    """先在各自目录暂存文件，状态写入失败时原地恢复。"""
    suffix = ".deleting-" + uuid.uuid4().hex
    staged, previous = [], {}
    try:
        for path in files:
            if path.is_symlink() or not path.is_file():
                raise ValueError("文件已变化，请重新确认")
            temp = path.with_name("." + uuid.uuid4().hex + suffix)
            path.rename(temp)
            staged.append((path, temp))
        for path, data in edits.items():
            previous[path] = run_batch._safe_read_state(path) if path.exists() else None
            run_batch._atomic_write_json(path, data)
    except Exception:
        for path, temp in reversed(staged):
            temp.rename(path)
        for path, content in reversed(list(previous.items())):
            if content is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or run_batch._safe_read_state(path) != content:
                run_batch._atomic_write_json(path, content)
        raise
    for path, temp in staged:
        temp.unlink()


_previews = {}


def handle(root, params, *, commit):
    """等待用户核对范围后再提交，提交时重新核实内容和关联会话。"""
    key = params.get("key")
    if not isinstance(key, str):
        raise ValueError("请选择要删除的录音")
    if commit and (params.get("confirmed") is not True or not isinstance(params.get("token"), str)):
        raise ValueError("请先确认整份原音的删除范围")
    keep_text = params.get("keep_text", False)
    if type(keep_text) is not bool:
        raise ValueError("请选择是否保留会话文字")
    with run_batch._batch_lock(wait_seconds=2):
        plan, uid, state, files, edits, sid, group = _prepare(root, key)
        linked = [root / "episodes" / name for name in group]
        session_path = root / "config/sessions.json"
        if session_path.is_symlink():
            raise ValueError("会话记录位置异常")
        fingerprint = library.version({"root": str(root), "key": key, "uid": uid, "plan": plan,
                                       "snapshot": _snapshot(files + linked + ([session_path] if session_path.exists() else [])), "group": group})
        now = time.monotonic()
        for expired in [t for t, (_, deadline) in _previews.items() if now >= deadline]:
            _previews.pop(expired)
        if not commit:
            token = uuid.uuid4().hex
            _previews[token] = fingerprint, now + 300
            return {**plan, "token": token,
                    "scope": "永久删除 Voice Memory 中的整份原音、接收副本及待确认的试听片段。",
                    "kept": "保留胶囊、Apple 语音备忘录中的源文件，以及已导出的笔记和知识资料。"}
        if _previews.pop(params["token"], (None,))[0] != fingerprint:
            raise ValueError("录音已变化或确认已过期，请重新核对")
        if sid:
            device_path = credentials.get_notepin_dir() / "device_state.json"
            device = run_batch._safe_read_state(device_path)
            if device_path.is_symlink() or (device_path.exists() and not device):
                raise ValueError("设备设置需要检查，已取消删除")
            ids = device.setdefault("deleted_ids", [])
            if not isinstance(ids, list):
                raise ValueError("设备设置格式异常")
            if sid not in {str(i) for i in ids}:
                ids.append(sid)
            edits[device_path] = device
        marks_path = root / "config/voice_review.json"
        marks = run_batch._safe_read_state(marks_path)
        if set(marks).intersection(group):
            edits[marks_path] = {k: v for k, v in marks.items() if k not in group}
        if keep_text and group:
            sessions = library.load(root)
            for name in group:
                sessions.setdefault(name, {})["audio_deleted"] = True
            edits[session_path] = sessions
        if not keep_text:
            for filename in ("sessions.json", "organizer_jobs.json"):
                path = root / "config" / filename
                data = run_batch._safe_read_state(path)
                if set(data).intersection(group):
                    edits[path] = {k:v for k,v in data.items() if k not in group}
            files.extend(linked)
        state["processed_files"][uid] = {"status": "done", "user_deleted": True, "bytes": plan["bytes"],
                                        "purged_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
        edits[root / "config/state.json"] = state
        _write_changes(edits, files)
        if keep_text:
            return {"ok": True, "message": "已删除整份原音，保留会话文字"}
        try:
            for day in {obj["date"][:10] for obj in group.values() if obj["tier"] == "tier_3_personal_chat"}:
                if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", day):
                    continue
                if not run_batch.refresh_daily_ramblings_md(day=day):
                    daily = root / "ramblings" / f"{day}_每日碎碎念与闪念汇总.md"
                    if daily.is_file() and not daily.is_symlink():
                        text = daily.read_text()
                        if 'doc_type: "daily_ramblings_inbox"' in text and "<!-- AI_LOCKED -->" not in text:
                            daily.unlink()
            run_batch.refresh_index_md()
        except Exception:
            return {"ok": True, "warning": True, "message": "已删除原音和会话，待刷新本机索引"}
        return {"ok": True, "message": "已删除整份原音和关联会话"}
