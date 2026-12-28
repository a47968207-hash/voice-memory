# 从逐字稿找到原音

这是运行 [Voice Memory 演示](../README.md#先用一段普通话试试)得到的结果。macOS 合成了一段 17.7 秒的普通话，程序用它登记临时测试声纹并在本机转写。以下内容来自这次运行，文件名和时间会随运行时间变化。

> `[16:22:50 · 原音+00:00]` 我：我在散步的时候想到了一个问题，为什么每次我一看到雨伞，就会想起昨天下午那场大雨？我想，可能是因为雨停的时候，天边刚好出现了一道彩虹。明天早晨我要早点出门，再去河边看一看。

- **查找原话。** 搜索「雨伞」可以定位到这一段。`16:22:50` 是录音的开始时间，`原音+00:00` 表示从文件开头播放。
- **截取原音。** 演示按时间 `16:23:00` 定位，截取了一段 6.0 秒的音频。
- **保留批注。** 程序在临时笔记里写入「明早带伞」，再次同步后检查这行字是否还在。本次检查通过。

演示退出时会清除测试文件。处理自己的录音时，可以在 `episodes/` 查看逐字稿，在 `clips/` 查看手动截取的片段。修改同步到 Obsidian 的笔记后，如有新内容，请到 `待合并/` 查看更新稿。

## Reading the example

[Run the demo](../README_EN.md#try-a-mandarin-recording) to generate a 17.7-second synthetic Mandarin recording. The example above shows the speaker label, the start time and the offset in the audio file. Search for `雨伞` (umbrella) to find the passage. In this run, the script located `16:23:00`, extracted six seconds of audio and verified that the note `明早带伞` (bring an umbrella tomorrow morning) survived a second sync.

The demo removes its temporary files when it exits. For your own recordings, look in `episodes/` for transcripts and `clips/` for excerpts you create. If you edit a synced Obsidian note, check `待合并/` for revisions to merge.
