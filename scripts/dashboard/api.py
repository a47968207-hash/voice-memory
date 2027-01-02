#!/usr/bin/env python3
"""
Voice Memory 本地统一仪表盘受控后端接口 (scripts/dashboard/api.py)

运行模式：
1. 常驻管道模式（供原生 `Voice Memory.app` 通过 stdin/stdout JSON-RPC 调用，不开放本地 TCP 端口）：
   `.venv/bin/python scripts/dashboard/api.py --serve`
2. 单次命令行调试模式：
   `.venv/bin/python scripts/dashboard/api.py --call dashboard.bootstrap`
   `.venv/bin/python scripts/dashboard/api.py --call episodes.get --params '{"episode_filename":"..."}'`

核心安全不变量：
- 转写模型只在本机运行。用户开启 Antigravity 整理后，另行提交新会话的文字。转写默认设置 `HF_HUB_OFFLINE=1`、`HF_HUB_DISABLE_TELEMETRY=1`。
- 私钥与向量不外泄：绝不向前端暴露 `.pem` 私钥、`SN_SIG`、`BIND_TOKEN` 或 `voiceprints.json` 内的 192 维浮点向量。
- 严格防声纹库污染：匿名说话人区分「仅改本段名称（不入库）」「确认同意并写入长期声纹库」「忽略外人/讲师」三路独立动作。
- 并发互斥与乐观校验：所有状态写入均走 `run_batch._batch_lock`，修改前自动备份 `state.json` / `voiceprints.json` / `hotwords.json`。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

SCRIPT_DIR = Path(__file__).resolve().parent.parent
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", SCRIPT_DIR.parent))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import glossary
import speaker_profile
from dashboard import followup, library, autosync, organize, scheduler, recording_delete, apple_check, voice_review
import obsidian_sync  # noqa: E402
import run_batch  # noqa: E402
import speaker_cli  # noqa: E402
import sync_openpin  # noqa: E402
import sync_voice_memos  # noqa: E402
from notepin import (  # noqa: E402
    abort_ble_sync,
    connect_notepin,
    disconnect_notepin,
    export_pairing_file,
    get_driver_status,
    get_notepin_dir,
    get_sync_progress,
    import_pairing_file,
    list_notepin_files,
    migrate_from_openpin,
    scan_notepin_devices,
    set_notepin_find_my,
    sync_notepin_ble,
)
from notepin import wifi_transfer
from notepin.wifi_transfer import sync_notepin_wifi_manual  # noqa: E402

SH_TZ = ZoneInfo("Asia/Shanghai")
SETTINGS_PATH = VAULT_ROOT / "config" / "settings.json"
STATE_PATH = VAULT_ROOT / "config" / "state.json"
VOICEPRINTS_PATH = VAULT_ROOT / "config" / "voiceprints.json"
PENDING_PATH = VAULT_ROOT / "config" / "pending_speakers.json"
HOTWORDS_PATH = VAULT_ROOT / "config" / "hotwords.json"
FFMPEG = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"

VALID_TIERS = run_batch.VALID_TIERS

TIER_LABELS = {
    "tier_1_decision": "档位 1 · 会议与工作讨论",
    "tier_2a_lecture": "档位 2A · 外部讲座与分享",
    "tier_2b_tutorial": "档位 2B · 实操培训与教程",
    "tier_3_personal_chat": "档位 3 · 个人碎碎念与日常交谈",
    "tier_pending_calendar": "待核实暂存保护",
    "tier_4_ambient_delete": "档位 4 · 纯环境杂音隔离",
}

_TURN_LINE_RE = re.compile(
    r"^- \*\*\[(?P<wall>\d{2}:\d{2}:\d{2})\s*·\s*原音\+(?P<offset>\d{2}:\d{2}(?::\d{2})?)\]\s*(?P<speaker>[^*]+?)\*\*：(?P<text>.*)$"
)
_ANON_SPEAKER_RE = re.compile(r"^(?:未标记说话人\d+|待确认说话人_[^\s\]]+|说话人\d+)$")

_jobs_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}


def _now_iso() -> str:
    return dt.datetime.now(SH_TZ).isoformat(timespec="seconds")


def _load_settings() -> Dict[str, Any]:
    if not SETTINGS_PATH.exists():
        return {}
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))


def _parse_offset_str(off_s: str) -> float:
    parts = [int(x) for x in off_s.strip().split(":")]
    if len(parts) == 3:
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    return 0.0


def _backup_config_file(path: Path, prefix: str) -> Optional[Path]:
    if not path.exists() or path.stat().st_size == 0:
        return None
    bdir = get_notepin_dir().parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(bdir, 0o700)
    except OSError:
        pass
    stamp = dt.datetime.now(SH_TZ).strftime("%Y%m%d_%H%M%S_%f")
    dst = bdir / f"{prefix}_{stamp}{path.suffix}"
    shutil.copy2(path, dst)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    return dst


def _validate_episode_path(episode_filename: str) -> Path:
    name = str(episode_filename or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name or not name.endswith(".md"):
        raise ValueError(f"非法的切片文件名: {episode_filename}")
    path = VAULT_ROOT / "episodes" / name
    if path.is_symlink():
        raise ValueError("请从会话列表选择原始逐字稿")
    p = path.resolve()
    ep_root = (VAULT_ROOT / "episodes").resolve()
    if p.parent != ep_root or not p.exists():
        raise FileNotFoundError(f"未找到逐字稿切片: {name}")
    return p


def _load_obsidian_ledger(settings: Dict[str, Any]) -> Tuple[Optional[Path], Dict[str, str]]:
    obs_cfg = settings.get("obsidian_sync") or {}
    if not obs_cfg.get("enabled", False):
        return None, {}
    target_str = str(obs_cfg.get("voice_inbox_dir") or "").strip()
    if not target_str:
        return None, {}
    root = Path(target_str).expanduser()
    if not root.exists():
        return root, {}
    try:
        resolved = root.resolve()
        digest = hashlib.sha256(os.fsencode(resolved)).hexdigest()
        ledger_p = VAULT_ROOT / "config" / f"obsidian-{digest}.json"
        if ledger_p.exists():
            obj = json.loads(ledger_p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return resolved, obj
        return resolved, {}
    except Exception:
        return None, {}


def _check_obsidian_key_status(obs_root: Optional[Path], ledger: Dict[str, str], rel_key: str) -> str:
    if obs_root is None:
        return "disabled"
    target = obs_root / rel_key
    if target.is_symlink() or target.parent.is_symlink():
        return "handwritten_preserved"
    if not target.exists():
        return "not_synced"
    try:
        cur_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        return "not_synced"
    conflict_dir = obs_root / "待合并" / Path(rel_key).parent
    stem_prefix = Path(rel_key).stem[:48] + "-"
    if conflict_dir.exists() and any(f.name.startswith(stem_prefix) for f in conflict_dir.glob("*.md")):
        return "conflict_pending_merge"
    rec_hash = ledger.get(rel_key)
    if rec_hash and rec_hash != cur_hash:
        return "handwritten_preserved"
    local = VAULT_ROOT / ("episodes" if rel_key.startswith("transcripts/") else Path(rel_key).parent) / Path(rel_key).name
    if local.is_file() and not local.is_symlink() and run_batch._sha256(local) != cur_hash:
        return "outdated" if rec_hash else "handwritten_preserved"
    return "synced"


def _parse_dialogue_turns(body: str) -> List[Dict[str, Any]]:
    dlg = run_batch._extract_dialogue_body(body)
    turns: List[Dict[str, Any]] = []
    for raw_ln in dlg.splitlines():
        m = _TURN_LINE_RE.match(raw_ln.strip())
        if not m:
            continue
        spk_raw = m.group("speaker").strip()
        is_vip = "[★重点标记]" in spk_raw
        clean_spk = spk_raw.replace("[★重点标记]", "").strip()
        off_str = m.group("offset")
        off_sec = _parse_offset_str(off_str)
        turns.append(
            {
                "index": len(turns),
                "wall_time": m.group("wall"),
                "offset_str": off_str,
                "offset_sec": off_sec,
                "speaker": clean_spk,
                "is_vip": is_vip,
                "is_anonymous": bool(_ANON_SPEAKER_RE.match(clean_spk)),
                "text": m.group("text").strip(),
            }
        )
    return turns


_infer_episode_tier = run_batch.infer_episode_tier


def _episode_display_title(meta: Dict[str, Any], stem: str) -> str:
    ev_title = str(meta.get("matched_meeting_title") or "").strip()
    if ev_title:
        return ev_title
    kind = str(meta.get("episode_kind") or "")
    tier = _infer_episode_tier(meta, stem)
    if kind == "personal_rehab_session":
        return "个人康复与日常交流记录"
    if tier == "tier_3_personal_chat":
        if kind == "solo_rambling_work":
            return "个人独白碎碎念 · 工作复盘与思考"
        if kind == "solo_rambling_idea":
            return "个人独白碎碎念 · 灵感与待办"
        return "我参与的日常交谈"
    if tier in ("tier_2a_lecture", "tier_2b_tutorial"):
        parts = stem.split("_", 4)
        if len(parts) >= 5 and parts[-1]:
            return parts[-1]
        if len(parts) >= 3 and not parts[2].isdigit():
            return "_".join(parts[2:])
        return f"{'外部讲座分享' if tier == 'tier_2a_lecture' else '实操培训课程'} ({stem[11:20]})"
    if tier == "tier_4_ambient_delete":
        return "纯环境杂音隔离片段"
    if tier == "tier_pending_calendar":
        return "待核实暂存保护片段"
    parts = stem.split("_", 4)
    return parts[-1] if len(parts) >= 5 else stem


# ---------------------------------------------------------------------------
# Page 1: Recordings Overview
# ---------------------------------------------------------------------------


_transcripts = {}


def search_transcripts(query):
    """仅返回命中处上下文。索引与当前列表一起重建，不生成逐字稿副本文件。"""
    q = str(query or "").strip().lower()
    if not q:
        return {}
    hits = {}
    for name, (original, lower) in _transcripts.items():
        pos = lower.find(q)
        if pos >= 0:
            hits[name] = original[max(0, pos - 24):pos + len(q) + 60]
    return hits


def api_recordings_list() -> Dict[str, Any]:
    global _transcripts
    transcripts = {}
    settings = _load_settings()
    state = run_batch._safe_read_state(STATE_PATH)
    obs_root, obs_ledger = _load_obsidian_ledger(settings)
    sessions = library.load(VAULT_ROOT)
    jobs = run_batch._safe_read_state(VAULT_ROOT / "config/organizer_jobs.json")
    name_groups = api_hotwords_get()["person_groups"]
    documents = library.catalog(settings)
    processed_map: Dict[str, Any] = state.get("processed_files") or {}
    by_path = {row["archived_path"]: uid for uid, row in processed_map.items() if row.get("archived_path")}
    pages = {doc["key"]: doc["body"] for doc in documents if doc["key"].startswith(library.EXPERIENCE_PREFIXES)}

    mt_by_ep_ref: Dict[str, List[str]] = {}
    mt_dir = VAULT_ROOT / "meetings"
    if mt_dir.exists():
        for mtf in mt_dir.glob("*.md"):
            mmeta, _ = run_batch._parse_frontmatter(mtf)
            ep_ref = str(mmeta.get("episode_ref") or "")
            if ep_ref:
                mt_by_ep_ref.setdefault(ep_ref, []).append(f"meetings/{mtf.name}")

    items: List[Dict[str, Any]] = []
    referenced_hashes: set[str] = set()
    referenced_paths = set()
    actual_counts = {}
    tier_counts: Dict[str, int] = {k: 0 for k in VALID_TIERS}

    ep_dir = VAULT_ROOT / "episodes"
    if ep_dir.exists():
        for epf in sorted(ep_dir.glob("*.md"), reverse=True):
            meta, body = run_batch._parse_frontmatter(epf)
            auid = str(by_path.get(meta.get("raw_audio_path")) or meta.get("audio_uid") or "")
            if auid:
                referenced_hashes.add(auid)
                actual_counts[auid] = actual_counts.get(auid, 0) + 1
            if meta.get("raw_audio_path"):
                referenced_paths.add(meta["raw_audio_path"])
            tier = _infer_episode_tier(meta, epf.stem)
            tier_counts[tier] = tier_counts.get(tier, 0) + 1
            cap_src = run_batch._infer_meta_capture_source(meta) or "external_inbox"
            raw_rel = str(meta.get("raw_audio_path") or "")
            raw_p = (VAULT_ROOT / raw_rel) if raw_rel else None
            raw_exists = bool(raw_p and raw_p.exists())
            raw_bytes = raw_p.stat().st_size if raw_exists and raw_p else 0

            rel_ep = f"episodes/{epf.name}"
            meetings = mt_by_ep_ref.get(rel_ep, [])
            mt_rel = meetings[0] if meetings else ""
            date_s = str(meta.get("date") or epf.name[:10])[:10]
            keys = run_batch.export_keys(meta, epf.name, mt_rel)
            if mt_rel and mt_rel in keys:
                keys.extend(meetings[1:])
            exports = {key: _check_obsidian_key_status(obs_root, obs_ledger, key) for key in keys}
            obs_st = "duplicate_backup" if meta.get("duplicate_of_episode") else "local_only"
            if exports:
                obs_st = next((status for status in ("not_synced", "conflict_pending_merge", "handwritten_preserved",
                              "outdated", "disabled") if status in exports.values()), "synced")

            turns = _parse_dialogue_turns(body)
            job = jobs.get(epf.name, {})
            progress = {k: job[k] for k in ("citations", "knowledge", "summary", "page", "unverified", "error") if k in job}
            if not progress.get("knowledge") and sessions.get(epf.name, {}).get("agent", {}).get("insights"):
                marker = f"<!-- voice-memory:{run_batch.recording_id(epf.name)} -->"
                linked = next((key for key, text in pages.items() if marker in text), "")
                progress.update(knowledge="written" if linked else "available", page=linked)
            if job.get("knowledge") == "written" and (
                    f"<!-- voice-memory:{run_batch.recording_id(epf.name)} -->" not in pages.get(job.get("page"), "")):
                progress["knowledge"] = "missing"
            if not (processed_map.get(auid, {}).get("user_deleted") or sessions.get(epf.name, {}).get("audio_deleted")):
                text = "\n".join(t["text"] for t in turns)
                lower = text.lower()
                transcripts[epf.name] = (text, text if text == lower else lower)
            preview_txt = " / ".join(f"{t['speaker']}：{t['text'][:42]}" for t in turns[:2])

            items.append(
                {
                    "item_type": "episode", "progress": progress,
                    "signature": library.version({"turns": turns}),
                    "speaker_review": sessions.get(epf.name, {}).get("speaker_review", []),
                    "id": str(meta.get("episode_id") or epf.stem),
                    "episode_filename": epf.name,
                    **library.describe({**meta, "tier": tier}, turns, sessions.get(epf.name, {}), name_groups),
                    "date": date_s,
                    "wall_start": str(meta.get("wall_start") or ""),
                    "wall_end": str(meta.get("wall_end") or ""),
                    "speech_seconds": round(float(meta.get("speech_seconds") or 0.0), 1),
                    "source": cap_src,
                    "transcribe_status": "done",
                    "tier": tier,
                    "tier_label": TIER_LABELS.get(tier, tier),
                    "episode_kind": str(meta.get("episode_kind") or ""),
                    "manual_tier_override": bool(meta.get("manual_tier_override")),
                    "duplicate_of_episode": str(meta.get("duplicate_of_episode") or ""),
                    "speakers": meta.get("speakers") if isinstance(meta.get("speakers"), list) else [],
                    "vip_speakers": meta.get("vip_speakers") if isinstance(meta.get("vip_speakers"), list) else [],
                    "pins_count": int(meta.get("hardware_pins_count") or 0),
                    "turns_count": len(turns),
                    "preview_text": preview_txt,
                    "obsidian_status": obs_st, "exports": exports,
                    "meeting_doc": mt_rel,
                    "user_deleted": bool(processed_map.get(auid, {}).get("user_deleted") or sessions.get(epf.name, {}).get("audio_deleted")),
                    "raw_audio_rel": raw_rel,
                    "raw_audio_exists": raw_exists,
                    "raw_audio_bytes": raw_bytes,
                    "raw_offset_start_sec": float(meta.get("raw_offset_start_sec") or 0.0),
                    "raw_offset_end_sec": float(meta.get("raw_offset_end_sec") or 0.0),
                }
            )

    # Inbox queued files
    inbox_dir = VAULT_ROOT / "inbox"
    if inbox_dir.exists():
        for p in sorted(inbox_dir.iterdir(), reverse=True):
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in run_batch.AUDIO_EXTS and not p.name.startswith("."):
                if any(r.get("user_deleted") and r.get("bytes") == p.stat().st_size for r in processed_map.values()):
                    if processed_map.get(run_batch._sha256(p), {}).get("user_deleted"):
                        continue
                rec_st, _ = run_batch.resolve_recording_start(p)
                src = run_batch._read_sidecar_capture_source(p)
                items.append(
                    {
                        "item_type": "queued_audio",
                        "id": f"inbox::{p.name}",
                        "episode_filename": "",
                        "title": p.stem,
                        "date": rec_st.strftime("%Y-%m-%d"),
                        "wall_start": rec_st.strftime("%Y-%m-%d %H:%M:%S"),
                        "wall_end": "",
                        "speech_seconds": 0.0,
                        "source": src,
                        "transcribe_status": "pending",
                        "tier": "",
                        "tier_label": "待本地转写与分流",
                        "episode_kind": "",
                        "manual_tier_override": False,
                        "duplicate_of_episode": "",
                        "speakers": [],
                        "vip_speakers": [],
                        "pins_count": 0,
                        "turns_count": 0,
                        "preview_text": "已同步至 inbox/，点击「立即转写待办录音」即可离线生成逐字稿。",
                        "obsidian_status": "pending",
                        "meeting_doc": "",
                        "raw_audio_rel": f"inbox/{p.name}",
                        "raw_audio_exists": True,
                        "raw_audio_bytes": p.stat().st_size,
                        "raw_offset_start_sec": 0.0,
                        "raw_offset_end_sec": 0.0,
                    }
                )

    # Unimported local Voice Memos or NotePin S files past current watermarks
    vm_wm = float(state.get("voice_memos_watermark_ts") or 0.0)
    vm_synced = state.get("voice_memos_synced") or {}
    if vm_wm > 0:
        st_vm, vm_items = sync_voice_memos.discover_voice_memos()
        if st_vm == "ok":
            known_names = {v.get("original_filename") for v in vm_synced.values() if isinstance(v, dict)}
            for v in vm_items:
                if (v["uid"] not in vm_synced and v["filename"] not in vm_synced
                        and v["filename"] not in known_names and v["start_ts"] >= vm_wm):
                    items.append(
                        {
                            "item_type": "unimported_source",
                            "id": f"vm::{v['uid']}",
                            "episode_filename": "",
                            "title": f"语音备忘录新录音 · {v.get('custom_title') or v['filename']}",
                            "date": v["start_iso"][:10],
                            "wall_start": v["start_iso"].replace("T", " ")[:19],
                            "wall_end": "",
                            "speech_seconds": round(float(v.get("db_duration") or 0.0), 1),
                            "source": "apple_voice_memos",
                            "transcribe_status": "pending",
                            "tier": "",
                            "tier_label": "发现新手机录音（待入箱转写）",
                            "episode_kind": "",
                            "manual_tier_override": False,
                            "duplicate_of_episode": "",
                            "speakers": [],
                            "vip_speakers": [],
                            "pins_count": 0,
                            "turns_count": 0,
                            "preview_text": "检测到 macOS 语音备忘录新文件，运行本地转写将自动通过 APFS 零占盘克隆处理。",
                            "obsidian_status": "pending",
                            "meeting_doc": "",
                            "raw_audio_rel": "",
                            "raw_audio_exists": True,
                            "raw_audio_bytes": v["path"].stat().st_size if v["path"].exists() else 0,
                            "raw_offset_start_sec": 0.0,
                            "raw_offset_end_sec": 0.0,
                        }
                    )

    op_wm = float(state.get("openpin_watermark_ts") or 0.0)
    op_synced = state.get("openpin_synced") or {}
    st_op, op_items, _ = sync_openpin.discover_openpin_recordings(settings=settings)
    if st_op == "ok":
        for o in op_items:
            if o["sid"] not in op_synced and o["filename"] not in op_synced and (op_wm == 0.0 or o["start_ts"] >= op_wm):
                items.append(
                    {
                        "item_type": "unimported_source",
                        "id": f"pin::{o['sid']}",
                        "episode_filename": "",
                        "title": f"NotePin S 新录音 · {o.get('custom_title') or o['filename']}",
                        "date": o["start_iso"][:10],
                        "wall_start": o["start_iso"].replace("T", " ")[:19],
                        "wall_end": "",
                        "speech_seconds": round(float(o.get("verified_duration_sec") or 0.0), 1),
                        "source": "openpin_notepin_s",
                        "transcribe_status": "pending",
                        "tier": "",
                        "tier_label": "胶囊已传回本机（待转写）",
                        "episode_kind": "",
                        "manual_tier_override": False,
                        "duplicate_of_episode": "",
                        "speakers": [],
                        "vip_speakers": [],
                        "pins_count": len(o.get("pins_sec") or []),
                        "turns_count": 0,
                        "preview_text": "NotePin S 音频已解密落盘，点击「立即转写待办录音」即可生成逐字稿。",
                        "obsidian_status": "pending",
                        "meeting_doc": "",
                        "raw_audio_rel": "",
                        "raw_audio_exists": True,
                        "raw_audio_bytes": o["path"].stat().st_size if o["path"].exists() else 0,
                        "raw_offset_start_sec": 0.0,
                        "raw_offset_end_sec": 0.0,
                    }
                )

    # 已归档原音也可以独立于逐字稿显示。
    for uid, row in recording_delete.untracked(VAULT_ROOT, processed_map, referenced_paths).items():
        processed_map[uid] = row
    mismatches = [{"uid": uid, "date": row.get("recording_start", ""), "expected": row["episodes_count"],
                   "actual": actual_counts.get(uid, 0)} for uid, row in processed_map.items()
                  if not row.get("user_deleted") and row.get("status") == "done" and
                  row.get("episodes_count", 0) != actual_counts.get(uid, 0) and "episodes_count" in row]
    for f_hash, pinfo in processed_map.items():
        if f_hash in referenced_hashes or pinfo.get("archived_path") in referenced_paths or pinfo.get("user_deleted"):
            continue
        st_val = str(pinfo.get("status") or "")
        if st_val in ("in_progress", "failed", "done") or pinfo.get("tier4_preview_only"):
            arch_rel = str(pinfo.get("archived_path") or "")
            arch_p = (VAULT_ROOT / arch_rel) if arch_rel else None
            ex = bool(arch_p and arch_p.is_file() and not arch_p.is_symlink() and
                      arch_p.resolve().is_relative_to((VAULT_ROOT / "archive_audio").resolve()))
            if not ex:
                continue
            rec_s = str(pinfo.get("recording_start") or "")
            is_t4 = bool(pinfo.get("tier4_preview_only"))
            if is_t4:
                tier_counts["tier_4_ambient_delete"] = tier_counts.get("tier_4_ambient_delete", 0) + 1
            items.append(
                {
                    "item_type": "processed_audio_only",
                    "id": f"audio::{f_hash[:12]}",
                    "episode_filename": "",
                    "title": f"{rec_s[11:16]} 的录音" if rec_s else "本地录音",
                    "retry_at": pinfo.get("retry_at"), "failure_stage": pinfo.get("failure_stage"),
                    "attempts": pinfo.get("attempts", 0),
                    "date": rec_s[:10],
                    "wall_start": rec_s,
                    "wall_end": "",
                    "speech_seconds": 0.0,
                    "source": run_batch._read_sidecar_capture_source(arch_p),
                    "transcribe_status": "skipped" if st_val == "done" else st_val,
                    "tier": "tier_4_ambient_delete" if is_t4 else "",
                    "tier_label": "已留存",
                    "episode_kind": "ambient_noise" if is_t4 else "",
                    "manual_tier_override": False,
                    "duplicate_of_episode": "",
                    "speakers": [],
                    "vip_speakers": [],
                    "pins_count": 0,
                    "turns_count": 0,
                    "preview_text": "",
                    "obsidian_status": "local_only",
                    "meeting_doc": "",
                    "raw_audio_rel": arch_rel,
                    "raw_audio_exists": ex,
                    "raw_audio_bytes": arch_p.stat().st_size if ex and arch_p else 0,
                    "raw_offset_start_sec": 0.0,
                    "raw_offset_end_sec": 0.0,
                }
            )

    library.connect(items, documents)
    _transcripts = transcripts
    items.sort(key=lambda x: (x.get("wall_start") or x.get("date") or ""), reverse=True)
    pending_cnt = sum(1 for x in items if x["transcribe_status"] in ("pending", "in_progress", "failed"))
    episode_cnt = sum(1 for x in items if x["item_type"] == "episode")

    return {
        "summary": {
            "total_items": len(items),
            "episodes_count": episode_cnt,
            "cleanup_pending": recording_delete.journal(VAULT_ROOT).exists(),
            "pending_count": pending_cnt, "archive_differences": mismatches,
            "tier_counts": tier_counts,
        },
        "transcript_search": True,
        "items": items,
        "documents": documents,
    }


# ---------------------------------------------------------------------------
# Page 2: Full Transcript Reader, Audio Resolution & Manual Tier Override
# ---------------------------------------------------------------------------


def _playback_ranges(meta, turns, audio_duration):
    """每个区间使用原音的绝对秒数。旧会话仅保留了开始时间的整数部分。"""
    start = max(0.0, float(meta.get("raw_offset_start_sec") or 0))
    end = float(meta.get("raw_offset_end_sec") or audio_duration or 0)
    if audio_duration > 0:
        end = min(end, audio_duration)
    ranges = meta.get("turn_audio_ranges")
    offsets = [turn["offset_sec"] for turn in turns]
    try:
        exact = (isinstance(ranges, list) and len(ranges) == len(turns) and
                 all(0 <= a < b <= end + 0.05 and offsets[i] <= a <= offsets[i] + 1
                     and (not i or a >= ranges[i-1][0]) for i, (a, b) in enumerate(ranges)))
    except (TypeError, ValueError):
        exact = False
    clips = []
    for i, offset in enumerate(offsets):
        if exact:
            left, right = ranges[i]
            if i + 1 < len(turns) and ranges[i+1][0] > left:
                right = min(right, ranges[i+1][0])
        else:
            # 同一秒内的交接只能定位到这一秒。每段转写最长 45 秒，预留取整误差。
            left, right = offset, offset + 46
            if i + 1 < len(turns):
                right = min(right, max(offset + 1, offsets[i+1]))
        left, right = max(start, left), min(end, right)
        # 旧版原生播放器把不足 0.1 秒的时长当作连续播放。
        if 0 < right - left < 0.12:
            left = max(start, right - 0.12)
        clips.append([round(left, 3), round(right, 3)] if right - left > 0.105 else None)
    return clips


def api_episodes_get(episode_filename: str) -> Dict[str, Any]:
    epf = _validate_episode_path(episode_filename)
    meta, body = run_batch._parse_frontmatter(epf)
    turns = _parse_dialogue_turns(body)
    raw_rel = str(meta.get("raw_audio_path") or "")
    raw_p = (VAULT_ROOT / raw_rel).resolve() if raw_rel else None
    raw_exists = bool(raw_p and raw_p.exists() and VAULT_ROOT.resolve() in raw_p.parents)

    audio_dur = 0.0
    if raw_exists and raw_p:
        d = sync_openpin._probe_audio_duration(raw_p)
        audio_dur = round(float(d or 0.0), 2)

    rel_ep = f"episodes/{epf.name}"
    meeting_md_text = ""
    meeting_rel = ""
    mt_dir = VAULT_ROOT / "meetings"
    if mt_dir.exists():
        for mtf in mt_dir.glob("*.md"):
            mmeta, mbody = run_batch._parse_frontmatter(mtf)
            if str(mmeta.get("episode_ref") or "") == rel_ep:
                meeting_rel = f"meetings/{mtf.name}"
                meeting_md_text = mbody.strip()
                break

    tier = _infer_episode_tier(meta, epf.stem)
    return {
        "episode_filename": epf.name,
        "episode_id": str(meta.get("episode_id") or epf.stem),
        **library.describe({**meta, "tier": tier}, turns, library.load(VAULT_ROOT).get(epf.name, {}), api_hotwords_get()["person_groups"]),
        "date": str(meta.get("date") or epf.name[:10])[:10],
        "wall_start": str(meta.get("wall_start") or ""),
        "wall_end": str(meta.get("wall_end") or ""),
        "speech_seconds": round(float(meta.get("speech_seconds") or 0.0), 1),
        "source": run_batch._infer_meta_capture_source(meta) or "external_inbox",
        "tier": tier,
        "tier_label": TIER_LABELS.get(tier, tier),
        "episode_kind": str(meta.get("episode_kind") or ""),
        "manual_tier_override": bool(meta.get("manual_tier_override")),
        "duplicate_of_episode": str(meta.get("duplicate_of_episode") or ""),
        "matched_meeting_title": str(meta.get("matched_meeting_title") or ""),
        "calendar_status": str(meta.get("calendar_status") or ""),
        "speakers": meta.get("speakers") if isinstance(meta.get("speakers"), list) else [],
        "vip_speakers": meta.get("vip_speakers") if isinstance(meta.get("vip_speakers"), list) else [],
        "ai_focus_windows": meta.get("ai_focus_windows") if isinstance(meta.get("ai_focus_windows"), list) else [],
        "raw_audio_rel": raw_rel,
        "raw_audio_exists": raw_exists,
        "raw_audio_duration_sec": audio_dur,
        "raw_offset_start_sec": float(meta.get("raw_offset_start_sec") or 0.0),
        "raw_offset_end_sec": float(meta.get("raw_offset_end_sec") or 0.0),
        "meeting_rel": meeting_rel,
        "meeting_preview": meeting_md_text[:2000],
        "playback_ranges": _playback_ranges(meta, turns, audio_dur) if raw_exists else [],
        "turns": turns,
    }


def api_audio_resolve(
    episode_filename: str = "",
    raw_audio_rel: str = "",
    enroll_filename: str = "",
) -> Dict[str, Any]:
    """Internal audio path resolver used by Swift native AVAudioEngine (blocks arbitrary filesystem paths)."""
    if enroll_filename:
        fname = Path(enroll_filename).name
        mic_dir = (get_notepin_dir().parent / "mic_enroll").resolve()
        cand = (mic_dir / fname).resolve()
        if cand.parent != mic_dir or not cand.exists():
            raise FileNotFoundError(f"未找到录音样本: {fname}")
        dur = sync_openpin._probe_audio_duration(cand) or 0.0
        return {"audio_path": str(cand), "duration_sec": round(float(dur), 2)}

    if episode_filename:
        epf = _validate_episode_path(episode_filename)
        meta, _ = run_batch._parse_frontmatter(epf)
        raw_audio_rel = str(meta.get("raw_audio_path") or "")

    rel = str(raw_audio_rel or "").strip()
    if not rel or ".." in rel or rel.startswith("/"):
        raise ValueError("无效的相对音频路径")
    vault_res = VAULT_ROOT.resolve()
    cand = (vault_res / rel).resolve()
    allowed_roots = (vault_res / "archive_audio", vault_res / "inbox", vault_res / "clips")
    if not any(r == cand.parent or r in cand.parents for r in allowed_roots) or not cand.exists():
        raise FileNotFoundError(f"原音文件不存在: {rel}")
    dur = sync_openpin._probe_audio_duration(cand) or 0.0
    return {"audio_path": str(cand), "duration_sec": round(float(dur), 2)}


def _build_meeting_scaffold_from_episode_md(epf: Path, meta: Dict[str, Any], turns: List[Dict[str, Any]]) -> Path:
    date_str = str(meta.get("date") or epf.name[:10])[:10]
    ws = str(meta.get("wall_start") or "0000-00-00 00:00:00")
    we = str(meta.get("wall_end") or "0000-00-00 00:00:00")
    hm = ws[11:16].replace(":", "") if len(ws) >= 16 else "0000"
    auid = str(meta.get("audio_uid") or "000000")
    m_title = str(meta.get("matched_meeting_title") or "").strip() or _episode_display_title(meta, epf.stem)
    slug = run_batch._slugify(m_title)
    mt_dir = VAULT_ROOT / "meetings"
    mt_dir.mkdir(parents=True, exist_ok=True)
    mt_path = mt_dir / f"{date_str}_{hm}_01_{auid[:6]}_{slug}.md"

    spks = meta.get("speakers") if isinstance(meta.get("speakers"), list) else []
    vips = meta.get("vip_speakers") if isinstance(meta.get("vip_speakers"), list) else []
    rel_ep = f"episodes/{epf.name}"
    preview_lines = [
        f"  - **{t['speaker']}{' [★重点标记]' if t['is_vip'] else ''}**：{t['text']}"
        for t in turns[:12]
    ]
    lines = [
        "---",
        f'date: "{date_str}"',
        f'meeting_title: "{m_title}"',
        f'schedule_id: "{meta.get("matched_meeting_id", "")}"',
        'scheduled_window: "人工归入工作会议"',
        f'actual_talk_window: "{ws[11:16]}-{we[11:16]}"',
        f'episode_ref: "{rel_ep}"',
        f"vip_speakers: {json.dumps(vips, ensure_ascii=False)}",
        'status: "pending_agent_crystallize"',
        "---",
        "",
        f"# {m_title} 决议与行动纪要（{date_str}）",
        "",
        f"- **参会与涉及方**：{'、'.join(spks) if spks else '待补充'}",
        f"- **实际讨论时段**：`{ws[11:16]}–{we[11:16]}`（关联原话切片：`{rel_ep}`）",
        "- **核心结论摘要**：*[已由人工改档至档位 1，完整带时间戳原话已同步至 transcripts/ 目录]*",
        "",
        "## 一、核心定调与已拍板决议",
        "- *[待从关联原话切片提炼已敲定结论与落地方式]*",
        "",
        "## 二、待收敛议题与跟进事项",
        "- *[待补充]*",
        "",
        "---",
        f"### 附：前序关键原话速览（完整逐段记录见 `{rel_ep}`）",
        *preview_lines,
    ]
    mt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return mt_path


def api_episodes_set_tier(episode_filename: str, new_tier: str) -> Dict[str, Any]:
    if new_tier not in VALID_TIERS:
        raise ValueError(f"不支持的档位值: {new_tier}")
    epf = _validate_episode_path(episode_filename)

    with run_batch._batch_lock(wait_seconds=10.0):
        settings = _load_settings()
        state = run_batch._safe_read_state(STATE_PATH)
        meta, body = run_batch._parse_frontmatter(epf)
        old_tier = str(meta.get("tier") or "")
        ep_id = str(meta.get("episode_id") or epf.stem)
        auid = str(meta.get("audio_uid") or "")
        raw_start = int(round(float(meta.get("raw_offset_start_sec") or 0.0)))

        kind_map = {
            "tier_1_decision": "scheduled_meeting" if meta.get("matched_meeting_title") else "adhoc_work_chat",
            "tier_2a_lecture": "lecture",
            "tier_2b_tutorial": "tutorial",
            "tier_3_personal_chat": "solo_rambling_work"
            if str(meta.get("episode_kind") or "").startswith("solo_")
            else "informal_chat",
            "tier_pending_calendar": "pending_verify",
            "tier_4_ambient_delete": "ambient_noise",
        }
        new_kind = kind_map[new_tier]

        overrides = state.setdefault("manual_tier_overrides", {})
        ov_record = {"tier": new_tier, "episode_kind": new_kind, "updated_at": _now_iso()}
        overrides[ep_id] = ov_record
        if auid:
            overrides[f"{auid}:{raw_start}"] = ov_record
        run_batch._atomic_write_json(STATE_PATH, state)

        txt = epf.read_text(encoding="utf-8")
        if re.search(r'^tier:\s*".*"$', txt, flags=re.M):
            txt = re.sub(r'^tier:\s*".*"$', f'tier: "{new_tier}"', txt, count=1, flags=re.M)
        elif txt.startswith("---\n"):
            txt = txt.replace("---\n", f'---\ntier: "{new_tier}"\nepisode_kind: "{new_kind}"\nmanual_tier_override: true\n', 1)
        if re.search(r'^episode_kind:\s*".*"$', txt, flags=re.M):
            txt = re.sub(r'^episode_kind:\s*".*"$', f'episode_kind: "{new_kind}"', txt, count=1, flags=re.M)
        if re.search(r"^manual_tier_override:\s*.*$", txt, flags=re.M):
            txt = re.sub(r"^manual_tier_override:\s*.*$", "manual_tier_override: true", txt, count=1, flags=re.M)
        else:
            txt = txt.replace(f'tier: "{new_tier}"\n', f'tier: "{new_tier}"\nmanual_tier_override: true\n', 1)
        auto_ign = "true" if (new_tier == "tier_4_ambient_delete" or bool(meta.get("duplicate_of_episode"))) else "false"
        txt = re.sub(r"^auto_ignored_tier3:\s*.*$", f"auto_ignored_tier3: {auto_ign}", txt, count=1, flags=re.M)
        epf.write_text(txt, encoding="utf-8")

        rel_ep = f"episodes/{epf.name}"
        retired_keys: List[str] = []
        mt_dir = VAULT_ROOT / "meetings"
        existing_mts: List[Path] = []
        if mt_dir.exists():
            for mtf in mt_dir.glob("*.md"):
                mmeta, _ = run_batch._parse_frontmatter(mtf)
                if str(mmeta.get("episode_ref") or "") == rel_ep:
                    existing_mts.append(mtf)

        if new_tier == "tier_1_decision" and not existing_mts and not meta.get("duplicate_of_episode"):
            turns = _parse_dialogue_turns(body)
            _build_meeting_scaffold_from_episode_md(epf, meta, turns)
        elif old_tier == "tier_1_decision" and new_tier != "tier_1_decision":
            arch_scaf_dir = VAULT_ROOT / "config" / "archived_scaffolds"
            arch_scaf_dir.mkdir(parents=True, exist_ok=True)
            for mtf in existing_mts:
                mmeta, _ = run_batch._parse_frontmatter(mtf)
                if "pending" in str(mmeta.get("status") or ""):
                    shutil.move(str(mtf), str(arch_scaf_dir / mtf.name))
                    retired_keys.append(f"meetings/{mtf.name}")

        if new_tier in ("tier_3_personal_chat", "tier_4_ambient_delete", "tier_pending_calendar"):
            retired_keys.append(f"transcripts/{epf.name}")

        obs_retire = {"archived": [], "preserved": []}
        obs_cfg = settings.get("obsidian_sync") or {}
        if retired_keys and obs_cfg.get("enabled") and obs_cfg.get("voice_inbox_dir"):
            inbox_root = Path(str(obs_cfg["voice_inbox_dir"])).expanduser()
            obs_retire = obsidian_sync.retire_unedited(VAULT_ROOT, inbox_root, retired_keys)

        # Also clean up empty daily ramblings file if the last tier_3 episode of a date was moved away
        date_s = str(meta.get("date") or epf.name[:10])[:10]
        if old_tier == "tier_3_personal_chat" and new_tier != "tier_3_personal_chat":
            still_has_t3 = False
            for other in (VAULT_ROOT / "episodes").glob(f"{date_s}*.md"):
                om, _ = run_batch._parse_frontmatter(other)
                if om.get("tier") == "tier_3_personal_chat" and not om.get("auto_ignored_tier3"):
                    still_has_t3 = True
                    break
            if not still_has_t3:
                stale_ram = VAULT_ROOT / "ramblings" / f"{date_s}_每日碎碎念与闪念汇总.md"
                if stale_ram.exists():
                    stale_ram.unlink(missing_ok=True)
                    if obs_cfg.get("enabled") and obs_cfg.get("voice_inbox_dir"):
                        obsidian_sync.retire_unedited(
                            VAULT_ROOT,
                            Path(str(obs_cfg["voice_inbox_dir"])).expanduser(),
                            [f"ramblings/{stale_ram.name}"],
                        )

        run_batch.refresh_daily_ramblings_md()
        run_batch.refresh_index_md()
        obs_sync = run_batch.sync_outputs_to_obsidian_inbox(settings)

    return {
        "ok": True,
        "episode_filename": epf.name,
        "old_tier": old_tier,
        "new_tier": new_tier,
        "new_tier_label": TIER_LABELS.get(new_tier, new_tier),
        "obsidian_retired": obs_retire,
        "obsidian_sync": obs_sync,
    }


# ---------------------------------------------------------------------------
# Page 3: Local Voiceprints & Strict Anti-Pollution Speaker Actions
# ---------------------------------------------------------------------------


def _replace_speaker_structured_in_episode(epf: Path, old_label: str, new_name: str,
                                            is_vip: bool = False, turn_index=None) -> bool:
    """只改发言标签，保留每句原话和其他批注。"""
    meta, body = run_batch._parse_frontmatter(epf)
    turns = _parse_dialogue_turns(body)
    selected = [t for t in turns if t["speaker"] == old_label
                and (turn_index is None or t["index"] == turn_index)]
    if not selected or old_label == new_name:
        return False
    lines = epf.read_text(encoding="utf-8").splitlines()
    vip_suffix = " [★重点标记]" if is_vip else ""
    for t in selected:
        t["speaker"], t["is_vip"] = new_name, is_vip
    labels = list(dict.fromkeys(t["speaker"] for t in turns))
    vips = list(dict.fromkeys(t["speaker"] for t in turns if t["is_vip"]))
    if old_label not in labels:
        lines = [line for line in lines if f"`{old_label}` → 确认命令：" not in line]
    fm_end = lines.index("---", 1) if lines and lines[0] == "---" else 0
    for i in range(fm_end):
        for field, values in (("speakers", labels), ("vip_speakers", vips)):
            if lines[i].startswith(field + ":"):
                lines[i] = field + ": " + json.dumps(values, ensure_ascii=False)
    selected_indices = {t["index"] for t in selected}
    count = 0
    for i, line in enumerate(lines):
        match = _TURN_LINE_RE.match(line.strip())
        if not match:
            continue
        if count >= len(turns) or match["text"].strip() != turns[count]["text"]:
            raise ValueError("逐字稿结构已变化，请刷新后再试")
        if turns[count]["index"] in selected_indices:
            lines[i] = f"- **[{match['wall']} · 原音+{match['offset']}] {new_name}{vip_suffix}**：{match['text']}"
        count += 1
    if count != len(turns):
        raise ValueError("无法定位原发言，请刷新后再试")
    _backup_config_file(epf, "speech")
    run_batch._write_if_changed(epf, "\n".join(lines) + "\n")
    followup.mark(VAULT_ROOT, epf, old_label, new_name, selected, old_label in labels,
                  _load_settings(), _backup_config_file)
    for mtf in (VAULT_ROOT / "meetings").glob("*.md"):
        mm, _ = run_batch._parse_frontmatter(mtf)
        if mm.get("episode_ref") != f"episodes/{epf.name}" or mtf.is_symlink():
            continue
        original = mtf.read_text(encoding="utf-8")
        text = original
        for field, values in (("speakers", labels), ("vip_speakers", vips)):
            text = re.sub("^" + field + r": .*?$", lambda m: field + ": " + json.dumps(values, ensure_ascii=False), text, count=1, flags=re.M)
        if old_label not in labels:
            text = re.sub(rf"^(  - \*\*){re.escape(old_label)}(?:\s*\[★重点标记\])?(\*\*：)",
                          lambda m: m[1] + new_name + vip_suffix + m[2], text, flags=re.M)
            text = re.sub(r"^- \*\*参会与涉及方\*\*：.*$", lambda m: m[0].replace(old_label, new_name)
                          if new_name not in m[0] else m[0], text, flags=re.M)
        elif turn_index is not None:
            old = re.escape(old_label)
            content = re.escape(selected[0]["text"])
            pattern = rf"^(  - \*\*){old}(?:\s*\[★重点标记\])?(\*\*：{content})$"
            if len(re.findall(pattern, text, re.M)) == 1:
                text = re.sub(pattern, lambda m: m[1] + new_name + vip_suffix + m[2], text, flags=re.M)
        if text != original:
            _backup_config_file(mtf, "meeting")
            run_batch._write_if_changed(mtf, text)
    return True


def _merge_or_remove(p):
    """删除档案保留历史姓名。合并只更新来源档案对应的发言标签。"""
    source, target = p.get("name"), p.get("target")
    if p.get("confirmed") is not True:
        raise ValueError("请确认档案变更")
    with run_batch._batch_lock(wait_seconds=10):
        db = json.loads(VOICEPRINTS_PATH.read_text())
        people = db["speakers"]
        if source not in people or target == source or (target is not None and target not in people):
            raise ValueError("档案已变化，请刷新")
        if source == run_batch._resolve_self_display_name(people) and target is not None:
            raise ValueError("请保留本人档案作为合并目标")
        if p.get("version") != library.version(people[source]):
            raise ValueError("声纹样本已变化，请刷新后再试")
        _backup_config_file(VOICEPRINTS_PATH, "voiceprints")
        if source == run_batch._resolve_self_display_name(people):
            (VAULT_ROOT / "config/voice_review.json").unlink(missing_ok=True)
        old = people.pop(source)
        changed = []
        if target:
            current = people[target]
            if p.get("include_samples") is True:
                import numpy as np
                samples = (current.get("prototypes") or [current["centroid"]]) + (old.get("prototypes") or [old["centroid"]])
                current["prototypes"] = samples if target == run_batch._resolve_self_display_name(people) else samples[-5:]
                current["centroid"] = speaker_cli._l2_norm(np.mean(current["prototypes"], axis=0).tolist())
                current["samples_count"] = int(current.get("samples_count", 1)) + int(old.get("samples_count", 1))
                current["total_seconds"] = round(current.get("total_seconds", 0) + old.get("total_seconds", 0), 1)
                current["updated_at"] = _now_iso()
            for ep in (VAULT_ROOT / "episodes").glob("*.md"):
                if ep.is_symlink() or (p.get("only_episode") and ep.name != p["only_episode"]):
                    continue
                if _replace_speaker_structured_in_episode(ep, source, target, bool(current.get("vip_alert"))):
                    changed.append(ep.name)
            if p.get("only_episode") and not changed:
                raise ValueError("该场会话没有对应的姓名")
        run_batch._atomic_write_json(VOICEPRINTS_PATH, db)
        if HOTWORDS_PATH.exists():
            words = json.loads(HOTWORDS_PATH.read_text())
            _backup_config_file(HOTWORDS_PATH, "hotwords")
            words.update(glossary.build(words, db))
            run_batch._atomic_write_json(HOTWORDS_PATH, words)
        if changed:
            run_batch.refresh_daily_ramblings_md()
            run_batch.refresh_index_md()
            run_batch.sync_outputs_to_obsidian_inbox(_load_settings())
    return {"ok": True, "episodes": changed}


def _profile_suggestion(meta, session, turns, *, existing=False):
    title = (session.get("title") or (session.get("agent") or {}).get("title")
             or meta.get("topic") or meta.get("session_title") or meta.get("matched_meeting_title"))
    return speaker_profile.suggest((t["text"] for t in turns), title, meta.get("date"),
                                   "" if existing else "会话登记")


def _speaker_catalog():
    marks = run_batch._safe_read_state(VAULT_ROOT / "config/voice_review.json")
    marked = []
    vp_db = run_batch._load_voiceprints_db()
    speakers_map: Dict[str, Any] = vp_db.get("speakers") or {}
    state = run_batch._safe_read_state(STATE_PATH)
    ignored_set = set(state.get("ignored_anonymous_speakers") or [])

    enrolled: List[Dict[str, Any]] = []
    for name, info in speakers_map.items():
        is_self = (name == "我") or ("（我）" in str(name))
        enrolled.append(
            {
                "name": name,
                "version": library.version(info),
                "is_self": is_self,
                "samples_count": int(info.get("samples_count", 1)),
                "total_seconds": round(float(info.get("total_seconds", 0.0)), 1),
                "vip_alert": bool(info.get("vip_alert", False)),
                "tag": str(info.get("tag") or ""),
                "updated_at": str(info.get("updated_at") or ""),
            }
        )
    enrolled.sort(key=lambda x: (0 if x["is_self"] else (1 if x["vip_alert"] else 2), x["name"]))

    legacy = {s["name"] for s in enrolled if "profile_draft" not in speakers_map[s["name"]]
              and not {"role", "remark"}.issubset(speakers_map[s["name"]])}
    suggestions = {}
    self_name = run_batch._resolve_self_display_name(speakers_map)
    sessions = library.load(VAULT_ROOT)
    anonymous_items: List[Dict[str, Any]] = []
    ep_dir = VAULT_ROOT / "episodes"
    if ep_dir.exists():
        for epf in sorted(ep_dir.glob("*.md"), reverse=True):
            if epf.is_symlink():
                continue
            meta, body = run_batch._parse_frontmatter(epf)
            tier = _infer_episode_tier(meta, epf.stem)
            kind = str(meta.get("episode_kind") or "")
            if (
                tier in ("tier_4_ambient_delete", "tier_2a_lecture", "tier_2b_tutorial")
                or kind == "personal_rehab_session"
                or meta.get("duplicate_of_episode")
            ):
                continue
            raw_rel = str(meta.get("raw_audio_path") or "")
            turns = _parse_dialogue_turns(body)
            source = library.version(raw_rel)
            try:
                audio = _archived_audio(raw_rel)
                stat = audio.stat()
                stamp = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
            except (OSError, ValueError):
                stamp = None
            session = sessions.get(epf.name, {})
            title = library.describe(meta, turns, session)["title"]
            # 旧档案仅在读取时展示建议，不改写声纹库。
            if legacy:
                known = {}
                for turn in turns:
                    if turn["speaker"] in legacy:
                        known.setdefault(turn["speaker"], []).append(turn)
                for person, group in known.items():
                    suggestion = _profile_suggestion(meta, session, group, existing=True)
                    if any(suggestion.values()):
                        suggestions[person] = suggestion
                        legacy.discard(person)

            def clip(turn):
                token = voice_review.clip_id(epf.name, meta, turns, turn)
                return {"key": library.version([token, stamp, turn["speaker"]]),
                        "token": token, "source": source, "index": turn["index"],
                        "episode_filename": epf.name, "episode_title": title,
                        "date": str(meta.get("date") or epf.name[:10])[:10],
                        "placeholder": turn["speaker"], "sample_wall_time": turn["wall_time"],
                        "sample_offset_sec": turn["offset_sec"], "sample_text": turn["text"][:110],
                        "sample_duration_sec": min(18.0, turn["est_dur"]), "raw_audio_exists": bool(stamp)}
            by_anon: Dict[str, List[Dict[str, Any]]] = {}
            for idx_t, t in enumerate(turns):
                confirmed = t["speaker"] == self_name and epf.name in marks and stamp
                if not confirmed and not t["is_anonymous"]:
                    continue
                if f"{epf.name}::{t['speaker']}" in ignored_set:
                    continue
                nxt = (turns[idx_t + 1]["offset_sec"] if idx_t + 1 < len(turns)
                       else float(meta.get("raw_offset_end_sec") or (t["offset_sec"] + 8.0)))
                turn = {**t, "est_dur": max(0.1, min(22.0, nxt - t["offset_sec"]))}
                if confirmed:
                    if voice_review.clip_id(epf.name, meta, turns, t) in marks[epf.name]:
                        marked.append(clip(turn))
                else:
                    by_anon.setdefault(t["speaker"], []).append(turn)

            for label, group in by_anon.items():
                best = max(group, key=lambda x: len(x["text"]))
                anonymous_items.append({
                    **clip(best), "id": f"{epf.name}::{label}", "tier": tier,
                    "profile_suggestion": _profile_suggestion(meta, session, group),
                    "tier_label": TIER_LABELS.get(tier, tier), "turns_count": len(group),
                    "estimated_seconds": round(sum(x["est_dur"] for x in group), 1),
                })
    for person in enrolled:
        name = person["name"]
        person.update(speaker_profile.fields(speakers_map[name], suggestions.get(name)))
    return ({"self_display_name": self_name, "enrolled_speakers": enrolled,
             "anonymous_clusters": anonymous_items}, marked, speakers_map)


def api_speakers_list():
    data, marked, people = _speaker_catalog()
    status, result = _review.results()
    valid = result.get("profile") == voice_review.voice_version(people)
    active = {x["key"] for x in marked}
    data["review"] = status
    data["candidates"] = [x for x in result.get("candidates", []) if valid and x["key"] in active]
    for item in data["anonymous_clusters"]:
        if valid:
            item["suggestion"] = result.get("suggestions", {}).get(item["key"])
    data["anonymous_clusters"].sort(key=lambda x: not x.get("suggestion"))
    return data


def _review_embedding(item, engine=None):
    path = _validate_episode_path(item["episode_filename"])
    samples = _extract_speaker_waveform_from_episode(
        path, item["placeholder"], item["sample_offset_sec"], turn_index=item["index"])
    return _validate_clean_speech_and_extract_embedding(samples, engine=engine)


def _compare_voices():
    data, marked, people = _speaker_catalog()
    settings = _load_settings()
    engine = None
    def embed(item):
        nonlocal engine
        if engine is None:
            engine = run_batch.LocalVoiceEngine(settings)
        return _review_embedding(item, engine)
    return voice_review.compare(people, data["self_display_name"], marked,
                                data["anonymous_clusters"], embed, settings.get("speaker_voiceprint", {}))


def _review_action(params):
    action = params.get("action")
    if action not in ("save", "dismiss") or params.get("confirmed") is not True:
        raise ValueError("请先确认如何处理这个片段")
    with run_batch._batch_lock(wait_seconds=10):
        data = api_speakers_list()
        sample = next((x for x in data["candidates"] if x["key"] == params.get("key")), None)
        if not sample or params.get("revision") != data["review"]["revision"]:
            raise ValueError("可选片段已变化，请刷新后再试听")
        if action == "save":
            emb, seconds = _review_embedding(sample)
            if not any(x["key"] == sample["key"] for x in api_speakers_list()["candidates"]):
                raise ValueError("原音或声纹已更新，请重新试听")
            _save_voiceprint_with_backup(data["self_display_name"], emb, seconds)
        voice_review.update_marks(VAULT_ROOT, sample["episode_filename"], remove=[sample["token"]])
    return {"ok": True, "voiceprint_written": action == "save"}


def api_speakers_rename_episode_only(episode_filename: str, placeholder: str, real_name: str, turn_index=None) -> Dict[str, Any]:
    """Option A: Rename speaker label inside THIS episode only — ZERO write to voiceprints.json!"""
    clean_name = str(real_name or "").strip()
    clean_ph = str(placeholder or "").strip()
    if not clean_name or len(clean_name) > 32 or "\n" in clean_name or "*" in clean_name:
        raise ValueError("请输入有效的说话人名称（1～32 个字符，不含星号或换行）")
    if not clean_ph:
        raise ValueError("缺少原匿名说话人标签")
    epf = _validate_episode_path(episode_filename)

    with run_batch._batch_lock(wait_seconds=10.0):
        settings = _load_settings()
        vp_db = run_batch._load_voiceprints_db()
        clean_name = glossary.canonical_name(clean_name, vp_db.get("speakers", {}))
        is_vip = bool(((vp_db.get("speakers") or {}).get(clean_name) or {}).get("vip_alert"))
        meta, body = run_batch._parse_frontmatter(epf)
        turns = _parse_dialogue_turns(body)
        chosen = [t for t in turns if t["speaker"] == clean_ph and
                  (turn_index is None or t["index"] == turn_index)]
        changed = _replace_speaker_structured_in_episode(epf, clean_ph, clean_name, is_vip=is_vip, turn_index=turn_index)
        if not changed:
            raise ValueError("姓名未改变或发言已更新，请刷新后检查")
        me = run_batch._resolve_self_display_name(vp_db.get("speakers", {}))
        if clean_name == me and chosen and chosen[0]["is_anonymous"]:
            best = max(chosen, key=lambda t: len(t["text"]))
            voice_review.update_marks(VAULT_ROOT, epf.name, add=voice_review.clip_id(epf.name, meta, turns, best))
        elif clean_ph == me:
            voice_review.update_marks(VAULT_ROOT, epf.name, remove=[
                voice_review.clip_id(epf.name, meta, turns, t) for t in chosen])
        if meta.get("tier") == "tier_3_personal_chat":
            run_batch.refresh_daily_ramblings_md()
        run_batch.refresh_index_md()
        obs_sync = run_batch.sync_outputs_to_obsidian_inbox(settings)

    return {
        "ok": True,
        "mode": "episode_only_no_voiceprint",
        "changed": changed,
        "episode_filename": epf.name,
        "old_label": clean_ph,
        "new_name": clean_name,
        "voiceprint_written": False,
        "obsidian_sync": obs_sync,
    }


def _archived_audio(raw_rel):
    base = VAULT_ROOT / "archive_audio"
    path = VAULT_ROOT / raw_rel
    if (not path.is_relative_to(base) or path.resolve() != path or base.is_symlink()
            or path.suffix.lower() not in run_batch.AUDIO_EXTS or not path.is_file()):
        raise ValueError("请检查归档原音的位置和格式")
    return path


def _extract_speaker_waveform_from_episode(epf: Path, placeholder: str, preview=None, turn_index=None):
    import numpy as np

    meta, body = run_batch._parse_frontmatter(epf)
    raw_rel = str(meta.get("raw_audio_path") or "")
    if not raw_rel:
        raise ValueError("该切片未关联归档原音文件")
    raw_p = _archived_audio(raw_rel)

    turns = _parse_dialogue_turns(body)
    ep_end_sec = float(meta.get("raw_offset_end_sec") or 0.0)
    slices: List[Tuple[float, float]] = []
    for i, t in enumerate(turns):
        if turn_index is not None and i != turn_index:
            continue
        if t["speaker"] != placeholder or (preview is not None and t["offset_sec"] != preview):
            continue
        s0 = float(t["offset_sec"])
        s1 = float(turns[i + 1]["offset_sec"]) if (i + 1 < len(turns)) else (ep_end_sec if ep_end_sec > s0 else s0 + 8.0)
        # Trim 0.15s boundary margins to avoid cross-talk at speaker transitions
        a = s0 + 0.15
        b = min(s0 + (18.0 if preview is not None else 15.0), s1 - 0.15)
        if b - a >= 0.8:
            slices.append((a, b))
        if sum(x[1] - x[0] for x in slices) >= 24.0:
            break

    if not slices:
        raise ValueError(f"未找到 `{placeholder}` 足够长的独立发言片段")

    chunks = []
    for a, b in slices:
        cmd = [
            FFMPEG,
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{a:.2f}",
            "-t",
            f"{(b - a):.2f}",
            "-i",
            str(raw_p),
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, timeout=20)
        arr = np.frombuffer(proc.stdout, dtype=np.float32)
        if len(arr) > 0:
            chunks.append(arr)

    if not chunks:
        raise ValueError("未能从原音解码出有效语音采样")
    merged = np.concatenate(chunks)
    return merged


def _validate_clean_speech_and_extract_embedding(samples, min_speech_sec: float = 4.0, engine=None) -> Tuple[List[float], float]:
    engine = engine or run_batch.LocalVoiceEngine(_load_settings())
    vad_segs = engine.run_vad(samples)
    speech_chunks = []
    speech_sec = 0.0
    for s0, s1 in vad_segs:
        i0 = max(0, int(s0 * 16000))
        i1 = min(len(samples), int(s1 * 16000))
        if i1 > i0:
            speech_chunks.append(samples[i0:i1])
            speech_sec += (i1 - i0) / 16000.0

    if speech_sec < min_speech_sec or not speech_chunks:
        raise ValueError(
            f"检测到有效清晰人声仅 {speech_sec:.1f} 秒（低于 {min_speech_sec:.1f} 秒最低防污染门槛）。请在安静环境下持续朗读 6～10 秒后再录入。"
        )

    import numpy as np

    voiced = np.concatenate(speech_chunks)
    # Extract embedding across up to two 8s windows and average for robust prototype quality
    win = 8 * 16000
    vecs = []
    for start in (0, max(0, len(voiced) - win)):
        sub = voiced[start : start + win]
        if len(sub) < int(1.5 * 16000):
            continue
        stream = engine.spk_extractor.create_stream()
        stream.accept_waveform(16000, sub.tolist())
        stream.input_finished()
        if engine.spk_extractor.is_ready(stream):
            vecs.append(np.asarray(engine.spk_extractor.compute(stream), dtype=np.float32))
        if len(voiced) <= win:
            break
    if not vecs:
        raise ValueError("音频信号过弱，无法提取稳定的 192 维声纹特征")
    mean_v = np.mean(np.stack(vecs, axis=0), axis=0)
    norm = float(np.linalg.norm(mean_v))
    emb_list = (mean_v / (norm if norm > 1e-8 else 1.0)).tolist()
    return emb_list, round(speech_sec, 1)


def _save_voiceprint_with_backup(
    name: str,
    emb: List[float],
    speech_sec: float,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    max_protos: int = 5,
    *, role=None, remark=None, suggestion=None,
) -> Dict[str, Any]:
    import numpy as np

    _backup_config_file(VOICEPRINTS_PATH, "voiceprints")
    db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8")) if VOICEPRINTS_PATH.exists() else {"speakers": {}}
    speakers = db.setdefault("speakers", {})
    name = glossary.canonical_name(name, speakers)
    now_s = _now_iso()

    if name in speakers:
        entry = speakers[name]
        protos: List[List[float]] = list(entry.get("prototypes") or ([entry["centroid"]] if entry.get("centroid") else []))
        protos.append(speaker_cli._l2_norm(emb))
        if name != "我" and "（我）" not in name:
            protos = protos[-max_protos:]
        mean_vec = speaker_cli._l2_norm(np.mean(np.asarray(protos, dtype=np.float32), axis=0).tolist())
        entry["centroid"] = mean_vec
        entry["prototypes"] = protos
        entry["samples_count"] = int(entry.get("samples_count", 1)) + 1
        entry["total_seconds"] = round(float(entry.get("total_seconds", 0.0)) + speech_sec, 1)
        if vip_alert is not None:
            entry["vip_alert"] = bool(vip_alert)
        entry["updated_at"] = now_s
    else:
        norm_v = speaker_cli._l2_norm(emb)
        speakers[name] = {
            "name": name,
            "centroid": norm_v,
            "prototypes": [norm_v],
            "samples_count": 1,
            "total_seconds": round(speech_sec, 1),
            "tag": "",
            "vip_alert": bool(vip_alert) if vip_alert is not None else False,
            "created_at": now_s,
            "updated_at": now_s,
        }

        suggestion = suggestion or speaker_profile.suggest(day=now_s, origin="音频登记")
        speaker_profile.update(speakers[name], suggestion=suggestion)
    info = speakers[name]
    speaker_profile.update(info, role=role if role is not None else tag, remark=remark)
    run_batch._atomic_write_json(VOICEPRINTS_PATH, db)

    return {
        "name": name,
        "samples_count": info["samples_count"],
        "total_seconds": info["total_seconds"],
        "vip_alert": bool(info.get("vip_alert")),
        "tag": str(info.get("tag") or ""),
        **speaker_profile.fields(info),
    }


def api_speakers_enroll_from_episode(
    episode_filename: str,
    placeholder: str,
    real_name: str,
    confirmed_consent: bool = False,
    tag: Optional[str] = None,
    vip_alert: Optional[bool] = None,
    mode: str = "auto", preview=None, role=None, remark=None,
) -> Dict[str, Any]:
    """Option B: Verified colleague consent -> extract >=4s clean speech, backup & enroll into voiceprints.json, rename target episode."""
    epf = _validate_episode_path(episode_filename)
    with run_batch._batch_lock(wait_seconds=10.0):
        settings = _load_settings()
        people = run_batch._load_voiceprints_db().get("speakers", {})
        clean_name = glossary.canonical_name(real_name, people)
        if clean_name != run_batch._resolve_self_display_name(people) and not confirmed_consent:
            raise ValueError("保存他人声纹前，请确认已获本人同意")
        if mode == "new" and (clean_name in people or "（我）" in clean_name or clean_name == "我"):
            raise ValueError("已有此档案，请选择本人或已登记的人")
        if mode == "existing" and clean_name not in people and clean_name != "我":
            raise ValueError("所选档案已变化，请刷新")
        if not _ANON_SPEAKER_RE.fullmatch(placeholder):
            raise ValueError("请从待确认声音中选择样本")
        samples = _extract_speaker_waveform_from_episode(epf, placeholder, preview)
        emb, speech_sec = _validate_clean_speech_and_extract_embedding(samples, min_speech_sec=4.0)
        suggestion = None
        if clean_name not in people:
            meta, body = run_batch._parse_frontmatter(epf)
            group = [t for t in _parse_dialogue_turns(body) if t["speaker"] == placeholder]
            suggestion = _profile_suggestion(meta, library.load(VAULT_ROOT).get(epf.name, {}), group)
        saved = _save_voiceprint_with_backup(
            name=clean_name,
            suggestion=suggestion,
            role=role if suggestion else None,
            remark=remark if suggestion else None,
            emb=emb,
            speech_sec=speech_sec,
            tag=tag,
            vip_alert=vip_alert,
            max_protos=5,
        )
        _replace_speaker_structured_in_episode(epf, placeholder, clean_name, is_vip=saved["vip_alert"])
        meta, _ = run_batch._parse_frontmatter(epf)
        if meta.get("tier") == "tier_3_personal_chat":
            run_batch.refresh_daily_ramblings_md()
        run_batch.refresh_index_md()
        obs_sync = run_batch.sync_outputs_to_obsidian_inbox(settings)

    return {
        "ok": True,
        "mode": "enrolled_long_term",
        "speaker": saved,
        "speech_seconds_used": speech_sec,
        "episode_filename": epf.name,
        "obsidian_sync": obs_sync,
    }


def api_speakers_ignore_anonymous(episode_filename: str, placeholder: str) -> Dict[str, Any]:
    """Option C: Mark external lecturer / passerby anonymous label ignored so it leaves the pending list without touching voiceprints.json."""
    epf = _validate_episode_path(episode_filename)
    clean_ph = str(placeholder or "").strip()
    if not clean_ph:
        raise ValueError("缺少说话人占位标签")
    with run_batch._batch_lock(wait_seconds=10.0):
        state = run_batch._safe_read_state(STATE_PATH)
        ignored: List[str] = list(state.get("ignored_anonymous_speakers") or [])
        key = f"{epf.name}::{clean_ph}"
        if key not in ignored:
            ignored.append(key)
        state["ignored_anonymous_speakers"] = ignored[-500:]
        run_batch._atomic_write_json(STATE_PATH, state)
    return {"ok": True, "ignored_key": key}


def api_speakers_enroll_self(
    enroll_filename: str = "",
    episode_filename: str = "",
    offset_sec: float = 0.0,
    duration_sec: float = 12.0,
) -> Dict[str, Any]:
    """Enroll a new prototype for 'self' from either a 10s native Mac mic WAV or a clean NotePin S monologue slice."""
    if enroll_filename:
        fname = Path(enroll_filename).name
        mic_dir = (get_notepin_dir().parent / "mic_enroll").resolve()
        audio_p = (mic_dir / fname).resolve()
        if audio_p.parent != mic_dir or not audio_p.exists():
            raise FileNotFoundError(f"未找到麦克风录音样本: {fname}")
        samples = speaker_cli._load_wav_16k_mono(audio_p)
    elif episode_filename:
        epf = _validate_episode_path(episode_filename)
        meta, _ = run_batch._parse_frontmatter(epf)
        raw_rel = str(meta.get("raw_audio_path") or "")
        raw_p = (VAULT_ROOT / raw_rel).resolve()
        if not raw_rel or not raw_p.exists():
            raise FileNotFoundError("未找到该切片对应的原音文件")
        import numpy as np

        dur_clamped = max(5.0, min(25.0, float(duration_sec or 12.0)))
        cmd = [
            FFMPEG,
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, float(offset_sec)):.2f}",
            "-t",
            f"{dur_clamped:.2f}",
            "-i",
            str(raw_p),
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, timeout=20)
        samples = np.frombuffer(proc.stdout, dtype=np.float32)
    else:
        raise ValueError("请先录制 10 秒麦克风样本或选择一段本人独白切片")

    emb, speech_sec = _validate_clean_speech_and_extract_embedding(samples, min_speech_sec=4.0)

    with run_batch._batch_lock(wait_seconds=10.0):
        vp_db = run_batch._load_voiceprints_db()
        self_name = run_batch._resolve_self_display_name(vp_db.get("speakers") or {})
        saved = _save_voiceprint_with_backup(
            name=self_name,
            emb=emb,
            speech_sec=speech_sec,
            suggestion=speaker_profile.suggest(day=_now_iso(), origin="麦克风登记" if enroll_filename else "本人录音登记"),
        )
        run_batch.refresh_index_md()

    return {"ok": True, "self_speaker": saved, "speech_seconds_used": speech_sec}


def api_speakers_update_meta(name: str, tag: Optional[str] = None, vip_alert: Optional[bool] = None,
                             *, role=None, remark=None, version=None) -> Dict[str, Any]:
    target = str(name or "").strip()
    if not target:
        raise ValueError("缺少说话人姓名")
    with run_batch._batch_lock(wait_seconds=10.0):
        if not VOICEPRINTS_PATH.exists():
            raise FileNotFoundError("voiceprints.json 不存在")
        db = json.loads(VOICEPRINTS_PATH.read_text(encoding="utf-8"))
        speakers = db.get("speakers") or {}
        if target not in speakers:
            raise KeyError(f"声纹库中不存在: {target}")
        entry = speakers[target]
        if version is not None and version != library.version(entry):
            raise ValueError("声纹档案已更新，请重新载入并核对后再保存")
        previous_display = (speaker_profile.index_role(entry), bool(entry.get("vip_alert")))
        speaker_profile.update(entry, role=role if role is not None else tag, remark=remark)
        _backup_config_file(VOICEPRINTS_PATH, "voiceprints")
        if vip_alert is not None:
            entry["vip_alert"] = bool(vip_alert)
        entry["updated_at"] = _now_iso()
        run_batch._atomic_write_json(VOICEPRINTS_PATH, db)
        if previous_display != (speaker_profile.index_role(entry), bool(entry.get("vip_alert"))):
            run_batch.refresh_index_md()
    return {
        "ok": True,
        "name": target,
        "tag": entry.get("tag", ""),
        "version": library.version(entry),
        **speaker_profile.fields(entry),
        "vip_alert": bool(entry.get("vip_alert")),
    }


# ---------------------------------------------------------------------------
# Page 4: Custom Glossary & Deterministic Replacement Dictionary
# ---------------------------------------------------------------------------


def api_hotwords_get() -> Dict[str, Any]:
    if not HOTWORDS_PATH.exists():
        raw = b'{"terms":[],"people":[],"replacements":{}}\n'
        obj: Dict[str, Any] = {"terms": [], "people": [], "replacements": {}}
    else:
        raw = HOTWORDS_PATH.read_bytes()
        obj = json.loads(raw.decode("utf-8"))
    words = glossary.build(obj, run_batch._load_voiceprints_db())
    version = hashlib.sha256(raw + json.dumps(words["people"], ensure_ascii=False).encode()).hexdigest()
    return {
        **words,
        "work_group": obj.get("work_group", "工作相关"),
        "version_hash": version,
        "per_episode_injection_cap": 60,
        "updated_at": str(obj.get("updated_at") or ""),
    }


def api_hotwords_preview(sample_text: str, replacements: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    txt = str(sample_text or "")
    if replacements is None:
        replacements = api_hotwords_get()["replacements"]
    applied: List[Dict[str, str]] = []
    out = txt
    for wrong, right in sorted((replacements or {}).items(), key=lambda kv: len(str(kv[0])), reverse=True):
        w = str(wrong).strip()
        r = str(right).strip()
        if w and w != r and w in out:
            out = out.replace(w, r)
            applied.append({"wrong": w, "right": r})
    return {"original": txt, "corrected": out, "applied_rules": applied}


def api_hotwords_save(
    terms: List[str],
    people: List[str],
    replacements: Dict[str, str],
    expected_version_hash: str = "",
    grouping: Optional[dict] = None,
) -> Dict[str, Any]:
    with run_batch._batch_lock(wait_seconds=10.0):
        old = api_hotwords_get()
        if expected_version_hash != old["version_hash"]:
            raise RuntimeError("词典或声纹已经更新，请刷新后再修改")
        groups = grouping if grouping is not None else {
            "groups": old["groups"], "person_groups": old["person_groups"],
            "term_groups": {k: v for k, v in old["term_groups"].items() if k in terms},
            "work_group": old["work_group"]
        }
        if not isinstance(groups, dict):
            raise ValueError("分组格式有误")
        payload = glossary.build({
            **groups, "terms": terms, "people": people,
            "replacements": {k.strip(): v.strip() for k, v in replacements.items()
                             if k.strip() and v.strip() and k.strip() != v.strip()},
        }, run_batch._load_voiceprints_db(), strict=True)
        payload["work_group"] = groups.get("work_group", old["work_group"])
        if payload["work_group"] and payload["work_group"] not in payload["groups"]:
            raise ValueError("工作分组无效")
        payload["updated_at"] = _now_iso()
        _backup_config_file(HOTWORDS_PATH, "hotwords")
        run_batch._atomic_write_json(HOTWORDS_PATH, payload)
        return {"ok": True, **api_hotwords_get()}


def _dir_usage(path: Path) -> Tuple[int, int]:
    if not path.exists():
        return 0, 0
    total_b = 0
    cnt = 0
    for p in path.rglob("*"):
        if p.is_file() and not p.name.startswith("."):
            try:
                total_b += p.stat().st_size
                cnt += 1
            except OSError:
                pass
    return total_b, cnt


def _resolve_local_mlx_snapshots() -> List[Dict[str, Any]]:
    hub = Path.home() / ".cache" / "huggingface" / "hub"
    found: List[Dict[str, Any]] = []
    if hub.exists():
        for d in sorted(hub.glob("models--*")):
            name = d.name[len("models--") :].replace("--", "/")
            if not any(k in name.lower() for k in ("asr", "qwen", "whisper", "paraformer", "sensevoice", "fun")):
                continue
            snaps_dir = d / "snapshots"
            if not snaps_dir.exists():
                continue
            snaps = [p for p in snaps_dir.iterdir() if p.is_dir() and (p / "config.json").exists()]
            if not snaps:
                continue
            latest = max(snaps, key=lambda x: x.stat().st_mtime)
            sz_b, _ = _dir_usage(d)
            found.append(
                {
                    "model_id": name,
                    "snapshot_path": str(latest),
                    "size_mb": round(sz_b / (1024 * 1024), 1),
                    "ready_offline": True,
                }
            )
    return found


def _get_launchd_status() -> Dict[str, Any]:
    label = "com.antigravity.voice-memory.batch"
    plist_p = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    loaded = False
    if plist_p.exists():
        r = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        loaded = r.returncode == 0
    out_log = VAULT_ROOT / "logs" / "batch.out.log"
    last_log_mtime = (
        dt.datetime.fromtimestamp(out_log.stat().st_mtime, tz=SH_TZ).isoformat(timespec="seconds")
        if out_log.exists()
        else ""
    )
    return {
        "label": label,
        "plist_exists": plist_p.exists(),
        "enabled": plist_p.exists() and loaded,
        "times": (_load_settings().get("batch_schedule_times") or scheduler.DEFAULT),
        "last_run_at": last_log_mtime,
    }


def api_system_get() -> Dict[str, Any]:
    settings = _load_settings()
    asr_cfg = settings.get("asr") or {}
    vad_cfg = settings.get("vad_and_slicing") or {}
    spk_cfg = settings.get("speaker_voiceprint") or {}
    tier_cfg = settings.get("tiering") or {}
    cal_cfg = settings.get("calendar_matching") or {}
    ret_cfg = settings.get("retention") or {}
    obs_cfg = settings.get("obsidian_sync") or {}
    drv_cfg = settings.get("notepin_driver") or {}

    vad_p = VAULT_ROOT / "models" / "silero_vad.onnx"
    spk_p = VAULT_ROOT / "models" / str(spk_cfg.get("embedding_model") or "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")
    mlx_models = _resolve_local_mlx_snapshots()
    cur_asr_id = str(asr_cfg.get("model") or "mlx-community/Qwen3-ASR-1.7B-8bit")
    cur_asr_ready = any(m["model_id"] == cur_asr_id or m["snapshot_path"] == cur_asr_id for m in mlx_models) or Path(cur_asr_id).expanduser().exists()

    arch_b, arch_cnt = _dir_usage(VAULT_ROOT / "archive_audio")
    ep_b, ep_cnt = _dir_usage(VAULT_ROOT / "episodes")
    pin_b, pin_cnt = _dir_usage(get_notepin_dir() / "recordings")
    free_b = shutil.disk_usage(VAULT_ROOT).free

    return {
        "models": {
            "active_asr_model": cur_asr_id,
            "active_asr_ready_offline": cur_asr_ready,
            "offline_only": bool(asr_cfg.get("offline_only", True)),
            "available_local_asr_models": mlx_models,
            "silero_vad": {
                "path": str(vad_p),
                "exists": vad_p.exists(),
                "size_mb": round(vad_p.stat().st_size / (1024 * 1024), 2) if vad_p.exists() else 0,
            },
            "campplus_speaker": {
                "path": str(spk_p),
                "exists": spk_p.exists(),
                "size_mb": round(spk_p.stat().st_size / (1024 * 1024), 2) if spk_p.exists() else 0,
            },
        },
        "parameters": {
            "vad_threshold": float(vad_cfg.get("vad_threshold", 0.26)),
            "episode_break_silence_sec": float(vad_cfg.get("episode_break_silence_sec", 300.0)),
            "auto_fill_cosine_threshold": float(spk_cfg.get("auto_fill_cosine_threshold", 0.64)),
            "auto_fill_margin_threshold": float(spk_cfg.get("auto_fill_margin_threshold", 0.03)),
            "self_soft_cosine_threshold": float(tier_cfg.get("self_soft_cosine_threshold", 0.56)),
            "tier4_physical_delete_enabled": bool(tier_cfg.get("tier4_physical_delete_enabled", False)),
            "raw_audio_keep_days": ret_cfg.get("raw_audio_keep_days", "forever"),
            "calendar_offline_cache_only": bool(cal_cfg.get("offline_cache_only", True)),
            "obsidian_sync_enabled": bool(obs_cfg.get("enabled", False)),
            "obsidian_voice_inbox_dir": str(obs_cfg.get("voice_inbox_dir") or ""),
            "notepin_auto_delete_from_device": bool(drv_cfg.get("auto_delete_from_device", False)),
        },
        "storage": {
            "archive_audio_mb": round(arch_b / (1024 * 1024), 1),
            "archive_files_count": arch_cnt,
            "episodes_mb": round(ep_b / (1024 * 1024), 2),
            "episodes_count": ep_cnt,
            "notepin_staging_mb": round(pin_b / (1024 * 1024), 1),
            "notepin_files_count": pin_cnt,
            "disk_free_gb": round(free_b / (1024 * 1024 * 1024), 1),
        },
        "schedule": _get_launchd_status(),
    }


def api_settings_patch(patch_data: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(patch_data, dict):
        raise ValueError("参数必须是对象")

    with run_batch._batch_lock(wait_seconds=10.0):
        _backup_config_file(SETTINGS_PATH, "settings")
        cfg = _load_settings()

        if "asr_model" in patch_data:
            mid = str(patch_data["asr_model"]).strip()
            local_ids = {m["model_id"] for m in _resolve_local_mlx_snapshots()} | {
                m["snapshot_path"] for m in _resolve_local_mlx_snapshots()
            }
            if mid not in local_ids and not Path(mid).expanduser().exists():
                raise ValueError(f"模型 {mid} 尚未缓存到本机，为保证纯离线运行，请先下载至本地后再切换。")
            cfg.setdefault("asr", {})["model"] = mid

        if "offline_only" in patch_data:
            cfg.setdefault("asr", {})["offline_only"] = bool(patch_data["offline_only"])

        if "vad_threshold" in patch_data:
            v = float(patch_data["vad_threshold"])
            if not (0.10 <= v <= 0.80):
                raise ValueError("VAD 阈值需在 0.10 ～ 0.80 之间")
            cfg.setdefault("vad_and_slicing", {})["vad_threshold"] = round(v, 3)

        if "episode_break_silence_sec" in patch_data:
            v = float(patch_data["episode_break_silence_sec"])
            if not (60.0 <= v <= 1800.0):
                raise ValueError("分场静音间隔需在 60 ～ 1800 秒之间")
            cfg.setdefault("vad_and_slicing", {})["episode_break_silence_sec"] = round(v, 1)

        if "auto_fill_cosine_threshold" in patch_data:
            v = float(patch_data["auto_fill_cosine_threshold"])
            if not (0.50 <= v <= 0.90):
                raise ValueError("熟人声纹余弦阈值需在 0.50 ～ 0.90 之间")
            cfg.setdefault("speaker_voiceprint", {})["auto_fill_cosine_threshold"] = round(v, 3)

        if "auto_fill_margin_threshold" in patch_data:
            v = float(patch_data["auto_fill_margin_threshold"])
            if not (0.01 <= v <= 0.20):
                raise ValueError("声纹领先幅度需在 0.01 ～ 0.20 之间")
            cfg.setdefault("speaker_voiceprint", {})["auto_fill_margin_threshold"] = round(v, 3)

        if "self_soft_cosine_threshold" in patch_data:
            v = float(patch_data["self_soft_cosine_threshold"])
            if not (0.45 <= v <= 0.85):
                raise ValueError("本人声纹召回软阈值需在 0.45 ～ 0.85 之间")
            cfg.setdefault("tiering", {})["self_soft_cosine_threshold"] = round(v, 3)

        if "raw_audio_keep_days" in patch_data:
            raw_k = patch_data["raw_audio_keep_days"]
            parsed_k = run_batch.parse_keep_days(raw_k)
            if parsed_k is None:
                cfg.setdefault("retention", {})["raw_audio_keep_days"] = "forever"
            else:
                if parsed_k < 7:
                    raise ValueError("定期清理天数至少为 7 天，或设为 forever 永久保留")
                cfg.setdefault("retention", {})["raw_audio_keep_days"] = parsed_k

        if "calendar_offline_cache_only" in patch_data:
            cfg.setdefault("calendar_matching", {})["offline_cache_only"] = bool(
                patch_data["calendar_offline_cache_only"]
            )

        if "obsidian_sync_enabled" in patch_data:
            cfg.setdefault("obsidian_sync", {})["enabled"] = bool(patch_data["obsidian_sync_enabled"])

        if "notepin_auto_delete_from_device" in patch_data:
            cfg.setdefault("notepin_driver", {})["auto_delete_from_device"] = bool(
                patch_data["notepin_auto_delete_from_device"]
            )

        run_batch._atomic_write_json(SETTINGS_PATH, cfg)

    return {"ok": True, "system": api_system_get()}


def api_schedule_set_enabled(enabled: bool) -> Dict[str, Any]:
    return save_schedule(enabled, _load_settings().get("batch_schedule_times") or scheduler.DEFAULT)


def save_schedule(enabled, times):
    if not isinstance(enabled, bool):
        raise ValueError("请检查定时开关")
    with run_batch._batch_lock(wait_seconds=10):
        _backup_config_file(SETTINGS_PATH, "settings")
        scheduler.install(VAULT_ROOT, enabled, times)
    _auto.wake.set()
    return {"ok": True, "schedule": _get_launchd_status()}



# ---------------------------------------------------------------------------
# Asynchronous Background Jobs (BLE Sync / Wi-Fi Manual Sync / MLX Batch Run)
# ---------------------------------------------------------------------------


def _register_job(kind: str, initial_msg: str) -> str:
    jid = f"{kind}_{uuid.uuid4().hex[:10]}"
    with _jobs_lock:
        _jobs[jid] = {
            "job_id": jid,
            "kind": kind,
            "status": "running",
            "message": initial_msg,
            "percent": 1,
            "started_at": _now_iso(),
            "finished_at": "",
            "result": None,
            "error": None,
        }
    return jid


def _update_job(jid: str, **fields) -> None:
    with _jobs_lock:
        if jid in _jobs:
            _jobs[jid].update(fields)


def api_jobs_get(job_id: str) -> Dict[str, Any]:
    with _jobs_lock:
        job = dict(_jobs.get(job_id) or {})
    if not job:
        raise KeyError(f"未找到任务: {job_id}")
    if job["kind"] == "notepin_ble_sync" and job["status"] == "running":
        prog = get_sync_progress()
        if prog.get("active"):
            job["message"] = prog.get("message") or job["message"]
            job["percent"] = prog.get("percent", job["percent"])
            job["file_index"] = prog.get("file_index", 0)
            job["file_count"] = prog.get("file_count", 0)
    return job


def _busy():
    with _jobs_lock:
        return any(j.get("status") == "running" for j in _jobs.values())


_apple_check = apple_check.AppleCheck(VAULT_ROOT, _load_settings, FFMPEG)
_auto = autosync.AutoSync(VAULT_ROOT, _busy)
_review = voice_review.ReviewQueue(VAULT_ROOT, _compare_voices, lambda: _auto.in_batch or _busy())
_organizer = organize.Organizer(VAULT_ROOT, _parse_dialogue_turns, _backup_config_file)
_cached_device = {}


def _live_transfer():
    # Device identity is cached, but byte counts must be read from the running receiver.
    with _jobs_lock:
        wifi = next((dict(job) for job in reversed(_jobs.values())
                     if job["kind"] == "notepin_wifi_sync"), None)
    ble = get_sync_progress()
    if wifi and wifi["status"] == "running" and not wifi.get("received"):
        return {**wifi.get("transfer", {}), "mode": "wifi_manual", "active": True,
                "message": wifi["message"], "percent": wifi["percent"]}
    last = (wifi or {}).get("transfer") or {}
    if last and not ble.get("active") and last.get("updated_at", 0) >= ble.get("finished_at", 0):
        return {**last, "active": False, "speed": 0, "finished_at": last["updated_at"]}
    return ble


def _wifi_note(phase, message, **detail):
    # 只保存阶段、时间和固定文案，避免把本机地址和配对信息写入日志。
    try:
        run_batch._atomic_write_json(VAULT_ROOT / "config/wifi_status.json", {
            "at": _now_iso(), "phase": phase, "message": message, **detail})
    except OSError:
        pass


def _ui_device(refresh=False):
    if refresh or not _cached_device:
        _cached_device.update(get_driver_status(live_probe=False))
    try:
        previous = run_batch._safe_read_state(VAULT_ROOT / "config/wifi_status.json")
    except (OSError, RuntimeError):
        previous = {}
    return {**_cached_device, **autosync.driver.connection_status(), "sync_progress": _live_transfer(),
            "last_wifi": previous, "restore_pending": (wifi_transfer.get_notepin_dir() / "wifi_restore.json").exists()}


def _manual_result(res):
    process = _auto.enabled or res.get("mode") == "wifi_manual"
    _auto.track_transfer(res.get("requested", {}), res, process=process)
    if process:
        _auto.reconcile_transfer()
        if _auto.pending() and not _auto.process_local():
            raise RuntimeError("已接收录音，请检查转写和同步状态")
    else:
        with run_batch._batch_lock(wait_seconds=30):
            res["inbox_import"] = sync_openpin.sync_new_openpin_recordings(settings=_load_settings(), verified_only=True)


_start_guard = threading.Lock()


def api_device_sync_start(mode: str = "ble", return_ssid: str = "") -> Dict[str, Any]:
    if mode not in ("ble", "wifi_manual"):
        raise ValueError("同步模式仅支持 ble 或 wifi_manual")
    if _auto.phase == "recording" or autosync.driver.connection_status().get("is_recording"):
        raise RuntimeError("胶囊正在录音，请等待停录后接收")
    wifi = mode == "wifi_manual"
    if wifi:
        # Refuse an unknown return network before touching the active Bluetooth transfer.
        _, _, return_ssid = wifi_transfer.return_network(return_ssid)
    with _start_guard:
        live = _live_transfer()
        switching = wifi and live.get("active") and live.get("mode") == "ble"
        if _auto.phone_until or (not switching and (
                _auto.phase == "receiving" or _auto.scheduled or _busy() or live.get("active"))):
            raise RuntimeError("已有任务正在处理，请稍后再试")
        kind = "notepin_wifi_sync" if wifi else "notepin_ble_sync"
        message = "正在准备 Wi-Fi 快传" if wifi else "正在连接胶囊"
        jid = _register_job(kind, "正在保存蓝牙进度" if switching else message)
        if switching:
            abort_ble_sync()

    def _worker():
        stage = "检查录音状态"
        failure = ""
        def progress(msg, pct):
            nonlocal stage
            _update_job(jid, message=msg, percent=pct)
            stages = {5:"查找胶囊", 6:"再次查找胶囊", 7:"蓝牙连接", 10:"核对设备状态",
                      15:"启动热点", 25:"连接热点", 35:"接收录音", 99:"恢复网络"}
            if pct in stages and msg.startswith(("正在", "已连接胶囊", "蓝牙连接未建立")):
                stage = stages[pct]
                _wifi_note("running", stage, percent=pct)
        try:
            if wifi:
                _wifi_note("running", stage)
            with _auto.radio:
                if autosync.driver.connection_status().get("connected") and autosync.driver.active_recording() != 0:
                    raise RuntimeError("等待录音结束并确认胶囊状态")
                if wifi:
                    res = sync_notepin_wifi_manual(
                        on_progress=progress,
                        on_bytes=lambda info: _update_job(jid, transfer=info), return_ssid=return_ssid)
                    failure = res.get("error", "")
                    if res.get("ok"):
                        stage = "核对本机副本"
                        queued = set(run_batch._safe_read_state(_auto.queue).get("wifi", {}))
                        delivered = {str(x["session_id"]) for x in res.get("files", [])
                                     if x.get("status") in ("new","exists")}
                        if queued - delivered:
                            failure = "待快传录音未全部收到，请核对胶囊清单。已保留未完成的记录"
                            res.update(ok=False, error=failure)
                else:
                    inventory = autosync.driver.list_notepin_files()
                    if not inventory.get("ok") or autosync.driver.active_recording() != 0:
                        raise RuntimeError("请确认胶囊已连接并已停止录音")
                    chosen = _auto.observe(inventory)
                    if chosen:
                        time.sleep(4)
                    res = sync_notepin_ble(auto_delete_from_device=False, stable_files=chosen, max_bytes=_auto.ble_limit)
                    res["deferred"] = run_batch._safe_read_state(_auto.queue).get("wifi", {})
                    if set(chosen) - {r.get("session_id") for r in res.get("files", [])}:
                        res.update(ok=False, error=res.get("error") or "录音清单发生变化，请稍后再试")
                if res.get("aborted") and _live_transfer().get("mode") == "wifi_manual":
                    _auto.reconcile_transfer()
                    _update_job(jid, status="done", message="已保存蓝牙进度", finished_at=_now_iso())
                    return
                if res.get("downloaded_count") or _auto.pending():
                    _update_job(jid, message="正在处理已校验的录音", received=True)
                _manual_result(res)
                complete = {str(f["session_id"]) for f in res.get("files", []) if f.get("status") in ("new", "exists")}
                failed = (any(f.get("status") not in ("new", "exists") for f in res.get("files", []))
                          or bool(set(map(str, res.get("requested", {}))) - complete))
                if not res.get("ok") or res.get("aborted") or failed:
                    raise RuntimeError(res.get("error") or "有录音未通过校验，已保留进度，请继续同步")
                count = int(res.get("downloaded_count") or 0)
                message = f"已接收并校验 {count} 份新录音" if count else "没有新的录音需要接收"
                if res.get("deferred"):
                    message = (message + " · " if count else "") + f"{len(res['deferred'])} 份待 Wi-Fi 快传"
                if wifi:
                    _wifi_note("done", message, count=count, restored=res.get("restored"))
                    if res.get("network_warning"):
                        message += "。" + res["network_warning"]
                _update_job(jid, status="done", percent=100, message=message,
                            result=res, finished_at=_now_iso())
        except Exception as exc:
            if wifi:
                why = "超时" if isinstance(exc, TimeoutError) else "未完成"
                failure = failure or f"{stage}{why}，请确认胶囊空闲并靠近 Mac 后重试"
                _wifi_note("failed", failure, stage=stage, error_type=type(exc).__name__)
            _update_job(jid, status="failed", error=failure or str(exc), finished_at=_now_iso())
        finally:
            _auto.next_list = 0
            _auto.wake.set()

    threading.Thread(target=_worker, name=f"job-{jid}", daemon=True).start()
    return {"ok": True, "job_id": jid, "mode": mode}


def _import_repair(uid, row, state, file):
    """仅复制用户选定的修复文件，保留损坏原件和以前的来源记录。"""
    source = Path(file).expanduser()
    if (row.get("status") != "failed" or not source.is_absolute() or source.is_symlink()
            or not source.is_file() or source.suffix.lower() not in run_batch.AUDIO_EXTS):
        raise ValueError("请选择本机修复后的音频文件")
    new_id = run_batch._sha256(source)
    if new_id in state["processed_files"] or source.stat().st_size == 0:
        raise ValueError("此文件为空或曾经导入，请选择新的修复录音")
    date = dt.datetime.fromisoformat(row["recording_start"])
    folder = VAULT_ROOT / "archive_audio" / date.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    audio = folder / (date.strftime("%H%M%S") + "_" + new_id[:12] + "_repaired" + source.suffix.lower())
    recording_delete._checked(VAULT_ROOT / "archive_audio", audio)
    with source.open("rb") as src, audio.open("xb") as dest:
        shutil.copyfileobj(src, dest)
    if run_batch._sha256(audio) != new_id:
        raise OSError("文件复制期间内容发生变化，请重试")
    state["processed_files"][new_id] = {
        "filename": audio.name, "archived_path": str(audio.relative_to(VAULT_ROOT)),
        "recording_start": row["recording_start"], "time_source": "user_repair",
        "status": "in_progress", "repair_of": uid,
    }
    row.update(status="done", repaired_by=new_id)
    row.pop("retry_at", None)
    run_batch._atomic_write_json(STATE_PATH, state)
    return new_id


def api_batch_start(latest_only: bool = False, retry_uid="") -> Dict[str, Any]:
    jid = _register_job("local_mlx_batch", "正在启动本地离线 Qwen3-ASR 1.7B 转写与声纹分流…")

    def _worker():
        py_bin = VAULT_ROOT / ".venv" / "bin" / "python"
        if not py_bin.exists():
            py_bin = Path(sys.executable)
        cmd = [str(py_bin), str(VAULT_ROOT / "scripts" / "run_batch.py"), "--wait-lock-seconds", "30"]
        if retry_uid:
            cmd.extend(["--retry-audio", retry_uid])
        elif latest_only:
            cmd.append("--latest")
        env = {
            **os.environ,
            "VOICE_MEMORY_HOME": str(VAULT_ROOT),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        try:
            proc = subprocess.run(cmd, cwd=str(VAULT_ROOT), env=env, capture_output=True, text=True, timeout=3600)
            out_s = (proc.stdout or "").strip()
            j_idx = out_s.rfind("\n{")
            parsed: Dict[str, Any] = {}
            if out_s.startswith("{") or j_idx != -1:
                try:
                    parsed = json.loads(out_s if out_s.startswith("{") else out_s[j_idx + 1 :])
                except Exception:
                    parsed = {}
            if proc.returncode != 0 or not parsed:
                err_tail = (proc.stderr or proc.stdout or "转写子进程异常退出")[-400:].strip()
                _update_job(jid, status="failed", error=err_tail, finished_at=_now_iso())
                return
            cnt = int(parsed.get("files_processed") or 0)
            msg = f"本地离线转写完成（处理 {cnt} 条新音频）" if cnt > 0 else "已检查双端录音源：当前无新增待转写音频"
            if parsed.get("failed_files"):
                msg = "有录音未完成，原音已保留，可在全部会话中重试"
            _update_job(jid, status="done", percent=100, message=msg, result=parsed, finished_at=_now_iso())
        except Exception as exc:
            _update_job(jid, status="failed", error=str(exc), finished_at=_now_iso())

    threading.Thread(target=_worker, name=f"job-{jid}", daemon=True).start()
    return {"ok": True, "job_id": jid}


# ---------------------------------------------------------------------------
# Bootstrap & JSON-RPC Dispatcher
# ---------------------------------------------------------------------------


def api_dashboard_bootstrap() -> Dict[str, Any]:
    return {
        "recordings": api_recordings_list(),
        "device": _ui_device(True),
        "auto": _auto.status(), "organizer": _organizer.status(),
        "speakers": api_speakers_list(),
        "apple_check": _apple_check.latest(_auto.source_status()),
        "hotwords": api_hotwords_get(),
        "system": api_system_get(),
    }


def dispatch_rpc(method: str, params: Optional[Dict[str, Any]] = None) -> Any:
    result = _dispatch(method, params or {})
    if method in {"speakers.renameEpisodeOnly", "speakers.enrollSelf", "speakers.enrollFromEpisode",
                  "speakers.ignoreAnonymous", "speakers.manage", "speakers.reviewAction", "recordings.delete"}:
        _review.schedule()
    return result


def _dispatch(method, p):
    if method == "speakers.review":
        _review.schedule(0)
        return _review.status()
    if method == "speakers.reviewAction":
        return _review_action(p)
    if method == "dashboard.bootstrap":
        return api_dashboard_bootstrap()
    if method == "recordings.recover":
        if not _auto.radio.acquire(blocking=False):
            raise RuntimeError("正在接收录音，请稍后重试")
        try:
            if _busy() or _auto.in_batch or get_sync_progress().get("active"):
                raise RuntimeError("正在处理录音，请稍后重试")
            recording_delete.resume(VAULT_ROOT)
        finally:
            _auto.radio.release()
        return {"ok": True}
    if method in ("recordings.deletePreview", "recordings.delete"):
        if method == "recordings.deletePreview":
            return recording_delete.handle(VAULT_ROOT, p, commit=False)
        import fcntl
        if not _auto.radio.acquire(blocking=False):
            raise RuntimeError("正在与胶囊通信，请稍后重试")
        try:
            if _busy() or get_sync_progress().get("active") or _auto.in_batch:
                raise RuntimeError("正在处理录音，请稍后重试")
            with (VAULT_ROOT / "config/organizer_jobs.lock").open("a") as guard:
                try:
                    fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RuntimeError("正在整理会话，请在完成后重试") from None
                return recording_delete.handle(VAULT_ROOT, p, commit=True)
        finally:
            _auto.radio.release()
    if method == "recordings.search":
        return search_transcripts(p.get("query"))
    if method == "recordings.list":
        return api_recordings_list()
    if method == "episodes.get":
        return api_episodes_get(str(p.get("episode_filename") or ""))
    if method in ("sessions.save", "sessions.summarize"):
        epf = _validate_episode_path(str(p.get("episode_filename") or ""))
        docs = library.catalog(_load_settings()) if "links" in p else []
        return library.patch(VAULT_ROOT, epf.name, p, docs, _backup_config_file,
                             agent=method == "sessions.summarize")
    if method == "sessions.pending":
        return [{"episode_filename": x["episode_filename"], "category": x["category"]}
                for x in api_recordings_list()["items"]
                if x.get("episode_filename") and not x["has_summary"] and x["turns_count"]
                and not x.get("duplicate_of_episode") and x["tier"] != "tier_4_ambient_delete"]
    if method == "audio.waveform":
        epf = _validate_episode_path(str(p.get("episode_filename") or ""))
        audio = api_audio_resolve(episode_filename=epf.name)
        meta, _ = run_batch._parse_frontmatter(epf)
        start = max(0, float(meta.get("raw_offset_start_sec") or 0))
        end = min(float(meta.get("raw_offset_end_sec") or audio["duration_sec"]), audio["duration_sec"])
        path = audio["audio_path"]
        return {"bars": library.waveform(FFMPEG, path, Path(path).stat().st_mtime_ns, start, end - start)}
    if method == "episodes.setTier":
        return api_episodes_set_tier(str(p.get("episode_filename") or ""), str(p.get("new_tier") or ""))
    if method == "audio.resolve":
        return api_audio_resolve(
            episode_filename=str(p.get("episode_filename") or ""),
            raw_audio_rel=str(p.get("raw_audio_rel") or ""),
            enroll_filename=str(p.get("enroll_filename") or ""),
        )
    if method == "speakers.list":
        return api_speakers_list()
    if method == "speakers.manage":
        return _merge_or_remove(p)
    if method == "speakers.renameEpisodeOnly":
        return api_speakers_rename_episode_only(
            episode_filename=str(p.get("episode_filename") or ""),
            placeholder=str(p.get("placeholder") or ""),
            real_name=str(p.get("real_name") or ""),
            turn_index=p.get("turn_index"),
        )
    if method == "speakers.enrollFromEpisode":
        return api_speakers_enroll_from_episode(
            episode_filename=str(p.get("episode_filename") or ""),
            placeholder=str(p.get("placeholder") or ""),
            real_name=str(p.get("real_name") or ""),
            confirmed_consent=p.get("confirmed_consent") is True,
            mode=p.get("mode", "auto"), preview=p.get("preview"),
            tag=p.get("tag"), role=p.get("role"), remark=p.get("remark"),
            vip_alert=p.get("vip_alert"),
        )
    if method == "speakers.ignoreAnonymous":
        return api_speakers_ignore_anonymous(
            episode_filename=str(p.get("episode_filename") or ""),
            placeholder=str(p.get("placeholder") or ""),
        )
    if method == "speakers.enrollSelf":
        return api_speakers_enroll_self(
            enroll_filename=str(p.get("enroll_filename") or ""),
            episode_filename=str(p.get("episode_filename") or ""),
            offset_sec=float(p.get("offset_sec") or 0.0),
            duration_sec=float(p.get("duration_sec") or 12.0),
        )
    if method == "speakers.updateMeta":
        return api_speakers_update_meta(
            version=p.get("version"),
            name=str(p.get("name") or ""),
            tag=p.get("tag"), role=p.get("role"), remark=p.get("remark"),
            vip_alert=p.get("vip_alert"),
        )
    if method == "hotwords.get":
        return api_hotwords_get()
    if method == "hotwords.preview":
        return api_hotwords_preview(str(p.get("sample_text") or ""), p.get("replacements"))
    if method == "hotwords.save":
        return api_hotwords_save(
            terms=list(p.get("terms") or []),
            people=list(p.get("people") or []),
            replacements=dict(p.get("replacements") or {}),
            expected_version_hash=str(p.get("expected_version_hash") or ""),
            grouping=p.get("grouping"),
        )
    if method == "system.get":
        return api_system_get()
    if method == "settings.patch":
        return api_settings_patch(dict(p))
    if method == "schedule.setEnabled":
        return api_schedule_set_enabled(bool(p.get("enabled")))
    if method == "device.phone":
        return _auto.for_phone(p.get("pause"))
    if _auto.phone_until and method in {"device.connect", "device.scan", "device.files", "device.setFindMy", "device.syncStart"}:
        raise RuntimeError("已暂停连接，点击恢复 Mac 接收后再操作")
    if method == "device.transfer":
        return _live_transfer()
    if method == "device.restoreWifi":
        if _busy() or _live_transfer().get("active"):
            raise RuntimeError("传输仍在进行，请等待快传结束")
        if not wifi_transfer.recover_network():
            raise RuntimeError("尚未确认原网络，请从 Mac 的 Wi-Fi 菜单选择原网络")
        return {"ok": True}
    if method == "device.wifiCheck":
        iface = wifi_transfer._detect_wifi_interface()
        return {"ask_network": bool(wifi_transfer._get_wifi_ip(iface) and not wifi_transfer._get_current_ssid(iface))}
    if method == "device.syncStart":
        return api_device_sync_start(mode=str(p.get("mode") or "ble"), return_ssid=str(p.get("return_ssid") or ""))
    if method in {"device.connect", "device.disconnect", "device.files", "device.setFindMy",
                  "device.scan"} and (_auto.scheduled or _auto.phase == "receiving" or _busy()):
        raise RuntimeError("正在同步录音，请在完成后操作设备")
    if method == "device.status":
        return get_driver_status(live_probe=bool(p.get("live_probe", False)))
    if method == "device.scan":
        return scan_notepin_devices(duration=float(p.get("duration") or 4.5))
    if method == "device.connect":
        connection = connect_notepin(address=p.get("address") or None, serial_override=p.get("serial") or None)
        if connection.get("code") == "other_app_key":
            _auto.pairing_conflict = True
        if connection.get("connected"):
            _auto.pairing_conflict = False
            autosync.power.save_reading(VAULT_ROOT, connection, _auto.options["history"])
            _auto.wake.set()
        return connection
    if method == "organizer.preview":
        return _organizer.preview()
    if method == "organizer.dismissQuote":
        path = _validate_episode_path(p.get("episode_filename", ""))
        return _organizer.request(path, dict(p, confirmed=True, dismiss_quote=True))
    if method in ("organizer.once", "sessions.reviewName", "sessions.separate"):
        path = _validate_episode_path(p.get("episode_filename", ""))
        if method == "organizer.once":
            return _organizer.request(path, p)
        if method == "sessions.reviewName":
            result = followup.resolve(VAULT_ROOT, path, p, _load_settings(), _backup_config_file)
        else:
            result = followup.separate(VAULT_ROOT, path, p, _backup_config_file)
        _organizer.wake.set()
        return result
    if method == "organizer.set":
        return _organizer.configure(p)
    if method == "schedule.save":
        return save_schedule(p.get("enabled"), p.get("times"))
    if method == "apple.openAccess":
        return apple_check.open_access_settings(VAULT_ROOT)
    if method == "apple.verify":
        return _apple_check.start()
    if method == "auto.get":
        return {"auto": _auto.status(), "organizer": _organizer.status(), "device": _ui_device(),
                "apple_check": _apple_check.latest(_auto.source_status()), "review": _review.status()}
    if method == "auto.preferences":
        return _auto.set_options(p)
    if method == "auto.set":
        if not isinstance(p.get("enabled"), bool):
            raise ValueError("请指定同步方式")
        return _auto.configure(p["enabled"])
    if method == "auto.login":
        autosync.set_login(p.get("enabled") is True)
        return _auto.status()
    if method == "device.disconnect":
        if _auto.enabled:
            _auto.configure(False)
        return disconnect_notepin()
    if method == "device.files":
        return list_notepin_files()
    if method == "device.setFindMy":
        if type(p.get("enabled")) is not bool:
            raise ValueError("请选择 Apple 查找状态")
        result = set_notepin_find_my(p["enabled"])
        autosync.power.save_reading(VAULT_ROOT, autosync.driver.connection_status(), _auto.options["history"])
        return result
    if method == "device.migrateOpenPin":
        return migrate_from_openpin()
    if method == "device.importPairingFile":
        return import_pairing_file(Path(str(p.get("path") or "")))
    if method == "device.exportPairingFile":
        return export_pairing_file(Path(str(p.get("path") or "")))
    if method == "device.syncAbort":
        return abort_ble_sync()
    if method == "batch.start":
        if _auto.in_batch or _busy():
            raise RuntimeError("已有任务正在处理，请稍后再试")
        uid = ""
        if p.get("retry"):
            raw_key = str(p["retry"])
            if not re.fullmatch(r"audio::[0-9a-f]{12}", raw_key):
                raise ValueError("请选择已保留的原音")
            with run_batch._batch_lock(wait_seconds=2):
                state = run_batch._safe_read_state(STATE_PATH)
                uid, row, raw = recording_delete._recording(VAULT_ROOT, raw_key, state)
                if recording_delete._group(VAULT_ROOT, uid, row):
                    raise ValueError("已有逐字稿，请刷新会话")
                if p.get("replacement"):
                    uid = _import_repair(uid, row, state, p["replacement"])
                elif uid not in run_batch._safe_read_state(STATE_PATH).get("processed_files", {}):
                    run_batch._atomic_write_json(STATE_PATH, state)
        return api_batch_start(latest_only=bool(p.get("latest_only", False)), retry_uid=uid)
    if method == "jobs.get":
        return api_jobs_get(str(p.get("job_id") or ""))
    if method == "obsidian.supplement":
        with run_batch._batch_lock(wait_seconds=5):
            data = api_recordings_list()
            allowed = {key for item in data["items"] for key, status in item.get("exports", {}).items()
                       if status in ("not_synced", "outdated")}
            keys = p.get("keys")
            if not isinstance(keys, list) or not keys or not set(keys).issubset(allowed):
                raise ValueError("请选择仍缺少的文件")
            settings = _load_settings()
            result = run_batch.sync_outputs_to_obsidian_inbox(settings, selected=set(keys))
            dest, ledger = _load_obsidian_ledger(settings)
            result["remaining"] = [key for key in keys if _check_obsidian_key_status(dest, ledger, key) != "synced"]
            return result
    if method == "obsidian.syncNow":
        with run_batch._batch_lock(wait_seconds=10.0):
            run_batch.refresh_daily_ramblings_md()
            run_batch.refresh_index_md()
            return run_batch.sync_outputs_to_obsidian_inbox(_load_settings())
    raise ValueError(f"未知的 RPC 方法: {method}")


def serve_stdio() -> int:
    """Line-delimited JSON-RPC loop over stdin/stdout with thread pool per request so BLE connects don't block UI reads."""
    out_lock = threading.Lock()

    def _write_resp(payload: Dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with out_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def _handle_line(raw_line: str) -> None:
        req_id = None
        try:
            req = json.loads(raw_line)
            req_id = req.get("id")
            method = str(req.get("method") or "")
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            result = dispatch_rpc(method, params)
            _write_resp({"id": req_id, "ok": True, "result": result})
        except Exception as exc:
            logging.debug(traceback.format_exc())
            _write_resp({"id": req_id, "ok": False, "error": str(exc)})

    import logging

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        recording_delete.resume(VAULT_ROOT)
    except Exception:
        logging.warning("上次删除操作尚未完成，请在全部会话中重试")
    threading.Thread(target=_review.loop, daemon=True, name="Voice review").start()
    _apple_check.resume()
    _auto.start()
    threading.Thread(target=_organizer.loop, daemon=True, name="Antigravity").start()
    for line in sys.stdin:
        s = line.strip()
        if not s:
            continue
        threading.Thread(target=_handle_line, args=(s,), daemon=True).start()
    _organizer.closing = True
    _organizer.wake.set()
    _auto.closing = True
    _auto.wake.set()
    try:
        disconnect_notepin()
    except Exception:
        pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Voice Memory 本地统一仪表盘 JSON-RPC 后端")
    ap.add_argument("--serve", action="store_true", help="启动常驻 stdin/stdout JSON-RPC 服务（供 Voice Memory.app 调用）")
    ap.add_argument("--call", default="", help="单次执行指定 RPC 方法并输出 JSON")
    ap.add_argument("--params", default="{}", help="配合 --call 传入 JSON 参数对象")
    args = ap.parse_args()

    if args.serve:
        return serve_stdio()
    if args.call:
        params = json.loads(args.params) if args.params.strip() else {}
        res = dispatch_rpc(args.call, params)
        print(json.dumps({"ok": True, "result": res}, ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
