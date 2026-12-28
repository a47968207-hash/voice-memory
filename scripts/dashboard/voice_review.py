"""只在本机比对待确认片段。临时特征只在本次复查中使用。"""
from __future__ import annotations

import datetime as dt
import logging
import subprocess
import threading
import time

import numpy as np

import run_batch
from dashboard import library


def clip_id(episode, meta, turns, turn):
    """发言、起止位置或原音关联变化时，旧的确认随之失效。"""
    idx = turn["index"]
    end = turns[idx + 1]["offset_sec"] if idx + 1 < len(turns) else meta.get("raw_offset_end_sec")
    return library.version([episode, meta.get("raw_audio_path"), meta.get("audio_uid"), idx,
                            turn["offset_sec"], end, turn["text"]])


def update_marks(root, episode, remove=(), add=None):
    """调用者持有批处理锁。仅保存会话文件名和已确认片段的摘要值。"""
    path = root / "config/voice_review.json"
    marks = run_batch._safe_read_state(path)
    tokens = [key for key in marks.get(episode, []) if key not in remove and key != add]
    if add:
        tokens.append(add)
    if tokens == marks.get(episode, []):
        return
    if tokens:
        marks[episode] = tokens
    else:
        marks.pop(episode, None)
    run_batch._atomic_write_json(path, marks)


def _unit(values):
    vector = np.asarray(values, dtype=np.float32)
    length = float(np.linalg.norm(vector))
    if vector.ndim != 1 or not np.isfinite(length) or length < 1e-8:
        raise ValueError("声纹特征无效")
    return vector / length


def voice_version(people):
    """仅在姓名或参与比对的声纹样本变化后，让原有复查结果失效。"""
    return library.version({name: entry.get("prototypes") or [entry.get("centroid")]
                            for name, entry in people.items()})


def compare(people, me, marked, pending, embed, settings):
    """分别比较档案和已确认片段，避免用同一份原音相互佐证。"""
    threshold = float(settings.get("auto_fill_cosine_threshold", 0.64))
    margin = float(settings.get("auto_fill_margin_threshold", 0.03))
    hint = float(settings.get("hint_cosine_threshold", 0.48))
    banks = {name: [_unit(p) for p in entry.get("prototypes") or [entry.get("centroid")] if p]
             for name, entry in people.items()}

    def scores(vector):
        return {name: max(float(vector @ p) for p in samples)
                for name, samples in banks.items() if samples}

    def extract(clip):
        try:
            vector, seconds = embed(clip)
            return _unit(vector), seconds
        except (ValueError, FileNotFoundError, subprocess.SubprocessError):
            return None, 0

    references = []
    usable = 0
    for clip in marked:
        vec, seconds = extract(clip)
        if vec is None:
            continue
        usable += 1
        matches = scores(vec)
        own = matches.pop(me, -1)
        lead = own - max(matches.values(), default=-1)
        # 已经被本人档案覆盖的声音无需再次登记。与他人难以区分时也不推荐。
        if hint <= own < threshold and lead >= margin:
            references.append((clip, vec, lead, seconds))

    suggestions = {}
    checked = 0
    for clip in pending:
        if not clip["raw_audio_exists"]:
            continue
        vec, _ = extract(clip)
        if vec is None:
            continue
        checked += 1
        matches = scores(vec)
        for ref, other, _, _ in references:
            if ref["source"] != clip["source"]:
                matches[me] = max(matches.get(me, -1), float(vec @ other))
        if not matches:
            continue
        name = max(matches, key=matches.get)
        best = matches.pop(name)
        if best >= threshold and best - max(matches.values(), default=-1) >= margin:
            suggestions[clip["key"]] = name

    # 仅推荐在另一份原音中也得到本人确认的声音。每组相近的片段只展示一份。
    candidates = []
    chosen = []
    for clip, vec, _, seconds in sorted(references, key=lambda item: item[2], reverse=True):
        if any(float(vec @ other) >= threshold for other in chosen):
            continue
        if any(clip["source"] != ref["source"] and float(vec @ other) >= threshold
               for ref, other, _, _ in references):
            candidates.append({**clip, "speech_seconds": seconds})
            chosen.append(vec)
    return {"pending": len(pending), "checked": checked, "marked": len(marked), "usable": usable,
            "suggestions": suggestions, "candidates": candidates, "profile": voice_version(people)}


class ReviewQueue:
    """连续标注后等待 30 秒。新标注到达时，舍弃旧任务的结果。"""
    def __init__(self, root, review, busy):
        self.root, self.review, self.busy = root, review, busy
        self.condition = threading.Condition()
        self.deadline = None
        self.revision = 0
        self.result = {}
        self.state = "idle"
        self.last_change = None
        self._voice_mtime = self._voice_version = None

    def schedule(self, delay=30):
        with self.condition:
            self.revision += 1
            self.deadline = time.monotonic() + delay
            self.state = "waiting"
            self.result = {}
            self.condition.notify()

    def status(self):
        with self.condition:
            return {"revision": self.revision, "state": self.state,
                    **{k: v for k, v in self.result.items() if k not in ("profile", "candidates", "suggestions")},
                    "count": len(self.result.get("suggestions", {})),
                    "available": len(self.result.get("candidates", []))}

    def results(self):
        with self.condition:
            return self.status(), self.result

    def _stamp(self):
        def mtime(path):
            try:
                return path.stat().st_mtime_ns
            except OSError:
                return 0
        profiles = self.root / "config/voiceprints.json"
        changed = mtime(profiles)
        if changed != self._voice_mtime:
            try:
                people = run_batch._safe_read_state(profiles).get("speakers") or {}
                self._voice_version = voice_version(people)
                self._voice_mtime = changed
            except (OSError, RuntimeError, TypeError, AttributeError):
                # 读取失败时保留原有重试机制，下次检查重新读取。
                self._voice_version = self._voice_mtime = None
        return mtime(self.root / "episodes"), self._voice_version, mtime(self.root / "config/voice_review.json")

    def loop(self):
        while True:
            with self.condition:
                stamp = self._stamp()
                if stamp != self.last_change and self.deadline is None:
                    self.schedule(0 if self.last_change is None else 30)
                self.last_change = stamp
                if self.deadline is None:
                    self.condition.wait(60)
                    continue
                delay = self.deadline - time.monotonic()
                if delay > 0 or self.busy():
                    self.condition.wait(delay if delay > 0 else 10)
                    continue
                revision, self.deadline = self.revision, None
                self.state = "running"
            try:
                result = self.review()
                result["checked_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                state = "done"
            except Exception:
                logging.exception("无法完成本地声音复查")
                result, state = {}, "error"
            with self.condition:
                if self.revision != revision or stamp != self._stamp():
                    continue
                self.state, self.result = state, result
                self.revision += 1
                try:
                    run_batch._atomic_write_json(self.root / "config/voice_review_status.json", self.status())
                except OSError:
                    logging.warning("无法保存声音复查统计")
