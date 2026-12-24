---
name: voice-memory
description: >-
  Local 0-Token Apple Silicon voice pipeline for iPhone / Apple Watch Voice Memos -> Qwen3-ASR 1.7B MLX transcription, 3D-Speaker CAM++ Chinese voiceprint identification, solo-rambling daily inbox distillation, 4-tier value routing, and multi-device Obsidian sync.
  Trigger when processing new Voice Memos recordings, reviewing daily solo ramblings & fleeting thoughts, running post-meeting motive & decision debriefs (`--latest`), managing enrolled speaker voiceprints, or slicing 25-second raw audio evidence clips by wall-clock timestamp.
---

# `voice-memory` — Local 0-Token Voice Ear Layer for Obsidian & Personal Agents

- **End-to-End Flow**: `iPhone / Apple Watch Voice Memos` → `iCloud Sync to Mac` (`APFS cp -c` zero-extra-disk clone) → `Apple Silicon Local 0-Token Engine` (`Qwen3-ASR-1.7B-8bit MLX` + `pyannote-segmentation-3-0` + `3D-Speaker CAM++` + `Silero VAD`) → `Obsidian Multi-Device Inbox` (`voice-inbox/`).

---

## 0. Voiceprint Safety Rules (Highest Priority)

1. **Never label unknown speakers unprompted**: Unless the user explicitly asks to confirm or enroll a speaker, never run `speaker_cli.py confirm` or `enroll` on your own. Keep unidentified speakers as `未标记说话人`.
2. **Do not enroll external lecturers or passersby**: External speakers in Tier 2 lectures/tutorials and Tier 3 casual clips must never be enrolled into `config/voiceprints.json`.
3. **High-precision direct cosine match only**: Automatic name filling requires direct cosine similarity `>= 0.64` and a `>= 0.03` margin over the runner-up.

---

## 1. Four-Tier Value Routing Gate (`0 Token` Local Triage)

- **Tier 1 (`tier_1_decision`) — Scheduled Meetings, VIP Decisions & Ad-Hoc Work Discussions**:
  - Triggered by calendar match, `[★重点标记]` VIP voiceprint, enrolled colleague discussing work terms, or uninvited work-meeting rescue (`>=120s & >=3 terms` or `>=45s & >=5 terms`).
  - Generates timestamped transcript (`episodes/*.md`) + structured meeting draft (`meetings/*.md`), mirrored to Obsidian `voice-inbox/meetings/`.
- **Tier 2 (`tier_2a_lecture` / `tier_2b_tutorial`) — External Talks & Hands-On Tutorials**:
  - Keeps external talks and software tutorials isolated from your core decision vault so third-party opinions never pollute your own project decisions.
- **Tier 3 (`tier_3_personal_chat`) — Solo Ramblings (First-Class Citizen!) & Personal Conversations**:
  - Distinguishes solo monologues (`solo_rambling_work` / `solo_rambling_idea`) from multi-person meetings even when you talk about work alone for minutes.
  - Rolls up daily thoughts into `ramblings/YYYY-MM-DD_每日碎碎念与闪念汇总.md` with a top **3-Line Evening Triage Card** (*Todos & Commitments / Subjective Judgments / Open Questions*) and mirrors incrementally to Obsidian `voice-inbox/ramblings/` for reading on iPhone, iPad, or Mac.
- **Tier 4 (`tier_4_ambient_delete`) & `tier_pending_calendar` (5-Lock Safety Net)**:
  - Drops pure ambient background chatter only when there is zero self-voiceprint within `±15 min`, no meeting match, and all 5 uncertainty locks pass; any uncertain clip is held safely in `tier_pending_calendar`.

---

## 2. Quick CLI Reference

```bash
# 1. Inspect or sync new Apple Voice Memos (automatically called by run_batch.py)
.venv/bin/python scripts/sync_voice_memos.py --list
.venv/bin/python scripts/sync_voice_memos.py --sync

# 2. Fast post-meeting processing of the latest recording only
.venv/bin/python scripts/run_batch.py --latest

# 3. Full batch run / dry-run 30-day retention check
.venv/bin/python scripts/run_batch.py
.venv/bin/python scripts/run_batch.py --dry-run-purge

# 4. Enroll your own voice (10 seconds) or manage speaker tags
bash scripts/enroll_me.sh latest-memo
.venv/bin/python scripts/speaker_cli.py list
.venv/bin/python scripts/speaker_cli.py confirm <pending_id> "<Name>"
.venv/bin/python scripts/speaker_cli.py tag "<Name>" --tag "<Role>" --vip

# 5. Cut a 25-second raw audio proof clip in 0.2s by wall-clock time
.venv/bin/python scripts/clip_audio.py episodes/<episode.md> 15:42:30
```
