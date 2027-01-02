# Voice Memory

**You remember the decision. What made you change your mind?** Search for a phrase on your Mac, find the conversation in a timestamped Mandarin transcript and replay the moment you want to check.

I often work through ideas on my walk home. Months later, when preparing a talk, I could still find my conclusion in my notes. The example that had convinced me was missing. I wanted to keep the original recording alongside the words, whether I was thinking out loud or discussing a problem with colleagues.

[Open Pin](https://github.com/Obednal97/OpenPin) inspired the automatic transfer from PLAUD NotePin S. By default, Voice Memory receives completed recordings up to 10 MB over Bluetooth and transcribes them on your Mac. Larger files stay on the recorder until you start a Wi-Fi transfer. If you use an iPhone or Apple Watch, you can import Voice Memos already on your Mac.

[中文说明](README.md) · [NotePin S](#notepin) · [Scheduling](#schedule) · [Optional console](#console) · [Preview and customize](docs/CONSOLE.md#english) · [Updates](#upgrade)

## Find the discussion behind a phrase

Remember someone mentioning five empty chairs? Search for that phrase, play just the matching turn and check why the group chose to improve waitlist notifications. The optional console shows the recording, transcript and related notes together. This book club example uses fictional data.

![The optional console showing a conversation, summary, waveform and per-turn playback controls](docs/assets/console-overview.png)

With Python 3 and a checkout, run `python3 scripts/preview_console.py` to explore the interface offline. You can change the layout, colors, search and reading behavior. [See the design rationale and working examples](docs/CONSOLE.md#english).

## Standalone command line

![Transcribing synthetic Mandarin speech, extracting a clip and keeping a note after sync](assets/demo.gif)

[See the transcript and annotation](docs/TRANSCRIPT-EXAMPLE.md#reading-the-example) · [Two examples from my own recordings, in Chinese](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)

## Try a Mandarin recording

Use an Apple Silicon Mac with macOS 14 or later, Homebrew, Git and several GB of free space for the models. **The command line works on its own. The macOS console, Obsidian and Antigravity are optional.**

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git && cd voice-memory
bash scripts/setup_models.sh
.venv/bin/python scripts/demo.py
```

The terminal shows a transcript about an umbrella, the duration of a six-second clip and the annotation `明早带伞` (bring an umbrella tomorrow morning) after a second sync. The demo uses the macOS Tingting voice and removes its temporary files on exit. The animation skips some waiting time.

## Why keep the recording alongside the transcript?

A summary helps me skim. When revisiting a decision, I want the example that changed my mind and the assumptions I made at the time. Text makes the passage easy to find. Audio keeps the pauses and tone.

| What I wanted to explain | What the recording preserved | How I used it |
| --- | --- | --- |
| Why an AI editor kept missing the tone I wanted | I had collected edits I liked and rejected, along with my reasons, and given the model those examples | I could explain which editorial judgments I had made explicit |
| Why keep original material for future use | A question from my walk home. Did the speaker sound hesitant or upset? | When a transcript is ambiguous, I can replay the passage in context |

I put my phone on the table in meetings. On winter walks, my coat muffled the microphone, so I tried a NotePin S on my collar. Both sources are searchable on the same Mac. Overlapping speech can lead to errors in words and speaker labels. Replay important passages to check them.

For reusable notes, turn on [Antigravity in the optional console](#knowledge). Each knowledge note includes a quote, a timestamp and a transcript link so you can check the conditions behind the original decision.

### How it compares with existing tools

| Existing tool | When to use it instead | Why Voice Memory exists |
| --- | --- | --- |
| **[Anarlog (formerly Hyprnote)](https://github.com/fastrepl/anarlog)** | **Live meetings at your desk**: captures system + mic audio without meeting bots via a packaged installer | Built for **away-from-desk spoken thoughts and in-person discussions**, with a two-layer `voice-inbox/` staging separation so single-session notes do not clutter your curated Obsidian vault |
| **[Open Pin](https://github.com/Obednal97/OpenPin)** | **English-first single-device NotePin S users**: native macOS installer with Whisper and conversation coaching | Unifies **both iPhone/Watch Voice Memos and NotePin S** (with cross-device overlap deduplication), pairs `Qwen3-ASR-1.7B` (Apple MLX) + `3D-Speaker CAM++` for **Mandarin & mixed Chinese-English technical speech**, and pairs with [openpin-cn-bridge](https://github.com/a47968207-hash/openpin-cn-bridge) for China Mainland `plaud.cn` pairing |
| **MacWhisper Pro / [VoiceInk](https://github.com/Beingpax/VoiceInk)** | **System-wide dictation or quick one-off file transcription** | Strict **anti-pollution voiceprint workbench** separating one-session speaker renames from consent-verified long-term voiceprint enrollment |
| **Apple Voice Memos / Obsidian Voice Capture** | **Quick solo voice notes** with zero setup | Adds **multi-speaker diarization** (missing in Apple's native transcript), collar-mic coverage when your phone is muffled in a winter coat pocket, and full reasoning-process preservation with verbatim quote verification |

### Related projects in the same product workflow

- **[idea-landscape](https://github.com/a47968207-hash/idea-landscape)** — Before writing code, check built-in software features, SaaS paywalls, admin permission walls, and open-source repo health to decide whether to use an existing feature, buy, or build.
- **[gpt-review](https://github.com/a47968207-hash/gpt-review)** — Before shipping a spec, PRD, or patch, run an independent cross-model fact & logic audit (separating hard user constraints from model assumptions) plus an offline zero-context reader test.
- **voice-memory** — Capture day-to-day discussions and first-pass spoken reasoning locally on Apple Silicon so the "why" behind decisions survives into your knowledge base.

## Everyday tasks

Run these commands from the project directory. You can add components later without replacing your settings.

| Task | What to run |
| --- | --- |
| Transcribe Voice Memos, exported audio or files saved by Open Pin | [Configure the sources](#local-audio), then run `.venv/bin/python scripts/run_batch.py` |
| Receive NotePin S recordings automatically | `bash scripts/setup_models.sh --notepin`, then [migrate the pairing and start the receiver](#notepin) |
| Check enabled sources every evening | `bash scripts/install_schedule.sh install`. New configurations default to [20:30](#schedule) |
| Search and replay sessions in the desktop app | `bash scripts/setup_models.sh --console`, then [build the optional console](#console) |
| Edit speaker profiles | [Use the CLI](#speaker-cli) or [review suggestions in the console](#voices) |

<a id="notepin"></a>
## Automatically receive NotePin S recordings

Pair your device in Open Pin on this Mac first. Leave Open Pin installed during migration, but quit it to free the Bluetooth connection. The repository contains no pairing keys. After installing with `--notepin` or `--console`, run the first command once and the second whenever you want to start the receiver.

```bash
.venv/bin/python scripts/watch_notepin.py --migrate-open-pin
.venv/bin/python scripts/watch_notepin.py
```

Allow Bluetooth access for your terminal and keep the Mac awake and in range. The receiver waits for a stable file size, verifies the transfer and retries after disconnections. Look in `episodes/` for transcripts. Press Ctrl+C to stop. Run one receiver at a time.

The command-line receiver uses the saved Bluetooth size limit, or 10 MB by default. Append `--ble-max-mb 20` to change it for one run or `--ble-max-mb 0` to remove the limit. For a one-time Wi-Fi transfer, stop the receiver and run the commands below. These install the optional transfer dependencies without building the console. The second command asks before switching networks, transcribes verified recordings and exits.

```bash
.venv/bin/python -m pip install -r requirements-console.txt
.venv/bin/python scripts/watch_notepin.py --wifi-once
```

## Local audio

Enable iCloud Voice Memos on your devices or copy audio into `inbox/`. Check the sources in `config/settings.json`. For Apple recordings alone, disable both `openpin.enabled` and `notepin_driver.enabled`. For manual imports only, also disable `apple_voice_memos.enabled`. To recognize your own voice, enroll from a solo recording. Run the second command without `--latest` to process the remaining files.

```bash
bash scripts/enroll_me.sh file "/path/to/solo.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

The first automatic import looks back 24 hours by default. To list Voice Memos visible to your terminal, run `.venv/bin/python scripts/sync_voice_memos.py --list`.

<a id="speaker-cli"></a>
## Edit speaker profiles from the command line

The base installation can edit existing profiles. For example, if Lin has agreed to voice enrollment, check the registered name and update the role and notes.

```bash
.venv/bin/python scripts/speaker_cli.py list
.venv/bin/python scripts/speaker_cli.py tag "Lin" --role "Product designer" --remark "Reviews mobile screens with me"
```

Omitted fields keep their values. Use `--remark ""` to clear a note. Editing a profile preserves voice samples. The role may appear in the local index. Notes stay out of the index and meeting minutes. Avoid sensitive details in commands because your shell may keep a history.

<a id="schedule"></a>
## Schedule a daily check

The receiver processes completed NotePin recordings over Bluetooth. A separate scheduled job checks all enabled sources on the Mac. It also checks the recorder if the command-line receiver is running or the optional console is installed for this checkout. Automatic transfers do not switch Wi-Fi networks.

Under **更多 → 蓝牙与节能设置 → 蓝牙单份上限**, choose 5, 10, 20, 50 or 100 MB or remove the limit. Immediate, scheduled and manual Bluetooth transfers use this limit. Local Apple Voice Memos are unaffected. The transfer bar shows the count and size of larger files. Select **Wi-Fi 批量快传** and confirm to receive all missing recordings. Interrupted large files wait for the next manual Wi-Fi transfer.

In the optional console, expand the transfer bar to see each recording, bytes received, speed, estimated time for the current pass, and verification status. The Mac checks the recording ID, packet offsets, file size, Opus frame count and decoded sample count. With end field 160, a matching end marker and tail plus successful local checks allow transcription after a single transfer. The original stays on the recorder. If data is missing or damaged, the receiver retries when the recorder is idle. Persistent failures are retried at increasing intervals without blocking other recordings. Bluetooth transfers have no overall time limit. After a disconnect, the receiver checks an overlapping range before resuming. If the device rejects the range or the data differs, the receiver restarts that file and skips verified recordings.

Select **Wi-Fi 快传** to switch manually. The Mac temporarily joins the recorder’s hotspot and may lose internet access. If macOS hides the network name, enter the current saved Wi-Fi name. No password is needed. Voice Memory tries to reconnect and checks the result even after a failed transfer. Verified recordings proceed to transcription even if the Mac cannot confirm the original network. Check the Wi-Fi menu or expand the network warning in the console. You do not need to transfer verified recordings again.

New configurations use **20:30** once scheduling is enabled. Existing schedules keep their times. Edit `batch_schedule_times` in `config/settings.json` and reinstall to change the times.

```bash
bash scripts/install_schedule.sh install
bash scripts/install_schedule.sh status
```

Use `bash scripts/install_schedule.sh uninstall` to turn off scheduling. The base installation can process local files on its own. For Bluetooth transfers only at scheduled times, install the optional console and enable scheduled processing alone.

<a id="console"></a>
## Optional macOS console

I usually remember a phrase, a speaker or an approximate date. The console lets me find a conversation across recording sources and listen without leaving the transcript. Transfer progress appears when needed. Device and automation settings live under 更多 (More). [Explore the UI and adapt it](docs/CONSOLE.md#english).

Install the Xcode command line tools and run the `--console` setup above. Keep this checkout in place because the app uses its Python environment.

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

### Connect the recorder

For NotePin S, allow Bluetooth access and migrate your Open Pin pairing under More → NotePin S → More Device Options. Skip pairing for local files. Immediate transfer is off on a new installation. Turn it on under More to receive recordings as they finish. Closing the window keeps the receiver active. Quit the app before starting the command-line receiver.

Smart mode listens for recording events over Bluetooth Low Energy. It checks for missed recordings every five minutes and on reconnection. The daily check includes local Apple Voice Memos. Both automatic modes use Bluetooth and keep the originals on the recorder. More lets you adjust the interval, battery threshold and quiet hours. Scheduled checks still process local recordings when battery protection or quiet hours defer recorder downloads. For scheduled transfers only, disable immediate transfer and keep the daily schedule enabled.

If the recorder is unavailable during a scheduled check, the app processes local files first and tries to reconnect for up to five minutes. Later scheduled checks or a Smart mode reconnection can retrieve missed recordings.

To pair with your iPhone, pause the Mac connection for ten minutes under More. Follow [PLAUD’s Find My instructions](https://support.plaud.ai/hc/en-us/articles/57806296675225-How-to-set-up-Find-My-for-my-Plaud-NotePin-S) and confirm the recorder appears in Items. The console reads only the device switch. Save your recordings first, as [the PLAUD app removes transferred recordings from the device](https://support.plaud.ai/hc/en-us/articles/53640104184985-Transfer-Files). Disconnect in PLAUD, quit the phone app and confirm the Mac reconnects. If pairing information from another client prevents a connection, back up all recordings before reviewing the device binding. [Removing a device permanently erases unsynced recordings](https://support.plaud.ai/hc/en-us/articles/63429895998617-Unbind-a-device-from-your-account). Once registered, use Find My directly to locate the recorder.

### Check Apple Voice Memos

In the optional console, use More → Apple Local Recordings → Check Read Access. This decodes local files without importing, transcribing or changing the import window. Scheduled sync reports files found, while the read check reports files decoded.

If macOS denies access, choose Open Permission Settings. Finder selects the installed app and [Privacy & Security](https://support.apple.com/guide/mac-help/mchl211c911f/mac) opens. Full Disk Access is broad. Grant it only if you trust the app. If access is already enabled but still denied, remove just the Voice Memory entry from that list, drag the selected app back in, enable it and quit and reopen Voice Memory. Keep the app and recordings in place. There is no need to grant access to a system Python interpreter.

After an access failure, the console checks again on startup. The installer also requests a read check after a signing identity change, such as switching from ad hoc signing to Apple Development. The permissions list may still show the old app as enabled. New recordings follow your existing sync schedule. If the folder is missing or the index cannot be read, check that Voice Memos can play the downloaded recordings on this Mac and retry.

### Recover recordings and check notes

A failed file keeps its original audio and retry time while other recordings continue. In All Sessions, filter for items needing review. You can play, transcribe again or delete an archived recording without a transcript. A repaired copy is imported as a separate local recording. A scheduled transfer queues verified recordings locally even if Bluetooth disconnects. Incomplete transfers wait for the next connection.

For simultaneous Apple and NotePin recordings, the app compares both timing and speech text. You can unlink a backup in its session view. If deletion is interrupted, reopening the console restores files before commit or finishes removing the confirmed copies after commit. The history check in More lets you select missing transcripts, meeting notes and daily notes individually.

NotePin and Apple have separate automatic organization switches. Resuming processes future sessions by default. Select a source to include its recordings from the pause. Manually imported recordings require per-session consent. The knowledge tab distinguishes unsupported quotes, no reusable experience, disabled publishing and write failures. You can retry publishing saved insights without calling the model again. After a speaker correction, review changes to generated summaries and optionally append a correction to linked knowledge pages. Handwritten notes stay intact.

<a id="voices"></a>
### Review speaker suggestions

Under Enrolled Voices, edit Role and Notes separately. When you enroll someone from a session, the app suggests a role from that speaker’s own description of their work. It uses the session topic or enrollment source for notes. If the role is unclear, the field stays blank. Edit suggestions at enrollment or confirm them later in the list. Saving an empty field clears it. Adding samples preserves your edits. Notes stay out of meeting minutes and the index.

Choose “This is me” to correct a speaker in one session. After 30 seconds without another edit, the app compares unconfirmed clips locally and suggests names for you to review. Use Review Now to start immediately. Temporary embeddings stay in memory during the review. The review leaves past transcripts and enrolled profiles unchanged. If similar clips from separate recordings match your corrections, you can listen and explicitly add a sample to your profile. Existing personal samples are preserved.

### Find sessions and manage original audio

Search by subject, date, speaker or transcript. Select **听这段** to play just one turn, pause or resume. Select another turn to switch. Timestamps and the waveform start continuous playback. Older transcripts only store start times in whole seconds, so playback boundaries are approximate. To delete a recording, use the trash button in All Sessions. The confirmation shows all sessions sharing that audio file. This permanently deletes the app’s original audio, received copies and pending speaker samples. Linked sessions and their text are deleted by default. Clear the checkbox to keep them. Future imports skip byte-identical copies of deleted recordings. Enrolled voices, separate notes, exports and external source files are preserved.

<a id="knowledge"></a>
### Optional summaries and knowledge notes

To enable optional summaries, install and sign in to the [Antigravity CLI](https://antigravity.google/docs/cli/headless/), then enable automatic organization under More. This sends new transcript text to the selected model, Gemini Carbon High by default. Audio and voiceprints stay local. You can also switch between locally cached Apple MLX transcription models directly under **More → Local Models**. You can manage Apple recordings and knowledge publishing separately. Knowledge notes use a subject and an action as the title and include the original quote, time and transcript link.

For Obsidian, enable `obsidian_sync.enabled` and set `voice_inbox_dir` to a dedicated folder in a vault outside the checkout. Edit the copies there. Sync preserves edits and places competing revisions in `待合并/` for review. Set `obsidian_sync.decision_vault_index` to the absolute path of your wiki index. When `voice_inbox_dir` is configured, single-session `#录音经验` notes are staged in `voice_inbox_dir/experiences/` so your curated `tacit-knowledge/` folder stays free of daily single-recording clutter (falling back to `tacit-knowledge/` beside the index only when `voice_inbox_dir` is unset).

<a id="upgrade"></a>
## Update an existing installation

Run `git pull --ff-only` from your checkout. If dependencies have changed, rerun the setup command for your installation. Existing settings are preserved. Command-line users only need to restart their receiver.

### Recover a blank or unresponsive console

While the window is visible, Voice Memory checks JavaScript and a small region of its own sidebar about every six seconds. It processes the pixels in memory and saves no images. Three consecutive failed checks or a terminated web process trigger a new view. The same background process continues recording transfers and transcription. You do not need to start sync again.

- Choose **恢复控制台** in the app menu or press `⌘⇧R`. If another failure follows two automatic attempts within two minutes, use the recovery button.
- The console tries to restore the last observed tab and session. Unsaved edits may be lost. Checks pause while hidden or minimized. Background launches defer loading the page until the window opens.
- This feature requires a native update. On macOS, `.venv/bin/python tests/check_console_recovery.py` opens an isolated window and simulates a blank page and file reception without connecting to a recorder.

### Update the optional macOS console

Keep the original checkout in a trusted directory. After updating it, run `bash scripts/build_macos_app.sh`. The optional console uses a single installation at `/Applications/Voice Memory.app`. Routine interface and Python updates keep the signed app intact. Quit and reopen it after recording and processing finish to load the changes.

- **Permissions.** The installer checks the project path, identifier and signature. For native changes it checks that each version satisfies the other's [Apple code signing requirement](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements/). Failed checks leave the current app in place.
- **Native updates.** Quit the app and run `bash scripts/build_macos_app.sh --replace-native` to rebuild and check native components. A change to an ad hoc signed binary can prompt macOS to request access again. Append `--allow-identity-change` only if you accept that change. To reuse a local developer certificate, save its 40-digit hex fingerprint from `security find-identity -v -p codesigning` on a single line in `config/macos-signing-identity.txt`. Git ignores this file. The private key stays in Keychain. Signing stops if the certificate is unavailable. Update the fingerprint after renewing the certificate. `VOICE_MEMORY_SIGN_IDENTITY` overrides the local preference. Archive-only builds ignore the preference. A failed post-install check restores the previous app.
- **Build without installing.** Use `bash scripts/build_macos_app.sh --build-only` to create `macos/build/Voice Memory.zip`. It includes web assets and still uses the local checkout. Temporary app bundles are cleaned up after the build. Routine updates do not require unzipping an archive.

After updating, check Voice Memos under More → Apple Local Recordings → Check Read Access. If you use NotePin S, check its connection under More.

## How recordings become notes

```mermaid
flowchart TD
    A["NotePin S stops recording"] --> B["Transfer over Bluetooth and verify audio"]
    B --> C["Local transcription and speaker diarization"]
    D["Voice Memos and local audio"] --> C
    C --> E["Timestamped transcript"]
    E --> F["Replay archived audio by time"]
    E -.-> G["Optional Obsidian sync"]
    E -.-> H["Optional Antigravity processing"]
    H --> I["Topics, summaries, categories and notes with quotes"]
```

| Script | Responsibility |
| --- | --- |
| `watch_notepin.py` and `sync_voice_memos.py` | Receive NotePin S recordings and import Voice Memos from the Mac, respectively |
| `run_batch.py` and `transcribe_engine.py` | Process batches, run Qwen3-ASR with MLX and use sherpa-onnx for speech detection, diarization and voice matching |
| `clip_audio.py` and `obsidian_sync.py` | Extract clips by timestamp and preserve edits when syncing notes |
| `dashboard/organize.py` | Send transcripts to Antigravity when enabled |

Parts of the Bluetooth and audio code are adapted from Open Pin. See the [attribution](third_party/OpenPin/NOTICE.md) and [upstream MIT license](third_party/OpenPin/LICENSE). Automatic transfers leave the original on the recorder.

## Privacy and retention

Speech recognition runs locally. iCloud and any vault sync service you choose may transfer files across devices. Obtain consent before recording or enrolling voices. Keep separate backups. The default configuration retains archived audio indefinitely and leaves Apple Voice Memos originals untouched.

## Run the tests

The base installation runs the demo. The full test suite also requires `cryptography`. Skip the first command if you installed with `--notepin` or `--console`.

```bash
.venv/bin/python -m pip install 'cryptography>=46.0.0'
.venv/bin/python -m unittest discover -s tests -v
```

## Further reading

[Processing guide](docs/ARCHITECTURE.md) · [Device comparison](docs/wearable-recorder-vs-phone-memory-pm-brief.md) · [Agent instructions](.agents/skills/voice-memory/SKILL.md) · [Tests](https://github.com/a47968207-hash/voice-memory/actions/workflows/tests.yml) · [MIT license](LICENSE)
