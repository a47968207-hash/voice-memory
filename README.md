# Voice Memory

**还记得会上做的决定，却想不起当时为什么这么选？** 在 Mac 上搜索讨论中提到的关键词，就能找到那场会的逐字稿，按时间回听当时的原话。

我常在下班路上边走边想。几个月后准备分享时，笔记里只剩一句结论，促使我改变主意的例子却没记下来。我想把路上的思考和会上的讨论都保留下来，既能按文字查找，也能听到当时的语气。

**自动获取录音的灵感来自 [Open Pin](https://github.com/Obednal97/OpenPin)。** 开启接收后，每当 PLAUD NotePin S 停止录音并保存文件，Voice Memory 就会通过蓝牙自动接收录音，在 Mac 本地转写。用 iPhone 或 Apple Watch 录音，也可以直接导入已同步到 Mac 的语音备忘录。

[English](README_EN.md) · [使用 NotePin S](#notepin) · [定时处理](#schedule) · [可选控制台](#console) · [版本更新](#upgrade)

![合成录音转成中文逐字稿，按时间截取原音，再次同步后保留批注](assets/demo.gif)

[查看演示逐字稿和批注](docs/TRANSCRIPT-EXAMPLE.md) · [阅读两段录音里保留下来的思考过程](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)

## 先用一段普通话试试

需要 Apple 芯片 Mac、macOS 14 或更新版本、Homebrew 和 Git。首次安装会下载模型，请预留数 GB 空间。**命令行可以独立使用，macOS 控制台、Obsidian 和 Antigravity 都可选。**

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git && cd voice-memory
bash scripts/setup_models.sh
.venv/bin/python scripts/demo.py
```

终端会显示一段关于雨伞的逐字稿。程序接着截取 6 秒原音，再次同步笔记，检查批注「明早带伞」是否保留。演示用 macOS 的 Tingting 合成语音，在临时目录完成，退出后清除测试文件。上方动图缩短了等待时间。

## 为什么要把原音和逐字稿放在一起

摘要适合快速浏览。复盘时，我更常问的是，当时哪个例子让我改了主意？这个条件现在还成立吗？逐字稿方便找到那几句话，原音保留了说话时的停顿和语气。

| 当时遇到的问题 | 录音里多保留了什么 | 后来有什么用 |
| --- | --- | --- |
| 想解释为什么 AI 改稿总是拿捏不好语气 | 我曾把每次接受或退回的写法和理由逐条记下来，再让模型参考这些例子改稿 | 再谈怎样把写作经验教给模型时，可以讲清楚自己补充了哪些判断条件 |
| 想解释为什么值得长期保留原始资料 | 我想到，同一句话可能听起来像是在犹豫，也可能像是在生气 | 读到有歧义的文字时，可以直接回听那几秒，再结合上下文判断 |

开会时我把手机放在桌上。冬天走路时，厚外套容易遮住手机麦克风，我才改用夹在领口的 NotePin S。录音设备按场景选择，两边都能在同一台 Mac 上查找。多人同时说话时，转写和说话人分离都可能出错，重要内容请回听核实。

如果想把经验整理成下次能用的笔记，可以在控制台开启 [Antigravity 自动整理](#knowledge)。生成的经验笔记会附上原话、时间和逐字稿链接，方便核对当时的条件。

## 日常使用速查

在项目目录执行下列命令。基础版已包含在上面的安装步骤中，补装组件会保留已有配置。

| 想做什么 | 操作 |
| --- | --- |
| 转写语音备忘录、导出的音频或 Open Pin 已同步的文件 | [设置录音来源](#local-audio)后运行 `.venv/bin/python scripts/run_batch.py` |
| 录完自动接收 NotePin S 的音频 | `bash scripts/setup_models.sh --notepin`，再[迁移配对并启动接收](#notepin) |
| 每晚核对所有已开启的来源 | `bash scripts/install_schedule.sh install`，新配置预设[每天 20:30](#schedule) |
| 搜索会话、回听原音、确认说话人 | `bash scripts/setup_models.sh --console`，再[编译可选控制台](#console) |
| 修改声纹档案 | [使用命令行](#speaker-cli)或[在控制台复查建议](#voices) |

<a id="notepin"></a>
## 自动接收 NotePin S 录音

1. 在这台 Mac 上用 Open Pin 完成设备配对。首次迁移时保留 Open Pin 应用，退出正在连接设备的程序。仓库不包含设备密钥和配对信息。
2. 使用上表的 `--notepin` 或 `--console` 安装依赖。在项目目录运行下列命令。第一条只需在首次迁移时运行，第二条在前台持续接收录音。

```bash
.venv/bin/python scripts/watch_notepin.py --migrate-open-pin
.venv/bin/python scripts/watch_notepin.py
```

允许终端访问蓝牙，保持 Mac 唤醒、设备在蓝牙范围内。录音停止后，程序等文件大小稳定再传输，校验通过后自动转写。断开连接时会重试。打开 `episodes/` 查看逐字稿。按 `Ctrl+C` 停止接收，下次运行第二条命令即可。命令行接收程序和桌面控制台任选一个运行。切换到命令行前，请完全退出控制台，单独关闭窗口会保留后台进程。

<a id="local-audio"></a>
## 处理手机录音和本地文件

1. 在 iPhone 和 Mac 上为同一 Apple 账户开启[语音备忘录同步](https://support.apple.com/zh-cn/guide/voice-memos/vma6cc4d0571/mac)。确认 Mac 上已有音频文件。也可以把音频副本放入 `inbox/`。
2. 检查 `config/settings.json`。只用手机时，可将 `openpin.enabled` 和 `notepin_driver.enabled` 都设为 `false`。只导入指定文件时，再将 `apple_voice_memos.enabled` 设为 `false`。要写入 Obsidian，请开启 `obsidian_sync.enabled`，将 `voice_inbox_dir` 指向 Obsidian 笔记库中的专用目录，例如 `~/Documents/MyVault/voice-inbox`。上级目录须已存在，笔记目录与本项目目录不能相互包含。
3. 如需识别本人的发言，先用一段只有自己说话的录音登记声纹。第二条命令处理最近的录音，去掉 `--latest` 可处理其余待转写文件。

```bash
bash scripts/enroll_me.sh file "/路径/个人独白.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

首次自动导入默认检查最近 24 小时。运行 `.venv/bin/python scripts/sync_voice_memos.py --list` 可以查看终端能列出的语音备忘录。可选控制台还支持[逐份解码检查](#apple-check)。

<a id="speaker-cli"></a>
## 用命令行维护声纹档案

基础版可以维护已登记人员的资料。以下示例假设你已获同意登记了“小林”的声纹。先核对姓名，再分别填入对方的工作职能和与你的协作关系。

```bash
.venv/bin/python scripts/speaker_cli.py list
.venv/bin/python scripts/speaker_cli.py tag "小林" --role "体验设计师" --remark "一起评审移动端界面"
```

只传一个参数会保留另一栏，传入 `--remark ""` 可以清空备注。修改职能和备注会保留原有声纹样本。职能可以出现在本机索引中，备注不写入索引和纪要。终端可能保存命令历史，请避免在命令中填写敏感内容。

<a id="schedule"></a>
## 定时处理与录完即转写

两种方式可以同时使用。比如工作时开启蓝牙接收，晚上再核对一次胶囊和 Apple 本地录音。自动接收使用蓝牙，不会自动切换 Mac 的 Wi-Fi 网络。

| 使用方式 | 何时处理 | 怎样启用 |
| --- | --- | --- |
| 录完即转写 | 胶囊录音停止且文件保存稳定后，接收并转写胶囊录音 | 启动命令行接收程序，或在控制台开启「录完即转写」 |
| 定时处理所有来源 | 到点检查已启用的本机来源。命令行接收程序正在运行或已安装本项目的控制台时，还会核对胶囊 | 安装下方定时任务，或在控制台「更多」中开启「定时处理所有来源」 |

新配置预设每天 **20:30**，启用定时任务后生效。已有配置保留原来的时间。修改 `config/settings.json` 中的 `batch_schedule_times` 后重新运行安装命令即可。

```bash
bash scripts/install_schedule.sh install
bash scripts/install_schedule.sh status
```

运行 `bash scripts/install_schedule.sh uninstall` 可关闭定时任务。只需要定时检查本地文件时，基础版即可。希望到点时直接从胶囊接收、平时断开蓝牙，可以安装可选控制台，只开启定时处理。

<a id="console"></a>
## 可选的 macOS 桌面控制台

安装 Xcode 命令行工具并运行上表的 `--console` 安装命令后，执行以下命令。应用使用当前项目的 Python 环境，请保留项目目录。

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

### 连接胶囊与节能设置

只用本地文件时可跳过配对。使用 NotePin S 时，允许控制台访问蓝牙。在「更多 → NotePin S → 更多设备选项」选择「从 Open Pin 迁移配对」。已迁移过的设备可直接连接。

- **录完即转写**在新配置中默认关闭。开启后，默认使用智能模式监听录音通知，每 5 分钟核对一次设备文件列表，重连后也会补查。请让 Mac 保持唤醒并让胶囊处于蓝牙范围内。
- **定时处理所有来源**可以在「更多」中编辑时间。胶囊离线时先处理本机录音，本次定时任务在约 5 分钟内尝试重连。仍未接收的录音会在下次定时任务或智能模式重连时再检查。
- **节能设置**位于「更多 → 录完即转写设置」和「蓝牙与节能设置」。可设置核对间隔、空闲暂停、低电量暂停、夜间节能和自动重连，也可以选择检查更频繁的即时模式。定时任务独立执行。手动 Wi-Fi 快传会切换网络，无法确认原网络时会提示改用蓝牙。
- **手机连接与 Apple 查找**。在“更多 → NotePin S → 在 iPhone 上设置 Apple 查找”中暂停 Mac 连接 10 分钟。按 [PLAUD 设置说明](https://support.plaud.ai/hc/en-us/articles/57806296675225-How-to-set-up-Find-My-for-my-Plaud-NotePin-S)在手机完成添加，并在 iPhone 的“查找 → 物品”确认。控制台中的设备开关只能反映胶囊端设置，注册结果请以 iPhone 的物品列表为准。请先确认 Mac 已保存录音，[PLAUD App 可能在传输后移除设备原件](https://support.plaud.ai/hc/en-us/articles/53640104184985-Transfer-Files)。完成后请在手机 App 中断开连接并退出，恢复 Mac 接收，确认控制台显示已连接。若提示配对冲突，说明胶囊仍保留其他客户端的配对信息。请先备份全部录音，再检查设备绑定。[移除设备会永久删除未同步的录音](https://support.plaud.ai/hc/en-us/articles/63429895998617-Unbind-a-device-from-your-account)。查看已添加物品的位置时，直接打开 Apple 查找即可。

<a id="apple-check"></a>
### 检查 Apple 本地录音

打开「更多 → Apple 本地录音 → 检查读取」。应用会逐份解码本机可见的录音，显示成功数量、时长异常和检查时间。检查不会导入录音、连接胶囊或启动转写。检查范围包括首次导入日期以前的本地录音，因此可读取数量可能大于已导入数量。

若曾出现权限错误，先点「检查读取」。新检查成功后，设备页会更新读取状态。若检查仍提示未授权，请在[隐私与安全性](https://support.apple.com/zh-cn/guide/mac-help/mchl211c911f/27/mac/27)中核对 Voice Memory 的权限，再退出并重新打开应用。终端和控制台分别使用各自的系统授权。

### 查找会话与删除原音

- **查找会话**。可选工作讨论、闲谈与想法、生活相关。按日期、来源和状态筛选后，搜索主题、姓名、摘要或原话。点击时间戳或波形回听。详情中的大小指原始音频文件大小。
- **删除整份原音**。在“全部会话”中选择录音，点击垃圾桶。确认前会列出使用同一份原音的所有会话。删除会清除本机归档、接收副本和待确认的试听片段。默认同时删除关联的会话、逐字稿、摘要和会话内心得。取消勾选「同时删除关联会话」可以保留文字。以后从其他来源读到内容完全相同的文件时会跳过。应用保留已登记的声纹、独立知识笔记、已导出的资料和外部来源中的文件。删除后无法在应用内撤销。

### 核对遗漏和处理失败的录音

- 在「全部会话」筛选「需要核对」。单份文件解码失败时，其余录音继续转写。没有逐字稿的本机归档也可回听、重新转写或删除。选择「换用修复文件」会保留损坏原件，将修复后的文件作为独立本地录音处理。
- 定时接收过程中断时，已通过校验的文件先进入本机转写队列，未传完的文件等下次连接补取。本机重试不会主动连接胶囊。
- Apple 与 NotePin 同时录音时，程序会同时核对时间和文字。内容不同、长录音另有发言或无法确认时，分别保留。误关联时，在备用录音详情点「取消关联」。
- 删除中断后重新打开控制台。提交前中断会恢复原文件，提交后中断会继续清理已确认的文件。若仍有异常，在顶部点击「重试恢复或清理」。
- 「更多 → 保存与同步 → 核对历史资料」分别列出逐字稿、纪要和每日笔记。勾选需要补充的文件后再同步。历史会话数量的差异仅供核对，原记录保持不变。

<a id="knowledge"></a>
### 自动整理与隐性知识

- **自动整理**。在 Mac 上安装并登录 [Antigravity CLI](https://antigravity.google/docs/cli/headless/)，确认 `agy models` 能列出可用模型，再到“更多”开启自动整理。默认使用 Gemini Carbon 高，如账号没有此模型，可改选其他可用模型。新录音先在本机转写，再把逐字稿文字交给当前账号的模型生成主题、摘要和分类。原音与声纹留在本机，原话可能包含姓名等个人信息。手动编辑优先。是否将经验写入知识库可单独设置。
- **整理经验**。个人知识库需配置下方索引。程序只新建含可核对原话的单次经验页，附时间和逐字稿链接。经验页标题采用「主题｜具体做法」，例如「文件导入｜按编号逐项核对遗漏」。网络中断会自动重试，写入知识库失败时保留已生成的摘要。首次启用前已有的会话不自动提交。
- **暂停和恢复**。NotePin 和 Apple 的自动整理可以分别开关。重新开启后默认只整理今后新增的会话。若要补处理暂停期间的录音，先查看会话，再勾选相应来源。手动导入的文件可在会话详情中单次授权，只有该场逐字稿交给模型。
- **核对经验**。会话摘要和知识写入分别显示。没有可提取经验的闲谈不创建知识页。未通过核对的引文不写入，可以忽略或重新整理。重新开启知识写入后，控制台会复用已保存的经验。写入失败可以只补写知识页。点击「查看原话」可回到发言位置。
- **关联知识**。个人心得只保存在本机。在 `config/settings.json` 中把 `obsidian_sync.decision_vault_index` 设为个人知识库中 `INDEX.md` 的绝对路径。如需写入经验页，请在索引旁创建 `tacit-knowledge/` 目录并打开「将可复用的经验写入隐性知识」。可以在应用内查看同级 `tacit-knowledge/`、`meetings/` 和 `topics/` 下的笔记。应用识别引用逐字稿的链接，按录音时间匹配的旧版纪要另作标注。你可以手动关联已有资料，无需开启文字同步。

<a id="voices"></a>
### 声纹复查与姓名纠正

- **声纹管理**。点击「这是我」会更新本次会话中该说话人的姓名。若只有一句需要修改，请在逐字稿中点「纠正」。最后一次标注 30 秒后，应用在本机复查待确认的声音。你也可以点「立即复查」。复查只显示建议，听不清时可以暂时不选。已登记的人员可以合并或删除，历史逐字稿和本机备份会保留。
- **角色职能和备注**。在「声纹管理 → 已登记的声纹」中可以分别修改两栏。从会话登记新声纹时，应用根据该说话人的自我介绍或职责描述填写职能建议，根据职责和会话主题填写备注。缺少明确信息时，职能显示「待确认」，备注可以只记录登记日期和来源。在登记窗口直接修改，或稍后在列表中核对，点「确认」或「保存」。手动清空后保存也会生效。补充声纹样本不会重写资料。备注不写入会议纪要或索引。
- **核对旧摘要**。纠正发言人后，在相关会话中点「查看修改建议」。确认后可更新自动摘要，并在关联的自动生成知识页末尾追加姓名更正。保留手写摘要、批注和原话。
- **补充本人声纹**。应用在本机用已标注的片段辅助比对。复查期间临时提取的声纹特征只保存在内存中，不会重新转写历史录音。来自不同录音的相似声音可以出现在「我的声纹 → 可补充的本人片段」。试听后确认只有本人说话，再点「补充到本人声纹」。只有单独确认后，样本才会加入长期档案，供以后识别。已有本人样本都会保留。选择「忽略片段」后，该片段不再参与复查。
- **姓名与术语**。姓名来自已登记声纹的其他人。姓名与术语可分组管理，可新建、改名或合并分组。日程参会人不会自动加入词典。纠错规则在此页的“更多”中。

### 查看整理结果

在控制台或项目的 `episodes/` 查看逐字稿。启用 Obsidian 文字同步后，专用目录中的 `ramblings/` 保存每日笔记，`meetings/` 保存会议草稿，`transcripts/` 保存会议和课程逐字稿。

## 如何保留批注和原音

- **在 Obsidian 里补充内容。** 目标笔记经过编辑后，程序保留原文。如果当天又有新录音，更新稿会出现在 `待合并/`。核对后把需要的段落复制到笔记中。保留批注的笔记后续仍由你合并。项目目录中的文件会重新生成。
- **按时间回听。** 将下面命令中的路径和时间替换成实际值。默认从指定时间前 5 秒开始，片段保存到 `clips/`。
- **原音默认永久保留。** `retention.raw_audio_keep_days` 的默认值是 `"forever"`，也可以设为保留天数。本机的归档清理不会删除 Apple 语音备忘录或胶囊上的源文件。

```bash
.venv/bin/python scripts/clip_audio.py "episodes/文件名.md" 09:15:10 --duration 25
```

<a id="upgrade"></a>
## 更新已有安装

在项目目录执行 `git pull --ff-only`。如果新版调整了依赖，请按原来的安装方式重新运行对应的 `setup_models.sh` 命令。只用命令行时，重新启动接收程序即可，无需编译应用。脚本会保留现有的个人配置。

### 更新可选的 macOS 控制台

保留原项目目录，更新代码后运行 `bash scripts/build_macos_app.sh`。应用始终安装在 `/Applications/Voice Memory.app`。默认从项目的 `macos/VoiceMemory/web/` 和 `scripts/` 载入界面与程序，请确保只有可信用户和程序可以修改项目。常规更新保留已签名的应用，等当前录音和处理结束后退出并重新打开，即可使用新版。安装程序不会中断正在进行的任务。

- **权限保护**。安装程序验证项目位置、应用标识和代码签名。原生组件发生变化时，先检查新旧签名能否相互识别。验证失败会保留现有应用。若需要更换签名身份，请先阅读 [Apple 对代码签名要求的说明](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements/)。
- **更新原生组件**。退出控制台后运行 `bash scripts/build_macos_app.sh --replace-native` 可重新编译并检查 Swift 程序和权限配置。使用本机临时签名时，原生程序变更可能需要重新授权。确定接受这次变化后，才在上述命令末尾添加 `--allow-identity-change`。如有开发者签名身份，可用 `VOICE_MEMORY_SIGN_IDENTITY` 指定并在后续更新中沿用。安装后检查失败时自动恢复原版本。
- **只生成安装包**。运行 `bash scripts/build_macos_app.sh --build-only` 会生成 `macos/build/Voice Memory.zip`，包含界面资源，仍依赖本机项目目录。临时应用在构建结束时清理。日常更新无需解压。

更新后打开「更多 → Apple 本地录音 → 检查读取」可核实权限。使用 NotePin S 时，在「更多」中检查连接状态。

## 常见问题

**有几百条旧录音，怎样先试三条？** 先关闭上述三个来源开关，手动将三份导出文件的副本放入 `inbox/`，运行 `.venv/bin/python scripts/run_batch.py`。再运行一次，检查是否重复生成笔记。若要按日期补录，重新启用语音备忘录，执行 `.venv/bin/python scripts/sync_voice_memos.py --sync --since YYYY-MM-DD`，再运行批处理。按日期导入会选中起始日以来的未同步录音。

**为什么没有笔记？** 先确认 Mac 已下载录音，文件写入完成后再试。输出出现 `permission_denied` 时检查终端的文件访问权限，或改用导出副本。出现 `parent_not_mounted` 时检查 Obsidian 目录。升级后已有的笔记与生成稿不同时，先查看 `待合并/`。

**只用 iPhone 可以吗？** 新录音可先试 [Obsidian 语音捕捉](https://obsidian.md/help/quick-capture)。如果希望继续用语音备忘录、定时归档或按时间截取原音，再考虑本项目。[调研报告](https://github.com/a47968207-hash/idea-landscape/blob/main/examples/04-iphone-obsidian/full-research.md)比较了这些做法，可接着问「不使用 iCloud 时，如何只导入我选好的文件？」

## 从录音到笔记

```mermaid
flowchart TD
    A["NotePin S 停止录音"] --> B["蓝牙接收并校验音频"]
    B --> C["Mac 本地转写和说话人分离"]
    D["语音备忘录及本地音频"] --> C
    C --> E["带时间戳的逐字稿"]
    E --> F["按时间回听归档原音"]
    E -.-> G["可选的 Obsidian 同步"]
    E -.-> H["可选的 Antigravity 整理"]
    H --> I["主题、摘要、分类和带原话的经验笔记"]
```

| 程序 | 职责 |
| --- | --- |
| `watch_notepin.py`、`sync_voice_memos.py` | 分别接收胶囊录音和导入 Mac 上的语音备忘录 |
| `run_batch.py`、`transcribe_engine.py` | 批量处理音频，用 MLX 运行 Qwen3-ASR 转写，用 sherpa-onnx 检测语音、区分说话人和匹配已登记声纹 |
| `clip_audio.py`、`obsidian_sync.py` | 按时间截取原音，同步笔记时保留手动编辑 |
| `dashboard/organize.py` | 启用后通过 Antigravity 整理转写文本 |

部分蓝牙通信和音频处理代码改编自 Open Pin，详见[来源说明](third_party/OpenPin/NOTICE.md)和 [MIT 许可](third_party/OpenPin/LICENSE)。自动接收会保留胶囊上的原件。

## 数据与隐私

录音、声纹、配置和笔记应保存在私人目录。转写和声纹识别在 Mac 上完成，开启 Antigravity 自动整理后，转写文本会发送给所选模型。

本地推理和跨设备传输分别配置。使用 iCloud、第三方同步服务或外部 AI 工具时，请先核对哪些文件会离开设备。录音和登记声纹前请取得相关人员同意。

## 进一步阅读

- [手机与随身录音设备的比较](docs/wearable-recorder-vs-phone-memory-pm-brief.md) · [完整研究](docs/wearable-recorder-vs-phone-memory-full-research.md)
- [录音设备使用记录](docs/WHY-PHONE-OVER-HARDWARE.md) · [保留原话的两个案例](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)
- [技术说明](docs/ARCHITECTURE.md) · [Agent 使用说明](.agents/skills/voice-memory/SKILL.md) · [MIT 许可](LICENSE)

## 运行自动测试

基础版可以运行转写演示。要运行[完整测试](https://github.com/a47968207-hash/voice-memory/actions/workflows/tests.yml)，还需要 `cryptography`。如果已经用 `--notepin` 或 `--console` 安装，直接运行第二行即可。

```bash
.venv/bin/python -m pip install 'cryptography>=46.0.0'
.venv/bin/python -m unittest discover -s tests -v
```
