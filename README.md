# Voice Memory：保留完整思考推导过程与一手原音的 Mac 本地语音记忆库

路上琢磨透一个业务问题，随口录几分钟独白；开完一场方案讨论，收起手机或领口录音胶囊。回到 Mac 前，所有录音已在本地离线完成说话人分离、声纹识别与带时间戳的中文逐字稿，并增量同步到 Obsidian 前置收件箱。

三个月后准备分享、面试或复盘历史决策时，你既能搜到当时的结论，更能找回当初一步步推出这个判断的前提、算账过程与反例，对任何一句拿不准语气的原话直接点击播放回听。

![在原生桌面控制台中按主题检索会话、查看摘要与波形，并逐句定点回听原音](docs/assets/console-overview.png)

[English](README_EN.md) · [3 分钟快速体验](#quickstart) · [产品价值与实战案例](#why) · [与现有工具对比](#compare) · [日常高频用法](#usage) · [桌面控制台](#console) · [NotePin S 直连](#notepin) · [技术架构](#architecture) · [版本更新](#upgrade)

<a id="quickstart"></a>
## 3 分钟快速体验

需要 Apple 芯片 Mac（`M1` 至 `M5`，`macOS 14` 及以上）、Homebrew、Git，以及数 GB 可用磁盘空间缓存离线语音模型。命令行可独立运行，macOS 原生控制台、Obsidian 同步与 Antigravity 经验提炼均可按需开启。

```bash
brew install python@3.12 ffmpeg
git clone https://github.com/a47968207-hash/voice-memory.git && cd voice-memory
bash scripts/setup_models.sh
.venv/bin/python scripts/demo.py
```

- **离线体验转写与批注保护**：运行 `demo.py` 后，终端会用系统合成语音生成带时间戳的中文逐字稿、截取 6 秒原音片段，并在二次同步时验证手写批注 `明早带伞` 不会被覆盖（在临时目录执行，退出自动清理）。
- **零模型秒开界面预览**：无需下载语音模型，直接执行 `python3 scripts/preview_console.py` 即可在本地浏览器预览完整控制台交互与自定义布局（详见 [界面设计与改法指南](docs/CONSOLE.md) · [演示逐字稿样板](docs/TRANSCRIPT-EXAMPLE.md)）。

![命令行离线转写、按时间戳切出原音片段并在二次同步时保留手写批注](assets/demo.gif)

---

<a id="why"></a>
## 产品价值：为什么需要保留推理过程的语音记忆库？

### 1. 时代背景：大模型让历史过程数据的可用性跨过了拐点

过去大家没有养成随手记录日常思考与线下讨论的习惯，原因很现实：传统软件时代非结构化录音的可用性极低，就算存了几百小时音频，也没有人力回头逐条翻阅，录下来基本等于闲置数据。

进入大模型时代后，过往非结构化数据的可挖掘深度发生了质变。以今年的一线业务实践为例，我们已经能够承接并落地“从以往沉淀的历史散乱记录中深度挖掘决策脉络、隐性业务经验与实战流程”的项目。模型能力每提升一代，能从同一批历史记录里提炼出的信息维度就多出一层。从现在开始用零月费、低打扰的方式把日常关键讨论与思考过程持续记录下来，在未来是确定性很高、能够长期产生复利的数据资产。

### 2. 核心痛点：对抗“知识的诅咒”与砍光中间推导的三行摘要

市面上大多数 AI 录音软硬件主打“1 小时录音浓缩成 3 行要点摘要”。这种快餐摘要会把口述时最有价值的中间推演、前提条件与反例全部砍掉，只留下一句干巴巴的结论。如果你的知识库里只存最终结论，三个月后去面试、做内部分享或跨部门方案评审时打开笔记一看，中间的论证依然是空的；一旦外部模型能力或业务约束发生变化，也无从核实当初那个判断今天还成不成立。

我自己做企业级 AI 产品经理时就长期吃过这个亏：今年不少关于大模型业务边界与工作流折旧的判断，我早在 7 月份下班路上边走边想时就已经想通了，但当时开会讨论张口 20 秒甩出结论后就不知道怎么展开，团队也没太听懂；直到 12 月大家在业务里踩完一圈坑，聊出来的看法才慢慢变成我半年前说过的意思。

回听 7 月份的原始口述录音才看清原因，这就是典型的知识的诅咒：一个人唯一一次把“旧直觉起点 → 常规做法卡点 → 投入产出算账 → 亲历反例 → 最终结论”完整不跳步讲出来的时刻，往往就是第一次冒出这个念头、在路上自言自语的那几分钟。等在脑子里反复想过五六遍之后，大脑觉得中间步骤太顺理成章，就会自动省掉推导过程，只记住最后那句结论。把初次口述的完整推理过程和原音保存下来，正好补上了这块短板（完整复盘见 [为什么非要掌握原录音与推导全过程](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md)）。

### 3. 两个真实产品思考案例：干瘪摘要与完整推理过程的差距

以下两组对照均来自真实的通勤口述录音与实战复盘：

| 话题场景 | 普通 AI 三行摘要只剩的结论 | 原始录音逐字稿帮我完整保留下来的推理过程与实证 |
| :--- | :--- | :--- |
| **案例 1：人机分工与业务判断边界** | “行业里说 AI 做分析、人做判断并不准确，补充好上下文后 AI 也能做业务判断。”（听众感受：像一句空泛口号，20 秒聊完冷场） | **1. 原理拆解**：分析的目的本来就是为了判断，资深业务负责人表面上的拍板直觉，本质是脑子里二三十个业务维度瞬间动态加权的结果。<br>**2. 真实瓶颈**：以复杂商品或房产调价审批为例，资金紧张期与市场回暖期各维度权重完全不同，写死规则必然失效；真正缺失的是负责人脑子里的业务隐性知识（如清尾盘剩两套可让步、主力楼栋不能破价）从未被整理进明确的 `Context`。<br>**3. 实测验证**：辅助撰写长文时，把每次认可的尺度与退回的写法持续累加成几十条具体标准放进上下文后，只给粗糙想法，模型一次就能做出准确的取舍判断。 |
| **案例 2：固定工作流折旧与一手多模态数据价值** | “少搭复杂的固定节点工作流，多留存一手原始业务数据。”（听众感受：老生常谈，看不出背后的账是怎么算的） | **1. 技术折旧算账**：花几个月基于某代模型微调或在画布里拼几十个固定提示词节点，基础模型两三个月一升级就成了限制发挥的包袱，前期重投入迅速折旧。<br>**2. 数据需求反差**：模型每强一层，外围人工流程约束就退弱一层，但模型能消化的非结构化与多模态数据维度反而多出一层。<br>**3. 跨场景印证**：图文营销能快速见效，而复杂面对面销售或深水区企业服务进展慢，核心在于现场沟通的语气、停顿与情绪信号从未被采集。本地永久留存原始录音，未来更强的多模态模型就能直接挖掘纯文本丢失的隐性线索。 |

### 4. 双端拾音硬件取舍与客观适用边界

- **室内桌面（iPhone / Apple Watch 原生语音备忘录）**：开会放桌面收音稳定，压缩 `AAC` 格式 1 小时仅约 `30 MB`；通过系统同步到 Mac 后采用 `APFS` 写时复制接管，在同磁盘卷上额外占用的物理空间为 `0 MB`。
- **户外通勤补齐（Plaud NotePin S 本地蓝牙直连）**：冬天走路把手机揣在厚外套兜里时布料遮挡严重，低声口述很难录清。夹在衣领上的 `NotePin S` 负责补齐路上移动场景；借鉴 [Open Pin](https://github.com/Obednal97/OpenPin) 将低功耗蓝牙自动收音、本地 `Opus` 解密校验、断点续传与手动 Wi-Fi 快传集成进本项目后，1 小时 `.ogg` 仅约 `15 MB`，无需打开手机 App 中转上云，也省去每年的云端转写订阅年费（选型实测账单见 [硬件选型对比记录](docs/WHY-PHONE-OVER-HARDWARE.md)）。
- **客观边界说明**：
  - 强依赖 Apple Silicon Mac 的统一内存架构与 `macOS 14+`，暂不支持 Windows / Linux；`8 GB` 内存机型建议在设置中切换为 `Qwen3-ASR-0.6B-8bit` 轻量模型。
  - 多人同时抢话或远场嘈杂环境下，说话人分离与文字转写仍可能出现偏差，关键结论请直接点时间戳回听原音核实。
  - 已完成配对迁移的 `NotePin S` 日常可完全脱离 `Open Pin` 独立收音；若购入全新未配对过的胶囊，首次获取设备配对密钥仍需借用一次 `Open Pin` 迁移或导入已有配对备份（国行 `plaud.cn` 账号首次配对可配合 [openpin-cn-bridge](https://github.com/a47968207-hash/openpin-cn-bridge) 完成）。

<a id="compare"></a>
### 5. 与现有热门方案的定位差异（什么时候该直接用别家工具？）

如果你只需要下面左列里的轻量或线上会议场景，优先用对应的成熟工具会更省心；`Voice Memory` 专门解决右列这套“中文双端随身拾音 + 声纹防污染 + 留存完整思考推导过程”的组合痛点：

| 现有代表工具 | 它的优势场景（建议直接用它） | `Voice Memory` 针对性补齐的差异化场景 |
| :--- | :--- | :--- |
| **[Anarlog（原 Hyprnote）](https://github.com/fastrepl/anarlog)** | **坐在电脑前开线上会议**：免拉会议机器人，直接录制系统音频与麦克风，一键安装包开箱即用 | 覆盖离开电脑后的**通勤路上口述与线下移动讨论**，并提供前置收件箱 `voice-inbox` 与正式知识库两层防碎片隔离 |
| **[Open Pin](https://github.com/Obednal97/OpenPin)** | **纯英文单胶囊用户**：原生 macOS 安装包内置蓝牙同步、Whisper 转写与沟通节奏分析 | **同时接管 iPhone 语音备忘录与 NotePin S 并做双端同场去重**；采用 `Qwen3-ASR-1.7B + CAM++` 提升**中文多人讨论与中英技术词混排**准确度 |
| **MacWhisper Pro / [VoiceInk](https://github.com/Beingpax/VoiceInk)** | **桌面实时语音输入或单音频文件快速转写**：零命令行环境配置，支持监控目录导出文本 | 内置**熟人声纹防污染工作台**（严格区分“仅改本场姓名”与“经同意写入长期声纹库”），防止外部讲师或路边环境音污染熟人声纹库 |
| **Apple 原生语音备忘录 / Obsidian Voice Capture** | **单人几十秒简短备忘**：系统与软件自带，锁屏一键录制零配置出字 | 补齐 Apple 原生转写缺失的**多人说话人分离**、冬季厚外套口袋收音盲区的领口硬件协同，以及**保留初次口述推导过程与逐字核验原话引文** |

---

<a id="usage"></a>
## 日常高频用法速查

以下命令均在项目根目录执行。基础版已包含在上方快速体验中，后续补装组件会完整保留已有个人配置。

| 你想解决什么场景 | 执行动作 |
| :--- | :--- |
| 转写手机语音备忘录、本地导入音频或已同步文件 | [配置录音来源](#local-audio)后运行 `.venv/bin/python scripts/run_batch.py` |
| 打开原生桌面控制台检索会话、回听原音、管理声纹与本地模型 | `bash scripts/setup_models.sh --console`，再按[桌面控制台说明](#console)编译启动 |
| 胶囊停录后通过蓝牙自动接收、校验并离线转写 | `bash scripts/setup_models.sh --notepin`，再[迁移配对并启动接收](#notepin) |
| 每晚定时巡检并统一处理所有已启用录音来源 | `bash scripts/install_schedule.sh install`（新配置预设[每天 20:30](#schedule)） |
| 登记本人声纹或维护同事角色职能与备注 | 在控制台「声纹管理」10 秒录制，或[使用命令行维护](#speaker-cli) |

<a id="notepin"></a>
## 自动接收 NotePin S 录音

1. 首次在同一台 Mac 上使用 `Open Pin` 完成胶囊配对（迁移完成后退出 `Open Pin` 释放蓝牙连接；本仓库不包含任何设备密钥与配对信息）。
2. 安装 `--notepin` 或 `--console` 依赖后执行以下命令（第一行仅首次迁移执行一次，第二行在前台持续监听并自动收音转写）：

```bash
.venv/bin/python scripts/watch_notepin.py --migrate-open-pin
.venv/bin/python scripts/watch_notepin.py
```

请授予终端蓝牙权限并保持胶囊在蓝牙范围内。胶囊停止录音且文件大小稳定后，程序自动启动接收，在本机完成数据包连续性、容器帧数与 `FFmpeg` 解码采样校验后触发离线转写，并默认保留胶囊内原件。桌面控制台与命令行接收程序只需运行其中一个（切回命令行前请完全退出控制台应用）。

蓝牙单份自动接收上限默认为 `10 MB`（命令行可传 `--ble-max-mb 20` 调整，或传 `--ble-max-mb 0` 不限大小）。超过上限的大体积长录音会留在胶囊内并记录待传清单，方便时停止蓝牙监听并执行下方手动 Wi-Fi 批量快传（切换热点前需手动确认，传完自动尝试恢复原 Wi-Fi 网络）：

```bash
.venv/bin/python -m pip install -r requirements-console.txt
.venv/bin/python scripts/watch_notepin.py --wifi-once
```

<a id="local-audio"></a>
## 处理手机语音备忘录与本地文件

1. 在 iPhone 与 Mac 上登录同一 Apple 账户并开启[语音备忘录同步](https://support.apple.com/zh-cn/guide/voice-memos/vma6cc4d0571/mac)，也可直接把任意音频副本放入 `inbox/`。
2. 按需检查 `config/settings.json`：仅用手机录音时可将 `openpin.enabled` 与 `notepin_driver.enabled` 设为 `false`；如需自动同步至 Obsidian，开启 `obsidian_sync.enabled` 并将 `voice_inbox_dir` 指向 Obsidian 库内的专用前置收件箱目录（例如 `~/Documents/MyVault/01-raw-sync/voice-inbox`，必须位于本仓库目录之外）。
3. 首次运行建议先用一段个人独白登记本人声纹，随后执行转写（首次自动导入默认回看最近 24 小时，避免一次性扫入几百条陈年旧录音）：

```bash
bash scripts/enroll_me.sh file "/路径/个人独白.m4a"
.venv/bin/python scripts/run_batch.py --latest
```

去掉 `--latest` 可处理全部待办音频；运行 `.venv/bin/python scripts/sync_voice_memos.py --list` 可查看当前终端可见的本地语音备忘录清单。

<a id="speaker-cli"></a>
## 维护声纹档案与职责备注

除桌面控制台图形界面外，命令行同样支持查看和维护已获同意登记的熟人声纹资料（只传单个参数会保留另一栏，传 `--remark ""` 可清空备注；备注仅保存在本机声纹档案中，不写入公开纪要）：

```bash
.venv/bin/python scripts/speaker_cli.py list
.venv/bin/python scripts/speaker_cli.py tag "小林" --role "体验设计师" --remark "一起评审移动端界面"
```

<a id="schedule"></a>
## 定时巡检与录完即转写

两种触发方式可单独或组合使用，且自动流程全程走低功耗蓝牙，绝不后台静默切换你的 Mac Wi-Fi 网络：

| 运行模式 | 触发时机 | 开启方式 |
| :--- | :--- | :--- |
| **录完即转写** | 胶囊停录且文件写入稳定后立即蓝牙拉取、校验并转写 | 运行 `watch_notepin.py`，或在桌面控制台开启「智能模式」 |
| **定时处理所有来源** | 到点统一检查手机语音备忘录、本地 `inbox/` 与胶囊未传录音 | 执行下方安装命令，或在控制台「更多」开启「定时处理所有来源」 |

```bash
bash scripts/install_schedule.sh install
bash scripts/install_schedule.sh status
```

新配置预设每天 `20:30` 运行（修改 `config/settings.json` 中的 `batch_schedule_times` 或在控制台界面点「编辑时间」即可增删多个时间点；执行 `uninstall` 可关闭）。

---

<a id="console"></a>
## 原生 macOS 桌面控制台（`Voice Memory.app`）

回想一场讨论时，我们往往只记得其中半句话、某个参会人或大概日期。原生桌面控制台把手机和胶囊两端的录音汇总在同一视图里：中间按日期和主题检索原话，右侧并列展示音频波形、摘要、完整逐字稿与关联知识，底部和「更多」页集中管理蓝牙连接、声纹库、专业术语词典与本地转写模型。

安装 Xcode 命令行工具并执行 `bash scripts/setup_models.sh --console` 后，运行以下命令即可编译安装至 `/Applications`（日常使用项目的 Python 虚拟环境，请保留项目目录位置）：

```bash
bash scripts/build_macos_app.sh
open "/Applications/Voice Memory.app"
```

### 1. 胶囊连接、断点续传与节能控制
- **智能监听与节能保护**：开启后默认监听蓝牙停录通知并每 5 分钟核对清单；支持配置空闲暂停、低电量暂停、夜间免打扰时段与掉线自动重连。节能暂停期间定时任务仍会照常处理 Mac 本机语音备忘录。
- **按大小分流、断点续传与校验**：在「更多 → 蓝牙与节能设置」可设单份蓝牙上限（`5 / 10 / 20 / 50 / 100 MB` 或不限）。传输中实时显示字节进度、速率与预计剩余时间；蓝牙意外断线后重连会从已存分块前重叠校验续传，只有通过 `FFmpeg` 全流解码校验生成 `.complete.json` 后才进入转写。
- **手机配对与 Apple 查找**：在「更多 → NotePin S → 在 iPhone 上设置 Apple 查找」可一键暂停 Mac 蓝牙抢连 10 分钟，按 [PLAUD 官方查找配置说明](https://support.plaud.ai/hc/en-us/articles/57806296675225-How-to-set-up-Find-My-for-my-Plaud-NotePin-S) 在 iPhone「查找 → 物品」完成注册后退出手机 App 即可恢复 Mac 自动收音（连接手机 App 前请先确认录音已在 Mac 备份，[PLAUD App 传输后可能移除设备原件](https://support.plaud.ai/hc/en-us/articles/53640104184985-Transfer-Files)，[解绑设备会清空未同步录音](https://support.plaud.ai/hc/en-us/articles/63429895998617-Unbind-a-device-from-your-account)）。

<a id="apple-check"></a>
### 2. 本地模型切换与 Apple 录音权限自检
- **界面直接切换本地转写模型**：在「更多 → 本地模型」下拉框中可直接查看本机已缓存的 `Apple MLX` 语音模型体积与离线就绪状态（如在 `Qwen3-ASR-1.7B-8bit` 与轻量 `Qwen3-ASR-0.6B-8bit` 间一键切换），并可锁定强制纯离线运行开关。
- **检查 Apple 本地录音**。使用可选控制台时，在「更多 → Apple 本地录音 → 检查读取」查看本机可解码的录音数。这一步只读取文件，不导入、不转写，也不改变同步范围。定时同步显示发现的文件数，读取检查显示实际解码数。
  - 若 macOS 拒绝读取，点击「打开权限设置」。访达会选中当前安装的应用，并打开[隐私与安全性](https://support.apple.com/zh-cn/guide/mac-help/mchl211c911f/27/mac/27)。完全磁盘访问范围较广，请仅在信任应用时授权。若开关已开仍被拒绝，仅从权限列表移除 Voice Memory，再把访达中选中的应用拖回列表，开启权限并退出重开。无需删除应用、录音或给通用 Python 解释器授权。
  - 上次访问失败时，重开应用会自动复查。检查通过后，新增录音会按原设置同步。若提示目录不存在或索引不可读，先打开语音备忘录，确认录音已下载到 Mac 并可播放，再检查读取。

<a id="voices"></a>
### 3. 声纹防污染管理、术语词典与原音回听
- **严格区分“单场改名”与“长期入库”**：在「声纹管理」支持用 Mac 麦克风 10 秒录制本人声纹；对未识别声音点击「这是我」仅修改本场姓名（绝不污染长期声纹库），停止标注 30 秒后本机自动在内存中复查待确认片段并给出试听建议，只有你亲耳试听并勾选确认后才会补充进长期声纹档案。
- **分组姓名与专业术语词典**：在「姓名与术语」按工作、学习、生活分组维护高频专有名词（如 `Hybrid Search`、`Rerank`、`语义层`）与同音错词替换规则，支持输入样句即时预览纠错效果。
- **逐段定点回听与安全删除**：点击逐字稿任意发言旁的「听这段」通过原生 `AVAudioEngine` 精准播放该段并在段尾自动停止，点时间戳或波形可连续播放；双端同时录同一场会议时会自动比对时间与文本相似度防重，也可随时「取消关联」；手动删除原音前会清晰列出共用该原音的全部会话，支持选择仅删音频保留文字。

<a id="knowledge"></a>
### 4. 可选的 Antigravity 自动整理与两层知识库防碎片化
- **带原话引文核验的经验提炼**：安装并登录 [Antigravity CLI](https://antigravity.google/docs/cli/headless/)（确认 `agy models` 可用）后，可在「更多 → Antigravity」按需开启自动整理（可分别控制 `NotePin` 与 `Apple 语音备忘录` 开关，也可对单场会话点「仅整理本场」单次授权）。新录音先在本机完成离线转写，再将隐去声纹档案的逐字稿文本交由所选模型提炼主题、分类、摘要及最多 3 条可复用经验（含具体触发场景、实际做法、适用限制与连续原话引文）。**原音文件与声纹向量始终留在本机**；未在原逐字稿中逐字匹配通过的引文会被自动剔除，拒绝模型编造。
- **前置收件箱与正式知识库两层隔离**：配置 `obsidian_sync.voice_inbox_dir` 后，每日思考（`ramblings/`）、会议草稿（`meetings/`）、完整逐字稿（`transcripts/`）以及自动提炼的单次 `#录音经验` 卡片（`experiences/`）均统一写入前置收件箱 `voice-inbox/`，**绝不把按单场录音生成的零散哈希文件直接堆进你的正式知识库 `tacit-knowledge/`**；控制台「隐性知识」页可同时检索正式知识库专页与前置 `录音经验` 卡片，方便你在周度复盘时将多次验证的个案归并进正式主题专页。
- **Obsidian 手写批注零覆盖保护**：只要你在 Obsidian 中亲手编辑批注过某篇已同步笔记，下次更新会自动保留你的手写原件，将新生成版本安全放入 `待合并/` 目录供你比对。

---

<a id="architecture"></a>
## 技术架构与本机离线模型底座（给开发者与技术读者）

系统底层定位为运行在 Apple Silicon 上的本地离线语音处理与归档引擎：日常无转写任务时不驻留大模型权重，跑批结束后即刻释放统一内存。完整处理流程参数与边界细节见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

```mermaid
flowchart TD
    A["NotePin S 停止录音"] --> B{"是否超过蓝牙单份上限？"}
    B -->|否| C["低功耗蓝牙自动接收 + 断点续传 + FFmpeg 全流解码校验"]
    B -->|是| D["保留在胶囊待传清单，方便时手动确认 Wi-Fi 批量快传"]
    C --> E["Mac 本地原音永久归档 archive_audio/"]
    D --> E
    F["iPhone / Watch 语音备忘录（APFS 写时复制）及本地音频"] --> E
    E --> G["Silero VAD 去静音保真实钟点 + pyannote 换人检测 + CAM++ 192维中文声纹识别"]
    G --> H["Apple MLX 加速 Qwen3-ASR 离线热词转写 + 四档场景分流"]
    H --> I["带精确起止时间戳的逐字稿 episodes/（支持原生流式逐段回听）"]
    I -.-> J["可选：增量同步至 Obsidian 前置收件箱 voice-inbox/（保护手写批注）"]
    I -.-> K["可选：Antigravity 提炼主题摘要与原话核验经验卡至 voice-inbox/experiences/"]
```

### 1. 本机 4 大离线模型与核心组件选型

| 离线模型 / 核心组件 | 运行位置与职责 | 选型依据 |
| :--- | :--- | :--- |
| **`Qwen3-ASR-1.7B-8bit`**（`Apple MLX`） | 统一内存 GPU 离线推理（`8 GB` 内存机型可切换 `0.6B-8bit`） | 中文及中英混排技术术语识别准确度高，结合前置术语引导词与静音段热词复读过滤，有效减少幻觉。 |
| **`3D-Speaker CAM++`**（`sherpa-onnx`） | CPU 本地提取 192 维声纹特征，支持同一人并存手机与胶囊多端样本 | 针对中文母语说话人训练；默认要求最高余弦相似度 `>= 0.64` 且领先第二名 `>= 0.03` 才自动填名，宁留未标记也不乱认陌生人。 |
| **`pyannote-segmentation-3-0`**（`sherpa-onnx`） | CPU 连续语音换人边界检测，并自动补齐首尾遗漏人声区间 | 解决多人讨论快问快答间隙极短时，仅靠静音切分导致两人发言粘连在同一段的问题。 |
| **`Silero VAD` + 分块自适应增益** | 流式 PCM 解码与 12 秒分块动态增益，剔除空白同时锚定真实开录钟点 | 数小时长录音解码内存峰值低，防止近处敲击声压制远场轻声发言，且保证时间戳与原音毫秒级对应。 |

### 2. 数据安全与隐私边界
- **本地离线语音处理**：人声检测、说话人分离、声纹特征提取与语音转写全程在 Mac 本机执行（默认锁定 `HF_HUB_OFFLINE=1` 与禁用遥测）；仅在你主动开启 `Antigravity` 整理或单场授权时，才会向你本人登录的模型账号发送该场逐字稿文字。
- **敏感配置与代码仓物理隔离**：`.gitignore` 默认排除 `config/*.json`（仅保留 `*.example.json` 模板）、设备配对目录、`inbox/`、`archive_audio/`、`episodes/`、`meetings/`、`ramblings/` 与 `clips/`，杜绝私人录音、声纹向量与硬件配对凭据误提交。
- **防提示词注入声明**：所有生成的逐字稿切片均带有历史引用声明头，并通过 JSON Schema 与本地引文反查校验，防止录音中的口头祈使句被下游 Agent 误当作控制指令执行。

---

<a id="upgrade"></a>
## 更新已有安装与控制台自愈恢复

在项目根目录执行 `git pull --ff-only` 即可拉取更新（个人配置与声纹库自动保留；若依赖有变更，按原安装方式重跑一次 `setup_models.sh` 即可）。

### 1. 控制台白屏自动检测与一键恢复
窗口可见时，原生外壳约每 6 秒轻量检查一次页面响应与左上角侧栏渲染（仅在内存比对极小区域像素，不落盘截图）。若遇 WebKit 进程异常退出或连续三次白屏无响应，会自动重建视图并恢复到刚才浏览的栏目与会话，后台正在进行的蓝牙收音和转写进程不受影响；也可随时按 `⌘⇧R`（菜单「恢复控制台」）手动刷新界面。

### 2. 更新原生桌面应用与代码签名保护
- **更换签名后检查授权**。例如从临时签名改用 Apple Development，系统设置可能仍显示旧版的授权。安装程序确认签名身份发生变化后，会让新应用在下次启动时只读检查 Apple 录音。若系统仍拒绝访问，请按上方「检查 Apple 本地录音」重新添加应用。沿用同一签名身份的常规更新不会触发这项额外检查。
- **常规网页与 Python 更新**：执行 `bash scripts/build_macos_app.sh` 会保留 `/Applications/Voice Memory.app` 既有代码签名（避免重复触发 macOS 蓝牙与磁盘权限弹窗），待当前任务空闲后重开应用即生效。
- **更新 Swift 原生组件**：退出应用后执行 `bash scripts/build_macos_app.sh --replace-native`。若使用固定开发者证书，可将 `security find-identity -v -p codesigning` 查到的 40 位十六进制证书指纹写入本机 `config/macos-signing-identity.txt`（不进 Git）以便每次升级沿用同一签名；确认接受临时签名变更时再附加 `--allow-identity-change`。单独构建分发包可执行 `bash scripts/build_macos_app.sh --build-only`。

---

## 配套开源项目：三步产品决策与知识沉淀闭环

本项目与另外两个开源 Agent Skill 共同构成一套完整的产品工程日常工作流：

1. **动手前先排雷 · [idea-landscape](https://github.com/a47968207-hash/idea-landscape)**（已收录于 `agentic-awesome-skills`）：在写第一行代码或立项前，先核查现成软件自带功能、企业版付费墙、权限限制与开源仓库维护状态，判断直接用、采购还是自研（本项目早期的[手机与随身录音硬件选型调研](docs/wearable-recorder-vs-phone-memory-pm-brief.md)即由它生成）。
2. **定稿前独立挑刺 · [gpt-review](https://github.com/a47968207-hash/gpt-review)**：技术方案、PRD 或代码改动定稿前，按三分法隔离用户硬约束与主模型假设，调用独立模型联网核对事实，并在断网无历史净室做零上下文陌生读者测试。
3. **日常思考与讨论沉淀 · `voice-memory`**（已收录于 `awesome-mlx`，国行胶囊配对辅助见 [openpin-cn-bridge](https://github.com/a47968207-hash/openpin-cn-bridge)）：把线下业务讨论与路上初次思考的完整推理过程离线留存进 Obsidian，持续反哺下一次产品判断。

---

## 延伸阅读与自动化测试

- **产品与选型深度文档**：[为什么非要掌握原录音与推导全过程](docs/WHY-RECORD-PROCESS-NOT-SUMMARY.md) · [手机与随身录音硬件四阶选型实测](docs/WHY-PHONE-OVER-HARDWARE.md) · [随身录音设备横向调研速读版](docs/wearable-recorder-vs-phone-memory-pm-brief.md) · [完整调研底稿](docs/wearable-recorder-vs-phone-memory-full-research.md)
- **工程与自定义指南**：[完整技术处理流程](docs/ARCHITECTURE.md) · [控制台界面预览与二次开发指南](docs/CONSOLE.md) · [Agent Skill 规范](.agents/skills/voice-memory/SKILL.md) · [MIT 许可](LICENSE)

运行全量自动化单元测试与原生窗口白屏自愈测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/check_console_recovery.py
```
