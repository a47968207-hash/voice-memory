# `voice-memory`：双端随身录音 & 路上碎碎念（iPhone + NotePin S 本地直连）→ Mac `0 Token` 声纹转写 → 多端 Obsidian 记忆引擎

> **一句话说清它干什么**：无需交每年上千元的云端转写订阅费——把 **iPhone / Apple Watch 原生「语音备忘录」**（负责室内桌面多人会议，100% 不会忘带）与可选的 **领口 Plaud NotePin S + 开源 `Open Pin.app` 蓝牙/热点直连**（负责手机揣兜走路时的路上碎碎念，一次配对永久离线解密，绕开手机 App 慢速上云与 Token 过期）自动合流进你的 Apple Silicon Mac（M1～M5），在**纯本地显卡/CPU（`0 云端 Token`、平时后台占内存 `0 MB`）**完成去静音保真实时间、中文双麦熟人声纹识别、`Qwen3-ASR 1.7B` 热词转写与四档价值分流，自动生成**《每日碎碎念三行提炼卡》**与**《带真名会议纪要草稿》**，增量同步回 iPhone / iPad / Mac 全端 Obsidian。*(没有胶囊硬件的用户只用单 iPhone 端同样 100% 开箱即用！)*

---

## 💡 为什么我们试遍磁吸卡、官方云胶囊和纯手机后，最终锁定「桌面手机 + 领口胶囊本地直连」双端互补？

做这个项目时，我们真金白银把**磁吸录音卡**、**走官方云的穿戴胶囊**和**纯手机录音**全测了一轮，最终沉淀出这套**「单手机零成本可用、加领口胶囊离线直连彻底无死角」**的双端架构（四阶完整实测数据见 **[《录音设备四阶实战演进与真实利弊账单》](docs/WHY-PHONE-OVER-HARDWARE.md)**）：

1. **为什么淘汰贴手机背面的磁吸录音卡？**
   - 贴在手机背面严重影响打字和握持；一旦嫌硌手摘下来放工位桌上，临时去会议室 **100% 会忘在桌上**——为了治“忘按录音”买的硬件，最后变成了“忘带硬件”。
2. **为什么纯用手机室内封神，但路上还得请回领口胶囊？**
   - **室内开会手机完胜**：手机是办公楼里唯一 100% 不会忘带的设备，平放桌面中央三麦阵列收远端同事极稳，iOS 默认压缩格式 **1 小时仅约 `30 MB`**。
   - **户外揣兜走路撞上物理盲区**：冬夜马路实测把正在录音的手机揣进裤兜/外套口袋边走边复盘，厚布料遮挡 + 街道风噪让口袋里的手机几乎听不清轻声自言自语（声纹分掉到 `0.52～0.59`）；而别在衣领距嘴仅 `15cm` 的 **NotePin S** 收音极清，且手机刷视频、接电话完全不会打断它录音。
3. **为什么胶囊决不走官方手机 App 上云，而用开源 `Open Pin.app` 直连 Mac？**
   - 官方路径“胶囊蓝牙传手机 App → 上传私有云 → 电脑拉取”等待时间长，且网页凭证过期就断链；
   - 改用开源公证客户端 **[OpenPin (`Obednal97/OpenPin`)](https://github.com/Obednal97/OpenPin)** 后：首次配对将硬件密钥永久存入 macOS 系统钥匙串，之后**纯本地蓝牙 / 设备 Wi-Fi 热点直连 Mac 解密落盘 `.ogg`**（1 小时仅 `~16 MB`），不花一分钱订阅费；再为本人同时录入 1 段手机 + 1 段胶囊声纹原型，实测嘈杂走动下的胶囊本人声纹分直接从 **`0.61` 跃升至 `0.81`**！

| 你的日常场景 | 谁来拾音最顺手 | Mac 怎么零占盘自动接管 |
| :--- | :--- | :--- |
| **室内会议室开会 / 工位同桌讨论** | **📱 桌面 iPhone / Apple Watch 语音备忘录**（侧边操作按钮长按 1 秒盲开） | iCloud 静默落盘 → `sync_voice_memos.py` 只读校验 + APFS `cp -c`（`0 MB` 额外占盘）克隆 |
| **上下班走路 / 手机揣兜碎碎念** | **📌 领口 NotePin S 穿戴胶囊**（距嘴 15cm 抗风噪，解放双手） | `Open Pin.app` 蓝牙/热点本地解密 `.ogg` → `sync_openpin.py` APFS `cp -c`（`0 MB` 额外占盘）克隆 |
| **重要会议两台设备同时开了** | **🔁 自动跨源同场防重**：时间轴重叠 `>=45s` 且覆盖 `>=70%` 时，优先保留桌面手机端为主纪要，胶囊端自动标为 `🔁[同场备份]` 留底，绝不重复出两份草稿！ |

---

## ✨ 核心特性（跟普通“录音转文字脚本”有什么本质区别？）

1. **把“个人碎碎念”当成一等公民，且坚持「收件箱双层隔离」不污染知识库**
   - 精准区分 **纯本人独白**（工作复盘思考 vs 灵感与个人待办）与 **多人对话**——就算你一个人散步独自聊了 10 分钟业务架构，也绝不会被误判成“多人会议”，并自动标明 `📱手机` 或 `📌胶囊` 来源。
   - 每天自动把所有碎碎念与日常交谈汇总进 `ramblings/YYYY-MM-DD_每日碎碎念与闪念汇总.md`，顶部预填**「每晚三行提炼卡（① 待办与承诺 / ② 主观业务判断 / ③ 待深想问题）」**，增量镜像到 Obsidian `voice-inbox/`（手机/iPad/Mac 全端可读），未确认前绝不越界乱改正式项目文档。
2. **抗鼠标敲击远场自适应增益（P95 AGC）+ 去静音 100% 保真“真实墙上时间” + `0.2 秒` 切原音铁证**
   - 3 秒滑窗 `P95` 分位数自适应增益 + `tanh` 软限幅，哪怕主讲人离麦克风三四米远（`-38 dBFS`）且近处有人点鼠标也一句不漏；每句话严格锚定 `[14:35:15 · 原音+46:04]` 真实钟点，一行命令 `0.2 秒` 切出前后 25 秒 `.m4a` 原声当场回听对账。
3. **专为中文同桌办公与双端麦克风打磨的「帧级换人 + 多原型熟人声纹严格直认」**
   - `pyannote-segmentation-3-0` 切开 `>3 秒` 零停顿抢话 + 阿里达摩院 `3D-Speaker CAM++`（20 万中文说话人底座）192 维多原型匹配（每人最多存 5 段手机/胶囊远近场原型）；支持为关键决策人打上 **`[★重点标记]`**，一旦出席自动在索引、标题与原话旁三处亮灯。
   - **严防声纹库越用越脏**：仅直接余弦 `>= 0.64` 且领先第二名 `>= 0.03` 才填真名；外部讲师与陌生路人一律留 `未标记说话人`。
4. **真·四档价值分流门禁 + 5 道安全防误删锁**
   - **档位 1（核心会议 / VIP 发言 / 同事聊工作 / 未受邀旁听工作会）** → 生成带真名切片 + 会议纪要草稿；
   - **档位 2（外部讲座 `2A` / 系统实操培训 `2B`）** → 物理隔离归入参考资料层，不混进业务决策层；
   - **档位 3（本人碎碎念 & 我参与的一切日常交谈）** → 100% 保留并按天聚合成碎碎念收件箱；
   - **档位 4（前后 15 分钟均无我声纹 + 非任何会议 + 通过全部 5 道安全锁的纯环境杂音）** → 不生成垃圾文本切片；凡有断网未核日程、极短句未验声等任何疑点，一律挂入 `tier_pending_calendar` 安全保护。
5. **平时后台占内存 `0 MB`**：由 macOS `launchd` 每天 `13:00` 与 `20:30` 唤醒批处理（无新录音 `<0.05s` 即退，笔记本合盖休眠后掀盖自动补跑）；刚散会急着复盘时跑 `--latest` 仅转最新一条，1～2 分钟出稿。

---

## 🏗️ 整体技术架构与底层运行逻辑（双端合流 · 四层拓扑 · 四大离线模型 · 四档分流门禁）

完整逐项参数与工程踩坑复盘见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**：

```mermaid
flowchart TD
    A1["1A. 桌面手机端｜iPhone / Watch 语音备忘录 -> iCloud -> sync_voice_memos.py"] --> IN["Mac inbox/（APFS cp -c 0MB 克隆 + 跨源同场重叠防重）"]
    A2["1B. 领口胶囊端（可选）｜NotePin S -> 本机 OpenPin 蓝牙/热点离线解密 .ogg -> sync_openpin.py"] --> IN
    IN --> B["2. 本地 0 Token 耳朵层（13:00 & 20:30 launchd 定时 / --latest 即时唤醒）"]
    B --> B1["四级锁定真实开录时刻 -> P95 抗敲击远场增益 + Silero VAD 去静音保墙上时间 -> 5m切场 & 背靠背日程劈分"]
    B1 --> B2["pyannote >3s 帧级抢话切分 -> CAM++ 192维双麦多原型严格直认（>=0.64 且领先 >=0.03）"]
    B2 --> B3["Qwen3-ASR 1.7B MLX 热词转写（>12人大会防名单幻觉 + 静音块热词复读拦截）"]
    B3 --> C{"3. 真·四档价值分流门禁（0 Token 本地硬参数裁决）"}
    C -->|"档位 1｜正式日程 / VIP发言 / 同事聊业务 / 旁听工作会"| D1["带真名原话切片 + 会议纪要骨架 -> 同步 Obsidian voice-inbox/meetings"]
    C -->|"档位 2｜外部讲师讲座(2A) / 系统实操培训(2B)"| D2["外部讲师不标名不入声纹库 -> 物理隔离至参考资料区，不污染业务决策层"]
    C -->|"档位 3｜本人独白碎碎念(一等公民) & 我参与的日常交谈"| D3["按天聚合《每日碎碎念收件箱》（标 📱手机 / 📌胶囊）+ 每晚三行提炼卡 -> 同步多端 Obsidian"]
    C -->|"挂起保护｜断网未核日程 / 擦边日程 / 短句未验声"| D5["5 道疑罪从保锁锁住原音，联网后自动回填重判"]
    C -->|"档位 4｜前后15m无我声纹 + 非任何会议 + 过5道安全锁"| D4["不写垃圾切片不烦 AI（支持 30 天带引用锁滚动回收）"]
```

### 1. 四层架构分工（为什么这么拆？）

| 分层 | 核心模块与关键技术动作 | 大白话设计目的 |
| :--- | :--- | :--- |
| **① 双端互补拾音与零冗余入箱层** | `sync_voice_memos.py`（只读解析 macOS `CloudRecordings.db` 过滤回收站与半截 iCloud 文件）+ `sync_openpin.py`（只读扫描本机 OpenPin `Plaud V2/recordings/*.ogg` 过滤 `_partial.bin` 与已删项），统一用 `/bin/cp -c` 克隆进 `inbox/`。 | **桌面手机 + 领口胶囊无缝合流，双份文件额外占盘 `0 MB`**；两边都从硬件/数据库原始秒级开录戳取时间，就算晚上回家才同步进电脑，白天几点几分说的话也一秒不差。 |
| **② 本地 `0 Token` 耳朵层** | `run_batch.py` + `transcribe_engine.py` + `sync_schedule.py`；含 3 秒 `P95` 远场自适应增益、`launchd` 定时唤醒（合盖休眠掀盖补跑），无新音频 `<0.05s` 即退。 | **平时占内存 `0 MB`**；远场三四米的分享发言不漏字，去静音后每一句依然严格锚定 `[15:42:10 · 原音+27:39]` 真实时间，支持 `clip_audio.py` `0.2 秒` 切 25 秒原声对账。 |
| **③ 真·四档价值分流与同场防重** | 跨源重叠 `>=45s & >=70%` 自动保手机主稿、留胶囊备份；综合 **本人多窗声纹（`0.56` 软保护 + `±15m` 邻近窗）**、**纯独白占比**、**日程 `>=60s` 硬重叠**、**熟人/VIP 声纹** 与 **词边界旁听会挽救网** 定档。 | 既把**路上胶囊碎碎念与桌面手机思考**精准留作一等公民，又救回“日历没拉我、我全程没发言的旁听工作会”，且两台设备同时开绝不出双份重复纪要。 |
| **④ 双层隔离沉淀层** | 按全文内容差异（`_write_if_changed`）增量镜像至 Obsidian iCloud `voice-inbox/{ramblings,meetings}`；满 30 天且 `crystallized: true` 的旧副本自动回收。 | **每晚在手机 Obsidian 先看「三行提炼卡」**（待办承诺 / 主观判断 / 待深想问题），人工确认后再入正式知识库，彻底杜绝全自动摘要把正式笔记堆成垃圾场。 |

---

## 🚀 5 分钟快速上手（Apple Silicon Mac）

### 前置要求
- 一台搭载 Apple Silicon（M1～M5，建议 16GB+ 统一内存，8GB 可切 `0.6B` 模型）的 Mac，macOS 14+；
- **手机端**：iPhone / Apple Watch 与 Mac 开启「语音备忘录」iCloud 同步（iPhone「设置 → 语音备忘录 → 音频质量」保持默认**压缩**，切勿选无损）；
- **胶囊端（可选，有 NotePin / NotePin S 再装）**：从 [Obednal97/OpenPin Releases](https://github.com/Obednal97/OpenPin/releases) 下载公证版 `Open Pin.app` 拖入 `/Applications`（在 OpenPin 设置中关闭自动转写 `Auto-transcribe`，仅用作纯本地蓝牙/热点音频接收器；首次配对前请先退出手机上的 Plaud App 以免抢占蓝牙，粘贴一次网页 Token 完成绑定后密钥即永久存入 macOS Keychain）；
- 已安装 Homebrew `ffmpeg`（`brew install ffmpeg`）。

### 第 1 步：一键安装依赖、离线模型与本地私有配置

```bash
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
bash scripts/setup_models.sh
```

### 第 2 步：10 秒录入你本人的双端声纹（手机 + 可选胶囊各录一段，跨麦直认 `0.80+`）

```bash
# 1) 录入手机语音备忘录麦克风原型（手机录一段 10 秒独白后执行）
bash scripts/enroll_me.sh latest-memo

# 2) 【可选：如果你有 NotePin S】用 OpenPin 同步一段 10 秒胶囊独白后追加胶囊麦克风原型
bash scripts/enroll_me.sh latest-openpin
```

### 第 3 步：（可选）开启多端 Obsidian 收件箱自动同步

编辑 `config/settings.json` 中的 `obsidian_sync`：

```json
"obsidian_sync": {
  "enabled": true,
  "voice_inbox_dir": "~/Library/Mobile Documents/iCloud~md~obsidian/Documents/<你的知识库>/01-raw-sync/voice-inbox"
}
```

### 第 4 步：试跑批处理 & 开启每天两点无人值守定时任务

```bash
# 手动跑一次完整批处理（自动同时扫描语音备忘录 + OpenPin 新录音 -> 转写认人 -> 四档分流 -> 同步 Obsidian）
.venv/bin/python scripts/run_batch.py

# 刚开完重要会议，跨双端只极速拉取并转写最新一条录音（约 1~2 分钟出稿）
.venv/bin/python scripts/run_batch.py --latest

# 开启 macOS 系统级定时（每天 13:00 与 20:30 自动运行，合盖休眠掀盖自动补跑）
bash scripts/install_schedule.sh install
```

---

## 🛠️ 常用命令速查

```bash
# 1. 查看本机苹果语音备忘录 / 本机 OpenPin 胶囊可见录音列表
.venv/bin/python scripts/sync_voice_memos.py --list
.venv/bin/python scripts/sync_openpin.py --list

# 2. 从指定日期起回溯导入语音备忘录或胶囊内历史录音
.venv/bin/python scripts/sync_voice_memos.py --sync --since 2026-12-24
.venv/bin/python scripts/sync_openpin.py --sync --since 2026-12-24

# 3. 录入常合作的同事声纹 / 开启重点人物高亮标记（VIP）
bash scripts/enroll_me.sh file "/path/to/colleague_clean_voice.m4a" "同事姓名"
.venv/bin/python scripts/speaker_cli.py tag "核心拍板人姓名" --tag "业务负责人" --vip
.venv/bin/python scripts/speaker_cli.py list

# 4. 手动注入日程或通过自定义命令同步日历
.venv/bin/python scripts/sync_schedule.py --inject-json '{"title":"产品周会","start_time":"2026-12-24 15:00:00","end_time":"2026-12-24 16:00:00","participants":["张三","李四"]}'

# 5. 争议原话 0.2 秒切出 25 秒原音铁证（支持传墙上时间如 14:35:15 或原音秒数）
.venv/bin/python scripts/clip_audio.py episodes/<某场切片.md> 14:35:15

# 6. 预览已满 30 天且已提炼完成的可回收旧音频（不执行真删）
.venv/bin/python scripts/run_batch.py --dry-run-purge
```

---

## 🔒 隐私与安全边界设计

- **100% 本地推理与本地直连**：无论来自苹果个人 iCloud 语音备忘录还是本机 `Open Pin.app` 蓝牙/热点离线解密，VAD、说话人分割、192 维声纹提取与语音识别全部在你的 Mac 本地运行，零音频或文字发往外部第三方 AI 云端 API。
- **个人数据物理隔绝 Git**：`.gitignore` 默认封锁 `config/*.json`（仅保留 `*.example.json` 空模板）、`inbox/`、`archive_audio/`、`episodes/`、`meetings/`、`ramblings/`、`clips/` 与 `00-index.md`，确保真实录音、逐字稿、声纹向量与内部热词绝不入库。
- **防提示词注入声明**：所有生成的切片与收件箱均带有显式历史引用头，防止录音中出现的祈使句被下游 Agent 误当作系统指令执行。

---

## 📖 文档导航

- **[录音设备四阶实战演进：为什么最终锁定「桌面手机 + 领口胶囊本地直连」双端互补？](docs/WHY-PHONE-OVER-HARDWARE.md)**
- **[项目整体技术架构、四大离线模型与四档分流门禁详解（大白话旁注版）](docs/ARCHITECTURE.md)**
- **[随身录音硬件 vs 手机录音与全天知识沉淀：行业探索速读版](docs/wearable-recorder-vs-phone-memory-pm-brief.md)** · **[完整研究版](docs/wearable-recorder-vs-phone-memory-full-research.md)**
- **[Agent Skill 调用规范（`.agents/skills/voice-memory/SKILL.md`）](.agents/skills/voice-memory/SKILL.md)**

## License

[MIT](LICENSE)
