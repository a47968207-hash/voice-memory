"""会话的个人整理信息与只读知识库索引。"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
from urllib.parse import unquote

import run_batch

CATEGORIES = ("工作讨论", "闲谈与想法", "生活相关")
FOLDERS = {"tacit-knowledge": "隐性知识", "meetings": "会议纪要", "topics": "专题"}
EXPERIENCE_PREFIXES = ("experiences/", "tacit-knowledge/")
WAVE_LOCK = threading.BoundedSemaphore(2)


def inbox_experiences_dir(settings: dict) -> Path | None:
    raw = str((settings.get("obsidian_sync") or {}).get("voice_inbox_dir") or "").strip()
    if not raw:
        return None
    inbox = Path(raw).expanduser()
    if not inbox.is_absolute() or inbox.is_symlink():
        return None
    return inbox / "experiences"


def load(root: Path) -> dict:
    path = root / "config/sessions.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(x, dict) for x in data.values()):
        raise ValueError("会话记录格式异常，请检查 config/sessions.json")
    return data


def version(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


def extract(turns):
    """根据句中重复出现的词组选择一条代表性原话，等待后续人工整理。"""
    sentences = []
    for turn in turns:
        for text in re.split(r"(?<=[。！？])", turn["text"]):
            text = text.strip()
            if len(text) >= 8:
                sentences.append(text[:160])
    if not sentences:
        return next((t["text"] for t in turns if t["text"]), "")
    def terms(text):
        return set(re.findall(r"[A-Za-z][a-zA-Z0-9]+|[一-鿿]{2}", text))
    counts = Counter(w for text in sentences for w in terms(text))
    return max(sentences, key=lambda text: sum(min(6, counts[k]) for k in terms(text)) / (len(text) ** 0.68))


def describe(meta, turns, entry, groups=None):
    """人工修改始终优先。没有摘要时只显示可核对的原文或日程。"""
    kind = meta.get("episode_kind")
    category = CATEGORIES[1]
    labels = {groups[name] for name in (meta.get("speakers") or []) if groups and name in groups}
    if kind == "personal_rehab_session" or labels == {"生活相关"}:
        category = CATEGORIES[2]
    elif str(meta.get("tier", "")).startswith(("tier_1", "tier_2")) or kind in ("adhoc_work_chat", "scheduled_meeting"):
        category = CATEGORIES[0]
    suggested = entry.get("agent") or {}
    topic = entry.get("title") or suggested.get("title") or meta.get("topic") or meta.get("session_title")
    summary = entry.get("summary", suggested.get("summary") or meta.get("summary") or "")
    excerpt = "" if summary and topic else extract(turns)
    if not topic:
        topic = meta.get("matched_meeting_title") or excerpt[:24] or ("待整理的会话" if turns else "无文字的录音")
    return {
        "title": str(topic),
        "category": entry.get("category") or suggested.get("category") or category,
        "summary": summary,
        "excerpt": excerpt,
        "insights": suggested.get("insights", []),
        "note": entry.get("note", ""),
        "manual_links": entry.get("links", []),
        "has_summary": bool(summary),
        "version": version(entry),
    }


def patch(root, filename, params, documents, backup, *, agent=False):
    with run_batch._batch_lock(wait_seconds=10):
        data = load(root)
        entry = data.setdefault(filename, {})
        if not agent and params.get("version") != version(entry):
            raise ValueError("会话已在其他地方修改，请刷新后再保存")
        target = entry.setdefault("agent", {}) if agent else entry
        if agent and "insights" in params:
            target["insights"] = params["insights"]
        if agent and not all(str(params.get(key) or "").strip() for key in ("title", "category", "summary")):
            raise ValueError("请提供主题、分类和摘要")
        if "category" in params:
            if params["category"] not in CATEGORIES:
                raise ValueError("请选择有效的会话分类")
            target["category"] = params["category"]
        for key, limit in (("title", 100), ("summary", 2400), ("note", 16000)):
            if key in params and (not agent or key != "note"):
                text = str(params[key]).strip()
                if len(text) > limit or (key == "title" and (not text or "\n" in text)):
                    raise ValueError("请检查主题和文字长度")
                target[key] = text
        if not agent and "links" in params:
            known = {d["key"] for d in documents} | set(entry.get("links") or [])
            if not isinstance(params["links"], list) or any(item not in known for item in params["links"]):
                raise ValueError("知识条目已变化，请刷新后再试")
            target["links"] = list(dict.fromkeys(params["links"]))
        path = root / "config/sessions.json"
        backup(path, "sessions")
        run_batch._atomic_write_json(path, data)
    return {"ok": True, "version": version(entry)}


def _read_doc(path: Path) -> str:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _document_title(body: str, stem: str) -> str:
    """用正文一级标题显示资料名称，路径仍用于查找引用和保存关联。"""
    text = body.lstrip("\ufeff \t\r\n")
    if text.startswith("---\n"):
        text = re.sub(r"\A---\n.*?\n(?:---|\.\.\.)[ \t]*\n", "", text, count=1, flags=re.S)
    text = re.sub(r"\A(?:\s*<!--.*?-->)*\s*", "", text, flags=re.S)
    heading = re.match(r"#[ \t]+([^\n]+)", text)
    if heading:
        title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[1]).strip()
        title = re.sub(r"\\([\\*_<>\[\]`#|])", r"\1", title)
        if title:
            return title
    return re.sub(r"^\d{4}-\d\d-\d\d_", "", stem)


def catalog(settings):
    """读取正式知识库中的三类正文与前置收件箱中的单次录音经验卡片，忽略归档、嵌套目录和符号链接。"""
    index = (settings.get("obsidian_sync") or {}).get("decision_vault_index")
    docs = []
    if index:
        root = Path(index).expanduser().parent
        for folder, label in FOLDERS.items():
            directory = root / folder
            if directory.is_symlink() or not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md"), reverse=True):
                try:
                    body = _read_doc(path)
                except OSError:
                    continue
                if body:
                    docs.append({"key": f"{folder}/{path.name}", "kind": label,
                                 "title": _document_title(body, path.stem), "body": body})
    exp_dir = inbox_experiences_dir(settings)
    if exp_dir is not None and not exp_dir.is_symlink() and exp_dir.is_dir():
        for path in sorted(exp_dir.glob("*.md"), reverse=True):
            try:
                body = _read_doc(path)
            except OSError:
                continue
            if body:
                docs.append({"key": f"experiences/{path.name}", "kind": "录音经验",
                             "title": _document_title(body, path.stem), "body": body})
    return docs


def connect(items, docs):
    """按逐字稿文件名、旧版原始会议链接或明确的手工选择建立关联。"""
    names = {i["episode_filename"]: i for i in items if i["episode_filename"]}
    by_id = {run_batch.recording_id(name): item for name, item in names.items()}
    stamps = defaultdict(list)
    for name, item in names.items():
        stamps[name[:15]].append(name)
        item["links"] = {}
    citations = {}
    for doc in docs:
        key = doc["key"]
        refs = set()
        marker = re.search(r"<!-- voice-memory:([0-9a-f]{12}) -->", doc["body"])
        if marker and marker[1] in by_id and key.startswith(EXPERIENCE_PREFIXES):
            by_id[marker[1]]["links"][key] = "引用逐字稿"
        for raw in re.findall(r"\]\(([^)\n]+)\)|\[\[([^\]|\n]+)", doc["body"]):
            uri = unquote(raw[0] or raw[1]).split("#")[0]
            file = Path(uri).name
            if not file:
                continue
            if not file.endswith(".md"):
                file += ".md"
            refs.add(file)
            if file in names:
                names[file]["links"][key] = "引用逐字稿"
            elif "/01-raw-sync/" in uri and "/meetings/" in uri and len(stamps.get(file[:15], [])) == 1:
                names[stamps[file[:15]][0]]["links"][key] = "同一录音时间"
        citations[key] = refs
    for item in names.values():
        linked = item["links"]
        meeting_files = {Path(k).name for k in linked if k.startswith("meetings/")}
        for key, refs in citations.items():
            if key.startswith(EXPERIENCE_PREFIXES) and meeting_files & refs:
                linked.setdefault(key, "引用相关纪要")
        for key in item["manual_links"]:
            if key in citations:
                linked.setdefault(key, "手动关联")


@lru_cache(maxsize=60)
def waveform(binary: str, path: str, modified: int, start: float, length: float) -> list[int]:
    """按播放区间计算实际音量，最多同时解码两个文件。"""
    import numpy as np

    if length <= 0:
        return []
    with WAVE_LOCK:
        args = [binary, "-nostdin", "-v", "error", "-ss", str(start), "-i", path,
                "-t", str(length), "-ac", "1", "-ar", "2000", "-f", "s16le", "pipe:1"]
        try:
            raw = subprocess.run(args, capture_output=True, check=True, timeout=45).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        samples = np.frombuffer(raw, dtype="<i2")
        if len(samples) < 128:
            return []
        bars = []
        for part in np.array_split(samples, 128):
            # 取短时平均音量的高分位值，降低孤立噪声的影响。
            frame = min(80, len(part))
            energy = np.abs(part[:len(part) // frame * frame].astype(np.float32)).reshape(-1, frame).mean(axis=1)
            bars.append(np.percentile(energy, 80))
        peak = max(1.0, np.percentile(bars, 98))
        return np.rint(100 * np.sqrt(np.clip(np.asarray(bars) / peak, 0, 1))).astype(int).tolist()
