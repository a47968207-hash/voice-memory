(function () {
  "use strict";

  // --- Native WKWebView Bridge ---
  let nextCbId = 1;
  const callbacks = new Map();

  function postNative(payload) {
    return new Promise((resolve, reject) => {
      const cbId = nextCbId++;
      callbacks.set(cbId, { resolve, reject });
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.nativeBridge) {
        window.webkit.messageHandlers.nativeBridge.postMessage(Object.assign({ cbId }, payload));
      } else {
        callbacks.delete(cbId);
        reject(new Error("当前未运行在 Voice Memory 原生容器内"));
      }
    });
  }

  window.__onNativeCallback = function (env) {
    const entry = callbacks.get(env.cbId);
    if (!entry) return;
    callbacks.delete(env.cbId);
    if (env.ok) {
      entry.resolve(env.data);
    } else {
      entry.reject(new Error(env.error || "操作失败"));
    }
  };

  function rpc(method, params) {
    return postNative({ kind: "rpc", method: method, params: params || {} });
  }

  // --- App State ---
  const state = {
    activeTab: "overview",
    recordings: [],
    recordingsSummary: {},
    currentEpisode: null,
    device: {},
    speakers: { self_display_name: "我", enrolled_speakers: [], anonymous_clusters: [] },
    hotwords: { version_hash: "", terms: [], people: [], replacements: {}, per_episode_injection_cap: 60 },
    system: {},
    lastMicFilename: "",
    activeJobId: null,
    audioState: { playing: false, paused: false, episode_filename: "", offset_sec: 0, total_duration_sec: 0 },
  };

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtSec(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const pad = (n) => (n < 10 ? "0" + n : "" + n);
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
  }

  function fmtBytes(bytes) {
    const b = Number(bytes) || 0;
    if (b <= 0) return "-";
    if (b < 1024 * 1024) return `${Math.round(b / 1024)} KB`;
    return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  }

  function toast(msg, type) {
    const box = document.getElementById("toastContainer");
    const el = document.createElement("div");
    el.className = "toast " + (type || "");
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 4200);
  }


  const $ = id => document.getElementById(id);
  const categories = ["工作讨论","闲谈与想法","生活相关"];
  const typeClass = name => ["work","idea","life"][categories.indexOf(name)] || "";
  const paths = {
    library:"M5 7v10M9.5 3v18M14 6v12M18.5 9v6",
    wave:"M3 10v4M7.5 6v12M12 2v20M16.5 7v10M21 9v6",
    book:"M12 6Q7 3 2 5v14Q7 17 12 20Q17 17 22 19V5Q17 3 12 6V20",
    mic:"M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 10v1a7 7 0 0 0 14 0v-1M12 18v4M9 22h6",
    text:"M3 5h12M9 5v14M6 19h6M16 11a4 4 0 1 0 4 4M20 11v8",
    settings:"M4 7h3m5 0h8M4 17h8m5 0h3M7 7a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M12 17a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0",
    pin:"M7 7a5 5 0 0 1 10 0v10a5 5 0 0 1-10 0ZM12 6v2",
    refresh:"M20 10A8 8 0 1 0 19 16M20 4v6h-6",
    search:"M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0M15 15l6 6",
    calendar:"M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM7 3v4M17 3v4M3 10h18",
    filter:"M3 5h18M6 12h12M9 19h6",
    edit:"M4 16 17 3q1-1 2 0l2 2q1 1 0 2L8 20l-5 1ZM14 6l4 4",
    play:"M7 4v16l13-8Z", pause:"M7 5v14M17 5v14", plus:"M12 4v16M4 12h16",
    link:"M10 13a5 5 0 0 0 7 .3l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.3l-3 3a5 5 0 0 0 7 7l2-2",
    check:"m4 12 5 5L20 6", more:"M5 12h.1M12 12h.1M19 12h.1",
    close:"M6 6 18 18M18 6 6 18", arrow:"M5 12h14m-6-6 6 6-6 6",
    clock:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2",
    note:"M5 3h14v12l-6 6H5ZM13 21v-6h6M9 8h6M9 12h3",
    trash:"M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7M14 10v7",
    file:"M3 5h7l2 3h9v12H3Z"
  };
  const icon = name => `<svg viewBox="0 0 24 24" aria-hidden="true" class="ico ${name}"><path d="${paths[name]}"/></svg>`;
  const option = (k,v) => `<option ${k===v?"selected":""}>${esc(k)}</option>`;
  const options = (list,v) => list.map(k=>option(k,v)).join("");
  function show(id,visible) { $(id).classList.toggle("hidden",!visible); }
  function safe(action) {
    return async (...args) => {try {await action(...args);} catch (e) {toast(e.message,"error");}};
  }
  function modal(title, body, onSave, label="保存") {
    const dialog=$("modal"), form=$("modalForm");
    form.innerHTML=`<div class="flex between"><h2>${esc(title)}</h2><button type="button" class="btn plain" data-dismiss aria-label="关闭">${icon("close")}</button></div>${body}
       <div class="error" id="modalError"></div>${onSave?`<div class="flex end"><button type="button" class="btn" data-dismiss>取消</button><button class="btn primary" type="submit">${esc(label)}</button></div>`:""}`;
    form.querySelectorAll("[data-dismiss]").forEach(b=>b.onclick=()=>dialog.close());
    form.onsubmit=async event=>{
      event.preventDefault();
      if(!onSave) return;
      event.submitter.disabled=true;
      try { await onSave(); dialog.close(); }
      catch (e) { $("modalError").textContent=e.message; event.submitter.disabled=false; }
    };
    if(!dialog.open) dialog.showModal();
  }
  const headings={overview:"全部会话",knowledge:"隐性知识",speakers:"声纹管理",hotwords:"姓名与术语",system:"更多"};
  Object.assign(state,{category:"",docs:[],auto:{},selected:"",detailTab:"turns",group:"",query:"",doc:"",ticket:0});
  function switchTab(tab,category=""){
    state.activeTab=tab;
    if(tab==="overview") state.category=category;
    document.querySelectorAll(".nav-item").forEach(b=>b.classList.toggle("active",
      tab==="overview" && category ? b.dataset.cat===category : b.dataset.tab===tab));
    document.querySelectorAll(".tab-panel").forEach(panel=>panel.classList.toggle("active",panel.id==="panel-"+tab));
    $("pageHeading").textContent=category || headings[tab];
    show("btnRunBatch",tab==="overview");
    if(tab==="overview") renderOverview();
    if(tab==="knowledge") renderDocs();
    updateAudio(state.audioState);
  }
  const checkedTime = iso => iso ? iso.slice(5,10)+" "+iso.slice(11,16)+" · " : "";
  function renderAppleCheck(){
    const r=state.appleCheck||{};
    const active=r.status==="running";
    const denied=r.status==="permission_denied";
    show("appleAccess",denied);
    const messages={
      running:r.local?`正在检查 ${r.checked} / ${r.local} 份录音`:"正在读取录音目录…",
      disabled:"已停用 Apple 录音来源",
      permission_denied:(r.stage==="file"?"无法读取录音文件。":"macOS 拒绝读取录音目录。")+
        "请为 Voice Memory 开启完全磁盘访问。若已开启，仅从权限列表移除该项，再添加访达中选中的应用，开启权限并重新打开应用。",
      database_error:"语音备忘录索引暂时不可读。请打开语音备忘录，等同步完成后重试。",
      storage_low:"本机空间不足，请释放空间后重试。",
      dir_not_found:"未找到本机语音备忘录目录",missing_file:"请检查录音文件和 FFmpeg 是否可用",
      error:"检查失败，请稍后重试"
    };
    let message=messages[r.status]||"只检查读取情况，不导入或转写";
    if(r.status==="ok" && r.source==="sync"){
      message=r.local==null?"上次同步已读取录音目录":`上次同步找到 ${r.local} 份本地录音`;
    }else if(["ok","partial"].includes(r.status)){
      message=r.local?`本地 ${r.decoded} / ${r.local} 份可读取`:"本地暂无录音";
      if(r.short)message+=`，其中 ${r.short} 份时长偏短`;
      if(r.listed>r.local)message+=`，另有 ${r.listed-r.local} 份未在本地找到`;
    }
    $("appleReport").textContent=checkedTime(r.checked_at)+message;
    $("appleVerify").disabled=active;
    $("appleVerify").textContent=active?"检查中…":"检查读取";
  }
  function showSyncIssues(a){
    const lines=[];
    const last=state.device?.last_wifi,live=state.device?.sync_progress;
    const recover=state.device?.restore_pending && !live?.active && !state.activeJobId;
    if(last?.phase==="failed" && !live?.active && !state.activeJobId)
      lines.push("上次 Wi-Fi 快传 · "+last.message);
    if(recover){
      const done=last?.phase==="done" && last.restored===false ? last.message+"。" : "";
      lines.push(done+"请检查 Mac 的 Wi-Fi。若仍连接胶囊热点，展开后可尝试恢复原网络。");
    }
    if(a.storage_low)lines.push("本机空间不足，原音和断点已保留。释放空间后可继续接收。");
    for(const r of a.missing||[]){
      const stamp=Number(r.session_id.split("/").at(-1));
      const date=stamp>1700000000?new Date(stamp*1000).toLocaleString("zh-CN"):"录音";
      const last=r.last_seen?"，上次见于 "+r.last_seen.replace("T"," "):"";
      lines.push(date+" · "+(r.reason==="local_missing"?"本机副本暂未找到":"源文件暂未找到")+last+"。下次连接时复查。");
    }
    if(a.local_error)lines.push(a.local_error);
    const s=a.sources||{};
    if(s.failed)lines.push("上次定时检查有 "+s.failed+" 份转写失败，请在会话中查看重试进度。");
    if(s.apple_read_check?.waiting)lines.push("Apple 有 "+s.apple_read_check.waiting+" 份录音尚未下载，下一次定时检查会继续获取。");
    if(["permission_denied","partial","error","dir_not_found","database_error","storage_low"].includes(s.apple))
      lines.push("Apple 录音未完成读取，请在「更多」中检查本机来源。");
    if(["error","storage_low"].includes(s.pin))lines.push("胶囊原音导入失败，请检查磁盘空间和本机目录。");
    const box=$("syncIssues");
    box.classList.toggle("hidden",!lines.length);
    box.querySelector("summary").textContent=lines.length>1?"有 "+lines.length+" 项需要留意，展开查看":lines[0]||"";
    box.querySelector("div").textContent=lines.length>1?lines.join("\n"):"上次核对胶囊清单　"+(a.inventory_at?.replace("T"," ")||"待检查");
    if(recover){
      const button=document.createElement("button");
      button.className="btn text";button.textContent="检查网络并在需要时恢复";
      button.onclick=safe(async()=>{await rpc("device.restoreWifi");await poll();});
      box.querySelector("div").append(button);
    }
  }
  function renderPower(){
    renderAppleCheck();
    const a=state.auto,c=a.options||{},quick=c.mode==="instant";
    const mode=quick?"即时模式":"智能模式";
    $("modeLabel").textContent=mode;
    $("autoLabel").textContent=mode+" · 录完即转写";
    $("autoHint").textContent=a.enabled?(quick?"保持蓝牙连接，频繁检查录音状态。":"监听胶囊按键通知，录完后通过蓝牙接收并处理。"):state.system?.schedule?.enabled?"目前仅在设定时间自动同步。":"已关闭自动接收，可手动同步。";
    $("networkHint").textContent=state.system?.schedule?.enabled?"蓝牙补取遗漏录音，同时检查 Apple 本地录音，自动去重。":"定时任务已关闭。";
    if(c.ble_max_mb)$("networkHint").textContent+=" 单份超过 "+c.ble_max_mb+" MB 的胶囊录音等待手动 Wi-Fi 快传。";
    if(a.transfer_ready)$("networkHint").textContent+=" 已接收的录音等待转写。";
    if(a.transfer_pending)$("networkHint").textContent+=" 有录音未传完，下次连接时补取。";
    $("phonePause").textContent=a.phone_until?"恢复 Mac 接收 · "+new Date(a.phone_until*1000).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"})+" 自动结束":"暂停 Mac 连接 10 分钟";
    if(a.phone_until)$("autoHint").textContent="已为 iPhone 暂停连接，在 Apple 查找设置中可提前恢复。";
    const conflict=!!a.pairing_conflict&&!state.device?.connected&&!a.phone_until;
    show("pairingConflict",conflict);
    if(conflict)$("autoHint").textContent="胶囊配对冲突，暂停接收新录音。请查看下方的 NotePin S 配对说明。";
    showSyncIssues(a);
    $("scheduleReport").textContent=a.scheduled?a.message:(a.report?"上次同步 · "+a.report:"");
    if(a.inventory_at)$("networkHint").textContent+=" 上次核对胶囊清单 "+a.inventory_at.slice(5,16).replace("T"," ")+"。";
    for(const el of document.querySelectorAll("[data-pref]")){
      const v=c[el.dataset.pref];
      if(v===undefined || (el.type==="time" && el===document.activeElement))continue;
      if(el.type==="checkbox")el.checked=v;else el.value=String(v);
    }
    for(const [id,hidden] of Object.entries({quietTimes:!c.night,intervalRow:quick,idleRow:quick})){
      $(id).classList.toggle("hidden",hidden);
    }
    const history=(a.readings||[]).slice(-24);
    $("batteryTrend").innerHTML=c.history&&history.length>1?
      '<span>近期电量</span>'+history.map(x=>'<i style="height:'+Math.max(2,Math.round(x.battery*0.28))+'px" title="'+esc(new Date(x.at*1000).toLocaleString("zh-CN")+" · "+x.battery+"%")+'"></i>').join(""):"";
  }
  function transferBytes(bytes) {
    return bytes > 0 ? fmtBytes(bytes) : "0 KB";
  }

  function renderTransfer(p = {}) {
    const a = state.auto || {}, wifi = p.active && p.mode === "wifi_manual";
    const pending = a.transfer_pending || 0;
    const deferred = wifi ? [] : a.wifi_pending || [];
    const waitingWifi = deferred.length > 0;
    const wifiBytes = deferred.reduce((sum,r)=>sum+r.size,0);
    const panel = $("transferPanel");
    const recent = p.finished_at && Date.now()/1000 - p.finished_at < 40;
    let rows = [...(p.files || [])];
    if (!p.active && waitingWifi) {
      const ids = new Set(deferred.map(r=>String(r.session_id)));
      rows = rows.filter(r=>!ids.has(String(r.session_id)) && (recent || a.transcribing || pending));
    }
    if (!p.active && pending) {
      const waiting = new Set((a.transfer_waiting || []).map(String));
      rows = rows.filter(x=>waiting.has(String(x.session_id)) || (recent && x.state === "verified"));
      for (const id of waiting) {
        if (!rows.some(x=>String(x.session_id) === id)) rows.push({session_id:id, state:"retry"});
      }
    }
    const busy = p.active || a.phase === "receiving";
    const visible = busy || waitingWifi || pending || a.transfer_ready || (rows.length && (recent || a.transcribing));
    panel.classList.toggle("hidden", !visible);
    const recording=a.phase==="recording"||state.device?.is_recording;
    const canSwitch = !recording && !a.phone_until && !wifi && !state.wifiStarting &&
      (!a.scheduled || p.active) && (!state.activeJobId || p.active);
    $("btnSysWifiSync").disabled = !canSwitch;
    $("switchWifi").disabled = !canSwitch;
    $("switchWifi").textContent = waitingWifi && !busy ? "Wi-Fi 批量快传" : "Wi-Fi 快传";
    show("switchWifi", !wifi && !a.transcribing && (busy || pending || waitingWifi));
    $("btnSidebarSync").disabled = $("btnSysBleSync").disabled = !!(recording || busy || a.phone_until || a.scheduled);
    $("btnSidebarSync").title=recording?"正在录音，停录后再接收":"同步胶囊录音";
    $("btnRunBatch").disabled = !!(busy || a.transcribing);
    if (!visible) return;
    const known = p.bytes_total > 0;
    const row = rows[p.file_index-1];
    const done = p.bytes_done;
    const percent = Math.min(100, Math.max(0, Number(p.percent) || 0));
    const speed = p.active && p.speed > 0 && p.stalled < 5 ? p.speed : 0;
    const eta = speed ? Math.ceil((p.bytes_total - done) / speed / 60) : 0;
    let title = wifi ? "Wi-Fi 快传" : busy ? "蓝牙接收" : pending ? "等待补传" : waitingWifi ? "待 Wi-Fi 快传" : "已接收";
    if (wifi && p.message?.includes("恢复原网络")) title = "正在恢复原网络";
    else if (a.transcribing && !busy && !pending && !waitingWifi) title = "本机转写中";
    else if (a.phone_until) title = "已暂停接收";
    else if (p.active && row?.state === "verifying") title = "正在本机校验";
    else if (p.active && row?.resume_from > 0 && row?.state === "receiving") title += " · 续传";
    else if (p.active && row?.retrying && row.state === "receiving") title = "蓝牙补传";
    $("transferTitle").textContent = title;
    const detail = [];
    if(a.transcribing && (busy||pending||waitingWifi))detail.push("同时在本机转写");
    if (known && p.active) {
      detail.push(transferBytes(done)+" / "+transferBytes(p.bytes_total));
      if (p.stalled >= 5) detail.push("已等候 "+p.stalled+" 秒");
      else if (speed) detail.push(transferBytes(speed)+"/秒");
      if (eta > 0 && !rows.some(x=>x.state==="retry")) detail.push("本轮约剩 "+eta+" 分钟");
      detail.push("校验通过 "+(p.verified||0)+"/"+rows.length);
    } else if (p.active) detail.push(p.message || "正在读取录音列表");
    else {
      if (a.transfer_ready) detail.push(a.transfer_ready+" 份已接收");
      if (pending) detail.push(pending+" 份待补传");
      if (!a.transcribing && pending) detail.push(a.message);
      if (!pending && !a.transfer_ready && !waitingWifi && rows.length) detail.push("校验通过 "+(p.verified||0)+"/"+rows.length);
    }
    if (waitingWifi) detail.push(deferred.length+" 份 · "+transferBytes(wifiBytes)+(busy||pending||a.transcribing?" 待快传":" 留在胶囊"));
    $("transferDetail").textContent = detail.filter(Boolean).join("  ·  ");
    $("transferPercent").textContent = known && p.active ? percent+"%" : "";
    show("transferTrack", known && p.active);
    $("transferFill").style.width = percent+"%";
    $("transferTrack").setAttribute("aria-valuenow", String(percent));
    const labels = {waiting:"等待接收", receiving:"接收中", retry:"待补传",
      verifying:"校验中", verified:"已校验", restart:"重新接收"};
    const list = rows.length ? rows : (a.transfer_waiting || []).map(session_id=>({session_id,state:"retry"}));
    for (const item of deferred) {
      if (!list.some(row=>String(row.session_id)===String(item.session_id))) list.push({...item,state:"wifi"});
    }
    $("transferExpand").disabled = !list.length;
    if (!list.length) panel.classList.remove("expanded");
    $("transferExpand").setAttribute("aria-expanded", String(panel.classList.contains("expanded")));
    $("transferRows").innerHTML = list.map(item=>{
      const verified = item.state === "verified";
      const stage = !p.active && !verified ? "retry" : item.state;
      const ratio = verified ? 100 : Math.min(99, Math.floor(100*(item.received||0)/(item.size||1)));
      const date = new Date(Number(item.session_id)*1000).toLocaleString("zh-CN",
        {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
      if(item.state==="wifi") return `<div class="transferRow"><time>${date}</time><span>${transferBytes(item.size)}</span><span>保留在胶囊</span><span>待快传</span></div>`;
      const amount = item.size ? transferBytes(item.received)+" / "+transferBytes(item.size) : "等待读取大小";
      return `<div class="transferRow"><time>${date}</time><span>${amount}</span>
        <div class="transferMeter"><i style="width:${ratio}%"></i></div>
        <span>${item.retrying && stage === "receiving" ? "补传 "+ratio+"%" : labels[stage]||"等待接收"}</span></div>`;
    }).join("");
  }

  async function confirmWifi() {
    const {ask_network} = await rpc("device.wifiCheck");
    const field = ask_network ? `<label class="returnNetwork">当前 Wi-Fi 名称
      <input class="input" id="returnSsid" required maxlength="32" autocomplete="off" placeholder="填写 Mac 已保存的网络名称">
      <small>macOS 隐藏了当前网络名称。切换前会检查是否已保存，无需密码。</small></label>` : "";
    const pending = state.auto.wifi_pending || [];
    const switching = !!state.device?.sync_progress?.active;
    const note = pending.length ? `有 ${pending.length} 份大录音，共 ${transferBytes(pending.reduce((n,x)=>n+x.size,0))}。将一并接收胶囊内尚未同步的录音。` : "";
    modal(switching?"切换到 Wi-Fi 快传？":"开始 Wi-Fi 批量快传？", `<p>${note}${switching?"将先保存蓝牙进度。若设备不支持续传，当前录音将重新接收。":""}连接胶囊热点时，Mac 会暂时断网。</p>
      ${field}<p>结束后会尝试恢复原网络。如未能恢复，请在 Mac 的 Wi-Fi 菜单重新连接。以后的自动同步仍使用蓝牙。</p>`,
      async () => {
        if (state.wifiStarting) return;
        state.wifiStarting = true;
        try {
          const res = await rpc("device.syncStart", {mode:"wifi_manual",return_ssid:$("returnSsid")?.value || ""});
          startJobMonitor(res.job_id,"正在准备 Wi-Fi 快传");
          await poll();
        } finally { state.wifiStarting = false; }
      }, switching?"保存进度并快传":"开始批量快传");
  }

  async function pollTransfer() {
    if (state.polling || state.transferPolling || document.hidden ||
        (!state.device?.sync_progress?.active && state.auto.phase !== "receiving" && !state.activeJobId)) return;
    state.transferPolling = true;
    try {
      const p = await rpc("device.transfer");
      state.device.sync_progress = p;
      renderTransfer(p);
    } catch {
      $("transferDetail").textContent = "正在重新读取传输状态";
    } finally { state.transferPolling = false; }
  }


  function renderDeviceSummary(){
    const d=state.device, a=state.auto;
    $("devDot").classList.toggle("online",!!d.connected);
    $("battery").textContent=d.connected && d.battery!=null?d.battery+"%":"";
    const schedule=state.system?.schedule;
    const waiting=schedule?.enabled?"每天 "+schedule.times.join(" / "):"手动同步";
    $("devMetaText").textContent=a.phone_until?"已为 iPhone 暂停":(a.enabled||a.scheduled)?a.message:d.connected?"已连接":waiting;
    renderPower();
    $("btnSidebarConnect").textContent=d.connected?"刷新":"连接";
    for(const id of ["btnSidebarConnect","btnSysConnect","btnSysBleSync","btnSysWifiSync","btnSysDisconnect"]){
      $(id).disabled=!!a.phone_until||a.scheduled||a.phase==="receiving";
    }
    $("autoSync").checked=$("autoSyncMore").checked=!!a.enabled;
    $("login").checked=!!a.login;
    $("activity").textContent=["recording","finishing","receiving","saving"].includes(a.phase)?a.message:
      a.transcribing?"本机转写中":a.local_pending?"等待本机处理":"";
    $("devMetaText").title=(a.updated_at?"更新于 "+a.updated_at.replace("T"," "):"");
    $("btnRunBatch").disabled=!!a.transcribing;
    $("btnSidebarSync").disabled=!!a.phone_until||a.scheduled||!!a.transcribing||a.phase==="receiving";
    renderDeviceSettings();showOrganization();renderTransfer(d.sync_progress);
  }
  function renderDeviceSettings(){
    const d=state.device,a=state.auto;
    const last=a.readings?.at(-1);
    const when=last?new Date(last.at*1000).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}):"";
    const find=d.connected?d.find_my_enabled:last?.find_my;
    const findButton=$("btnToggleFindMy");
    findButton.disabled=!d.connected||find==null||a.scheduled||!!a.phone_until;
    findButton.textContent=!d.connected?"连接后管理 Apple 查找":find?"关闭 Apple 查找":"开启 Apple 查找";
    const paired=d.serial_tail ? "尾号 "+d.serial_tail : "未配对";
    const since=sec=>new Date(sec*1000).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"});
    const lastFile=a.recent?.at(-1);
    const elapsed=lastFile?.transfer_seconds;
    $("systemDeviceDetail").innerHTML=kv([
      ["配对设备",paired],["蓝牙",d.connected ? (d.is_recording?"录音中":"已连接"):"未连接"],
      ["设备电量",d.connected && d.battery!=null?d.battery+"%":last?last.battery+"% · "+when:"暂无数据"],
      ...(d.connected && a.connected_since?[["本次连接",since(a.connected_since)+" 起 · 本次启动后连接 "+a.connections+" 次"]]:[]),
      ...(d.connected && a.recording_since?[["检测到录音",since(a.recording_since)+" · 监听停录通知"]]:[]),
      ...(lastFile?[["上次接收",transferBytes(lastFile.size)+(elapsed?" · 传输 "+Number(elapsed).toFixed(1)+" 秒 · 校验 "+Number(lastFile.verification_seconds||0).toFixed(2)+" 秒":"")],
        ["上次接收结果",({too_short:"过短，未导入",imported:"已导入本机",verified:"已校验，等待本机处理",user_deleted:"已删除"})[lastFile.result]||"请检查本机副本"]]:[]),
      ["固件版本",d.firmware_version || "暂无数据"],
      ["胶囊的查找开关",find==null?"连接后读取":(find?"已开启":"已关闭")+(d.connected?"":" · 上次读取")],
      ["Apple 账户绑定","请在「查找 → 物品」确认"],
      ["上次自动处理",a.last_run?.replace("T"," ")||"暂无记录"]
    ]);
  }
  function kv(rows){return rows.map(([a,b])=>`<div><span>${esc(a)}</span><strong>${esc(b)}</strong></div>`).join("");}
  const keyOf=x=>x.episode_filename||x.id;
  const sourceName=x=>({apple_voice_memos:"语音备忘录",openpin_notepin_s:"NotePin S"})[x.source]||"本地导入";
  const hasLinks=x=>!!x.insights?.length || !!x.note || Object.keys(x.links||{}).length>0;
  const stored=x=>x.user_deleted?"原音已删除":x.raw_audio_exists && x.item_type!=="unimported_source" ? "已留存" : x.item_type==="unimported_source"?"待导入":"原音缺失";
  const knowledgeText={available:"已有经验，尚未写入",none:"没有可提取的经验",review:"引文待核对",disabled:"未开启知识写入",
    written:"隐性知识已写入",failed:"知识写入失败",missing:"未找到知识页"};
  const needsReview=x=>x.speaker_review?.length||x.transcribe_status==="failed"||x.progress?.citations==="review"||
    x.progress?.error||["failed","missing"].includes(x.progress?.knowledge);
  function status(x){
    if(x.transcribe_status==="failed")return "转写失败";
    if(x.episode_filename&&x.episode_filename===state.organizer?.active)return "整理中";
    if(x.duplicate_of_episode)return "备用录音";
    if(x.speaker_review?.length)return "姓名待核对";
    if(x.progress?.citations==="review")return "引文待核对";
    if(x.progress?.knowledge==="failed"||x.progress?.knowledge==="missing")return "知识待写入";
    if(x.progress?.error)return "整理未完成";
    if(x.has_summary)return x.progress?.knowledge==="written"?"已写入知识库":"已有摘要";
    if(x.transcribe_status==="done")return x.turns_count?"已转写":"无文字";
    return x.transcribe_status==="skipped"?"已留存":x.transcribe_status==="in_progress"?"待恢复":"待转写";
  }
  const start=x=>Number(x.raw_offset_start_sec)||0;
  const duration=x=>Math.max(0,Math.min(x.raw_offset_end_sec||Infinity,x.raw_audio_duration_sec||Infinity)-start(x));
  function lengthOf(x){return Number.isFinite(duration(x))?duration(x):x.speech_seconds||0;}
  function localDate(offset=0){
    const d=new Date(); d.setDate(d.getDate()+offset);
    return [d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
  }
  function dateLabel(date){
    if(date===localDate()) return "今天";
    if(date===localDate(-1)) return "昨天";
    const d=new Date(date+"T12:00:00");
    if(isNaN(d)) return "其他日期";
    return d.toLocaleDateString("zh-CN",{year:date.slice(0,4)===localDate().slice(0,4)?undefined:"numeric",month:"long",day:"numeric",weekday:"short"});
  }
  function mark(text,query){
    if(!query) return esc(text);
    const re=new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g,"\\$&"),"ig");
    let last=0,result="";
    for(const match of String(text).matchAll(re)){
      result+=esc(text.slice(last,match.index))+"<mark>"+esc(match[0])+"</mark>";
      last=match.index+match[0].length;
    }
    return result+esc(text.slice(last));
  }
  function selected(){return state.recordings.find(x=>keyOf(x)===state.selected);}
  function resetFilter(){
    for(const id of ["overviewSearch","source","status","fromDate","toDate"]) $(id).value="";
    $("period").value="all"; show("filterOptions",false); $("moreFilter").setAttribute("aria-expanded","false");
    renderOverview();
  }
  function excerptOf(x,q,hits=state.matches){
    return hits?.[x.episode_filename]||x.search_text||"";
  }
  async function transcriptMatches(q){
    if(!q||!state.remoteSearch)return {};
    return rpc("recordings.search",{query:q});
  }
  function filtered(q,hits=state.matches){
    const source=$("source").value, filter=$("status").value, period=$("period").value;
    const custom=period==="custom";
    const from=custom?$("fromDate").value:period==="all"?"":localDate(1-Number(period));
    const to=custom?$("toDate").value:period==="all"?"":localDate();
    return state.recordings.filter(x=>{
      if((state.category && state.category!==x.category)||(source && x.source!==source))return false;
      if((from && x.date<from)||(to && x.date>to))return false;
      if(filter && !({attention:needsReview(x),pending:["pending","in_progress","failed"].includes(x.transcribe_status),done:x.transcribe_status==="done"&&x.turns_count,
        todo:x.turns_count&&!x.has_summary, linked:hasLinks(x),unlinked:!hasLinks(x),kept:stored(x)==="已留存"})[filter])return false;
      return !q||[x.title,x.summary,x.note,excerptOf(x,q,hits),...(x.speakers||[])].some(v=>v?.toLowerCase().includes(q));
    });
  }
  function renderOverview(force=false){
    const q=$("overviewSearch").value.trim().toLowerCase(), source=$("source").value, filter=$("status").value, period=$("period").value;
    const from=$("fromDate").value,to=$("toDate").value;
    show("resetFilter",!!(q||source||filter||period!=="all"));
    $("moreFilter").classList.toggle("chosen",!!(source||filter));
    $("periodLabel").textContent=periods[period]||(from===to?from:from.slice(2).replaceAll("-","/")+" 至 "+to.slice(2).replaceAll("-","/"));
    $("dateButton").title=periods[period]||from+" 至 "+to;
    $("searchLabel").textContent=q||"搜索主题、姓名或原话";
    const list=filtered(q);
    const old=state.selected, oldQuery=state.query;
    state.query=q;
    if(!list.some(x=>keyOf(x)===old))state.selected=list.length?keyOf(list[0]):"";
    const box=$("recordingList");
    if(!list.length){
      state.currentEpisode=null; state.ticket++;
      const msg=from&&to&&from>to?"开始日期晚于结束日期":state.recordings.length?"没有符合条件的会话":"还没有录音";
      box.innerHTML=`<div class="empty-state">${msg}${state.recordings.length?'<button class="btn" id="clearAll">查看全部会话</button>':''}</div>`;
      if($("clearAll"))$("clearAll").onclick=()=>{state.category="";resetFilter();switchTab("overview");};
      $("readerMain").innerHTML=`<div class="empty-state">${icon("wave")}${state.recordings.length?"试试其他日期或关键词":"同步胶囊或转写新录音后，在这里回听。"}</div>`;
      return;
    }
    let day="";
    const selectedIndex=list.findIndex(x=>keyOf(x)===state.selected);
    let cursor=Math.floor(Math.max(0,selectedIndex)/80)*80;
    let end=cursor;
    function more(){
      const batch=list.slice(end,end+80);
      end+=batch.length;
      box.querySelector("[data-more]")?.remove();
      box.insertAdjacentHTML("beforeend",batch.map(x=>{
      const text=q?excerptOf(x,q):"";
      const idx=text.toLowerCase().indexOf(q);
      const excerpt=q&&idx>=0 ? (idx>10?"…":"")+text.slice(Math.max(0,idx-10),idx+q.length+38) : "";
      const head=day!==x.date?`<div class="day">${esc(dateLabel(x.date))}</div>`:"";
      day=x.date;
      const canDelete=!!x.raw_audio_exists&&(x.episode_filename||x.item_type==="processed_audio_only"&&["skipped","failed"].includes(x.transcribe_status));
      return head+`<div class="recordRow"><button class="record ${keyOf(x)===state.selected?"selected":""}" data-record="${esc(keyOf(x))}">
        <div class="record-title">${mark(x.title,q)}</div>
        ${excerpt?`<div class="excerpt">${mark(excerpt,q)}</div>`:""}
        <div class="meta">${x.category?`<span class="tag ${typeClass(x.category)}">${esc(x.category)}</span>`:""}
          <span>${esc(x.wall_start.slice(11,16))}</span>${lengthOf(x)?`<span>${fmtSec(lengthOf(x))}</span>`:""}
          <span class="right">${hasLinks(x)?icon("link"):""}${status(x)}</span>
        </div></button>${canDelete?`<button class="recordDelete" data-erase="${esc(keyOf(x))}" aria-label="删除整份原音 · ${esc(x.title)}" title="删除整份原音">${icon("trash")}</button>`:""}</div>`;
      }).join(""));
      if(end<list.length){
        box.insertAdjacentHTML("beforeend",'<button class="btn text" data-more>显示更多会话</button>');
        box.querySelector("[data-more]").onclick=more;
      }
    }
    box.innerHTML="";
    if(cursor){
      const before=document.createElement("button");
      before.className="btn text";before.textContent="显示之前的会话";
      before.onclick=()=>{state.selected=keyOf(list[cursor-1]);renderOverview(true);};
      box.append(before);
    }
    more();
    box.onscroll=()=>{if(end<list.length && box.scrollTop+box.clientHeight+120>box.scrollHeight)more();};
    if(old!==state.selected||oldQuery!==q||force===true)openSession(state.selected,old!==state.selected||oldQuery!==q);
    if(old!==state.selected||oldQuery!==q)box.scrollTop=0;
  }
  async function openSession(key,reset=true){
    state.selected=key;
    const item=selected(), ticket=++state.ticket;
    if(!item)return;
    if(reset)state.detailTab="turns";
    document.querySelectorAll("[data-record]").forEach(b=>b.classList.toggle("selected",b.dataset.record===key));
    state.currentEpisode=null;
    $("readerMain").innerHTML='<div class="empty-state">正在读取会话…</div>';
    if(!item.episode_filename){
      $("readerMain").innerHTML=`<div class="hero"><h2>${esc(item.title)}</h2><p>${esc(item.wall_start)} · ${sourceName(item)} · ${stored(item)} · ${fmtBytes(item.raw_audio_bytes)}</p>
      ${item.transcribe_status==="failed"?`<div class="followup"><span>${({decode:"原音解码失败",archive:"归档失败",save:"保存转写结果失败"})[item.failure_stage]||"转写失败"} · 已尝试 ${Number(item.attempts)} 次</span>
        <p>${item.retry_at?"下次重试 "+esc(new Date(item.retry_at*1000).toLocaleString("zh-CN")):"可手动重试"}</p></div>`:""}
      <div class="flex wrap rawControls">${item.raw_audio_exists&&item.raw_audio_rel?`<button class="btn" data-play-ep="" data-raw="${esc(item.raw_audio_rel)}" data-play-title="${esc(item.title)}">回听原音</button>`:""}
      ${item.item_type==="processed_audio_only"&&["skipped","failed"].includes(item.transcribe_status)?
        `<button class="btn primary" data-retry-raw="${esc(key)}">重新转写</button>
        ${item.transcribe_status==="failed"?`<button class="btn" data-repair="${esc(key)}">换用修复文件</button>`:""}
        <button class="btn text danger" data-erase="${esc(key)}">删除整份原音</button>`:
        '<button class="btn primary" data-trigger-batch>转写新录音</button>'}</div></div>`;
      return;
    }
    try{
      const detail=await rpc("episodes.get",{episode_filename:key});
      if(ticket!==state.ticket)return;
      state.currentEpisode={...item,...detail};
      renderReaderMain();
    }catch(e){if(ticket===state.ticket)$("readerMain").innerHTML=`<div class="empty-state">${esc(e.message)}</div>`;}
  }


  function jumpTurn(index){
    $("modal").close();
    $("textTab").click();
    const row=$("readerTurnsList").children[index];
    if(row){row.scrollIntoView({block:"center"});row.classList.add("cited");}
  }
  function locateQuote(x,quote){
    const matches=x.turns.map((t,i)=>({t,i})).filter(({t})=>quote&&t.text.includes(quote));
    if(matches.length===1)return jumpTurn(matches[0].i);
    if(!matches.length){
      $("modal").close();$("textTab").click();
      toast("逐字稿中未找到这句原话，请核对正文。");return;
    }
    modal("请选择原话所在的位置",matches.map(({t,i})=>`<button type="button" class="linked" data-jump-turn="${i}" data-episode="${esc(x.episode_filename)}"><span>${esc(t.wall_time)} · 第 ${i+1} 段 · ${esc(t.speaker)}<br>${mark(x.turns.slice(Math.max(i-1,0),i+2).map(v=>v.text).join(" "),quote)}</span></button>`).join(""));
  }
  function renderReaderMain(){
    const x=state.currentEpisode;
    if(!x)return;
    const date=x.wall_start.slice(0,16).replaceAll("-","/"),size=fmtBytes(x.raw_audio_bytes);
    const header=`<div class="hero">
        <div class="flex between">
          <div class="flex wrap"><label class="tag ${typeClass(x.category)}"><select id="category" aria-label="会话分类">${options(categories,x.category)}</select></label>
            <small>${esc(date)} · ${sourceName(x)}</small></div>
          <button id="sessionMore" aria-label="更多会话操作" title="更多" class="btn plain">${icon("more")}</button>
        </div>
        <div class="title-row"><h2>${mark(x.title,state.query)}</h2><button class="btn plain" id="editSession" aria-label="编辑主题与摘要" title="编辑主题与摘要">${icon("edit")}</button></div>
        <div class="meta"><span>${icon("check")}${status(x)}</span><span>${stored(x)}</span>${x.raw_audio_bytes?`<span title="原始文件大小">${size}</span>`:""}
        ${x.obsidian_status==="conflict_pending_merge"?'<span>笔记待合并</span>':""}</div>
        ${x.raw_audio_exists?`<div class="player">
          <button id="play" aria-label="播放" title="播放或暂停">${icon("play")}</button>
          <div class="track"><div id="bars"></div><input id="seek" type="range" min="0" step="0.1" max="${lengthOf(x)}" value="0" aria-label="定位原音"></div>
          <div class="times"><span id="elapsed">00:00</span> / ${fmtSec(lengthOf(x))}</div></div>`:""}
        </div>`;
    const isLinked=state.detailTab==="links";
    $("readerMain").innerHTML=header+`<div class="tabs"><button id="textTab" class="${isLinked?"":"current"}">逐字稿</button>
          <button id="linkTab" class="${isLinked?"current":""}">关联知识${hasLinks(x)?'<i class="has-link"></i>':""}</button>
          <button id="writeNote" class="btn text">${icon("note")}记心得</button></div>
          <div id="content" class="scroll"></div>`;
    $("category").onchange=safe(async e=>{
      try{await saveSession(x,{category:e.target.value});}catch(err){e.target.value=x.category;throw err;}
    });
    $("editSession").onclick=()=>editSession(x);
    $("writeNote").onclick=()=>editNote(x);
    $("sessionMore").onclick=()=>sessionMore(x);
    $("textTab").onclick=()=>detailContent("turns");
    $("linkTab").onclick=()=>detailContent("links");
    if(x.raw_audio_exists){
      $("play").onclick=safe(()=>isCurrentAudio()?postNative({kind:"audio",action:"togglePause"}):playAt(x,start(x)));
      $("seek").oninput=e=>progress(Number(e.target.value));
      $("seek").onchange=safe(e=>playAt(x,Number(e.target.value)+start(x)));
      const bars=$("bars");
      setTimeout(safe(async()=>{
        if(!bars.isConnected)return;
        const result=await rpc("audio.waveform",{episode_filename:x.episode_filename});
        if(!bars.isConnected||!result.bars?.length)return;
        bars.classList.add("ready");
        bars.innerHTML=result.bars.map(h=>`<i style="height:${Math.max(6,h)}%"></i>`).join("");
        updateAudio(state.audioState);
      }),160);
    }
    detailContent(state.detailTab);
    updateAudio(state.audioState);
  }
  function detailContent(tab){
    const x=state.currentEpisode,q=state.query,box=$("content");
    state.detailTab=tab;
    $("textTab").classList.toggle("current",tab==="turns");
    $("linkTab").classList.toggle("current",tab==="links");
    box.scrollTop=0;
    if(tab==="links"){
      box.innerHTML=`${progressPanel(x,true)}${(x.insights||[]).map((k,i)=>`<div class="summary"><h3>${esc(k.situation)}</h3><p>${esc(k.lesson)} ${esc(k.boundary)}</p><button class="btn text" data-original="${i}">查看原话 · ${esc(k.time)}</button><small>${esc(k.quote)}</small></div>`).join("")}<div class="rowHeading"><h3>个人心得</h3><button id="editNote" class="btn text">${x.note?"编辑":"添加"}</button></div>
        <div class="prose">${x.note?mark(x.note,q):"还没有记录心得。"}</div>
        <div class="rowHeading"><h3>知识库</h3><button class="btn text" id="associate">${icon("link")}管理关联</button></div>
        ${state.docs.filter(d=>x.links[d.key]).map(d=>`<button class="linked" data-doc="${esc(d.key)}"><span>${esc(d.title)}</span><small>${esc(d.kind)} · ${esc(x.links[d.key])}</small>${icon("arrow")}</button>`).join("")||'<p>可以关联已有的隐性知识、会议纪要或专题。</p>'}`;
      $("editNote").onclick=()=>editNote(x);
      $("associate").onclick=()=>associate(x);
      return;
    }
    const summary=x.summary||x.excerpt||"";
    box.innerHTML=`${progressPanel(x,false)}<div class="summary">
      <div class="flex between"><h3>${icon("note")}${x.summary?"会话摘要":x.excerpt?"原文摘录":"会话摘要"}</h3>
      <button class="btn text" id="editSummary">${summary?"编辑":"添加"}</button></div>
      <div class="prose">${mark(summary,q)||"还没有摘要"}</div></div>
      <div id="readerTurnsList">${x.turns.map((t,i)=>{
        const self=t.speaker===state.speakers.self_display_name||t.speaker.includes("（我）")||t.speaker==="我";
        const name=self?"我":t.speaker.replace("未标记说话人","说话人 ");
        const avatar=self?"我":t.is_anonymous?name.match(/\d+$/)?.[0]||"?" :name.slice(0,1);
        const clip=x.playback_ranges?.[i];
        return `<div class="turn-row ${self?"self":""}" data-turn-offset="${clip?.[0]??t.offset_sec}">
          <span class="avatar">${esc(avatar)}</span>
          <div><div class="turn-meta">
            <strong>${mark(name,q)}</strong>
            <button class="timestamp" title="从这里连续播放" data-continuous="${i}" ${x.raw_audio_exists?"":"disabled"}>${esc(t.wall_time)}</button>
            ${clip&&x.raw_audio_exists?`<button class="clipPlay" data-turn="${i}" title="只听这段，结束后自动停止">${icon("play")}听这段</button>`:""}
            <button class="hover" data-fix="${i}">${t.is_anonymous?"标注姓名":"纠正"}</button>
            <button class="hover right" title="摘录到个人心得" aria-label="摘录到个人心得" data-quote="${i}">${icon("note")}</button>
          </div><div class="turn-body">${mark(t.text,q)}</div></div>
        </div>`;
      }).join("")||'<div class="empty-state">没有识别出文字，可以直接回听原音。</div>'}</div>`;
    $("editSummary").onclick=()=>editSession(x);
    updateAudio(state.audioState);
    if(q){
      const hit=box.querySelector(".turn-body mark");
      if(hit)box.scrollTop=Math.max(0,hit.getBoundingClientRect().top-box.getBoundingClientRect().top-72);
    }
  }
  async function saveSession(x,changes){
    if(!Object.keys(changes).length)return;
    await rpc("sessions.save",{episode_filename:x.episode_filename,version:x.version,...changes});
    await reloadLibrary();
    toast("已保存","success");
  }
  function editSession(x){
    modal("编辑会话",`<label>主题<input required maxlength="100" id="newTitle" value="${esc(x.title)}"></label>
      <label>摘要<textarea id="newSummary" maxlength="2400" rows="6">${esc(x.summary)}</textarea></label>`,()=>{
      const patch={};
      if($("newTitle").value.trim()!==x.title)patch.title=$("newTitle").value.trim();
      if($("newSummary").value.trim()!==x.summary)patch.summary=$("newSummary").value.trim();
      return saveSession(x,patch);
    });
  }
  function editNote(x,quote=""){
    modal("个人心得",`<p>${esc(x.title)} · 保存在这台 Mac 上</p><textarea id="note" rows="8" maxlength="16000" placeholder="写下判断、适用条件或下次想试的做法">${esc([x.note,quote].filter(Boolean).join("\n\n"))}</textarea>`,
      async()=>{state.detailTab="links";await saveSession(x,{note:$("note").value});});
  }
  function associate(x){
    modal("关联知识",`<p>引用这条录音的资料会自动显示。其他资料可以手动选择。</p>
      <div class="checks">${state.docs.map(d=>{
        const active=x.links[d.key], automatic=active&&active!=="手动关联";
        return `<label><input type="checkbox" value="${esc(d.key)}" ${active?"checked":""} ${automatic?"disabled":""}><span>${esc(d.title)}<small>${esc(active||d.kind)}</small></span></label>`;
      }).join("")||"还未读取到个人知识库"}</div>`,state.docs.length?()=>{
        const links=Array.from(document.querySelectorAll(".checks input:checked:not(:disabled)"),e=>e.value);
        return saveSession(x,{links:[...links,...x.manual_links.filter(k=>x.links[k]!=="手动关联")]});
      }:null);
  }
  async function eraseRecording(key){
    const item=state.recordings.find(x=>keyOf(x)===key);
    if(!item)throw new Error("会话已变化，请刷新列表");
    const info=await rpc("recordings.deletePreview",{key});
    const names=info.sessions.length?info.sessions:[item];
    const rows=names.map(x=>`<li>${esc(x.title)}<small>${esc(x.date||x.wall_start)}</small></li>`).join("");
    modal("删除整份原音？",`<div class="erasePanel">
      <p class="eraseMeta">${esc(sourceName(item))} · ${esc(info.start)} · ${fmtBytes(info.bytes)}</p>
      <p>${esc(info.scope)}</p>
      ${info.sessions.length>1?`<strong>以下 ${info.sessions.length} 条会话共用这份原音</strong>`:""}
      <ul>${rows}</ul>
      ${info.sessions.length?`<label class="eraseText"><input type="checkbox" id="eraseText" checked>同时删除关联会话、逐字稿、摘要和会话内心得</label>`:""}
      <p>${esc(info.kept)}</p>
      <p class="eraseWarning">删除后无法在应用内撤销。</p>
      </div>`,async()=>{
        if(state.audioState.playing||state.audioState.paused){
          if(info.sessions.some(x=>x.key===state.audioState.episode_filename)||!state.audioState.episode_filename)
            await postNative({kind:"audio",action:"stop"});
        }
        const keep_text=$("eraseText")?.checked===false;
        const result=await rpc("recordings.delete",{key,token:info.token,confirmed:true,keep_text});
        state.ticket++;
        await reloadAll(false);
        toast(result.message,result.warning?"error":"");
      },"确认删除整份原音");
    const submit=$("modalForm").querySelector('[type="submit"]');
    submit.classList.add("eraseConfirm");
    if($("eraseText"))$("eraseText").onchange=()=>{submit.textContent=$("eraseText").checked?"确认删除原音和会话":"只删除整份原音";};
    if($("eraseText"))$("eraseText").onchange();
    $("modalForm").querySelector(".end [data-dismiss]").focus();
  }
  const fileType=k=>({transcripts:"逐字稿",meetings:"纪要",ramblings:"每日笔记"})[k.split("/")[0]]||"资料";
  function progressPanel(x,full){
    const current=x.progress||{}, knowledge=current.knowledge;
    let html="";
    if(x.duplicate_of_episode)return `<div class="followup neutral">本场已列为双设备备份<button class="btn text" data-separate>取消关联</button></div>`;
    if(x.speaker_review?.length)html+='<div class="followup">发言姓名已纠正，相关资料待核对<button class="btn text" data-review-name>查看修改建议</button></div>';
    if(current.citations==="review")html+=`<div class="followup">有引文未在原话中找到，已排除
      <button class="btn text" data-review-quote>核对引文</button></div>`;
    if(["missing","failed","disabled","available"].includes(knowledge)){
      html+=`<div class="followup">${knowledgeText[knowledge]}
        ${state.organizer.knowledge?'<button class="btn text" data-republish>只补写知识页</button>':'<small>可在「更多」中开启</small>'}</div>`;
    }else if(full&&knowledgeText[knowledge]){
      html+=`<div class="followup neutral">${knowledgeText[knowledge]}
        ${knowledge==="written"?`<button class="btn text" data-doc="${esc(current.page)}">打开知识页</button>`:""}</div>`;
    }
    if(!x.has_summary&&x.turns_count&&!state.organizer.active&&x.tier!=="tier_4_ambient_delete")
      html+=`<div class="followup neutral">${current.error?"上次整理未完成":"可以单独整理这场会话"}<button class="btn text" data-once>仅整理本场</button></div>`;
    return html;
  }
  function organizeOnce(x,local){
    modal(local?"补写隐性知识":"仅整理本场会话",
      local?"<p>复用已核对的经验和摘要，不调用模型。现有知识页不会被覆盖。</p>":
      `<p>将「${esc(x.title)}」的逐字稿文字交给 Antigravity。仅授权本场，保留手动编辑的内容。原音与声纹留在本机。</p>`,
      async()=>{
        await rpc("organizer.once",{episode_filename:x.episode_filename,signature:x.signature,confirmed:true,publish_only:local});
        toast(local?"已安排补写":"已安排本场整理");
        await reloadLibrary();
      },local?"确认补写":"授权本场并整理");
  }
  function reviewName(x){
    const r=x.speaker_review[0];
    modal("核对发言人和相关资料",`<p>${esc(r.time)}　${esc(r.old)} → ${esc(r.new)}</p>
      ${r.after?`<div class="reviewDiff"><small>原摘要</small><p>${esc(r.before)}</p><small>建议修改为</small><p>${esc(r.after)}</p></div>`:""}
      ${r.pages.length?"<p>确认后，会在关联知识页末尾追加这条姓名更正，保留原文和批注。</p>":""}
      ${!r.after&&!r.pages.length?"<p>已更新引用发言的姓名，原话不变。请核对关联经验。</p>":
      '<div class="checks"><label><input type="checkbox" id="applyChange">采用以上建议</label></div>'}`,async()=>{
      await rpc("sessions.reviewName",{episode_filename:x.episode_filename,version:x.version,action:$("applyChange")?.checked?"apply":"keep"});
      await reloadLibrary();
    },"完成核对");
  }
  async function previewNotes(){
    const data=await rpc("recordings.list");
    const unique=new Map();
    for(const x of data.items)for(const [key,v] of Object.entries(x.exports||{}))
      if(!unique.has(key))unique.set(key,{key,v,date:x.date,title:fileType(key)==="每日笔记"?x.date:x.title});
    const missing=[...unique.values()].filter(x=>["not_synced","outdated"].includes(x.v));
    const differences=data.summary?.archive_differences||[];
    const preserved=[...unique.values()].filter(x=>["handwritten_preserved","conflict_pending_merge"].includes(x.v)).length;
    modal("核对历史资料",`<p>可补充 ${missing.length} 份资料，保留 ${preserved} 份有批注或待合并的文件。只同步勾选项。现有文件有更新时会单独标明。</p>
      <div class="auditRows">${missing.map(x=>`<label><input type="checkbox" value="${esc(x.key)}"><span>${esc(x.title)}<small>${esc(x.date)} · ${fileType(x.key)}${x.v==="outdated"?" · 有新版":""}</small></span></label>`).join("")}</div>
      ${differences.map(row=>`<p>${esc(row.date)} 的会话数量与历史记录不同，记录为 ${row.expected} 场，现有 ${row.actual} 场。保留原始记录。</p>`).join("")}
      <details><summary>查看各类资料的状态</summary><div class="auditRows">${[...unique.values()].map(x=>`<p>${esc(x.title)} · ${fileType(x.key)} · ${({disabled:"已关闭",not_synced:"待补充",outdated:"有新版",synced:"已同步",conflict_pending_merge:"待合并",handwritten_preserved:"已保留批注"})[x.v]}</p>`).join("")}</div></details>`,missing.length?async()=>{
        const keys=Array.from($("modalForm").querySelectorAll("input:checked"),el=>el.value);
        if(!keys.length)throw Error("请先勾选要补充的资料");
        const result=await rpc("obsidian.supplement",{keys});
        await reloadLibrary();
        if(result.remaining.length)throw Error("仍有资料未能补充，请重新核对本机文件和笔记目录");
        toast("已补充所选资料");
      }:null,"补充所选资料");
  }
  async function changeOrganizer(key,value){
    const change={[key]:value},config={...state.organizer,...change};
    const set=async patch=>{
      state.organizer=await rpc("organizer.set",patch);
      showOrganization();
      toast("已更新自动整理设置");
    };
    if(!value||!config.enabled||!["enabled","pin","apple"].includes(key))return set(change);
    const list=await rpc("organizer.preview");
    const groups=Object.entries(list.sources).filter(([k,names])=>names.length&&config[k]!==false&&(key==="enabled"||key===k));
    if(!groups.length)return set(change);
    modal("恢复自动整理",`<p>默认只提交今后新增的会话。勾选来源后，该来源暂停期间的逐字稿也会交给 Antigravity。</p>
      <div class="checks">${groups.map(([k,names])=>`<label><input type="checkbox" value="${k}">补处理 ${k==="pin"?"NotePin":"Apple"} 的 ${names.length} 场会话</label>
      <details><summary>查看会话</summary>${names.map(name=>`<p>${esc(state.recordings.find(x=>x.episode_filename===name)?.title||name)}</p>`).join("")}</details>`).join("")}</div>`,
      ()=>set({...change,preview:list.version,include:Array.from($("modalForm").querySelectorAll("input:checked"),el=>el.value)}),"按所选范围开启");
  }
  async function retryRecording(key,replacement){
    if(state.activeJobId)throw Error("已有任务正在处理");
    const res=await rpc("batch.start",{retry:key,...(replacement?{replacement}:{})});
    startJobMonitor(res.job_id,"正在重新转写本机原音…");
  }
  function sessionMore(x){
    const sync={disabled:"同步已关闭",synced:"已同步",not_synced:"待同步",outdated:"有新版",handwritten_preserved:"已保留批注",conflict_pending_merge:"待合并",local_only:"仅本机",duplicate_backup:"备用录音"};
    modal("会话文件",`<div class="kv">${kv([["原音",stored(x)],["原始文件",fmtBytes(x.raw_audio_bytes)],["Obsidian",sync[x.obsidian_status]||"暂无记录"],...Object.entries(x.exports||{}).map(([k,v])=>[fileType(k),sync[v]||v])])}</div>
      <div class="flex"><button class="btn" type="button" data-reveal-rel="episodes/${esc(x.episode_filename)}">${icon("file")}定位逐字稿</button>
      ${x.raw_audio_exists?`<button class="btn" type="button" data-reveal-rel="${esc(x.raw_audio_rel)}">定位原音</button>`:""}</div>
      ${x.turns_count&&!x.duplicate_of_episode&&x.tier!=="tier_4_ambient_delete"?`<button type="button" class="btn text" data-once>${x.has_summary?"用 Antigravity 重新整理本场":"仅整理本场"}</button>`:""}
      ${x.raw_audio_exists?`<button type="button" class="btn danger eraseMore" data-erase="${esc(x.episode_filename)}">${icon("trash")}删除整份原音</button>`:""}`);
  }
  const isCurrentAudio=()=>state.currentEpisode&&state.currentEpisode.episode_filename===state.audioState.episode_filename&&(state.audioState.playing||state.audioState.paused);
  function clipActive(x,i){
    return state.turnClip?.episode===x.episode_filename && state.turnClip.index===i;
  }
  async function playTurn(x,i){
    if(isCurrentAudio() && clipActive(x,i))return postNative({kind:"audio",action:"togglePause"});
    const clip=x.playback_ranges?.[i];
    if(!clip || !(clip[1]-clip[0]>0.1))return;
    state.turnClip={episode:x.episode_filename,index:i};
    $("abEpisodeTitle").textContent=x.title+" · "+x.turns[i].wall_time;
    try{
      await postNative({kind:"audio",action:"play",episodeFilename:x.episode_filename,
        offsetSec:clip[0],durationSec:clip[1]-clip[0]});
    }catch(error){state.turnClip=null;throw error;}
  }
  async function playAt(x,offset){
    state.turnClip=null;
    $("abEpisodeTitle").textContent=x.title;
    const end=start(x)+lengthOf(x);
    offset=Math.min(Math.max(start(x),offset),Math.max(start(x),end-0.2));
    await postNative({kind:"audio",action:"play",episodeFilename:x.episode_filename,offsetSec:offset,durationSec:end-offset});
  }
  function progress(sec){
    if(!$("seek"))return;
    $("elapsed").textContent=fmtSec(sec);
    $("seek").value=sec;
    const ratio=sec/Math.max(1,Number($("seek").max));
    $("bars").style.setProperty("--progress",ratio*100+"%");
    const bars=$("bars").children;
    for(let i=0;i<bars.length;i++)bars[i].classList.toggle("played",i<bars.length*ratio);
  }
  function updateAudio(st){
    const current=isCurrentAudio();
    const playing=st.playing||st.paused;
    const inline=current&&state.activeTab==="overview";
    show("audioPlayerBar",playing&&!inline);
    $("btnAudioToggle").textContent=st.paused?"继续":"暂停";
    $("abTimeText").textContent=fmtSec(st.offset_sec);
    if($("play")){
      $("play").innerHTML=icon(current && st.playing?"pause":"play");
      $("play").setAttribute("aria-label",current&&st.playing?"暂停":"播放");
      if(document.activeElement!==$("seek")||!$("seek").matches(":active"))progress(current?Math.max(0,st.offset_sec-start(state.currentEpisode)):0);
    }
    const clip=inline && state.turnClip?.episode===state.currentEpisode.episode_filename ? state.turnClip.index : null;
    const prev=document.querySelector(".clipPlay.active");
    const button=clip==null?null:document.querySelector(`[data-turn="${clip}"]`);
    if(prev && prev!==button){
      prev.classList.remove("active");
      prev.innerHTML=icon("play")+"听这段";
      delete prev.dataset.label;
    }
    if(button){
      const label=st.paused?"继续":"暂停";
      if(button.dataset.label!==label){
        button.dataset.label=label;
        button.classList.add("active");
        button.innerHTML=icon(st.paused?"play":"pause")+label;
      }
    }
    if(inline)highlightPlayingTurn(st.offset_sec,clip);
    else document.querySelector(".turn-row.playing")?.classList.remove("playing");
  }
  window.__onNativeAudioState=st=>{
    state.audioState=st;
    if(st.ended||st.error||(!st.playing&&!st.paused))state.turnClip=null;
    if(st.error)toast(st.error,"error");
    updateAudio(st);
  };
  function highlightPlayingTurn(sec,clip){
    const rows=$("readerTurnsList")?.children;
    if(!rows?.length)return;
    let lo=0,hi=rows.length;
    while(lo<hi){
      const m=(lo+hi)>>1;
      if(Number(rows[m].dataset.turnOffset)<=sec+0.2)lo=m+1;
      else hi=m;
    }
    const active=rows[clip??(lo-1)],prev=document.querySelector(".turn-row.playing");
    if(prev===active)return;
    prev?.classList.remove("playing");
    active?.classList.add("playing");
    if(active && Date.now()>(state.manualScroll||0)){
      const box=$("content"),r=active.getBoundingClientRect(),b=box.getBoundingClientRect();
      if(r.top<b.top||r.top>b.bottom-60)box.scrollTo({top:box.scrollTop+r.top-b.top-12,behavior:"smooth"});
    }
  }


  function readable(text){
    return text.replace(/^---\n[\s\S]*?\n---\n/,"").replace(/\[([^\n]*?)\]\([^)]+\)/g,"$1")
      .replace(/\[\[([^\]]+)\]\]/g,"$1").replace(/\*\*|`/g,"").replace(/^[-|: ]+$/gm,"").trim();
  }
  function renderDocs(){
    const q=$("queryDocs").value.trim().toLowerCase(),kind=$("docKind").value;
    const notes=state.recordings.filter(x=>x.note).map(x=>({title:x.title,key:"note/"+keyOf(x),kind:"个人心得",body:x.note}));
    const docs=[...notes,...state.docs].filter(d=>(!kind||kind===d.kind)&&(!q||(d.title+d.body).toLowerCase().includes(q)));
    const doc=docs.find(d=>d.key===state.doc)||docs[0];
    state.doc=doc?.key||"";
    $("docList").innerHTML=docs.map(d=>`<button class="record ${d===doc?"selected":""}" data-doc="${esc(d.key)}"><div class="record-title">${mark(d.title,q)}</div><small>${d.kind}</small></button>`).join("")||'<p class="empty-state">没有找到资料</p>';
    if(!doc){$("docDetail").innerHTML='<div class="empty-state">在会话中记录的心得也会显示在这里。</div>';return;}
    const related=state.recordings.filter(x=>x.links?.[doc.key]||"note/"+keyOf(x)===doc.key);
    const lines=readable(doc.body).split("\n").filter(s=>s.trim()&&!s.startsWith("# "));
    $("docDetail").innerHTML=`<div class="document"><small>${doc.kind}</small><h2>${esc(doc.title)}</h2>
      ${related.length?`<div class="related"><h3>相关会话</h3>${related.map(x=>`<button data-jump="${esc(keyOf(x))}">${icon("wave")}${esc(x.title)}<small>${esc(x.wall_start.slice(5,16))}</small></button>`).join("")}</div>`:""}
      ${lines.map(line=>{
        const tag=line.startsWith("#")?"h3":"p";
        return `<${tag}>${mark(line.replace(/^#+\s*|^>\s*/,"").replace(/^\s*-\s+/,"• "),q)}</${tag}>`;
      }).join("")}</div>`;
    $("docDetail").scrollTop=0;
  }
  function renderHotwords(){
    const h=state.hotwords,group=state.group;
    if(!h.groups)return;
    $("glossaryBar").innerHTML=["",...h.groups].map((g,i)=>`<button class="btn ${group===g?"chosen":"plain"}" data-group="${i}">${esc(g||"全部")}</button>`).join("")+
      `<button class="btn text" id="newGroup">${icon("plus")}新建分组</button>${group?'<button class="btn plain" id="editGroup">管理分组</button>':""}`;
    $("termGroup").innerHTML=options(h.groups,group);
    $("people").innerHTML=h.people.map((name,i)=>group&&h.person_groups[name]!==group?"":`<div class="person"><span class="avatar">${esc(name[0])}</span>${esc(name)}
       <select aria-label="${esc(name)}的分组" data-person="${i}">${options(h.groups,h.person_groups[name])}</select></div>`).join("")||"<p>此分组还没有已登记的姓名。</p>";
    $("terms").innerHTML=h.groups.filter(g=>!group||g===group).map(g=>`<h3>${esc(g)}</h3><div class="chips">${h.terms.map((t,i)=>h.term_groups[t]!==g?"":`<button data-term="${i}">${esc(t)}</button>`).join("")||"<small>暂无术语</small>"}</div>`).join("");
    $("rules").innerHTML=Object.entries(h.replacements).map(([k,v])=>`<button data-rule="${esc(k)}">${esc(k)} → ${esc(v)} ${icon("close")}</button>`).join("");
    $("newGroup").onclick=()=>groupForm("");
    if($("editGroup"))$("editGroup").onclick=()=>groupForm(group);
  }
  async function words(change,newGroup=state.group){
    if(state.savingWords)throw new Error("正在保存词典");
    const copy=structuredClone(state.hotwords);
    change(copy);
    state.savingWords=true;
    const {terms,people,replacements,groups,person_groups,term_groups,work_group,version_hash}=copy;
    try{
      state.hotwords=await rpc("hotwords.save",{terms,people,replacements,expected_version_hash:version_hash,
        grouping:{groups,person_groups,term_groups,work_group}});
      state.group=newGroup;
    }finally{state.savingWords=false;renderHotwords();}
  }
  function groupForm(old){
    const remaining=state.hotwords.groups.filter(g=>g!==old);
    modal(old?"管理分组":"新建分组",`<label>分组名称<input id="groupName" maxlength="32" required value="${esc(old)}"></label>
      ${old&&remaining.length?`<details><summary>删除分组</summary><label>将姓名与术语移至<select id="moveGroup">${options(remaining)}</select></label>
      <button class="btn danger" type="button" id="removeGroup">移动后删除此分组</button></details>`:""}`,()=>apply(false));
    function apply(remove){
      const next=remove?$("moveGroup").value:$("groupName").value.trim();
      return words(h=>{
        if(old){
          h.groups=remove?remaining:h.groups.map(g=>g===old?next:g);
          for(const labels of [h.person_groups,h.term_groups])for(const k in labels)if(labels[k]===old)labels[k]=next;
          if(h.work_group===old)h.work_group=remove?"":next;
        }else h.groups.push(next);
      },next);
    }
    if($("removeGroup"))$("removeGroup").onclick=async()=>{try{await apply(true);$("modal").close();}catch(e){$("modalError").textContent=e.message;}};
  }
  function termForm(term){
    modal("编辑术语",`<label>术语<input id="termName" maxlength="96" value="${esc(term)}" required></label>
      <label>分组<select id="termDest">${options(state.hotwords.groups,state.hotwords.term_groups[term])}</select></label>
      <button type="button" id="delTerm" class="btn danger">移除术语</button>`,()=>words(h=>{
        const val=$("termName").value.trim();
        if(!val||(val!==term&&h.terms.includes(val)))throw new Error("请填写未重复的术语");
        h.terms[h.terms.indexOf(term)]=val;
        delete h.term_groups[term];h.term_groups[val]=$("termDest").value;
      }));
    $("delTerm").onclick=safe(async()=>{await words(h=>{h.terms=h.terms.filter(t=>t!==term);delete h.term_groups[term];});$("modal").close();});
  }
  const periods={all:"全部时间","1":"今天","7":"近 7 天","30":"近 30 天"};
  const asDay=d=>[d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
  function chooseDates(){
    const picker=$("calendarPicker"), today=localDate();
    const shown=$("period").value==="custom";
    let startDay=shown?$("fromDate").value:"",endDay=shown?$("toDate").value:"";
    const base=new Date((startDay||today)+"T12:00:00");
    let view=new Date(base.getFullYear(),base.getMonth(),1,12);
    const existing=new Set(state.recordings.map(x=>x.date));
    function month(delta){
      const y=view.getFullYear(),m=view.getMonth()+delta,first=new Date(y,m,1,12);
      const cells=Array.from({length:42},(_,i)=>{
        const date=new Date(y,m,i-first.getDay()+1,12),key=asDay(date);
        if(date.getMonth()!==first.getMonth())return `<span class="dim">${date.getDate()}</span>`;
        return `<button data-date="${key}" aria-label="${key}" class="${key===today?"today":""} ${existing.has(key)?"recorded":""}"
           ${key>today?"disabled":""}>${date.getDate()}</button>`;
      }).join("");
      return `<section><h3>${first.getFullYear()} 年 ${first.getMonth()+1} 月</h3><div class="week">${[..."日一二三四五六"].map(x=>`<span>${x}</span>`).join("")}</div><div class="days">${cells}</div></section>`;
    }
    function shade(preview){
      let a=startDay,b=endDay||preview||"";
      if(b&&b<a)[a,b]=[b,a];
      for(const el of picker.querySelectorAll("[data-date]")){
        const k=el.dataset.date;
        el.classList.toggle("selected",k===a||k===b);
        el.classList.toggle("inside",!!b&&k>a&&k<b);
        el.setAttribute("aria-pressed",String(k===a||k===b));
      }
    }
    function draw(){
      picker.innerHTML=`<div class="quick flex">${["all","1","7","30"].map(k=>`<button class="btn btn-xs ${$("period").value===k?"chosen":""}" data-period="${k}">${periods[k]}</button>`).join("")}
        <small class="right">${startDay?startDay+" 至 "+(endDay||"结束日期"):"开始日期　至　结束日期"}</small></div>
        <div class="months"><div class="arrows"><button aria-label="上一年" data-move="-12">«</button><button aria-label="上个月" data-move="-1">‹</button></div>
        ${month(0)}${month(1)}
        <div class="arrows next"><button aria-label="下个月" data-move="1">›</button><button aria-label="下一年" data-move="12">»</button></div></div>
        <div class="flex between calFoot"><small>● 有录音的日期</small><small>${startDay&&!endDay?"再次点击同一天可只看当天":"依次选择开始与结束日期"}</small></div>`;
      shade();
    }
    function apply(value){
      $("period").value=value;
      $("fromDate").value=value==="custom"?startDay:"";
      $("toDate").value=value==="custom"?endDay:"";
      picker.close();renderOverview();
    }
    picker.onclick=e=>{
      if(e.target===picker){const r=picker.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)picker.close();return;}
      const b=e.target.closest("button"); if(!b||b.disabled)return;
      const d=b.dataset;
      if(d.period)return apply(d.period);
      if(d.move){view.setMonth(view.getMonth()+Number(d.move));draw();return;}
      if(!d.date)return;
      if(!startDay||endDay){startDay=d.date;endDay="";draw();return;}
      [startDay,endDay]=[startDay,d.date].sort();apply("custom");
    };
    picker.onmouseover=e=>{if(startDay&&!endDay&&e.target.dataset.date&&!e.target.disabled)shade(e.target.dataset.date);};
    draw();
    const b=$("dateButton").getBoundingClientRect();
    picker.showModal();
    picker.style.left=Math.max(10,Math.min(innerWidth-picker.offsetWidth-12,b.left-7))+"px";
    picker.style.top=Math.max(8,Math.min(innerHeight-picker.offsetHeight-12,b.bottom+9))+"px";
    $("dateButton").setAttribute("aria-expanded","true");
    picker.onclose=()=>$("dateButton").setAttribute("aria-expanded","false");
  }
  function searchSessions(){
    const dialog=$("searchWindow"),input=$("searchPhrase"),box=$("hits");
    input.value=$("overviewSearch").value;
    let index=0,results=[],ticket=0,rendered=0,hits={},pendingEnter=false;
    function highlight(){
      if(index>=rendered && rendered<results.length)moreHits();
      const list=box.querySelectorAll("[data-hit]");
      list.forEach((b,i)=>b.classList.toggle("activeHit",i===index));
      list[index]?.scrollIntoView({block:"nearest"});
    }
    async function render(){
      const q=input.value.trim().toLowerCase(), request=++ticket;
      index=0;results=[];rendered=0;pendingEnter=false;
      try{
        const found=await transcriptMatches(q);
        if(request!==ticket||!dialog.open)return;
        hits=found;
      }catch(e){
        if(request===ticket)box.textContent="查询失败，请重新输入关键词。";
        return;
      }
      results=filtered(q,hits);
      $("searchHint").textContent=(q?"匹配 "+results.length+" 场":"最近的会话")+"　·　"+(state.category||"全部分类")+"　·　"+$("periodLabel").textContent;
      box.innerHTML=results.length?"":'<div class="empty-state">没有符合条件的会话，可以修改关键词或清除筛选。</div>';
      moreHits();box.scrollTop=0;highlight();
      if(pendingEnter)go(0);
    }
    function moreHits(){
      const q=input.value.trim().toLowerCase(),start=rendered;
      const batch=results.slice(start,start+60);
      rendered+=batch.length;
      box.insertAdjacentHTML("beforeend",batch.map((x,n)=>{
        const i=start+n;
        const field=[excerptOf(x,q,hits),x.summary,x.note,x.speakers?.join("　")].find(s=>s&&q&&s.toLowerCase().includes(q))||x.summary||x.excerpt||"";
        const j=Math.max(0,field.toLowerCase().indexOf(q));
        return `<button data-hit="${i}"><div class="flex"><strong>${mark(x.title,q)}</strong><small class="right">${esc(x.wall_start.slice(0,16))}</small></div>
          <div class="snippet">${j>24?"…":""}${mark(field.slice(Math.max(0,j-24),j+76),q)}</div></button>`;
      }).join(""));
    }
    box.onscroll=()=>{if(rendered<results.length && box.scrollTop+box.clientHeight+120>box.scrollHeight)moreHits();};
    function go(i){
      if(!results[i]){pendingEnter=true;return;}
      state.matches=hits;
      $("overviewSearch").value=input.value.trim();state.selected=keyOf(results[i]);state.detailTab="turns";
      dialog.close();renderOverview(true);
      document.querySelector(".record.selected")?.scrollIntoView({block:"nearest"});
    }
    box.onclick=e=>{const b=e.target.closest("[data-hit]");if(b)go(Number(b.dataset.hit));};
    input.oninput=render;
    input.onkeydown=e=>{
      if(e.isComposing)return;
      if(e.key==="Enter"){e.preventDefault();go(index);}
      if(["ArrowUp","ArrowDown"].includes(e.key)){
        e.preventDefault();index=Math.min(results.length-1,Math.max(0,index+(e.key==="ArrowDown"?1:-1)));highlight();
      }
    };
    $("searchAll").onclick=()=>{resetFilter();switchTab("overview");render();input.focus();};
    $("closeSearch").onclick=()=>dialog.close();
    dialog.onclick=e=>{if(e.target===dialog)dialog.close();};
    dialog.showModal();render();input.focus();input.select();
  }
  function manageVoice(person){
    const others=state.speakers.enrolled_speakers.filter(s=>s.name!==person.name);
    modal("管理声纹 · "+person.name,`<label>操作<select id="voiceAction">
      ${!person.is_self&&others.length?'<option value="merge">合并到已有档案</option>':""}
      <option value="remove">删除声纹档案</option></select></label>
      <div id="mergeChoices"><label>保留的档案<select id="mergeTarget">${options(others.map(x=>x.name))}</select></label>
      <div class="checks"><label><input type="checkbox" id="mergeSamples">确认声音一致，同时合并样本</label></div>
      <p>统一历史逐字稿中的发言标签。默认只保留目标档案的声纹，原话不变。</p></div>
      <p id="removeHelp">停止使用这份声纹，并从姓名热词移除。历史逐字稿、原音和本机备份会保留。</p>
      <div class="checks"><label><input required type="checkbox">我已确认要变更此档案</label></div>`,async()=>{
        const merge=$("voiceAction").value==="merge";
        await rpc("speakers.manage",{name:person.name,target:merge?$("mergeTarget").value:null,include_samples:merge&&$("mergeSamples").checked,version:person.version,confirmed:true});
        await reloadAll(false);toast(merge?"已合并档案":"已删除声纹档案");
      },"确认变更");
    const update=()=>{const merge=$("voiceAction").value==="merge";show("mergeChoices",merge);show("removeHelp",!merge);};
    $("voiceAction").onchange=update;update();
  }
  function assignVoice(a,turn=null){
    const me=state.speakers.self_display_name;
    const names=[me,...state.speakers.enrolled_speakers.filter(s=>!s.is_self).map(s=>s.name)];
    const known=turn!==null;
    const proposed=a.profile_suggestion || {};
    modal(known?"纠正说话人":"确认说话人",`<p>${esc(a.placeholder)}　·　${esc(a.sample_wall_time)}<br>${esc(a.sample_text)}</p>
      <label>这是谁<select id="who">${names.map((n,i)=>`<option value="${i}">${i?esc(n):"我 · "+esc(n)}</option>`).join("")}
      <option value="new">其他人，输入姓名…</option></select></label>
      <label id="newNameRow">姓名<input id="newPerson" maxlength="32" placeholder="输入新姓名"></label>
      ${known?'<label>修改范围<select id="scope"><option value="one">仅这句发言</option><option value="all">本次会话中的同名发言</option></select></label>':
      `<div class="checks"><label><input id="learn" type="checkbox" ${a.raw_audio_exists?"":"disabled"}><span id="learnText">用试听片段补充已有声纹</span></label>
      <label id="consentRow"><input id="consent" type="checkbox">已征得本人同意保存声纹</label></div>
      <div id="newVoiceFields" class="hidden">
        <small>根据本次会话自动填写。可以直接修改，也可以登记后再核对。</small>
        <label>角色职能<input id="newRole" maxlength="64" value="${esc(proposed.role || "")}" placeholder="待确认"></label>
        <label>备注<textarea id="newRemark" rows="2" maxlength="500" placeholder="添加备注">${esc(proposed.remark || "")}</textarea></label>
      </div>`}
      <small>${known?"只更新发言标签，保留现有声纹。":"默认只标注本次会话中该说话人的发言。补充声纹需至少 4 秒清晰人声。"}</small>`,
      async()=>{
        const value=$("who").value,isNew=value==="new",name=isNew?$("newPerson").value.trim():names[Number(value)];
        if(!name)throw Error("请填写姓名");
        const params={episode_filename:a.episode_filename,placeholder:a.placeholder,real_name:name};
        if(!known&&$("learn").checked){
          if(isNew){
            if($("newRole").value!==(proposed.role||""))params.role=$("newRole").value;
            if($("newRemark").value!==(proposed.remark||""))params.remark=$("newRemark").value;
          }
          await rpc("speakers.enrollFromEpisode",{...params,confirmed_consent:$("consent").checked,mode:isNew?"new":"existing",preview:a.sample_offset_sec});
          toast(isNew?"已登记新声纹":"已补充原档案的声纹");
        }else{
          if(known&&$("scope").value==="one")params.turn_index=turn;
          await rpc("speakers.renameEpisodeOnly",params);toast("已更新发言姓名");
        }
        await reloadAll(false);
      });
    const update=()=>{
      const v=$("who").value;show("newNameRow",v==="new");
      if(!known){$("learnText").textContent=v==="new"?"登记为新声纹":"用试听片段补充已有声纹";
        show("consentRow",v!=="0"&&$("learn").checked);
        show("newVoiceFields",v==="new"&&$("learn").checked);}
    };
    $("who").onchange=()=>{if(!known){$("consent").checked=false;$("learn").checked=false;}update();};
    if(!known&&a.suggestion&&names.includes(a.suggestion))$("who").value=String(names.indexOf(a.suggestion));
    if(known&&a.placeholder===me)$("who").value=names.length>1?"1":"new";
    if(!known)$("learn").onchange=update;
    update();
  }
  function editSchedule(){
    const times=state.system.schedule.times;
    modal("定时汇总转写",`<p>每天到点后检查胶囊和 Apple 本地录音，统一处理已保存的新内容。</p><div id="timesRows"></div>
      <button type="button" class="btn text" id="newTime">＋ 添加时间</button>`,async()=>{
        await schedule($("scheduleOn").checked,Array.from(document.querySelectorAll("#timesRows input"),x=>x.value));
      });
    const add=(value)=>{
      const row=document.createElement("div");
      row.className="flex timeRow";row.innerHTML=`<input aria-label="转写时间" type="time" required value="${esc(value)}"><button class="btn text" type="button">移除</button>`;
      row.querySelector("button").onclick=()=>row.remove();$("timesRows").appendChild(row);
    };
    times.forEach(add);$("newTime").onclick=()=>add("");
  }
  async function schedule(enabled,times){
    const res=await rpc("schedule.save",{enabled,times});
    state.system.schedule=res.schedule;renderSchedule();renderDeviceSummary();toast(enabled?"定时转写已开启":"定时转写已关闭");
  }
  function renderSchedule(){
    const s=state.system.schedule;
    $("scheduleOn").checked=s.enabled;$("scheduleTimes").textContent=s.times.join("　·　");
  }
  function showOrganization(){
    const a=state.organizer;
    if(!a)return;
    $("pinOn").checked=a.pin!==false;
    $("organizeOn").checked=a.enabled;$("knowledgeOn").checked=a.knowledge;$("appleOn").checked=a.apple;
    $("aiModel").value=a.model;
    $("organizerState").textContent=a.message;
    $("flow").dataset.stage=a.active?(a.message.includes("写入")?"knowledge":"ai"):state.auto.transcribing?"text":state.auto.phase==="receiving"?"sync":"";
    if(a.active&&!state.auto.transcribing)$("activity").textContent=a.message;
  }
  function bindExtras(){
    $("previewNotes").onclick=safe(previewNotes);
    $("recoverDelete").onclick=safe(async()=>{
      await rpc("recordings.recover");await reloadAll(false);toast("已完成上次删除操作的核对");
    });
    let checkOnReturn=false;
    $("appleAccess").onclick=safe(async()=>{
      checkOnReturn=true;
      try{ await rpc("apple.openAccess"); }
      catch(error){ checkOnReturn=false; throw error; }
    });
    window.addEventListener("focus",()=>{
      if(checkOnReturn && !document.hidden){
        checkOnReturn=false;
        if(state.appleCheck?.status==="permission_denied") $("appleVerify").click();
      }
    });
    $("appleVerify").onclick=safe(async()=>{
      $("appleVerify").disabled=true;
      try{state.appleCheck=await rpc("apple.verify");}finally{renderAppleCheck();}
    });
    $("reviewNow").onclick=safe(async()=>{
      state.speakers.review=await rpc("speakers.review");
      state.speakers.candidates=[];
      for(const item of state.speakers.anonymous_clusters)delete item.suggestion;
      renderSpeakers();
    });
    $("dateButton").onclick=chooseDates;$("openSearch").onclick=searchSessions;
    $("scheduleTimeButton").onclick=editSchedule;
    $("phonePause").onclick=safe(async()=>{
      state.auto=await rpc("device.phone",{pause:!state.auto.phone_until});
      if(state.auto.phone_until)state.device.connected=false;
      renderDeviceSummary();
    });
    for(const el of document.querySelectorAll("[data-pref]")){
      el.onchange=safe(async()=>{
        const value=el.type==="checkbox"?el.checked:el.hasAttribute("data-number")?Number(el.value):el.value;
        el.disabled=true;
        try{
          state.auto=await rpc("auto.preferences",{[el.dataset.pref]:value});
          toast("已保存连接设置");
        }finally{el.disabled=false;el.blur();renderDeviceSummary();}
      });
    }
    $("scheduleOn").onchange=safe(async e=>{try{await schedule(e.target.checked,state.system.schedule.times);}finally{renderSchedule();}});
    for(const [key,id] of Object.entries({enabled:"organizeOn",model:"aiModel",knowledge:"knowledgeOn",apple:"appleOn",pin:"pinOn"})){
      $(id).onchange=safe(async e=>{
        try{await changeOrganizer(key,key==="model"?e.target.value:e.target.checked);}
        finally{showOrganization();}
      });
    }
  }

  function bindLibrary(){
    bindExtras();
    document.querySelectorAll("[data-icon]").forEach(el=>el.innerHTML=icon(el.dataset.icon));
    $("mainNav").onclick=e=>{
      const b=e.target.closest(".nav-item");
      if(b)switchTab(b.dataset.tab||"overview",b.dataset.cat||"");
    };
    $("deviceOptions").onclick=()=>switchTab("system");
    $("manageVoices").onclick=()=>switchTab("speakers");
    for(const id of ["autoSync","autoSyncMore","login"]){
      $(id).onchange=safe(async e=>{
        try{
          state.auto=await rpc(id==="login"?"auto.login":"auto.set",{enabled:e.target.checked});
          toast(id==="login"?(state.auto.login?"登录时将在后台启动":"已取消登录时启动"):state.auto.enabled?"已开启录完即转写":"已关闭录完即转写");
        }finally{renderDeviceSummary();}
      });
    }
    document.addEventListener("keydown",e=>{
      if((e.metaKey||e.ctrlKey)&&e.key==="f"&&!document.querySelector("dialog[open]")){
        e.preventDefault();
        if(state.activeTab!=="knowledge"&&state.activeTab!=="overview")switchTab("overview");
        if(state.activeTab==="overview")searchSessions();else $("queryDocs").select();
      }
    });
    $("readerMain").addEventListener("wheel",()=>state.manualScroll=Date.now()+6500,{passive:true});
    for(const id of ["overviewSearch","period","fromDate","toDate","source","status"]) $(id).oninput=e=>{if(!e.isComposing)renderOverview();};
    $("moreFilter").onclick=()=>{
      const open=$("filterOptions").classList.toggle("hidden");
      $("moreFilter").setAttribute("aria-expanded",String(!open));
    };
    $("resetFilter").onclick=resetFilter;
    $("queryDocs").oninput=$("docKind").onchange=renderDocs;
    $("people").onchange=safe(e=>{
      const {person}=e.target.dataset;
      return words(h=>h.person_groups[h.people[Number(person)]]=e.target.value);
    });
    $("addTerm").onsubmit=safe(async e=>{
      e.preventDefault();
      const group=$("termGroup").value;
      const values=$("termText").value.split(/[,，、\n]/).map(v=>v.trim()).filter(Boolean);
      if(!values.length)return;
      await words(h=>{
        for(const val of values.reverse()){
          if(val.length>96)throw new Error("术语过长");
          if(!h.terms.includes(val))h.terms.unshift(val);
          h.term_groups[val]=group;
        }
      },state.group?group:"");
      $("termText").value="";$("termGroup").value=group;
    });
    $("replForm").onsubmit=safe(async e=>{
      e.preventDefault();
      const a=$("wrong").value.trim(),b=$("right").value.trim();
      if(!a||!b||a===b)throw new Error("请填写两个不同的词");
      await words(h=>h.replacements[a]=b);
      $("wrong").value=$("right").value="";
    });
    $("previewBtn").onclick=safe(async()=>{
      const result=await rpc("hotwords.preview",{sample_text:$("sample").value});
      $("preview").textContent=result.corrected;
    });
    document.body.addEventListener("click",safe(async e=>{
      const b=e.target.closest("button");if(!b)return;
      const d=b.dataset,x=state.currentEpisode;
      if(d.retryRaw)await retryRecording(d.retryRaw);
      if(d.repair)modal("换用修复后的录音",`<p>保留损坏原件，将修复后的文件作为新的本地录音转写。提交模型前需单独授权。</p><label>本机音频文件的完整路径<input required id="fixedAudio" placeholder="/Users/…/录音.m4a"></label>`,
        ()=>retryRecording(d.repair,$("fixedAudio").value.trim()),"导入并转写");
      if(d.separate!=null)modal("取消备用录音关联","<p>这份录音将独立显示，并按当前授权范围进行整理。两份原音都会保留。</p>",async()=>{
        await rpc("sessions.separate",{episode_filename:x.episode_filename,primary:x.duplicate_of_episode});
        await reloadLibrary();
      },"取消关联");
      if(d.reviewName!=null)reviewName(x);
      if(d.reviewQuote!=null)modal("核对引文",`<p>这些内容没有写入知识页。请对照逐字稿核实，也可重新授权本场整理。</p>
        ${(x.progress.unverified||[]).map((q,i)=>`<p class="reviewDiff">${esc(q)} <button type="button" class="btn text" data-find-quote="${i}">查看上下文</button></p>`).join("")}
        <button class="btn text" type="button" data-once>重新整理本场</button>`,async()=>{
          await rpc("organizer.dismissQuote",{episode_filename:x.episode_filename,signature:x.signature});await reloadLibrary();
        },"忽略未核实的引文");
      if(d.once!=null||d.republish!=null)organizeOnce(x,d.republish!=null);
      if(d.original!=null)locateQuote(x,x.insights[Number(d.original)]?.quote);
      if(d.findQuote!=null)locateQuote(x,x.progress.unverified[Number(d.findQuote)]);
      if(d.jumpTurn!=null && x.episode_filename===d.episode)jumpTurn(Number(d.jumpTurn));
      if(d.erase)await eraseRecording(d.erase);
      if(d.record)await openSession(d.record);
      if(d.doc){
        if(state.activeTab!=="knowledge")$("docKind").value=$("queryDocs").value="";
        state.doc=d.doc;switchTab("knowledge");
      }
      if(d.jump){
        state.category="";state.selected=d.jump;state.detailTab="turns";resetFilter();switchTab("overview");
        await openSession(d.jump);document.querySelector(".record.selected")?.scrollIntoView({block:"nearest"});
      }
      if(d.group!=null){state.group=["",...state.hotwords.groups][Number(d.group)];renderHotwords();}
      if(d.term!=null)termForm(state.hotwords.terms[Number(d.term)]);
      if(d.rule)await words(h=>delete h.replacements[d.rule]);
      if(d.turn!=null)await playTurn(x,Number(d.turn));
      if(d.continuous!=null){
        const i=Number(d.continuous);
        await playAt(x,x.playback_ranges?.[i]?.[0]??x.turns[i].offset_sec);
      }
      if(d.quote!=null){
        const t=x.turns[Number(d.quote)];
        editNote(x,`[${t.wall_time}] ${t.speaker}　${t.text}`);
      }
      if(d.fix!=null){
        const t=x.turns[Number(d.fix)];
        assignVoice({episode_filename:x.episode_filename,placeholder:t.speaker,sample_wall_time:t.wall_time,sample_text:t.text},Number(d.fix));
      }
    }));
  }
  async function reloadLibrary(data){
    const a=data||await rpc("recordings.list");
    show("cleanupNotice",!!a.summary?.cleanup_pending);
    state.recordings=a.items;state.docs=a.documents;state.remoteSearch=!!a.transcript_search;
    const q=$("overviewSearch").value.trim().toLowerCase();
    if(q){const hits=await transcriptMatches(q);if(q===$("overviewSearch").value.trim().toLowerCase())state.matches=hits;}
    renderOverview(true);if(state.activeTab==="knowledge")renderDocs();
  }
  async function reloadAll(notify){
    try {
      const data=await rpc("dashboard.bootstrap");
      Object.assign(state,{device:data.device,auto:data.auto,appleCheck:data.apple_check,organizer:data.organizer,speakers:data.speakers,hotwords:data.hotwords,system:data.system});
      await reloadLibrary(data.recordings);
      renderSystem();renderDeviceSummary();renderSpeakers();renderHotwords();
      if(notify)toast("已刷新");
    }catch(e){toast(e.message,"error");}
  }
  async function poll(){
    if(document.hidden)return;
    if(!state.polling){
      state.polling=true;
      try{
        const {auto,device,organizer,apple_check,review}=await rpc("auto.get");
        state.appleCheck=apple_check;
        const voicesChanged=review&&(review.revision!==state.speakers.review?.revision||review.state!==state.speakers.review?.state);
        const changed=auto.change!==state.auto.change||state.organizer?.active!==organizer?.active||state.organizer?.revision!==organizer?.revision;
        state.organizer=organizer;
        state.auto=auto;state.device=device;renderDeviceSummary();
        if(changed)await reloadLibrary();
        if((changed||voicesChanged)&&!document.querySelector("#panel-speakers :is(input,textarea):focus")){
          state.speakers=await rpc("speakers.list");renderSpeakers();
        }
      }catch(e){$("devMetaText").textContent="等待重新连接";}
      finally{state.polling=false;}
    }
  }

  function renderReview(sp){
    const r=sp.review||{};
    $("reviewNow").disabled=r.state==="running";
    const labels={waiting:"等待复查 · 可随时继续标注",running:"正在本机比对声音…",error:"未能完成复查，请检查本机模型后重试。"};
    let message=labels[r.state]||"建议仅供试听核对，确认后才会修改姓名。";
    if(r.state==="done"){
      message=checkedTime(r.checked_at)+(r.pending?`已比对 ${r.checked} 组 · ${r.count} 条建议`:"没有待确认的声音");
      if(r.checked<r.pending)message+=` · ${r.pending-r.checked} 组缺少可用语音`;
    }
    $("reviewReport").textContent=message;
    const choices=sp.candidates||[];
    $("voiceCandidates").innerHTML=choices.length?`<h3>可补充的本人片段</h3>
      <p>来自你在不同录音中确认过的相似声音。请先试听，确认只有你在说话。</p>`+
      choices.map(x=>`<div class="voiceSample">
        <strong>${esc(x.episode_title)}</strong>
        <small>${esc(x.date)}　${esc(x.sample_wall_time)} · 有效人声 ${x.speech_seconds} 秒</small>
        <div class="anon-actions">
          <button class="btn" data-play-ep="${esc(x.episode_filename)}" data-play-off="${x.sample_offset_sec}" data-play-dur="${x.sample_duration_sec}" data-play-title="${esc(x.episode_title)}">${icon("play")}试听</button>
          <button class="btn" data-candidate="${esc(x.key)}">补充到本人声纹</button>
          <button class="btn text" data-dismiss-sample="${esc(x.key)}">忽略片段</button>
        </div></div>`).join(""):"";
  }

  function confirmSample(key,save){
    const item=state.speakers.candidates?.find(x=>x.key===key);
    if(!item)return;
    const revision=state.speakers.review.revision;
    modal(save?"补充本人声纹":"忽略这段声音",`<p>${esc(item.episode_title)}<br>${esc(item.date)}　${esc(item.sample_wall_time)}</p>
      <p>${save?"仅将这段试听中的有效人声加入你的长期档案。已有样本和历史姓名都会保留。":"以后复查时不再使用这个片段。已确认的姓名和长期声纹会保留。"}</p>
      ${save?'<label class="checks"><input type="checkbox" id="onlyMe" required>我已试听，确认只有我在说话</label>':""}`,
      async()=>{
        if(save&&!$("onlyMe").checked)throw Error("请先试听并确认声音");
        await rpc("speakers.reviewAction",{key,revision,action:save?"save":"dismiss",confirmed:true});
        toast(save?"已补充本人声纹，保留原有样本":"已忽略这个片段");
        await reloadAll(false);
      },save?"确认补充":"确认忽略");
  }

  const profileEdits = new Map();
  function profileValues(row) {
    return {
      name: row.dataset.person,
      version: row.dataset.version || undefined,
      role: row.querySelector("[data-spk-role]").value,
      remark: row.querySelector("[data-spk-remark]").value,
      vip_alert: row.querySelector("[data-spk-vip-chk]").checked,
    };
  }

  function renderProfiles(enrolled) {
    const wrap = $("enrolledSpeakersWrap");
    for (const name of profileEdits.keys()) {
      if (!enrolled.some(s => s.name === name)) profileEdits.delete(name);
    }
    if (!enrolled.length) {
      wrap.innerHTML = '<div class="empty-state">尚未录入熟人声纹。</div>';
      return;
    }
    const rows = enrolled.map(person => {
      const name = esc(person.name);
      const edits = profileEdits.get(person.name);
      const fields = edits || person;
      const conflict = edits && edits.version !== person.version;
      const badge = conflict ? "已更新" : edits ? "未保存" : person.profile_pending ? "待核对" : "";
      const action = !edits && person.profile_pending ? "确认" : "保存";
      return `<tr data-person="${name}" data-version="${esc(fields.version || "")}">
        <td><strong>${name}</strong>
          ${person.is_self ? '<small class="profileSelf">本人</small>' : ""}
          <small class="profileStatus">${badge}</small></td>
        <td><input class="input" type="text" data-spk-role maxlength="64" aria-label="${name}的角色职能"
             placeholder="待确认" value="${esc(fields.role || "")}"></td>
        <td><textarea class="input" rows="1" maxlength="500" data-spk-remark aria-label="${name}的备注"
             placeholder="添加备注">${esc(fields.remark || "")}</textarea></td>
        <td><input type="checkbox" ${fields.vip_alert ? "checked" : ""} data-spk-vip-chk aria-label="重点标记${name}"></td>
        <td><div class="profileActions">
          ${conflict ? `<button class="btn btn-xs text" data-reset-profile="${name}" title="放弃此行修改，显示最新资料">重新载入</button>` :
            `<button class="btn btn-xs text" data-save-spk-meta="${name}">${action}</button>`}
          <button class="btn btn-xs" data-manage-voice="${name}">管理</button>
        </div></td>
      </tr>`;
    }).join("");
    wrap.innerHTML = `<table class="data-table" aria-label="已登记的声纹">
      <thead><tr><th>姓名</th><th>角色职能</th><th>备注</th><th>重点</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
    wrap.oninput = event => {
      const row = event.target.closest("tr[data-person]");
      if (!row) return;
      profileEdits.set(row.dataset.person, profileValues(row));
      const save = row.querySelector("[data-save-spk-meta]");
      if (save) {
        save.textContent = "保存";
        row.querySelector(".profileStatus").textContent = "未保存";
      }
    };
  }

  function renderSpeakers() {
    const sp = state.speakers || {};
    const enrolled = sp.enrolled_speakers || [];
    const anons = sp.anonymous_clusters || [];
    renderReview(sp);


    document.getElementById("selfSpeakerName").textContent = sp.self_display_name || "我";

    renderProfiles(enrolled);

    const anonBox = document.getElementById("anonymousClustersList");
    if (!anons.length) {
      anonBox.innerHTML = '<div class="empty-state">没有待确认的声音。</div>';
    } else {
      anonBox.innerHTML = anons
        .map(
          (a, idx) => `
          <div class="anon-card" data-anon-idx="${idx}">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
              <div>
                ${a.suggestion?`<span class="voiceHint">可能是${a.suggestion===sp.self_display_name?"本人":esc(a.suggestion)}</span>`:""}
                <strong>${esc(a.placeholder)}</strong>
                <span style="font-size:12px; color:var(--text-muted);"> · ${esc(a.date)} 《${esc(a.episode_title)}》</span>
              </div>

            </div>
            <div class="anon-quote">“[${esc(a.sample_wall_time)}] ${esc(a.sample_text)}”</div>
            <div class="anon-actions">
              ${
                a.raw_audio_exists
                  ? `<button class="btn btn-xs btn-secondary" data-play-ep="${esc(a.episode_filename)}" data-play-off="${a.sample_offset_sec}" data-play-dur="${a.sample_duration_sec}" data-play-title="${esc(a.episode_title)} · ${esc(a.placeholder)}">▶ 试听原音 (${a.sample_duration_sec}s)</button>`
                  : ""
              }
              <button class="btn btn-xs primary" data-iam="${idx}" title="只修改本场姓名，稍后复查待确认的声音">这是我</button>
              <button class="btn btn-xs" data-assign="${idx}">选择或新增人员</button>
              <button class="btn btn-xs btn-ghost" data-anon-ignore="${idx}">忽略</button>
            </div>
          </div>
        `
        )
        .join("");
    }
  }

  function renderSystem() {
    const sys = state.system || {};
    const d = state.device || {};
    const models = sys.models || {};
    const params = sys.parameters || {};
    const storage = sys.storage || {};



    renderDeviceSettings();
    const ready=ok=>ok?"已就绪":"缺失";
    const asrSel = $("cfgAsrModel");
    if (asrSel) {
      const curModel = models.active_asr_model || "mlx-community/Qwen3-ASR-1.7B-8bit";
      const localList = Array.isArray(models.available_local_asr_models) ? models.available_local_asr_models : [];
      const seenIds = new Set();
      const optsHtml = [];
      for (const item of localList) {
        if (!item?.model_id || seenIds.has(item.model_id)) continue;
        seenIds.add(item.model_id);
        const shortName = item.model_id.split("/").pop();
        const sizeLabel = item.size_mb ? ` · ${Math.round(item.size_mb)} MB` : "";
        optsHtml.push(`<option value="${esc(item.model_id)}">${esc(shortName)}${sizeLabel}（已缓存）</option>`);
      }
      if (curModel && !seenIds.has(curModel)) {
        seenIds.add(curModel);
        optsHtml.unshift(`<option value="${esc(curModel)}">${esc(curModel.split("/").pop())}（当前配置）</option>`);
      }
      for (const preset of ["mlx-community/Qwen3-ASR-1.7B-8bit", "mlx-community/Qwen3-ASR-0.6B-8bit"]) {
        if (!seenIds.has(preset)) {
          optsHtml.push(`<option value="${esc(preset)}" disabled>${esc(preset.split("/").pop())}（未下载至本机）</option>`);
        }
      }
      asrSel.innerHTML = optsHtml.join("");
      asrSel.value = curModel;
    }
    if ($("cfgOfflineOnly")) {
      $("cfgOfflineOnly").checked = models.offline_only !== false;
    }
    $("systemModelsList").innerHTML=kv([
      ["当前转写权重", (models.active_asr_model||"").split("/").pop()+" · "+ready(models.active_asr_ready_offline)],
      ["人声检测","Silero VAD · "+ready(models.silero_vad?.exists)],
      ["声纹识别","3D-Speaker CAM++ · "+ready(models.campplus_speaker?.exists)]
    ]);
    $("systemStorageAndSchedule").innerHTML=kv([
      ["已归档的原音",storage.archive_audio_mb+" MB"],
      ["胶囊录音",storage.notepin_staging_mb+" MB"],
      ["可用空间",storage.disk_free_gb+" GB"],

    ]);
    renderSchedule();showOrganization();
    $("btnObsidianSync").disabled=!params.obsidian_sync_enabled;
    const keepSel = document.getElementById("cfgKeepDays");
    const keepVal = String(params.raw_audio_keep_days || "forever");
    if (["forever", "90", "30"].indexOf(keepVal) === -1) {
      const opt = document.createElement("option");
      opt.value = keepVal;
      opt.textContent = `保留 ${keepVal} 天`;
      keepSel.appendChild(opt);
    }
    keepSel.value = keepVal;
    document.getElementById("cfgVadThreshold").value = params.vad_threshold ?? 0.26;
    document.getElementById("cfgSpkCosine").value = params.auto_fill_cosine_threshold ?? 0.64;
    document.getElementById("cfgSpkMargin").value = params.auto_fill_margin_threshold ?? 0.03;
    document.getElementById("cfgSelfSoft").value = params.self_soft_cosine_threshold ?? 0.56;
    document.getElementById("cfgBreakSec").value = params.episode_break_silence_sec ?? 300;
    document.getElementById("cfgOfflineCacheOnly").checked = !!params.calendar_offline_cache_only;
    document.getElementById("cfgObsidianEnabled").checked = !!params.obsidian_sync_enabled;
    document.getElementById("cfgAutoDeletePin").checked = !!params.notepin_auto_delete_from_device;

  }
  function startJobMonitor(jobId, initialText) {
    state.activeJobId = jobId;
    const banner = document.getElementById("jobBanner");
    const msgEl = document.getElementById("jobMessage");
    const fillEl = document.getElementById("jobBarFill");
    banner.classList.toggle("hidden",jobId.startsWith("notepin_"));
    msgEl.textContent = initialText || "正在执行后台任务…";
    fillEl.style.width = "10%";

    let reading = false;
    const timer = setInterval(async () => {
      if (reading || document.hidden) return;
      reading = true;
      try {
        if (state.activeJobId !== jobId) return clearInterval(timer);
        const job = await rpc("jobs.get", { job_id: jobId });
        if (state.activeJobId !== jobId) return clearInterval(timer);
        msgEl.textContent = job.message || "正在处理…";
        fillEl.style.width = Math.max(8, Math.min(100, Number(job.percent) || 15)) + "%";
        if (job.status === "done") {
          clearInterval(timer);
          state.activeJobId = null;
          setTimeout(() => banner.classList.add("hidden"), 1200);
          toast(job.message || "任务已完成", job.result?.failed_files?.length ? "error" : "success");
          await reloadAll(false);
        } else if (job.status === "failed") {
          clearInterval(timer);
          state.activeJobId = null;
          banner.classList.add("hidden");
          toast("任务未完成：" + (job.error || "未知原因"), "error");
          await reloadAll(false);
        }
      } catch (err) {
        clearInterval(timer);
        if (state.activeJobId !== jobId) return;
        state.activeJobId = null;
        banner.classList.add("hidden");
      } finally {
        reading = false;
      }
    }, 1000);
  }

  window.__onNativeMicState = function (st) {
    const wrap = document.getElementById("micMeterWrap");
    const fill = document.getElementById("micMeterFill");
    const timerTxt = document.getElementById("micTimerText");
    const btnStart = document.getElementById("btnMicStart");
    const btnStop = document.getElementById("btnMicStop");
    const btnPrev = document.getElementById("btnMicPreview");
    const btnCommit = document.getElementById("btnMicCommit");

    if (st.error) {
      wrap.classList.add("hidden");
      btnStart.classList.remove("hidden");
      btnStop.classList.add("hidden");
      toast(st.error, "error");
      return;
    }

    if (st.recording) {
      wrap.classList.remove("hidden");
      btnStart.classList.add("hidden");
      btnStop.classList.remove("hidden");
      fill.style.width = Math.round((st.level || 0) * 100) + "%";
      timerTxt.textContent = `${(st.elapsed_sec || 0).toFixed(1)} / ${(st.target_sec || 10).toFixed(0)} 秒`;
    } else if (st.finished && st.filename) {
      wrap.classList.add("hidden");
      btnStart.classList.remove("hidden");
      btnStop.classList.add("hidden");
      state.lastMicFilename = st.filename;
      btnPrev.disabled = false;
      btnCommit.disabled = false;
      toast("录制完成，可以试听或保存。", "success");
    }
  };

  async function handleConnectNotePin() {
    toast("正在通过低功耗蓝牙连接 NotePin S…");
    try {
      const res = await rpc("device.connect");
      if (!res.connected) {
        toast(res.error || "未能连上 NotePin S", "error");
      } else {
        state.device = Object.assign({}, state.device, res);
        renderDeviceSummary();
        renderSystem();
        toast(`已连接 ${res.device_name || "NotePin S"}（电量 ${res.battery ?? "-"}%）`, "success");
      }
    } catch (err) {
      toast("蓝牙连接异常：" + err.message, "error");
    }
  }

  async function handleSyncNotePin(mode) {
    if (state.activeJobId) {
      toast("当前已有后台任务正在执行，请稍候", "error");
      return;
    }
    try {
      const res = await rpc("device.syncStart", { mode: mode || "ble" });
      startJobMonitor(
        res.job_id,
        mode === "wifi_manual" ? "正在通过手动热点快传 NotePin S 录音…" : "正在通过蓝牙同步 NotePin S 新录音…"
      );
    } catch (err) {
      toast("启动胶囊同步失败：" + err.message, "error");
    }
  }

  async function handleStartBatch() {
    if (state.activeJobId) {
      toast("当前已有后台任务正在执行，请稍候", "error");
      return;
    }
    try {
      const res = await rpc("batch.start", { latest_only: false });
      startJobMonitor(res.job_id, "正在本机转写录音…");
    } catch (err) {
      toast("启动离线转写失败：" + err.message, "error");
    }
  }

  function bindEvents() {
    bindLibrary();
    // Global & Sidebar actions
    document.getElementById("btnRefreshAll").addEventListener("click", () => reloadAll(true));
    document.getElementById("btnRunBatch").addEventListener("click", handleStartBatch);
    document.getElementById("btnObsidianSync").addEventListener("click", async () => {
      try {
        const r = await rpc("obsidian.syncNow");
        if(r.status!=="ok")throw new Error("请检查笔记目录及同步设置");
        toast(r.conflicts?.length?"已保留原文，请到待合并目录查看新稿":"文字同步完成","success");
        await reloadAll(false);
      } catch (err) {
        toast("Obsidian 同步失败：" + err.message, "error");
      }
    });

    document.getElementById("btnSidebarConnect").addEventListener("click", handleConnectNotePin);
    document.getElementById("btnSidebarSync").addEventListener("click", () => handleSyncNotePin("ble"));

    // Delegated clicks across workspace
    document.body.addEventListener("click", async (e) => {
      const playBtn = e.target.closest("[data-play-ep]");
      if (playBtn) {
        const epFn = playBtn.dataset.playEp;
        const off = Number(playBtn.dataset.playOff) || 0;
        const dur = Number(playBtn.dataset.playDur) || 0;
        const title = playBtn.dataset.playTitle || epFn;
        document.getElementById("abEpisodeTitle").textContent = title;
        document.getElementById("audioPlayerBar").classList.remove("hidden");
        try {
          await postNative({
            kind: "audio",
            action: "play",
            episodeFilename: epFn,
            rawAudioRel: playBtn.dataset.raw || "",
            offsetSec: off,
            durationSec: dur,
          });
        } catch (err) {
          toast("播放原音失败：" + err.message, "error");
        }
        return;
      }

      if (e.target.closest("[data-trigger-batch]")) {
        handleStartBatch();
        return;
      }

      const revBtn = e.target.closest("[data-reveal-rel]");
      if (revBtn) {
        postNative({ kind: "revealInFinder", relPath: revBtn.dataset.revealRel });
        return;
      }

      const reset = e.target.closest("[data-reset-profile]");
      if (reset) {
        profileEdits.delete(reset.dataset.resetProfile);
        renderProfiles(state.speakers.enrolled_speakers);
        return;
      }
      const spkMetaBtn = e.target.closest("[data-save-spk-meta]");
      if (spkMetaBtn) {
        const row = spkMetaBtn.closest("tr");
        const params = profileValues(row);
        const controls = row.querySelectorAll("button,input,textarea");
        controls.forEach(el => el.disabled = true);
        try {
          const saved = await rpc("speakers.updateMeta", params);
          profileEdits.delete(params.name);
          const person = state.speakers.enrolled_speakers.find(s => s.name === params.name);
          if (person) Object.assign(person, saved);
          renderProfiles(state.speakers.enrolled_speakers);
          toast(`已保存「${params.name}」的声纹资料`, "success");
        } catch (err) {
          toast("保存失败，" + err.message, "error");
          controls.forEach(el => el.disabled = false);
          if (err.message.includes("档案已更新")) await reloadAll(false);
        }
        return;
      }

      const choice=e.target.closest("[data-candidate],[data-dismiss-sample]");
      if(choice)return confirmSample(choice.dataset.candidate||choice.dataset.dismissSample,!!choice.dataset.candidate);
      const voice=e.target.closest("[data-manage-voice],[data-iam],[data-assign]");
      if(voice){
        const {manageVoice:name,iam,assign}=voice.dataset;
        if(name)return manageVoice(state.speakers.enrolled_speakers.find(s=>s.name===name));
        const a=state.speakers.anonymous_clusters[Number(iam??assign)];
        if(iam==null)return assignVoice(a);
        voice.disabled=true;
        try{
          await rpc("speakers.renameEpisodeOnly",{episode_filename:a.episode_filename,placeholder:a.placeholder,real_name:state.speakers.self_display_name});
          toast("已标为本人，30 秒后复查。长期声纹未改动");await reloadAll(false);
        }catch(err){toast(err.message,"error");}finally{voice.disabled=false;}
        return;
      }
      const ignAnon = e.target.closest("[data-anon-ignore]");
      if (ignAnon) {
        const idx = Number(ignAnon.dataset.anonIgnore);
        const item = state.speakers.anonymous_clusters[idx];
        try {
          await rpc("speakers.ignoreAnonymous", {
            episode_filename: item.episode_filename,
            placeholder: item.placeholder,
          });
          toast(`已忽略 ${item.placeholder}（不写入声纹库）`, "success");
          await reloadAll(false);
        } catch (err) {
          toast("忽略失败：" + err.message, "error");
        }
        return;
      }

    });
    // Audio player bar controls
    document.getElementById("btnAudioToggle").addEventListener("click", () => {
      postNative({ kind: "audio", action: "togglePause" });
    });
    document.getElementById("btnAudioBack5").addEventListener("click", () => {
      postNative({ kind: "audio", action: "seekRelative", deltaSec: -5.0 });
    });
    document.getElementById("btnAudioFwd10").addEventListener("click", () => {
      postNative({ kind: "audio", action: "seekRelative", deltaSec: 10.0 });
    });
    document.getElementById("btnAudioStop").addEventListener("click", () => {
      postNative({ kind: "audio", action: "stop" });
      document.getElementById("audioPlayerBar").classList.add("hidden");
    });

    // Self microphone recording & enrollment
    document.getElementById("btnMicStart").addEventListener("click", () => {
      postNative({ kind: "mic", action: "start", durationSec: 10.0 });
    });
    document.getElementById("btnMicStop").addEventListener("click", () => {
      postNative({ kind: "mic", action: "stop" });
    });
    document.getElementById("btnMicPreview").addEventListener("click", async () => {
      if (!state.lastMicFilename) return;
      document.getElementById("abEpisodeTitle").textContent = "本人 10 秒麦克风声纹样本试听";
      document.getElementById("audioPlayerBar").classList.remove("hidden");
      try {
        await postNative({
          kind: "audio",
          action: "play",
          enrollFilename: state.lastMicFilename,
          offsetSec: 0,
        });
      } catch (err) {
        toast("试听失败：" + err.message, "error");
      }
    });
    document.getElementById("btnMicCommit").addEventListener("click", async () => {
      if (!state.lastMicFilename) return;
      const btn = document.getElementById("btnMicCommit");
      btn.disabled = true;
      try {
        const res = await rpc("speakers.enrollSelf", { enroll_filename: state.lastMicFilename });
        toast(
          `本人声纹录入成功！有效语音 ${res.speech_seconds_used}s`,
          "success"
        );
        await reloadAll(false);
      } catch (err) {
        toast("声纹校验未通过：" + err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // System & NotePin controls
    document.getElementById("btnSysConnect").addEventListener("click", handleConnectNotePin);
    document.getElementById("btnSysBleSync").addEventListener("click", () => handleSyncNotePin("ble"));
    $("btnSysWifiSync").onclick = $("switchWifi").onclick = safe(confirmWifi);
    $("transferExpand").onclick = () => {
      const expanded = $("transferPanel").classList.toggle("expanded");
      $("transferExpand").setAttribute("aria-expanded", String(expanded));
    };
    document.getElementById("btnSysDisconnect").addEventListener("click", async () => {
      try {
        await rpc("device.disconnect");
        state.device.connected = false;state.auto.enabled=false;
        renderDeviceSummary();
        renderSystem();
        toast("已断开 NotePin S 蓝牙连接", "success");
      } catch (err) {
        toast("断开失败：" + err.message, "error");
      }
    });
    async function toggleFindMy(){
      if(!state.device.connected||state.device.find_my_enabled==null)return;
      const target = !state.device.find_my_enabled;
      try {
        const res = await rpc("device.setFindMy", { enabled: target });
        if(res.find_my_enabled==null)throw new Error("未能回读开关状态");
        state.device.find_my_enabled = res.find_my_enabled;
        renderSystem();
        toast(
          `已向胶囊发送 Find My 指令，设备回读状态：${res.find_my_enabled ? "已开启" : "未开启"}`,
          "success"
        );
      } catch (err) {
        toast("设置 Find My 失败：" + err.message, "error");
      }
    }
    $("btnToggleFindMy").onclick=()=>{
      const closing=state.device.find_my_enabled===true;
      modal(closing?"关闭胶囊的查找开关？":"开启胶囊的查找开关？",
        closing?"<p>关闭后可能无法定位胶囊。需要配对时，请使用上方的 iPhone 设置指引。</p>":"<p>开启后仍需在 iPhone 的「查找」中注册物品。</p>",
        toggleFindMy,closing?"关闭开关":"开启开关");
    };
    document.getElementById("btnMigrateOpenPin").addEventListener("click", async () => {
      try {
        const res = await rpc("device.migrateOpenPin");
        toast(
          `离线配对迁移完成：已导入 ${res.migrated_devices_count} 台胶囊（尾号 ${(res.migrated_serial_tails || []).join(", ") || "-"}）`,
          "success"
        );
        await reloadAll(false);
      } catch (err) {
        toast("迁移失败：" + err.message, "error");
      }
    });
    document.getElementById("btnExportPairing").addEventListener("click", async () => {
      try {
        const res = await postNative({ kind: "fileDialog", mode: "exportPairing" });
        if (!res.cancelled) toast(`已导出离线配对备份文件 (${res.path})`, "success");
      } catch (err) {
        toast("导出失败：" + err.message, "error");
      }
    });
    document.getElementById("btnImportPairing").addEventListener("click", async () => {
      try {
        const res = await postNative({ kind: "fileDialog", mode: "importPairing" });
        if (!res.cancelled) {
          toast(`已导入 ${res.imported_count} 台胶囊配对凭据`, "success");
          await reloadAll(false);
        }
      } catch (err) {
        toast("导入失败：" + err.message, "error");
      }
    });

    if ($("cfgAsrModel")) {
      $("cfgAsrModel").onchange = safe(async (e) => {
        const nextModel = e.target.value;
        try {
          const res = await rpc("settings.patch", { asr_model: nextModel });
          state.system = res.system;
          renderSystem();
          toast(`已切换本地转写模型为 ${nextModel.split("/").pop()}`, "success");
        } catch (err) {
          renderSystem();
          throw err;
        }
      });
    }
    if ($("cfgOfflineOnly")) {
      $("cfgOfflineOnly").onchange = safe(async (e) => {
        try {
          const res = await rpc("settings.patch", { offline_only: e.target.checked });
          state.system = res.system;
          renderSystem();
          toast(e.target.checked ? "已开启转写强制纯离线模式" : "已关闭转写强制离线限制", "success");
        } catch (err) {
          renderSystem();
          throw err;
        }
      });
    }

    document.getElementById("btnSaveSystemSettings").addEventListener("click", async () => {
      try {
        const keepVal = document.getElementById("cfgKeepDays").value;
        const patch = {
          raw_audio_keep_days: keepVal === "forever" ? "forever" : Number(keepVal),
          vad_threshold: Number(document.getElementById("cfgVadThreshold").value),
          auto_fill_cosine_threshold: Number(document.getElementById("cfgSpkCosine").value),
          auto_fill_margin_threshold: Number(document.getElementById("cfgSpkMargin").value),
          self_soft_cosine_threshold: Number(document.getElementById("cfgSelfSoft").value),
          episode_break_silence_sec: Number(document.getElementById("cfgBreakSec").value),
          calendar_offline_cache_only: document.getElementById("cfgOfflineCacheOnly").checked,
          obsidian_sync_enabled: document.getElementById("cfgObsidianEnabled").checked,
          notepin_auto_delete_from_device: document.getElementById("cfgAutoDeletePin").checked,
        };
        if ($("cfgAsrModel")?.value) patch.asr_model = $("cfgAsrModel").value;
        if ($("cfgOfflineOnly")) patch.offline_only = $("cfgOfflineOnly").checked;
        const res = await rpc("settings.patch", patch);
        state.system = res.system;
        renderSystem();
        renderOverview();
        toast("系统参数与原音保留策略已保存", "success");
      } catch (err) {
        toast("保存参数失败：" + err.message, "error");
      }
    });


  }

  // Only restore navigation and observe existing tasks. Never replay a user action.
  window.__vmHealth = () => {
    if (!document.querySelector(".sidebar") || !document.querySelector(".tab-panel.active")) return null;
    return {
      tab: state.activeTab, category: state.category, selected: String(state.selected || ""),
      detail: state.detailTab, doc: state.doc, job: String(state.activeJobId || ""),
    };
  };

  document.addEventListener("DOMContentLoaded", async () => {
    const saved = window.__vmRestore || {};
    delete window.__vmRestore;
    bindEvents();
    if (Object.hasOwn(headings, saved.tab)) {
      state.category = saved.category || "";
      state.selected = saved.selected || "";
      state.detailTab = saved.detail || "turns";
      state.doc = saved.doc || "";
      if (saved.job) startJobMonitor(saved.job, "正在读取任务进度…");
    }
    if (document.hidden) {
      await new Promise(resolve => {
        const onShow = () => {
          if (document.hidden) return;
          document.removeEventListener("visibilitychange", onShow);
          resolve();
        };
        document.addEventListener("visibilitychange", onShow);
      });
    }
    await reloadAll(false);
    if (Object.hasOwn(headings, saved.tab)) switchTab(saved.tab, state.category);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) poll();
    });
    setInterval(poll, 4000);
    setInterval(pollTransfer, 1000);
  });
})();
