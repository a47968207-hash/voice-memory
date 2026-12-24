---
name: voice-memory
description: >-
  Local 0-Token Apple Silicon voice pipeline for dual-source capture (iPhone / Apple Watch Voice Memos + Plaud NotePin S via offline OpenPin direct BLE/Wi-Fi sync) -> Qwen3-ASR 1.7B MLX transcription, 3D-Speaker CAM++ Chinese dual-mic voiceprint identification, solo-rambling daily inbox distillation, 4-tier value routing, and multi-device Obsidian sync.
  Trigger when processing new Voice Memos or OpenPin NotePin S recordings, reviewing daily solo ramblings & fleeting thoughts, running post-meeting motive & decision debriefs (`--latest`), managing enrolled speaker voiceprints, or slicing 25-second raw audio evidence clips by wall-clock timestamp.
---

# `voice-memory` — Local 0-Token Dual-Source Voice Ear Layer for Obsidian & Personal Agents

- **End-to-End Flow**:
  - **Source A (Desk Meetings & Always-With-You Backup)**: `iPhone / Apple Watch Voice Memos` → `iCloud Sync to Mac` (`scripts/sync_voice_memos.py`, `APFS cp -c` zero-extra-disk clone)
  - **Source B (Walking / Pocket-Phone Collar Ramblings, Optional)**: `Plaud NotePin S` → `Local OpenPin Direct BLE/Wi-Fi Decrypt` (`~/Library/Application Support/Plaud V2/recordings/*.ogg`, zero cloud subscription, permanent macOS Keychain hardware pairing) → `scripts/sync_openpin.py` (`APFS cp -c` zero-extra-disk clone)
  - **Unified Local Engine**: `Apple Silicon 0-Token Engine` (`Qwen3-ASR-1.7B-8bit MLX` + `pyannote-segmentation-3-0` + `3D-Speaker CAM++` multi-prototype dual-mic matching + `Silero VAD` with P95 far-field AGC + cross-source overlap dedup) → `Obsidian Multi-Device Inbox` (`voice-inbox/`).

---

## 0. Voiceprint Safety Rules (Highest Priority)

1. **Never label unknown speakers unprompted**: Unless the user explicitly asks to confirm or enroll a speaker, never run `speaker_cli.py confirm` or `enroll` on your own. Keep unidentified speakers as `未标记说话人`.
2. **Do not enroll external lecturers or passersby**: External speakers in Tier 2 lectures/tutorials and Tier 3 casual clips must never be enrolled into `config/voiceprints.json`.
3. **High-precision direct cosine match + dual-mic prototypes**: Automatic name filling requires direct cosine similarity `>= 0.64` and a `>= 0.03` margin over the runner-up. When using both iPhone and NotePin S, enroll one clean solo clip from each mic (`enroll_me.sh latest-memo` + `enroll_me.sh latest-openpin`) so `prototypes` covers both acoustic profiles (`0.80+` direct match on both devices).

---

## 1. Four-Tier Value Routing Gate (`0 Token` Local Triage)

- **Tier 1 (`tier_1_decision`) — Scheduled Meetings, VIP Decisions & Ad-Hoc Work Discussions**:
  - Triggered by calendar match, `[★重点标记]` VIP voiceprint, enrolled colleague discussing work terms, or uninvited work-meeting rescue (`>=120s & >=3 terms` or `>=45s & >=5 terms`).
  - Generates timestamped transcript (`episodes/*.md`) + structured meeting draft (`meetings/*.md`), mirrored to Obsidian `voice-inbox/meetings/`.
  - **Cross-Source Overlap Protection**: If both iPhone and NotePin S record the same meeting (`>=45s` & `>=70%` wall-clock overlap), desk iPhone is kept as primary while NotePin S is preserved as `🔁[同场备份]` without generating duplicate meeting drafts.
- **Tier 2 (`tier_2a_lecture` / `tier_2b_tutorial`) — External Talks & Hands-On Tutorials**:
  - Keeps external talks and software tutorials isolated from your core decision vault so third-party opinions never pollute your own project decisions.
- **Tier 3 (`tier_3_personal_chat`) — Solo Ramblings (First-Class Citizen: Preserve the Reasoning Ladder, Never Compress Away the Process!) & Personal Conversations**:
  - **Core Philosophy (Why We Capture Raw Voice Instead of Traditional AI Summaries)**: Ordinary AI summaries chop off your richest middle reasoning steps and leave a dry one-line conclusion — three months later before an interview or talk, your notes are empty of arguments and you still cannot explain *how* you got there. Preserving raw audio + full timestamped rambling transcripts freezes the entire reasoning ladder (`1F Conventional Intuition -> 2F-4F Middle Deduction & Personal Counterexamples -> 5F Final Judgment`), ensuring both repeatable judgment accuracy and expressive depth.
  - Distinguishes solo monologues (`solo_rambling_work` / `solo_rambling_idea`) from multi-person meetings even when you talk about work alone for minutes, tagging each entry with `📱手机` or `📌胶囊`.
  - Rolls up daily thoughts into `ramblings/YYYY-MM-DD_每日碎碎念与闪念汇总.md` with a top **3-Line Evening Index Card** (*Todos & Commitments / Subjective Judgments / Open Questions* — serving as a retrieval signpost, never a replacement for the full reasoning timeline below) and mirrors incrementally to Obsidian `voice-inbox/ramblings/`.
- **Tier 4 (`tier_4_ambient_delete`) & `tier_pending_calendar` (5-Lock Safety Net)**:
  - Drops pure ambient background chatter only when there is zero self-voiceprint within `±15 min`, no meeting match, and all 5 uncertainty locks pass; any uncertain clip is held safely in `tier_pending_calendar`.

---

## 2. Quick CLI Reference

```bash
# 1. Inspect or sync new Apple Voice Memos & local OpenPin NotePin S recordings (both auto-called by run_batch.py)
.venv/bin/python scripts/sync_voice_memos.py --list
.venv/bin/python scripts/sync_openpin.py --list
.venv/bin/python scripts/sync_openpin.py --sync

# 2. Fast post-meeting processing of the latest recording across either device
.venv/bin/python scripts/run_batch.py --latest

# 3. Full batch run / dry-run 30-day retention check
.venv/bin/python scripts/run_batch.py
.venv/bin/python scripts/run_batch.py --dry-run-purge

# 4. Enroll dual-mic self voiceprints (10s each) or manage speaker tags
bash scripts/enroll_me.sh latest-memo
bash scripts/enroll_me.sh latest-openpin
.venv/bin/python scripts/speaker_cli.py list
.venv/bin/python scripts/speaker_cli.py confirm <pending_id> "<Name>"
.venv/bin/python scripts/speaker_cli.py tag "<Name>" --tag "<Role>" --vip

# 5. Cut a 25-second raw audio proof clip in 0.2s by wall-clock time
.venv/bin/python scripts/clip_audio.py episodes/<episode.md> 15:42:30
```
