# Voice Memory

Transcribe NotePin S, iPhone and Apple Watch recordings on an Apple Silicon Mac. Find a conversation by its words, replay a passage by timestamp and optionally publish notes to Obsidian.

**[Open Pin](https://github.com/Obednal97/OpenPin) inspired the NotePin integration.** We chose automatic retrieval of recordings from the device. When recording stops, Voice Memory transfers the saved audio over Bluetooth, verifies it and transcribes it locally. Automatic sync leaves the original on the recorder. Parts of the Bluetooth and audio code are adapted from Open Pin. See the [attribution](third_party/OpenPin/NOTICE.md) and [upstream MIT license](third_party/OpenPin/LICENSE).

**The macOS console is optional.** The command-line receiver handles automatic NotePin S transfers on its own.

[中文说明](README.md) · [NotePin setup](#notepin) · [Optional desktop console](#console)

The demo transcribes 17.7 seconds of synthesized Mandarin, extracts a six-second clip and preserves an edit during a second sync.

![Transcribing Mandarin, extracting a clip and preserving an edit](assets/demo.gif)

## Get started

Use macOS 14 or later on Apple Silicon with Homebrew. The initial download needs several GB of disk space.

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
```

Choose one installation command. You can add components later without replacing your configuration.

| Use case | Install |
| --- | --- |
| Apple Voice Memos, audio files or recordings already downloaded by Open Pin | `bash scripts/setup_models.sh` |
| Receive recordings directly from a paired NotePin S | `bash scripts/setup_models.sh --notepin` |
| Optional macOS console with search, filters and playback | `bash scripts/setup_models.sh --console`, then [build the app](#console) |

Try `.venv/bin/python scripts/demo.py` using the macOS Tingting voice. The demo runs in a temporary directory without using personal recordings.

<a id="notepin"></a>
## Automatically receive NotePin S recordings

Pair your device in Open Pin on this Mac first. Leave Open Pin installed during migration, but quit it to free the Bluetooth connection. The repository contains no pairing keys. After installing with `--notepin` or `--console`, run the first command once and the second whenever you want to start the receiver.

```bash
.venv/bin/python scripts/watch_notepin.py --migrate-open-pin
.venv/bin/python scripts/watch_notepin.py
```

Allow Bluetooth access for your terminal and keep the Mac awake and in range. The receiver waits for a stable file size, verifies the transfer and retries after disconnections. Look in `episodes/` for transcripts. Press Ctrl+C to stop. Run one receiver at a time.

## Local audio and scheduling

Enable iCloud Voice Memos on your devices or copy audio into `inbox/`. Check the sources in `config/settings.json`. For Apple recordings alone, disable both `openpin.enabled` and `notepin_driver.enabled`. For manual imports only, also disable `apple_voice_memos.enabled`. To recognize your own voice, enroll from a solo recording. Run the second command without `--latest` to process the remaining files.

```bash
bash scripts/enroll_me.sh file "/path/to/solo.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

The first automatic import looks back 24 hours by default. Run `bash scripts/install_schedule.sh install` to schedule daily imports at 13:00 and 20:30. Adjust `batch_schedule_times` and reinstall to change the times. Use `uninstall` to stop. Without a running receiver or installed console, the schedule processes files already on the Mac.

<a id="console"></a>
## Optional macOS console

Install the Xcode command line tools and run the `--console` setup above. Keep this checkout in place because the app uses its Python environment.

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

Allow Bluetooth access, migrate your Open Pin pairing under More if needed, and enable automatic sync. Closing the window keeps sync active. Quitting the app pauses it. Search by subject, date, speaker or transcript and select a timestamp to listen.

To enable optional summaries, install and sign in to the [Antigravity CLI](https://antigravity.google/docs/cli/headless/), then enable automatic organization under More. This sends new transcript text to the selected model. Audio and voiceprints stay local. You can manage Apple recordings and knowledge publishing separately.

For Obsidian, enable `obsidian_sync.enabled` and set `voice_inbox_dir` to a dedicated folder in a vault outside the checkout. Edit the copies there. Sync preserves edits and places competing revisions in `待合并/` for review. Set `obsidian_sync.decision_vault_index` to your wiki index to link recordings to knowledge pages with supporting quotes.

## Privacy and retention

Speech recognition runs locally. iCloud and any vault sync service you choose may transfer files across devices. Obtain consent before recording or enrolling voices. Keep separate backups. The default configuration retains archived audio indefinitely and leaves Apple Voice Memos originals untouched.

[MIT license](LICENSE)
