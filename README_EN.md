# Voice Memory

Transcribe NotePin S, iPhone and Apple Watch recordings on an Apple Silicon Mac. Find a conversation by its words, replay a passage by timestamp and optionally publish notes to Obsidian.

**[Open Pin](https://github.com/Obednal97/OpenPin) inspired the NotePin integration.** We chose automatic retrieval of recordings from the device. With the receiver running, Voice Memory waits for recording to stop, then transfers the saved audio over Bluetooth, verifies it and transcribes it locally. Automatic sync leaves the original on the recorder. Parts of the Bluetooth and audio code are adapted from Open Pin. See the [attribution](third_party/OpenPin/NOTICE.md) and [upstream MIT license](third_party/OpenPin/LICENSE).

**The macOS console is optional.** The command-line receiver handles automatic NotePin S transfers on its own.

[中文说明](README.md) · [NotePin setup](#notepin) · [Scheduling](#schedule) · [Optional desktop console](#console) · [Speaker review](#voices) · [Updates](#upgrade)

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

## Local audio

Enable iCloud Voice Memos on your devices or copy audio into `inbox/`. Check the sources in `config/settings.json`. For Apple recordings alone, disable both `openpin.enabled` and `notepin_driver.enabled`. For manual imports only, also disable `apple_voice_memos.enabled`. To recognize your own voice, enroll from a solo recording. Run the second command without `--latest` to process the remaining files.

```bash
bash scripts/enroll_me.sh file "/path/to/solo.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

The first automatic import looks back 24 hours by default. To list Voice Memos visible to your terminal, run `.venv/bin/python scripts/sync_voice_memos.py --list`.

<a id="schedule"></a>
## Schedule a daily check

The receiver processes completed NotePin recordings over Bluetooth. A separate scheduled job checks all enabled sources on the Mac. It also checks the recorder if the command-line receiver is running or the optional console is installed for this checkout. Automatic transfers do not switch Wi-Fi networks.

New configurations use **20:30** once scheduling is enabled. Existing schedules keep their times. Edit `batch_schedule_times` in `config/settings.json` and reinstall to change the times.

```bash
bash scripts/install_schedule.sh install
bash scripts/install_schedule.sh status
```

Use `bash scripts/install_schedule.sh uninstall` to turn off scheduling. The base installation can process local files on its own. For Bluetooth transfers only at scheduled times, install the optional console and enable scheduled processing alone.

<a id="console"></a>
## Optional macOS console

Install the Xcode command line tools and run the `--console` setup above. Keep this checkout in place because the app uses its Python environment.

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

### Connect the recorder

For NotePin S, allow Bluetooth access and migrate your Open Pin pairing under More → NotePin S → More Device Options. Skip pairing for local files. Immediate transfer is off on a new installation. Turn it on under More to receive recordings as they finish. Closing the window keeps the receiver active. Quit the app before starting the command-line receiver.

Smart mode listens for recording events over Bluetooth Low Energy. It checks for missed recordings every five minutes and on reconnection. The daily check includes local Apple Voice Memos. Both automatic modes use Bluetooth and keep the originals on the recorder. More lets you adjust the interval, battery threshold and quiet hours. Turn off Smart mode to use the schedule alone.

If the recorder is unavailable during a scheduled check, the app processes local files first and tries to reconnect for up to five minutes. Later scheduled checks or a Smart mode reconnection can retrieve missed recordings.

To pair with your iPhone, pause the Mac connection for ten minutes under More. Follow [PLAUD’s Find My instructions](https://support.plaud.ai/hc/en-us/articles/57806296675225-How-to-set-up-Find-My-for-my-Plaud-NotePin-S) and confirm the recorder appears in Items. The console reads only the device switch. Save your recordings first, as [the PLAUD app removes transferred recordings from the device](https://support.plaud.ai/hc/en-us/articles/53640104184985-Transfer-Files). Disconnect in PLAUD, quit the phone app and confirm the Mac reconnects. If pairing information from another client prevents a connection, back up all recordings before reviewing the device binding. [Removing a device permanently erases unsynced recordings](https://support.plaud.ai/hc/en-us/articles/63429895998617-Unbind-a-device-from-your-account). Once registered, use Find My directly to locate the recorder.

### Check Apple Voice Memos

Use More → Apple Local Recordings → Check Read Access to decode local Voice Memos without importing or transcribing them. This check includes local recordings older than the initial import window. Terminal and the console have separate permissions. If access is denied, check Voice Memory in [Privacy & Security](https://support.apple.com/guide/mac-help/mchl211c911f/mac) and reopen the app.

<a id="voices"></a>
### Review speaker suggestions

Choose “This is me” to correct a speaker in one session. After 30 seconds without another edit, the app compares unconfirmed clips locally and suggests names for you to review. Use Review Now to start immediately. Temporary embeddings stay in memory during the review. The review leaves past transcripts and enrolled profiles unchanged. If similar clips from separate recordings match your corrections, you can listen and explicitly add a sample to your profile. Existing personal samples are preserved.

### Find sessions and manage original audio

Search by subject, date, speaker or transcript and select a timestamp to listen. To delete a recording, use the trash button in All Sessions. The confirmation shows all sessions sharing that audio file. This permanently deletes the app’s original audio, received copies and pending speaker samples. Linked sessions and their text are deleted by default. Clear the checkbox to keep them. Future imports skip byte-identical copies of deleted recordings. Enrolled voices, separate notes, exports and external source files are preserved.

### Optional summaries and knowledge notes

To enable optional summaries, install and sign in to the [Antigravity CLI](https://antigravity.google/docs/cli/headless/), then enable automatic organization under More. This sends new transcript text to the selected model, Gemini Carbon High by default. Audio and voiceprints stay local. You can manage Apple recordings and knowledge publishing separately. Knowledge notes use a subject and an action as the title and include the original quote, time and transcript link.

For Obsidian, enable `obsidian_sync.enabled` and set `voice_inbox_dir` to a dedicated folder in a vault outside the checkout. Edit the copies there. Sync preserves edits and places competing revisions in `待合并/` for review. Set `obsidian_sync.decision_vault_index` to the absolute path of your wiki index. To publish knowledge notes, create a `tacit-knowledge/` directory beside the index and enable knowledge publishing in the console.

<a id="upgrade"></a>
## Update an existing installation

Run `git pull --ff-only` from your checkout. If dependencies have changed, rerun the setup command for your installation. Existing settings are preserved. Command-line users only need to restart their receiver.

The optional console loads its interface and Python code from the checkout by default. Keep it in a trusted directory. Quit and reopen the console after routine updates. The installer verifies the current app and preserves its signature when native components are unchanged.

To replace native components or migrate from a bundled interface, quit the app and run `bash scripts/build_macos_app.sh --replace-native`. macOS may request permission again when the ad hoc signature changes. Set `VOICE_MEMORY_SIGN_IDENTITY` to use an installed signing identity. Use `--build-only` to stage a build with bundled web assets without installing it.

See [the processing guide](docs/ARCHITECTURE.md) for how the receiver, transcription and optional console work together.

## Privacy and retention

Speech recognition runs locally. iCloud and any vault sync service you choose may transfer files across devices. Obtain consent before recording or enrolling voices. Keep separate backups. The default configuration retains archived audio indefinitely and leaves Apple Voice Memos originals untouched.

[MIT license](LICENSE)
