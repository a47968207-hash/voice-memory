# 如何用 Voice Memory 找回一场讨论，按自己的习惯改界面

我做控制台时，最常遇到的问题是记得一句原话，却忘了是哪天、用什么设备录的。找到录音后，还得弄清楚自己为什么改变了主意。于是我把查找、回听、看笔记放在同一个窗口，让人能一边听原话，一边判断当时的办法今天还能不能用。

**控制台是可选的。** [命令行](../README.md)可以独立接收和转写录音。[界面源码](../macos/VoiceMemory/web)随项目发布，你可以直接改布局、配色、搜索范围和打开会话时显示的内容。[English guide](#english)

## 先用虚构会话试一遍

下载仓库后，在项目根目录用 Python 3 运行下面的命令。浏览器会打开本地页面，无需安装应用、语音模型或前端依赖。

```bash
python3 scripts/preview_console.py
```

1. 在「全部会话」搜索 **五把椅子**。按回车打开读书会讨论，看看为什么报名已满，现场却有空位。
2. 选择「关联知识」，点击「查看原话」，回到 10:20:09 的发言。选「打开知识页」可以查看经验和相关会话。
3. 清除筛选，点击「全部时间」，在双月日历选择起止日期。点两次同一天可以只看当天。也可以按来源和处理状态缩小范围。
4. 点击页顶的「示例数据 · 预览传输」，再展开进度条，看看第一份已校验、第二份正在续传时各自显示什么。

预览只读取仓库中的界面文件和[虚构数据](console-demo.js)。人物、波形、设备状态与传输速度都是示例。播放、保存、删除、转写和连接设备需要[安装正式控制台](../README.md#console)。页顶的示例切换按钮只在预览里出现。

## 为什么这样排列

![全部会话，左侧选择分类，中间按主题找会话，右侧查看摘要和逐字稿](assets/console-overview.png)

| 使用时想知道什么 | 界面如何回答 |
| --- | --- |
| 是哪场讨论？ | 左侧切换工作讨论、闲谈与想法、生活相关。中间按日期列出主题、时间、时长和处理状态。搜索框可查人名、原话、摘要和心得。 |
| 当时具体怎么说？ | 右侧把播放器、摘要和逐字稿放在一起。正式应用里点「听这段」只播放一次发言，点时间可从这里连续听。标题下显示原音留存情况和大小。 |
| 以后还能用这个办法吗？ | 「关联知识」并列展示经验、适用条件、引文和个人心得。左侧「隐性知识」也能从笔记回到相关会话。 |
| 人名错了怎么办？ | 从发言处纠正姓名，或在「声纹管理」查看建议。确认这次是谁和补充长期样本分开操作。「姓名与术语」维护转写热词。 |
| 设备还在传吗？ | 左下角常驻连接状态和电量。进度条按需出现。定时处理、蓝牙上限和自动整理放在「更多」，阅读时不用逐项设置。 |

### 从经验回到原话

![读书会的候补通知经验，带有适用条件、原话时间和相关笔记](assets/console-knowledge.png)

读书会有五个空位，其中四个人提前取消。这个细节解释了为什么先改候补通知。如果大部分人都是临时缺席，做法就可能不同。把条件和原话放在一起，方便下次自己判断。

自动整理和知识写入分别开启。整理程序先保存主题、摘要和分类，再检查提取的经验能否在逐字稿中找到对应原话。只有进展或待办的会话可以保留摘要，不必生成知识页。你也可以直接写心得或关联已有笔记。

### 传输时继续阅读

![两份录音的整体进度、估计剩余时间、校验和续传状态](assets/console-transfer.png)

整体百分比按字节计算，剩余时间只估算本轮接收。展开后，每份录音分别显示接收和校验状态。蓝牙断线后优先续传。Mac 核对录音编号、连续性、字节数、帧数和实际解码长度，通过后直接转写。校验失败才需要补传。超过蓝牙上限的录音留在胶囊，用户手动确认后才切换到 Wi-Fi 快传。[接收与恢复细节](ARCHITECTURE.md#接收进度与断点续传)

## 自己调整外观和操作逻辑

页面由 HTML、CSS 和原生 JavaScript 组成。建议先改源码，再运行预览命令检查效果。每次运行都会更新 `macos/build/preview/`，直接修改该目录里的副本会丢失改动。

| 要调整什么 | 从哪里开始 |
| --- | --- |
| 入口顺序、筛选项、面板位置 | [index.html](../macos/VoiceMemory/web/index.html) 中的 `mainNav`、`filterOptions` 和 `panel-overview`。移动现有控件时保留其 ID 和事件使用的 `data-*` 属性。 |
| 深蓝导航、白色阅读区、当前选中项和波形 | [styles.css](../macos/VoiceMemory/web/styles.css) 中的 `:root`、`.sidebar`、`.record.selected`、`.player` 和 `#bars`。颜色和文字一起表达状态，方便分辨。 |
| 哪些会话出现、日期与关键词如何匹配 | [app.js](../macos/VoiceMemory/web/app.js) 的 `filtered()` 同时用于列表和搜索框。`chooseDates()` 处理日期范围，`searchSessions()` 处理搜索结果与键盘选择。 |
| 打开会话、逐段试听、经验与原话跳转 | 同一文件的 `openSession()`、`detailContent()`、`playTurn()`、`playAt()` 和 `renderDocs()`。 |
| 接收进度和异常提示 | `renderTransfer()` 负责显示，[transfer.py](../scripts/notepin/transfer.py) 提供进度数据，[autosync.py](../scripts/dashboard/autosync.py) 安排自动处理。 |

**例一，放大原话并加宽会话列表。** 把下面的样式加到 `styles.css` 末尾。宽度设置只作用于较宽的窗口。

```css
.turn-body { font-size: 17px; line-height: 1.85; }
@media (min-width: 1280px) {
  :root { --master: 390px; }
}
```

**例二，有笔记时优先打开关联知识。** 在 `app.js` 的 `openSession()` 内，找到 `if(reset)state.detailTab="turns";`，替换为下面一行。通过关键词搜索进入时仍显示逐字稿，方便定位命中的句子。

```js
if (reset) state.detailTab = !state.query && hasLinks(item) ? "links" : "turns";
```

再运行一次 `python3 scripts/preview_console.py`。读书会应先打开关联知识，搜索「五把椅子」后应直接显示高亮原话。若浏览器没有自动打开，可运行 `python3 scripts/preview_console.py --no-open`，复制终端打印的本地地址。

### 哪些修改需要改到应用内部

正式控制台通过 [Swift](../macos/VoiceMemory/main.swift) 的 WKWebView 加载界面。网页用 `dashboard.bootstrap` 读取初始列表，选择会话时用 `episodes.get` 请求详情，传输时用 `device.transfer` 更新进度。对应的数据处理在 [api.py](../scripts/dashboard/api.py)。播放和录音由原生应用执行。

如果只换颜色或调整现有字段的展示，修改网页文件即可。新字段需要同步修改 Python 返回值和演示数据。改变录音分类还涉及保存校验和[自动整理](../scripts/dashboard/organize.py)。涉及删除、配对和知识写入时，保留原有确认步骤及数据检查。

默认本机安装从项目读取界面。等当前任务完成，退出并重新打开应用即可查看改动。安装包内置界面或 Swift 源码有变化时，按[更新说明](../README.md#upgrade)操作。分享截图时使用预览，避免把本人录音、声纹、设备信息或真实姓名放进公开仓库。

<a id="english"></a>
## Customize the optional console

The console is for the moment when you remember a phrase but have forgotten the date or recorder. The center column lists conversations by topic. The right side keeps the transcript, audio and linked notes together. The dark sidebar holds navigation and device status. A progress bar appears during transfers. The command line works independently.

Run `python3 scripts/preview_console.py` from the repository root. The preview uses the production HTML, CSS and JavaScript with fictional data. It has no access to your recordings or device. Audio playback and persistent changes require the [macOS app](../README_EN.md#console).

- Search for **五把椅子** (five chairs). Open **关联知识** (linked notes), then **查看原话** (original words) to find the reason for the waitlist decision. Use the header button to preview a transfer.
- Edit [index.html](../macos/VoiceMemory/web/index.html) to move controls. The CSS example above increases transcript size and widens the list on large screens. Append it to [styles.css](../macos/VoiceMemory/web/styles.css).
- To show linked notes first, replace `if(reset)state.detailTab="turns";` in `openSession()` in [app.js](../macos/VoiceMemory/web/app.js) with the JavaScript example above. Keyword searches still open the matching transcript.
- Run the preview again after editing. The default local installation reads these web files on restart. For bundled assets or native edits, see [update instructions](../README_EN.md#upgrade).
