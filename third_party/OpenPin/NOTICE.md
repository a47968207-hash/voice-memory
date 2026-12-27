# Open Pin attribution

[Open Pin](https://github.com/Obednal97/OpenPin) inspired Voice Memory’s choice to fetch recordings directly from a paired NotePin S after recording stops.

Voice Memory adapts code from [Open Pin v2.12.3](https://github.com/Obednal97/OpenPin/commit/9c29ff8284f2b2564468bea195383c9bebf93509) by Ollie Bednal. The upstream [MIT license and copyright notice](LICENSE) are included here.

The adapted components in [scripts/notepin](../../scripts/notepin/) handle device discovery, Bluetooth communication, audio decoding and optional manual Wi-Fi transfer. Voice Memory uses local pairing information, checks completed audio with FFmpeg and keeps the original on the device during automatic sync.

The command-line receiver and the optional macOS console use the same Bluetooth receiver. Local transcription, optional Antigravity summaries and Obsidian publishing are separate processing steps in Voice Memory.
