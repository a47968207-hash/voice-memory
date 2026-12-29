"""Automated regression tests for permanent raw audio retention, data-loss prevention,
offline isolation, NotePin S driver sidecars, and dashboard JSON-RPC mutations.

All tests execute strictly inside isolated `tempfile.TemporaryDirectory()` sandboxes
and never touch personal recordings or Keychain items.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import obsidian_sync  # noqa: E402
import run_batch  # noqa: E402
import sync_openpin  # noqa: E402
import sync_schedule  # noqa: E402
import sync_voice_memos  # noqa: E402
from dashboard import api as dash_api  # noqa: E402


class DataProtectionAndDashboardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "vault"
        self.obs = Path(tmp.name) / "obsidian_inbox"
        self.notepin_dir = Path(tmp.name) / "notepin_support"
        for sub in ("config", "inbox", "archive_audio/2026-12-27", "episodes", "meetings", "ramblings", "models"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.obs.mkdir(parents=True, exist_ok=True)
        (self.notepin_dir / "recordings").mkdir(parents=True, exist_ok=True)

        self.settings = {
            "timezone": "Asia/Shanghai",
            "asr": {"engine": "mlx_audio", "model": "mlx-community/Qwen3-ASR-1.7B-8bit", "offline_only": True},
            "vad_and_slicing": {"vad_threshold": 0.26, "episode_break_silence_sec": 300.0},
            "speaker_voiceprint": {"auto_fill_cosine_threshold": 0.64, "auto_fill_margin_threshold": 0.03},
            "tiering": {"self_soft_cosine_threshold": 0.56, "tier4_physical_delete_enabled": False},
            "calendar_matching": {"offline_cache_only": True, "provider_commands": []},
            "retention": {"raw_audio_keep_days": "forever"},
            "obsidian_sync": {"enabled": True, "voice_inbox_dir": str(self.obs)},
            "notepin_driver": {"enabled": True, "app_support_dir": str(self.notepin_dir), "auto_delete_from_device": False},
        }
        (self.root / "config/settings.json").write_text(json.dumps(self.settings, ensure_ascii=False), encoding="utf-8")
        (self.root / "config/state.json").write_text(json.dumps({"processed_files": {}}), encoding="utf-8")
        (self.root / "config/voiceprints.json").write_text(
            json.dumps(
                {
                    "speakers": {
                        "我": {
                            "name": "我",
                            "centroid": [0.1] * 192,
                            "prototypes": [[0.1] * 192],
                            "samples_count": 2,
                            "total_seconds": 16.0,
                            "vip_alert": False,
                            "tag": "本人",
                        },
                        "测试同事甲": {
                            "name": "测试同事甲",
                            "centroid": [0.2] * 192,
                            "prototypes": [[0.2] * 192],
                            "samples_count": 1,
                            "total_seconds": 8.0,
                            "vip_alert": True,
                            "tag": "协作负责人",
                        },
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (self.root / "config/hotwords.json").write_text(
            json.dumps({"terms": ["混合检索", "语义层"], "people": ["测试同事甲"], "replacements": {"多之能体": "多智能体"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.root / "config/pending_speakers.json").write_text('{"pending":[]}', encoding="utf-8")

        env_patch = patch.dict(
            os.environ,
            {
                "VOICE_MEMORY_HOME": str(self.root),
                "VOICE_MEMORY_NOTEPIN_DIR": str(self.notepin_dir),
                "VOICE_MEMORY_KEYCHAIN": "0",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

        for mod, attr, val in [
            (run_batch, "VAULT_ROOT", self.root),
            (sync_openpin, "VAULT_ROOT", self.root),
            (sync_openpin, "STATE_PATH", self.root / "config/state.json"),
            (sync_openpin, "SETTINGS_PATH", self.root / "config/settings.json"),
            (sync_openpin, "INBOX_DIR", self.root / "inbox"),
            (sync_voice_memos, "VAULT_ROOT", self.root),
            (sync_voice_memos, "STATE_PATH", self.root / "config/state.json"),
            (sync_schedule, "VAULT_ROOT", self.root),
            (sync_schedule, "CACHE_DIR", self.root / "config/schedule_cache"),
            (dash_api, "VAULT_ROOT", self.root),
            (dash_api, "SETTINGS_PATH", self.root / "config/settings.json"),
            (dash_api, "STATE_PATH", self.root / "config/state.json"),
            (dash_api, "VOICEPRINTS_PATH", self.root / "config/voiceprints.json"),
            (dash_api, "PENDING_PATH", self.root / "config/pending_speakers.json"),
            (dash_api, "HOTWORDS_PATH", self.root / "config/hotwords.json"),
        ]:
            p = patch.object(mod, attr, val)
            p.start()
            self.addCleanup(p.stop)

    def _write_sample_episode(self, name: str, tier: str = "tier_1_decision", extra_fm: str = "") -> Path:
        raw_audio = self.root / "archive_audio/2026-12-27/090000_abcdef12_sample.ogg"
        raw_audio.write_bytes(b"OggS" * 512)
        ep_p = self.root / "episodes" / name
        ep_p.write_text(
            "\n".join(
                [
                    "---",
                    f'episode_id: "{ep_p.stem}"',
                    'audio_uid: "abcdef1234567890"',
                    'capture_source: "openpin_notepin_s"',
                    'duplicate_of_episode: ""',
                    'date: "2026-12-27"',
                    'wall_start: "2026-12-27 09:00:00"',
                    'wall_end: "2026-12-27 09:10:00"',
                    "speech_seconds: 120.5",
                    'raw_audio_path: "archive_audio/2026-12-27/090000_abcdef12_sample.ogg"',
                    "raw_offset_start_sec: 0.00",
                    "raw_offset_end_sec: 600.00",
                    'calendar_status: "pending_intranet"',
                    'matched_meeting_id: ""',
                    'matched_meeting_title: ""',
                    'speakers: ["我", "未标记说话人1"]',
                    "self_max_sim: 0.7200",
                    "vip_speakers: []",
                    f'tier: "{tier}"',
                    'episode_kind: "adhoc_work_chat"',
                    "manual_tier_override: false",
                    "crystallized: false",
                    "auto_ignored_tier3: false",
                    *(extra_fm.splitlines() if extra_fm else []),
                    "---",
                    "",
                    "# 对话原话切片：测试讨论",
                    "",
                    "- **日程关联状态**：待核实",
                    "",
                    "## 分段带时间戳对话记录",
                    "",
                    "- **[09:00:05 · 原音+00:05] 我**：我先把中间的推理过程讲清楚，不要只留一句结论。",
                    "- **[09:00:25 · 原音+00:25] 未标记说话人1**：同意，而且未标记说话人1这四个字如果出现在正文里不应该被误替换。",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return ep_p

    def test_1_forever_and_nonpositive_keep_days_never_purge_raw_audio(self):
        old_audio = self.root / "archive_audio/2026-12-27/old_recording.m4a"
        old_audio.write_bytes(b"audio" * 400)
        ancient_ts = (dt.datetime.now(run_batch.SH_TZ) - dt.timedelta(days=400)).isoformat(timespec="seconds")
        state = {
            "processed_files": {
                "h1": {
                    "status": "done",
                    "archived_path": "archive_audio/2026-12-27/old_recording.m4a",
                    "processed_at": ancient_ts,
                }
            }
        }
        for raw_setting in ("forever", "FOREVER", None, "", 0, -1, -30, False):
            parsed = run_batch.parse_keep_days(raw_setting)
            self.assertIsNone(parsed)
            res = run_batch.purge_expired_raw_audio(parsed, state, dry_run=False)
            self.assertEqual(res["removed"], [])
            self.assertEqual(res["candidates"], [])
            self.assertTrue(old_audio.exists())

    def test_2_backfill_never_deletes_transcripts_on_offline_unconfigured_or_safe_tier4(self):
        ep = self._write_sample_episode("2026-12-27_0900-0910_01_abcdef_背景测试.md", tier="tier_pending_calendar")
        fake_engine = MagicMock()

        # Case A: unconfigured / offline_no_cache must skip without touching file
        for sched_st in ("offline_no_cache", "cached_offline", "unconfigured"):
            with patch.object(sync_schedule, "get_schedule_for_date", return_value={"status": sched_st, "events": []}):
                cnt = run_batch.backfill_pending_intranet_episodes(fake_engine, self.settings, state={})
                self.assertEqual(cnt, 0)
                self.assertTrue(ep.exists())

        # Case B: even if live_synced classifies as drop_t4=True, tier4_physical_delete_enabled=False preserves transcript!
        with patch.object(sync_schedule, "get_schedule_for_date", return_value={"status": "live_synced", "events": []}), \
             patch.object(run_batch, "_classify_episode_tier", return_value=("tier_4_ambient_delete", True, True)):
            cnt = run_batch.backfill_pending_intranet_episodes(fake_engine, self.settings, state={})
            self.assertEqual(cnt, 1)
            self.assertTrue(ep.exists(), "Transcript must never be unlinked when tier4_physical_delete_enabled is False")
            meta, _ = run_batch._parse_frontmatter(ep)
            self.assertEqual(meta["tier"], "tier_4_ambient_delete")

    def test_3_corrupt_state_refuses_overwrite_and_missing_archive_is_restored(self):
        corrupt_p = self.root / "config/state.json"
        corrupt_p.write_text("{ broken json ", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            run_batch._safe_read_state(corrupt_p)
        with self.assertRaises(RuntimeError):
            sync_openpin._safe_read_state(corrupt_p)
        with self.assertRaises(RuntimeError):
            sync_voice_memos._safe_read_state(corrupt_p)

        # Now test duplicate done SHA256 whose archive_audio was accidentally missing: inbox copy restores archive!
        inbox_audio = self.root / "inbox/2026-12-27_10-00-00_pin_1766800800.ogg"
        inbox_audio.write_bytes(b"unique_raw_opus_payload_12345")
        f_hash = run_batch._sha256(inbox_audio)
        missing_rel = "archive_audio/2026-12-27/100000_restored.ogg"
        corrupt_p.write_text(
            json.dumps(
                {
                    "processed_files": {
                        f_hash: {
                            "status": "done",
                            "filename": "100000_restored.ogg",
                            "archived_path": missing_rel,
                            "purged_tier4_only": False,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with patch.object(sync_voice_memos, "sync_new_voice_memos", return_value={"status": "ok", "imported": []}), \
             patch.object(sync_openpin, "sync_new_openpin_recordings", return_value={"status": "ok", "imported": []}):
            res = run_batch.run_pipeline()
        self.assertEqual(res["status"], "no_new_audio")
        self.assertTrue((self.root / missing_rel).exists(), "Missing archived raw audio should be restored from inbox copy")

    def test_only_equal_speech_can_link_across_sources_in_both_orders(self):
        start = dt.datetime.now(run_batch.SH_TZ)
        from transcribe_engine import SpeechTurn, EpisodeResult
        def make(text, offset, seconds):
            return EpisodeResult(1, 0, seconds, start+dt.timedelta(seconds=offset),
                                 start+dt.timedelta(seconds=offset+seconds), seconds,
                                 turns=[SpeechTurn(0,seconds,text=text)])
        def duplicate(a, b):
            return run_batch._find_cross_source_duplicate(a, "a", "openpin_notepin_s", [{
                "capture_source":"apple_voice_memos","audio_uid":"b","episode_id":"other",
                "text":run_batch._speech_text(t.text for t in b.turns),
                "wall_start":b.wall_start,"wall_end":b.wall_end}])
        base = "本次核对导入前后的编号，发现有一条记录没有导入，补上之后数量一致。"
        original = make(base, 0, 80)
        self.assertEqual(duplicate(original,make(base.replace("，",""), 1,80)), "other")
        for item in (make("今天我们去公园踏青，然后去图书馆看有关金融历史的书。",0,80),
                     make(base,20,50),make("另外还有一件独立的事情。"+base,0,80),make("",0,80)):
            self.assertFalse(duplicate(original,item))
            self.assertFalse(duplicate(item,original))

    def test_failed_input_does_not_block_batch_and_can_be_repaired(self):
        for hour in (8,9,10):
            (self.root / f"inbox/2026-12-27_{hour:02d}-00-00.wav").write_bytes(bytes([hour]))
        engine = MagicMock()
        engine.split_episodes_on_calendar_boundaries.return_value = []
        def decode(path):
            if path.read_bytes() == bytes([8]):
                raise ValueError("音频不完整")
            return [1.]
        with patch.object(sync_voice_memos,"sync_new_voice_memos",return_value={"status":"ok"}), \
                patch.object(sync_openpin,"sync_new_openpin_recordings",return_value={"status":"ok"}), \
                patch.object(run_batch,"LocalVoiceEngine",return_value=engine), \
                patch.object(run_batch,"decode_audio_16k_mono",side_effect=decode) as read:
            report = run_batch.run_pipeline()
            self.assertEqual(report["files_processed"], 2)
            self.assertEqual(len(report["failed_files"]), 1)
            uid = report["failed_files"][0]["uid"]
            state = run_batch._safe_read_state(dash_api.STATE_PATH)
            row = state["processed_files"][uid]
            self.assertEqual(row["failure_stage"], "decode")
            self.assertTrue((self.root / row["archived_path"]).is_file())
            self.assertEqual(run_batch.run_pipeline()["status"], "no_new_audio")
            self.assertEqual(read.call_count, 3)
            self.assertEqual(run_batch.run_pipeline(retry_uid=uid)["failed_files"][0]["attempts"], 2)
            fixed = self.root / "repair.wav"
            fixed.write_bytes(b"repaired")
            with patch.object(dash_api, "api_batch_start") as batch:
                dash_api.dispatch_rpc("batch.start", {"retry":"audio::"+uid[:12], "replacement":str(fixed)})
                new = batch.call_args.kwargs["retry_uid"]
            self.assertEqual(run_batch.run_pipeline(retry_uid=new)["files_processed"],1)
            self.assertEqual(read.call_count,5)
            self.assertTrue((self.root / row["archived_path"]).exists())
            self.assertEqual(fixed.read_bytes(), b"repaired")

    def test_4_rename_episode_only_does_not_touch_voiceprints_or_other_episodes(self):
        ep1 = self._write_sample_episode("2026-12-27_0900-0910_01_abcdef_第一场.md")
        ep2 = self._write_sample_episode("2026-12-27_1000-1010_01_fedcba_第二场.md")
        vp_before = (self.root / "config/voiceprints.json").read_text(encoding="utf-8")

        res = dash_api.dispatch_rpc(
            "speakers.renameEpisodeOnly",
            {
                "episode_filename": ep1.name,
                "placeholder": "未标记说话人1",
                "real_name": "测试同事甲",
            },
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["voiceprint_written"])
        self.assertEqual((self.root / "config/voiceprints.json").read_text(encoding="utf-8"), vp_before)

        txt1 = ep1.read_text(encoding="utf-8")
        txt2 = ep2.read_text(encoding="utf-8")
        # Structured prefix updated with VIP badge, while body text mentioning "未标记说话人1" remains intact!
        self.assertIn("**[09:00:25 · 原音+00:25] 测试同事甲 [★重点标记]**：", txt1)
        self.assertIn("而且未标记说话人1这四个字如果出现在正文里不应该被误替换", txt1)
        # Second episode untouched!
        self.assertIn("**[09:00:25 · 原音+00:25] 未标记说话人1**：", txt2)

    def test_5_manual_tier_override_persists_and_protects_obsidian_handwritten_edits(self):
        ep = self._write_sample_episode("2026-12-27_0900-0910_01_abcdef_讨论转碎碎念.md", tier="tier_1_decision")
        # Initial sync publishes transcripts/<ep.name>
        run_batch.sync_outputs_to_obsidian_inbox(self.settings)
        obs_tr = self.obs / "transcripts" / ep.name
        self.assertTrue(obs_tr.exists())
        # Simulate user adding handwritten notes to transcripts/<ep.name> in Obsidian
        obs_tr.write_text(obs_tr.read_text(encoding="utf-8") + "\n## 我的手写批注\n不能被删！\n", encoding="utf-8")

        res = dash_api.dispatch_rpc(
            "episodes.setTier",
            {"episode_filename": ep.name, "new_tier": "tier_3_personal_chat"},
        )
        self.assertTrue(res["ok"])
        meta, _ = run_batch._parse_frontmatter(ep)
        self.assertEqual(meta["tier"], "tier_3_personal_chat")
        self.assertTrue(meta["manual_tier_override"])
        # Handwritten note in Obsidian must be preserved untouched!
        self.assertIn("我的手写批注", obs_tr.read_text(encoding="utf-8"))
        # Daily ramblings note now published to Obsidian
        self.assertTrue((self.obs / "ramblings/2026-12-27_每日碎碎念与闪念汇总.md").exists())

        # Backfill must skip manually overridden episodes
        st = run_batch._safe_read_state(self.root / "config/state.json")
        self.assertIn(ep.stem, st.get("manual_tier_overrides") or {})

    def test_6_hotwords_optimistic_lock_and_builtin_notepin_verified_discovery(self):
        hw = dash_api.dispatch_rpc("hotwords.get")
        # Save with wrong hash raises concurrency error
        with self.assertRaises(RuntimeError):
            dash_api.dispatch_rpc(
                "hotwords.save",
                {
                    "terms": hw["terms"] + ["Rerank"],
                    "people": hw["people"],
                    "replacements": hw["replacements"],
                    "expected_version_hash": "stale_hash",
                },
            )
        saved = dash_api.dispatch_rpc(
            "hotwords.save",
            {
                "terms": hw["terms"] + ["Rerank"],
                "people": hw["people"],
                "replacements": hw["replacements"],
                "expected_version_hash": hw["version_hash"],
            },
        )
        self.assertIn("Rerank", saved["terms"])

        # Builtin NotePin verified recording discovery (0s age wait when .complete.json verified=true)
        sid = str(int(dt.datetime.now(run_batch.SH_TZ).timestamp()) - 10)
        ogg = self.notepin_dir / "recordings" / f"{sid}.ogg"
        ogg.write_bytes(b"OggS" * 600)
        (self.notepin_dir / "recordings" / f"{sid}.metadata.json").write_text(
            json.dumps({"driver": "builtin_notepin", "transfer_mode": "ble", "device_serial_tail": "3572", "verified_duration_sec": 18.4}),
            encoding="utf-8",
        )
        (self.notepin_dir / "recordings" / f"{sid}.complete.json").write_text(
            json.dumps({"verified": True, "duration_sec": 18.4, "bytes": ogg.stat().st_size}),
            encoding="utf-8",
        )
        imp = sync_openpin.sync_new_openpin_recordings(settings=self.settings)
        self.assertEqual(imp["status"], "ok")
        self.assertEqual(len(imp["imported"]), 1)
        self.assertEqual(imp["imported"][0]["sid"], sid)


if __name__ == "__main__":
    unittest.main()
