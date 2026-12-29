// 仅由 preview_console.py 加载。所有会话、人物、波形及设备状态均为演示数据。
(() => {
  "use strict";
  if (window.webkit?.messageHandlers?.nativeBridge) return;
  const day = offset => {
    const d = new Date();
    d.setDate(d.getDate() - offset);
    return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("-");
  };
  const work = "工作讨论", idea = "闲谈与想法", life = "生活相关";
  const items = [];
  function session(days, time, category, title, summary, lines, source = "openpin_notepin_s") {
    const date = day(days);
    const turns = lines.map(([speaker, text], i) => ({
      speaker, text, wall_time: time + ":" + String(i * 9).padStart(2, "0"), offset_sec: i * 9
    }));
    const seconds = turns.length * 9;
    const item = {
      episode_filename: "demo-" + items.length + ".md", wall_start: date + " " + time + ":00",
      date, category, title, summary, source, turns, links: {}, insights: [],
      has_summary: Boolean(summary), transcribe_status: "done", turns_count: turns.length,
      speakers: [...new Set(turns.map(t => t.speaker))], search_text: turns.map(t => t.text).join(" "),
      raw_audio_duration_sec: seconds, raw_audio_bytes: seconds * 4000 + 512, raw_audio_exists: true,
      playback_ranges: turns.map(t => [t.offset_sec, t.offset_sec + 9])
    };
    items.push(item);
    return item;
  }

  const first = session(0, "10:20", work, "读书会报名页要不要保留候补入口",
    "保留候补入口，写清递补顺序和通知时间。下周比较实际到场人数，再决定要不要扩大名额。", [
      ["林夏", "上次报名满了，现场却空着五把椅子。我们要不要多放几个名额？"],
      ["我", "先看看空位是怎么来的。五个人里有四个在前一天就说来不了，只是没人接着通知候补。"],
      ["林夏", "那就保留候补入口，按报名顺序通知，晚上八点前确认。"],
      ["我", "这次先不加座位。下周看实际到场人数，再决定要不要调整。"]
    ]);
  session(0, "08:35", idea, "走路时想到的播客开场", "先讲一次迷路的经历，再介绍城市声音地图。",
    [["我", "先放一小段车站的报站声，讲我第一次在这条街迷路的经历。"]], "apple_voice_memos");
  session(1, "19:40", life, "周末骑行路线和集合时间", "周六九点在北门集合，沿河骑行。",
    [["我", "从北门出发，沿河往东骑，回程在桥边会合。"]]);
  session(1, "16:05", work, "活动结束后怎么收集建议", "把问卷缩短到两个问题。",
    [["林夏", "大家散场时只问两件事，记住了什么，还想听什么。"]]);
  session(2, "18:15", idea, "给旧照片补一段声音", "",
    [["我", "每次选一张照片，录下当时为什么停下来拍它。"]], "apple_voice_memos");
  session(2, "11:30", work, "新书分享会的场地安排", "先布置四排座位，留出过道。",
    [["林夏", "过道和出口要留出来，最后一排留给晚到的读者。"]]);
  session(4, "09:15", life, "阳台上的薄荷换盆", "周末换成透气的陶盆。",
    [["我", "新叶长出来了，周末记得给薄荷换盆。"]]);

  const doc = {
    key: "demo/waitlist", title: "活动报满仍有空位时，先检查候补通知", kind: "隐性知识",
    body: "## 适用场景\n活动已经报满，仍有人在开始前一天主动取消。\n## 下次怎么做\n记录取消时间，按候补顺序通知并约定答复时间。比较两次活动的实际到场人数。\n## 适用条件\n如果多数人临时缺席，需要另行评估。"
  };
  first.progress = {knowledge: "written", page: doc.key};
  first.links[doc.key] = "候补通知";
  first.insights = [{
    situation: "报名已满，现场还有空位",
    lesson: "先核对取消和候补通知的时间，再决定是否增加名额。",
    boundary: "适用于提前收到取消通知的活动。", time: first.turns[1].wall_time, quote: first.turns[1].text
  }];
  first.note = "下次复盘时，同时看报名、取消和到场人数。";
  const progress = {
    active: true, mode: "ble", bytes_done: 5242880, bytes_total: 8388608, percent: 62,
    file_index: 2, verified: 1, speed: 16384, stalled: 0,
    files: [
      {session_id: Date.parse(day(0) + "T11:00:00") / 1000, size: 2097152, received: 2097152, state: "verified"},
      {session_id: Date.parse(day(0) + "T13:00:00") / 1000, size: 6291456, received: 3145728, state: "receiving", resume_from: 1048576}
    ]
  };
  const transfer = location.hash === "#transfer";
  const data = {
    recordings: {items, documents: [doc]},
    device: {connected: true, battery: 86, serial_tail: "DEMO", sync_progress: transfer ? progress : {}},
    auto: {enabled: true, phase: transfer ? "receiving" : "idle",
      message: transfer ? "正在接收录音" : "智能监听中", options: {ble_max_mb: 10, mode: "smart"}},
    organizer: {enabled: true, knowledge: true, message: "已完成整理"},
    speakers: {self_display_name: "我", enrolled_speakers: [
      {name: "我", role: "活动策划", remark: "负责读书会", is_self: true},
      {name: "林夏", role: "活动运营", remark: "负责报名与场地"}
    ]},
    hotwords: {people: ["林夏"], groups: ["工作相关", "生活相关", "学习相关"],
      person_groups: {"林夏": "工作相关"}, terms: ["候补名单", "薄荷", "声音地图"],
      term_groups: {"候补名单": "工作相关", "薄荷": "生活相关", "声音地图": "学习相关"}, replacements: {}},
    system: {schedule: {enabled: true, times: ["20:30"]},
      storage: {archive_audio_mb: 25, notepin_staging_mb: 8, disk_free_gb: 128},
      models: {active_asr_model: "mlx-community/Qwen3-ASR-1.7B-8bit", active_asr_ready_offline: true,
        offline_only: true,
        available_local_asr_models: [
          {model_id: "mlx-community/Qwen3-ASR-1.7B-8bit", size_mb: 1840, ready_offline: true},
          {model_id: "mlx-community/Qwen3-ASR-0.6B-8bit", size_mb: 690, ready_offline: true}
        ],
        silero_vad: {exists: true}, campplus_speaker: {exists: true}}}
  };
  const bars = Array.from({length: 130}, (_, i) => Math.round(8 + 86 * Math.abs(Math.sin(i * 2.3) * Math.cos(i / 9))));
  const responses = new Map([
    ["dashboard.bootstrap", data], ["auto.get", data], ["speakers.list", data.speakers],
    ["device.transfer", data.device.sync_progress], ["recordings.list", data.recordings], ["audio.waveform", {bars}]
  ]);
  function postMessage({cbId, method, params}) {
    const result = method === "episodes.get"
      ? items.find(x => x.episode_filename === params.episode_filename) : responses.get(method);
    queueMicrotask(() => window.__onNativeCallback({
      cbId, ok: Boolean(result), data: result, error: "仅供预览，未接入真实录音、设备或存储。"
    }));
  }
  window.webkit = {messageHandlers: {nativeBridge: {postMessage}}};
  document.title = "Voice Memory · 离线预览";
  const toggle = document.createElement("button");
  toggle.className = "btn text";
  toggle.textContent = transfer ? "示例数据 · 返回会话" : "示例数据 · 预览传输";
  toggle.onclick = () => {
    location.hash = transfer ? "" : "transfer";
    location.reload();
  };
  document.getElementById("activity").before(toggle);
})();
