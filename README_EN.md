# voice-memory

Turn iPhone and Apple Watch Voice Memos into searchable Markdown notes for Obsidian. Transcribe Mandarin on an Apple Silicon Mac, find a passage by timestamp, and clip the original audio for playback.

[中文说明](README.md) · [Compare recording workflows (Chinese)](https://github.com/a47968207-hash/idea-landscape/blob/main/examples/04-iphone-obsidian/pm-brief.md)

![Transcribing synthetic Mandarin, extracting a clip and preserving an edit](assets/demo.gif)

## Try it with synthetic audio

Use macOS 14 or later on Apple Silicon with Homebrew and the Tingting system voice. The first run downloads dependencies and model weights. The demo uses a temporary folder and leaves your personal recordings and vault alone.

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
python3.12 -m venv .venv
bash scripts/setup_models.sh
.venv/bin/python scripts/demo.py
```

## Import your own recordings

Enable Voice Memos in iCloud on both devices. Check the sources in `config/settings.json`. Disable `openpin.enabled` if you only use Voice Memos. Set `obsidian_sync.enabled` to `true` and point `voice_inbox_dir` at a dedicated subfolder of an existing vault outside the checkout. Enroll your voice from a short solo recording, then process the latest recording.

```bash
bash scripts/enroll_me.sh file "/path/to/solo.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

The first import looks back 24 hours by default. Run without `--latest` for the rest. Check `episodes/` on the Mac and `ramblings/` in the destination. Enable scheduled runs at 13:00 and 20:30 with `bash scripts/install_schedule.sh install`. Use `uninstall` to stop them.

Edit the copies in Obsidian. The next sync preserves your changes and puts a competing revision in `待合并/` for manual review. Files inside the checkout are regenerated. Only the index, daily notes and meeting drafts are published to the vault.

## Privacy and retention

Speech recognition runs locally. iCloud and any vault sync service you choose may transfer files across devices. Obtain consent before recording or enrolling voices. Keep a separate backup of audio you want to retain. Completed, eligible local archives expire after 30 days by default. Apple Voice Memos originals remain untouched.

[MIT license](LICENSE)
