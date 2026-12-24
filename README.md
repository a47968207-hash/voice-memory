# `voice-memory`：iPhone 随身录音 & 碎碎念 → Mac 本地 `0 Token` 声纹转写 → 多端 Obsidian 记忆引擎

> **一句话说清它干什么**：不用买上千元的 AI 录音卡或穿戴胶囊，也不用交每年上千元的云端转写订阅费——直接用你每天 100% 随身带的 **iPhone / Apple Watch 原生「语音备忘录」** 录下会议、同桌讨论和走路时的个人碎碎念，通过 iCloud 自动同步回 Apple Silicon Mac（M1～M5），在**纯本地显卡/CPU（`0 云端 Token`、平时后台占内存 `0 MB`）**完成去静音保真实时间、中文熟人声纹识别、`Qwen3-ASR 1.7B` 热词转写与四档价值分流，自动生成**《每日碎碎念三行提炼卡》**与**《带真名会议纪要草稿》**，增量同步回 iPhone / iPad / Mac 全端 Obsidian。

---

## 💡 为什么我们实测过磁吸录音卡与穿戴胶囊后，最终选择只用手机？（真实利弊摊开讲）

做这个项目时，我们真金白银买过并深度用过**磁吸录音卡**（贴手机背面那种）和**穿戴式录音胶囊**（别衣领/戴手腕那种），最后还是把专用硬件连接全部砍掉，彻底锁定在 **「手机原生录音 + Mac 本地处理 + 全端 Obsidian」**。核心原因与真实利弊如下（完整实测数据见 **[《为什么最终选手机而非专用硬件：6 利 4 弊深度账单》](docs/WHY-PHONE-OVER-HARDWARE.md)**）：

### 1. 专用录音硬件在真实日常里的两个隐形死穴
- **磁吸录音卡**：贴在手机背面严重影响平时双手打字和单手握持；一旦嫌硌手摘下来放工位桌上，临时去会议室时 **100% 会忘在桌上**——为了治“忘按录音”买的硬件，最后变成了“忘带硬件”。
- **穿戴录音胶囊（如 NotePin S 等）**：虽然不硌手机了，但对已经有 Mac 本地模型的人来说，花一千多块等于只买了一颗蓝牙小麦克风；专用磁吸底座**不能当 U 盘直拷文件**（忘带底座就断粮），拿原音还得绕道“蓝牙传手机 App → 同步厂商私有云 → 电脑再拉取”；更要命的是**跨麦克风声纹掉分**——我们在安静工位与午间边走边聊实测对比发现，用 iPhone 录入的声纹底库，切到穿戴胶囊微型麦并遇到餐厅走动环境音时，本人声纹相似度会从 `0.72` 跌到 `0.62`（跌破高把握自动认人线），而全程统一用 iPhone 收音则稳如磐石。

### 2. 「iPhone 语音备忘录 + Mac 本地处理」的真实利弊对照表（不吹神话，客观选型）

| 维度 | ✅ 手机方案实打实的优势（利） | ⚠️ 手机方案必须知道的短板与应对（弊） |
| :--- | :--- | :--- |
| **随身携带与防忘录** | **唯一 100% 不会忘带的设备**；配合 iPhone 侧边「操作按钮（Action Button）」长按 1 秒盲开（或 Apple Watch 抬腕点一下）+ 日历会前提醒，漏录率最低。 | **社交可见度高于衣领胸针**：双手完全腾不开的岗位（如医生问诊、车间巡检）不方便掏手机，这类场景仍建议用领夹硬件。 |
| **录音防打断能力** | 锁屏揣兜里、平放会议桌中央都能持续稳定录；桌中央三麦阵列对远端同事收音往往比衣服褶皱里的胶囊更清楚。 | **最大物理限制——播音视频或接电话会停录**：iOS 规定录音期间刷有声短视频、点开微信语音或接电话会暂停/中断录音（挂断后需按一下侧键续录）。 |
| **内存体积与硬盘占用** | iOS 默认压缩格式（`48kHz ~64kbps AAC`）实测 **1 小时仅约 `30 MB`**（录满 8 小时仅 `~240 MB`）；Mac 侧用 APFS `cp -c` 写时复制克隆，**双份文件额外占盘 `0 MB`**，满 30 天自动清理已提炼旧副本。 | **千万别开 iOS 无损（ALAC）**（体积会暴涨 17 倍且对识别率零帮助）；连续录 8 小时约耗手机 `25%～35%` 电量，每月约占 `~5 GB` iCloud 空间（建议每月在手机端手动清一次上月已入库旧录音）。 |
| **成本、声纹与隐私** | **硬件 `¥0` + 年费 `¥0` + 云端 Token `¥0`**；同源麦克风声纹识别最稳；音频全程只走你自己的 Apple iCloud 与本机离线推理，不怕创业硬件厂商被收购停服。 | **Mac 端需后台挂着「语音备忘录」**：macOS 语音备忘录若彻底 `Cmd+Q` 退出，iCloud 拉新录音会变慢；建议打开后最小化隐藏在后台，并给终端授予一次磁盘读取权限。 |

> 📊 还想看市面上主流开源软硬件（`OpenPin` / `Applaud` / `OpenPlod` / `Nomily AI` / `Omi` / `Screenpipe`）与 Reddit、知乎玩家的横向评测？仓库已附完整调研报告：
> - **[《随身录音硬件 vs 手机录音与全天知识沉淀：产品经理速读版》](docs/wearable-recorder-vs-phone-memory-pm-brief.md)**
> - **[《完整研究与证据版》](docs/wearable-recorder-vs-phone-memory-full-research.md)**

---

## ✨ 核心特性（跟普通“录音转文字脚本”有什么本质区别？）

1. **把“个人碎碎念”当成一等公民，且坚持「收件箱双层隔离」不污染知识库**
   - 精准区分 **纯本人独白**（工作复盘思考 vs 灵感与个人待办）与 **多人对话**——就算你一个人散步独自聊了 10 分钟业务架构，也绝不会被误判成“多人会议”。
   - 每天自动把所有碎碎念与日常交谈汇总进 `ramblings/YYYY-MM-DD_每日碎碎念与闪念汇总.md`，并在顶部预填**「每晚三行提炼卡（① 待办与承诺 / ② 主观业务判断 / ③ 待深想问题）」**，自动增量镜像到 Obsidian `voice-inbox/`（手机/iPad/Mac 全端可读），未确认前绝不越界乱改你的正式项目文档。
2. **去静音但 100% 保真“真实墙上时间” + `0.2 秒` 切原音铁证**
   - `Silero VAD` 切掉空白沉默省算力，但每句话都严格锚定 `[14:35:15 · 原音+46:04]` 真实钟点；开会扯皮或怀疑同音词听错时，一行命令 `0.2 秒` 切出前后 25 秒 `.m4a` 原声当场回听对账。
3. **专为中文同桌办公打磨的「帧级换人 + 熟人声纹严格直认」**
   - `pyannote-segmentation-3-0` 切开 `>3 秒` 零停顿抢话 + 阿里达摩院 `3D-Speaker CAM++`（20 万中文说话人底座）192 维多原型匹配；支持为关键决策人打上 **`[★重点标记]`**，一旦出席自动在索引、标题与原话旁三处亮灯。
   - **严防声纹库越用越脏**：砍掉一切低分强凑兜底，仅直接余弦 `>= 0.64` 且领先第二名 `>= 0.03` 才填真名；外部讲师与陌生路人一律留 `未标记说话人`，绝不污染熟人档案。
4. **真·四档价值分流门禁 + 5 道安全防误删锁**
   - **档位 1（核心会议 / VIP 发言 / 同事聊工作 / 未受邀旁听工作会）** → 生成带真名切片 + 会议纪要草稿；
   - **档位 2（外部讲座 `2A` / 系统实操培训 `2B`）** → 物理隔离归入参考资料层，不混进业务决策层；
   - **档位 3（本人碎碎念 & 我参与的一切日常交谈）** → 100% 保留并按天聚合成碎碎念收件箱；
   - **档位 4（前后 15 分钟均无我声纹 + 非任何会议 + 通过全部 5 道安全锁的纯环境杂音）** → 不生成垃圾文本切片；凡有断网未核日程、极短句未验声等任何疑点，一律挂入 `tier_pending_calendar` 安全保护。
5. **平时后台占内存 `0 MB`**：由 macOS `launchd` 每天 `13:00` 与 `20:30` 唤醒批处理（无新录音 `<0.05s` 即退，笔记本合盖休眠后掀盖自动补跑）；刚散会急着复盘时跑 `--latest` 仅转最新一条，1～2 分钟出稿。

---

## 🚀 5 分钟快速上手（Apple Silicon Mac）

### 前置要求
- 一台搭载 Apple Silicon（M1 / M2 / M3 / M4 / M5，建议 16GB+ 统一内存，8GB 亦可切换 `0.6B` 模型）的 Mac，macOS 14+；
- iPhone / Apple Watch 与 Mac 登录同一 Apple ID 并开启「语音备忘录」iCloud 同步（建议在 iPhone「设置 → 语音备忘录 → 音频质量」保持默认**压缩**，切勿选无损）；
- 已安装 Homebrew `ffmpeg`（`brew install ffmpeg`）。

### 第 1 步：一键安装依赖、离线模型与本地私有配置

```bash
git clone https://github.com/a47968207-hash/voice-memory.git
cd voice-memory
bash scripts/setup_models.sh
```

> `setup_models.sh` 会自动建好 `.venv`、下载 3 个轻量级 `.onnx` 离线语音模型到 `models/`，并从 `config/*.example.json` 生成仅本机可读（权限 `600`，且已被 `.gitignore` 严格排除）的 `config/settings.json`、`config/hotwords.json` 与 `config/voiceprints.json`。首次执行转写时，`mlx-audio` 会自动缓存 `mlx-community/Qwen3-ASR-1.7B-8bit` 权重。

### 第 2 步：10 秒录入你本人的声纹（让系统精准认出哪句是你说的）

```bash
# 方式 A：直接对着当前 Mac / 耳机麦克风说 10 秒话自动入库
bash scripts/enroll_me.sh mic

# 方式 B：在手机或 Mac「语音备忘录」录一段 10 秒独白，一键抓取最新一条入库
bash scripts/enroll_me.sh latest-memo
```

*(若首次读取系统语音备忘录提示权限不足，请在 macOS「系统设置 → 隐私与安全性 → 完全磁盘访问权限」中勾选你使用的终端应用，并把 Mac「语音备忘录」App 打开最小化挂在后台。)*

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
# 手动跑一次完整批处理（同步新语音备忘录 -> 转写认人 -> 四档分流 -> 同步 Obsidian）
.venv/bin/python scripts/run_batch.py

# 刚开完重要会议，只极速拉取并转写最新一条录音（约 1~2 分钟出稿）
.venv/bin/python scripts/run_batch.py --latest

# 开启 macOS 系统级定时（每天 13:00 与 20:30 自动运行，合盖休眠掀盖自动补跑）
bash scripts/install_schedule.sh install
```

---

## 🛠️ 常用命令速查

```bash
# 1. 查看本机语音备忘录可见录音列表（自动过滤回收站）
.venv/bin/python scripts/sync_voice_memos.py --list

# 2. 从指定日期起回溯导入语音备忘录（首次初始化默认只同步当前时刻之后的新录音）
.venv/bin/python scripts/sync_voice_memos.py --sync --since 2026-12-24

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

- **100% 本地推理**：VAD、说话人分割、192 维声纹提取与语音识别全部在你的 Mac 本地运行，零音频或文字发往外部云端 API。
- **个人数据物理隔绝 Git**：`.gitignore` 默认封锁 `config/*.json`（仅保留 `*.example.json` 空模板）、`inbox/`、`archive_audio/`、`episodes/`、`meetings/`、`ramblings/`、`clips/` 与 `00-index.md`，确保真实录音、逐字稿、声纹向量与内部热词绝不入库。
- **防提示词注入声明**：所有生成的切片与收件箱均带有显式历史引用头，防止录音中出现的祈使句被下游 Agent 误当作系统指令执行。

---

## 📖 文档导航

- **[为什么我们最终选择手机录音而非专用录音硬件？（6 利 4 弊与实测容量账）](docs/WHY-PHONE-OVER-HARDWARE.md)**
- **[项目整体技术架构、四大离线模型与四档分流门禁详解（大白话旁注版）](docs/ARCHITECTURE.md)**
- **[随身录音硬件 vs 手机录音与全天知识沉淀：行业探索速读版](docs/wearable-recorder-vs-phone-memory-pm-brief.md)** · **[完整研究版](docs/wearable-recorder-vs-phone-memory-full-research.md)**
- **[Agent Skill 调用规范（`.agents/skills/voice-memory/SKILL.md`）](.agents/skills/voice-memory/SKILL.md)**

## License

[MIT](LICENSE)
