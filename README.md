# voice-memory

把 iPhone 和 Apple Watch 的语音备忘录整理成可搜索的 Obsidian 笔记。在 Apple 芯片 Mac 上转写中文，按时间查找原话，再从本机录音截取片段回听。

[English](README_EN.md) · [录音方案比较](https://github.com/a47968207-hash/idea-landscape/blob/main/examples/04-iphone-obsidian/pm-brief.md) · [测试](https://github.com/a47968207-hash/voice-memory/actions/workflows/tests.yml)

**想法是怎样记下来的？** 下图是一次真实运行。程序将 17.7 秒合成普通话转成文字，截取 6 秒原音，再次同步后保留了手写批注。演示缩短了等待时间。

![用合成语音转写、回听和验证批注保留](assets/demo.gif)

## 先用一段测试录音

需要 Apple 芯片 Mac、macOS 14 或更新版本、Python 3.12、FFmpeg 和系统普通话语音 Tingting。首次运行会联网下载依赖和模型，请预留数 GB 空间。已安装 Homebrew 的用户可运行下列命令。

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
python3.12 -m venv .venv
bash scripts/setup_models.sh
.venv/bin/python scripts/demo.py
```

演示用 macOS 合成语音，在临时目录完成转写和同步。退出时删除测试数据。无需打开个人录音目录或指定真实的 Obsidian 仓库。

## 用自己的录音生成笔记

1. 在 iPhone 和 Mac 上为同一 Apple 账户开启[语音备忘录同步](https://support.apple.com/zh-cn/guide/voice-memos/vma6cc4d0571/mac)。录一段约 15 秒的个人独白，在 Mac 上确认它是最近更新的录音。如果不确定，导出文件后使用 `bash scripts/enroll_me.sh file "/路径/独白.m4a"` 代替下面的第一条命令。
2. 在 `config/settings.json` 中检查录音来源。默认检查语音备忘录和 OpenPin。仅需手机录音时将 `openpin.enabled` 设为 `false`。要写入 Obsidian，把 `obsidian_sync.enabled` 改成 `true`，将 `voice_inbox_dir` 指向仓库中的专用目录，例如 `~/Documents/MyVault/voice-inbox`。上级目录须已存在，笔记目录与本项目目录不能相互包含。
3. 登记自己的声音，然后处理最近一条录音。

```bash
bash scripts/enroll_me.sh latest-memo
.venv/bin/python scripts/run_batch.py --latest
```

第一次默认检查最近 24 小时。先在项目的 `episodes/` 查看逐字稿，再到 Obsidian 的 `voice-inbox/ramblings/` 找当天的想法。会议草稿在 `meetings/`。自动同步的内容包括每日笔记、会议草稿和索引。原音和分段逐字稿留在 Mac 上。

**确认结果后再启用定时任务。** 运行 `bash scripts/install_schedule.sh install`，Mac 每天 13:00 和 20:30 处理新录音。运行 `bash scripts/install_schedule.sh uninstall` 可关闭。手机查看笔记还需自行配置 Obsidian 仓库同步。

## 如何保留批注和原音

- **在 Obsidian 里补充内容。** 目标笔记经过编辑后，程序保留原文。如果当天又有新录音，更新稿会出现在 `待合并/`。核对后把需要的段落复制到笔记中。保留批注的笔记后续仍由你合并。项目目录中的文件会重新生成。
- **按时间回听。** 将下面命令中的路径和时间替换成实际值。默认从指定时间前 5 秒开始，片段保存到 `clips/`。
- **独立备份重要原音。** 默认保留期是 30 天。处理已完成且满足清理条件的本地归档会被删除，待确认的录音会保留。程序不删除 Apple 语音备忘录中的源文件。

```bash
.venv/bin/python scripts/clip_audio.py "episodes/文件名.md" 09:15:10 --duration 25
```

## 常见问题

**有几百条旧录音，怎样先试三条？** 先关闭两个自动来源，手动将三份导出文件的副本放入 `inbox/`，运行 `.venv/bin/python scripts/run_batch.py`。再运行一次，检查是否重复生成笔记。若要按日期补录，重新启用语音备忘录，执行 `.venv/bin/python scripts/sync_voice_memos.py --sync --since YYYY-MM-DD`，再运行批处理。按日期导入会选中起始日以来的未同步录音。

**为什么没有笔记？** 先确认 Mac 已下载录音，文件写入完成后再试。输出出现 `permission_denied` 时检查终端的文件访问权限，或改用导出副本。出现 `parent_not_mounted` 时检查 Obsidian 目录。升级后已有的笔记与生成稿不同时，先查看 `待合并/`。

**只用 iPhone 可以吗？** 新录音可先试 [Obsidian 语音捕捉](https://obsidian.md/help/quick-capture)。如果希望继续用语音备忘录、定时归档或按时间截取原音，再考虑本项目。[调研报告](https://github.com/a47968207-hash/idea-landscape/blob/main/examples/04-iphone-obsidian/full-research.md)比较了这些做法，可接着问「不使用 iCloud 时，如何只导入我选好的文件？」

## 数据和运行环境

本地使用 MLX 和 Qwen3-ASR 转写，使用 sherpa-onnx 处理语音活动检测、说话人分离和声纹识别。本人声纹用于区分自己的发言。其他人的姓名需要经同意登记，嘈杂或多人同时说话时请回听核实。录音、声纹、配置和笔记应保存在私人目录。

本地推理和跨设备传输分别配置。使用 iCloud、第三方同步服务或外部 AI 工具时，请先核对哪些文件会离开设备。录音和登记声纹前请取得相关人员同意。

## 进一步阅读

- [手机与随身录音设备的比较](docs/wearable-recorder-vs-phone-memory-pm-brief.md) · [完整研究](docs/wearable-recorder-vs-phone-memory-full-research.md)
- [录音设备使用记录](docs/WHY-PHONE-OVER-HARDWARE.md) · [保留原话的两个案例](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)
- [技术说明](docs/ARCHITECTURE.md) · [Agent 使用说明](.agents/skills/voice-memory/SKILL.md) · [MIT 许可](LICENSE)

在 Linux 或 macOS 上运行 `python3 -m unittest discover -s tests -v` 可检查录音导入和笔记保护。完整转写演示需要上述 Mac 环境。
