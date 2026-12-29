"""会话整理后的人工核对。所有建议在本机生成，不更改用户批注。"""
from pathlib import Path
import re

import obsidian_sync
import run_batch
from dashboard import library


def _related(text, turns):
    return any(t["wall_time"] in text or any(
        t["text"][i:i + 5] in text for i in range(max(0, len(t["text"]) - 4))
    ) for t in turns)


def mark(root, path, old, new, selected, remaining, settings, backup):
    sessions = library.load(root)
    entry = sessions.get(path.name, {})
    agent = entry.get("agent", {})
    if not agent:
        return
    summary = agent.get("summary", "")
    # 其他发言仍使用旧姓名时，只对能定位到被改原话的句子给出建议。
    sentences = re.split(r"(?<=[。！？\n])", summary)
    after = "".join(s.replace(old, new) if not remaining or _related(s, selected) else s for s in sentences)
    if "summary" in entry or old not in summary or old == "我":
        after = summary
    citations = [k for k in agent.get("insights", []) if any(
        k.get("time") == t["wall_time"] and k.get("quote") and k["quote"] in t["text"] for t in selected)]
    marker = f"<!-- voice-memory:{run_batch.recording_id(path.name)} -->"
    pages = []
    if citations or after != summary:
        for doc in library.catalog(settings):
            if doc["key"].startswith(library.EXPERIENCE_PREFIXES) and marker in doc["body"] and (
                any(k["time"] in doc["body"] for k in citations) or
                after != summary and old in doc["body"]
            ):
                pages.append(doc["key"])
    if after == summary and not citations and not pages:
        return
    review = {"old": old, "new": new, "time": selected[0]["wall_time"], "pages": pages,
              "before": summary if after != summary else "", "after": after if after != summary else ""}
    entry.setdefault("speaker_review", []).append(review)
    target = root / "config/sessions.json"
    backup(target, "sessions")
    run_batch._atomic_write_json(target, sessions)


def resolve(root, path, params, settings, backup):
    with run_batch._batch_lock(wait_seconds=5):
        sessions = library.load(root)
        entry = sessions.get(path.name, {})
        reviews = entry.get("speaker_review", [])
        if not reviews or library.version(entry) != params.get("version"):
            raise ValueError("会话内容已变化，请重新核对")
        review = reviews[0]
        if params.get("action") not in ("keep", "apply"):
            raise ValueError("请选择核对结果")
        if params["action"] == "apply":
            agent = entry.get("agent", {})
            if review["after"] and (agent.get("summary") != review["before"] or "summary" in entry):
                raise ValueError("摘要已另行修改，请核对后选择保留当前内容")
            if review["pages"]:
                obs_cfg = settings.get("obsidian_sync") or {}
                index = Path(obs_cfg.get("decision_vault_index") or "").expanduser()
                exp_dir = library.inbox_experiences_dir(settings)
                marker = f"<!-- voice-memory:{run_batch.recording_id(path.name)} -->"
                correction = f"发言人更正 · {review['time']} 的发言人由 {review['old']} 更正为 {review['new']}。"
                for key in review["pages"]:
                    if key.startswith("experiences/") and exp_dir is not None:
                        dest = exp_dir.parent / key
                        valid_dir = not exp_dir.parent.is_symlink() and not exp_dir.is_symlink() and dest.parent == exp_dir
                    else:
                        dest = index.parent / key
                        valid_dir = index.is_absolute() and dest.parent == index.parent / "tacit-knowledge" and not dest.parent.is_symlink()
                    if not valid_dir:
                        raise ValueError("请检查知识库目录")
                    data = obsidian_sync._read(dest)
                    if not data or marker.encode() not in data:
                        raise ValueError("知识页已变化，请手动核对")
                    if correction.encode() not in data and not obsidian_sync._replace(
                        dest, data + ("\n\n" + correction + "\n").encode(), data
                    ):
                        raise ValueError("知识页正在编辑，请重试")
            if review["after"]:
                agent["summary"] = review["after"]
                for other in reviews[1:]:
                    if other["before"] == review["before"]:
                        other["before"] = review["after"]
                        other["after"] = other["after"].replace(review["old"], review["new"])
        reviews.pop(0)
        if not reviews:
            entry.pop("speaker_review", None)
        target = root / "config/sessions.json"
        backup(target, "sessions")
        run_batch._atomic_write_json(target, sessions)
    return {"ok": True}


def separate(root, path, params, backup):
    """移除备份关系，保留原有逐字稿、批注和分类。"""
    with run_batch._batch_lock(wait_seconds=5):
        meta, _ = run_batch._parse_frontmatter(path)
        if not meta.get("duplicate_of_episode") or meta["duplicate_of_episode"] != params.get("primary"):
            raise ValueError("关联已变化，请刷新会话")
        text = path.read_text()
        head, body = text.split("\n---\n", 1)
        head = re.sub(r"^duplicate_of_episode:.*$", 'duplicate_of_episode: ""', head, flags=re.M)
        head = re.sub(r"^auto_ignored_tier3:.*$", "auto_ignored_tier3: false", head, flags=re.M)
        body = re.sub(r"^- \*\*🔁 双端同场备份保护\*\*.*\n", "", body, count=1, flags=re.M)
        backup(path, "speech")
        run_batch._write_if_changed(path, head + "\n---\n" + body)
        if meta.get("tier") == "tier_3_personal_chat":
            run_batch.refresh_daily_ramblings_md(day=meta.get("date"))
        run_batch.refresh_index_md()
    return {"ok": True}
