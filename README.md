# Voice Memory

在 Mac 上把 NotePin S、iPhone 和 Apple Watch 的录音转成带时间戳的中文逐字稿。按原话查找会话，回听对应片段，也可以把笔记同步到 Obsidian。

**NotePin 功能的灵感来自 [Open Pin](https://github.com/Obednal97/OpenPin)。** 我们选用了自动获取设备录音的功能。停止录音后，Voice Memory 会通过蓝牙把已经保存的录音传到 Mac，校验音频，再在本机转写。自动同步保留设备上的原件。部分蓝牙通信与音频处理代码改编自 Open Pin，详见[来源说明](third_party/OpenPin/NOTICE.md)和 [MIT 许可](third_party/OpenPin/LICENSE)。

**macOS 桌面控制台可选。** 用命令行就能自动接收 NotePin S 录音。只想处理手机录音或已有音频，可以直接安装基础版。

[English](README_EN.md) · [自动接收 NotePin S 录音](#notepin) · [安装控制台](#console) · [测试](https://github.com/a47968207-hash/voice-memory/actions/workflows/tests.yml)

下面是一次实际运行。程序将 17.7 秒的合成普通话转成文字，按时间截取 6 秒原音，再次同步时保留了手写批注。演示缩短了等待时间。

![用合成语音转写、回听和验证批注保留](assets/demo.gif)

## 开始使用

需要 Apple 芯片 Mac、macOS 14 或更新版本、Homebrew 和数 GB 可用空间。安装时会下载依赖和模型。先获取项目，进入项目目录。

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
```

根据用途选择一条安装命令。已有项目也可以用这些命令补装组件，脚本会保留现有配置。

| 想做什么 | 安装命令 |
| --- | --- |
| 处理语音备忘录、导出的音频或 Open Pin 已同步到 Mac 的文件 | `bash scripts/setup_models.sh` |
| 直接从 NotePin S 自动接收录音并转写 | `bash scripts/setup_models.sh --notepin` |
| 使用可选的桌面控制台筛选、搜索和回听 | `bash scripts/setup_models.sh --console`，随后[编译应用](#console) |

三种方式都能运行 `.venv/bin/python scripts/demo.py`。演示使用 macOS 的 Tingting 语音和临时目录，退出后清除测试文件。

<a id="notepin"></a>
## 自动接收 NotePin S 录音

1. 在这台 Mac 上用 Open Pin 完成设备配对。首次迁移时保留 Open Pin 应用，退出正在连接设备的程序。仓库不包含设备密钥和配对信息。
2. 使用上表的 `--notepin` 或 `--console` 安装依赖。在项目目录运行下列命令。第一条只需在首次迁移时运行，第二条在前台持续接收录音。

```bash
.venv/bin/python scripts/watch_notepin.py --migrate-open-pin
.venv/bin/python scripts/watch_notepin.py
```

允许终端访问蓝牙，保持 Mac 唤醒、设备在蓝牙范围内。录音停止后，程序等文件大小稳定再传输，校验通过后自动转写。断开连接时会重试。打开 `episodes/` 查看逐字稿。按 `Ctrl+C` 停止接收，下次运行第二条命令即可。命令行接收程序和桌面控制台任选一个运行。

## 处理手机录音和本地文件

1. 在 iPhone 和 Mac 上为同一 Apple 账户开启[语音备忘录同步](https://support.apple.com/zh-cn/guide/voice-memos/vma6cc4d0571/mac)。确认 Mac 上已有音频文件。也可以把音频副本放入 `inbox/`。
2. 检查 `config/settings.json`。只用手机时，可将 `openpin.enabled` 和 `notepin_driver.enabled` 都设为 `false`。只导入指定文件时，再将 `apple_voice_memos.enabled` 设为 `false`。要写入 Obsidian，请开启 `obsidian_sync.enabled`，将 `voice_inbox_dir` 指向仓库中的专用目录，例如 `~/Documents/MyVault/voice-inbox`。上级目录须已存在，笔记目录与本项目目录不能相互包含。
3. 如需识别本人的发言，先用一段只有自己说话的录音登记声纹。第二条命令处理最近的录音，去掉 `--latest` 可处理其余待转写文件。

```bash
bash scripts/enroll_me.sh file "/路径/个人独白.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

首次导入默认回看最近 24 小时。需要定时处理时，运行 `bash scripts/install_schedule.sh install`，默认每天 13:00 和 20:30 执行，时间可在 `batch_schedule_times` 修改后重新安装。使用 `uninstall` 关闭。未运行接收程序且没有安装控制台时，定时任务直接处理 Mac 上已保存的录音。

<a id="console"></a>
## 可选的 macOS 桌面控制台

安装 Xcode 命令行工具并运行上表的 `--console` 安装命令后，执行以下命令。应用使用当前项目的 Python 环境，请保留项目目录。

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

首次使用时允许蓝牙访问。在“更多”中的 NotePin S 设备选项里选择“从 Open Pin 迁移配对”，然后开启“录完即转写”。已经迁移过配对的用户可以直接开启。只使用本地文件时可跳过配对。

- **自动同步**。Mac 保持唤醒，胶囊在蓝牙范围内，且应用正在运行时，程序定期检查录音状态。停止录音后，等待两次读取的文件大小一致，再接收、校验、归档并转写。断开连接时稍后重试。自动同步不会删除设备原件。关闭窗口仍可在后台运行，完全退出会暂停接收。“更多”里可设置登录时启动。
- **查找会话**。可选工作讨论、闲谈与想法、生活相关。按日期、来源和状态筛选后，搜索主题、姓名、摘要或原话。点击时间戳或波形回听。详情中的大小指原始音频文件大小。
- **自动整理**。在 Mac 上安装并登录 [Antigravity CLI](https://antigravity.google/docs/cli/headless/)，确认 `agy models` 能列出可用模型，再到“更多”开启自动整理。新录音先在本机转写，再把逐字稿文字交给当前账号的模型生成主题、摘要和分类。原音与声纹留在本机，原话可能包含姓名等个人信息。手动编辑优先。可分别关闭 Apple 录音整理和知识库写入。
- **整理经验**。个人知识库需配置下方索引。程序只新建含可核对原话的单次经验页，附时间和逐字稿链接。网络中断会自动重试，写入知识库失败时保留已生成的摘要。首次启用前已有的会话不自动提交。
- **声纹管理**。点击“这是我”只修改本次会话的姓名。选择已有人员时，可选用试听片段补充声纹。逐字稿支持单句纠正。档案管理支持合并和删除，删除会移除当前声纹及姓名热词，保留历史逐字稿、本机备份和原音。
- **关联知识**。个人心得只保存在本机。在 `config/settings.json` 中把 `obsidian_sync.decision_vault_index` 指向个人知识库的 `INDEX.md`，即可在应用内查看同级 `tacit-knowledge/`、`meetings/` 和 `topics/` 下的笔记。应用识别引用逐字稿的链接，按录音时间匹配的旧版纪要另作标注。你可以手动关联已有资料，无需开启文字同步。
- **姓名与术语**。姓名来自已登记声纹的其他人。姓名与术语可分组管理，可新建、改名或合并分组。日程参会人不会自动加入词典。纠错规则在此页的“更多”中。

第一次默认检查最近 24 小时。先在 `Voice Memory.app` 或项目的 `episodes/` 查看逐字稿，再到 Obsidian 的 `voice-inbox/ramblings/` 找当天的想法，会议草稿在 `meetings/`，完整会议与课程逐字稿同步在 `transcripts/`。

**定时汇总转写**可在“更多”中单独开关和编辑时间，默认每天 13:00 和 20:30。到时应用会在后台检查已配对的胶囊和 Apple 本地录音，处理已经保存的新文件。设备离线时先处理本机文件，重连后补取。若显示“Apple 录音未授权”，请在 macOS 的“隐私与安全性”中检查 Voice Memory 的访问权限。允许读取语音备忘录后，已启用的定时任务会自动补查。手机查看笔记还需自行配置 Obsidian 仓库同步。

## 如何保留批注和原音

- **在 Obsidian 里补充内容。** 目标笔记经过编辑后，程序保留原文。如果当天又有新录音，更新稿会出现在 `待合并/`。核对后把需要的段落复制到笔记中。保留批注的笔记后续仍由你合并。项目目录中的文件会重新生成。
- **按时间回听。** 将下面命令中的路径和时间替换成实际值。默认从指定时间前 5 秒开始，片段保存到 `clips/`。
- **原音默认永久保留。** 默认配置 `"raw_audio_keep_days": "forever"` 永久留存归档原音，供随时对照时间戳回听以及未来更强多模态模型持续挖掘；程序不删除 Apple 语音备忘录源文件，默认也不删除 NotePin S 硬件内文件。如需定期清理可在设置中改为保留天数。

```bash
.venv/bin/python scripts/clip_audio.py "episodes/文件名.md" 09:15:10 --duration 25
```

## 常见问题

**有几百条旧录音，怎样先试三条？** 先关闭上述三个来源开关，手动将三份导出文件的副本放入 `inbox/`，运行 `.venv/bin/python scripts/run_batch.py`。再运行一次，检查是否重复生成笔记。若要按日期补录，重新启用语音备忘录，执行 `.venv/bin/python scripts/sync_voice_memos.py --sync --since YYYY-MM-DD`，再运行批处理。按日期导入会选中起始日以来的未同步录音。

**为什么没有笔记？** 先确认 Mac 已下载录音，文件写入完成后再试。输出出现 `permission_denied` 时检查终端的文件访问权限，或改用导出副本。出现 `parent_not_mounted` 时检查 Obsidian 目录。升级后已有的笔记与生成稿不同时，先查看 `待合并/`。

**只用 iPhone 可以吗？** 新录音可先试 [Obsidian 语音捕捉](https://obsidian.md/help/quick-capture)。如果希望继续用语音备忘录、定时归档或按时间截取原音，再考虑本项目。[调研报告](https://github.com/a47968207-hash/idea-landscape/blob/main/examples/04-iphone-obsidian/full-research.md)比较了这些做法，可接着问「不使用 iCloud 时，如何只导入我选好的文件？」

## 数据和运行环境

本地使用 MLX 和 Qwen3-ASR 转写，使用 sherpa-onnx 处理语音活动检测、说话人分离和声纹识别。本人声纹用于区分自己的发言。其他人的姓名需要经同意登记，嘈杂或多人同时说话时请回听核实。录音、声纹、配置和笔记应保存在私人目录。

本地推理和跨设备传输分别配置。使用 iCloud、第三方同步服务或外部 AI 工具时，请先核对哪些文件会离开设备。录音和登记声纹前请取得相关人员同意。

## 进一步阅读

- [手机与随身录音设备的比较](docs/wearable-recorder-vs-phone-memory-pm-brief.md) · [完整研究](docs/wearable-recorder-vs-phone-memory-full-research.md)
- [录音设备使用记录](docs/WHY-PHONE-OVER-HARDWARE.md) · [保留原话的两个案例](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)
- [技术说明](docs/ARCHITECTURE.md) · [Agent 使用说明](.agents/skills/voice-memory/SKILL.md) · [MIT 许可](LICENSE)

在 Python 3.12 环境中安装 `numpy`、`sherpa-onnx` 和 `cryptography` 后，可用 `python -m unittest discover -s tests -v` 检查录音导入和笔记保护。完整转写演示需要上述 Mac 环境。
