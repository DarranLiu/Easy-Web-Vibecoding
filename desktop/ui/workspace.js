"use strict";
const $ = id => document.getElementById(id);
const make = (tag, cls, value) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
};
const {invoke, Channel} = window.__TAURI__.core;
const tabs = new Map();
let generation = 0, config = null, sessions = [], selected = null;
let splitPair = null, layoutKind = "cols";
let folder = "", parent = null, fileSeq = 0, previewSeq = 0;
let gpuBusy = null, gpuState = null, sessionsSeq = 0;
let sessionPoll = null;
const read = (resource, path = "", refresh = false) => invoke("read_resource", {resource, path, refresh});
const status = message => { $("status").title = $("status").textContent = String(message); };
const empty = message => make("p", "empty", message);
const errorText = error => String(error?.message || error);
const liveName = s => s.name || s.title || s.id;
const gb = value => Number.isFinite(value) ? (value / 1024).toFixed(1) : "—";
const types = {shell:"Shell", claude:"Claude Code", codex:"Codex", opencode:"OpenCode", antigravity:"Antigravity"};
function action(id, fn) { $(id).addEventListener("click", fn); }
function show(id) { if (!$(id).open) $(id).showModal(); }
function panelState() {
  $("new").disabled = !config && !tabs.size;
  $("session-refresh").disabled = !config;
  $("connection-button").title = config ? "断开 Easy 工作区" : "连接 Easy 工作区";
  $("welcome-title").textContent = config ? "选择会话" : "打开终端";
  $("welcome-text").textContent = config ? "接回服务器上的 Agent 或 Shell 会话。" : "从主机库打开 SSH 或本地 PowerShell。";
  $("welcome-action").textContent = config ? "打开会话" : "连接 Easy 工作区";
}
let existingLogin = null;
function loginDialog(source = null) {
  existingLogin = source;
  $("login-error").textContent = ""; show("connection-dialog");
}
function createDialog() {
  if (!config) return;
  const kinds = Object.entries(config.types || {}).filter(([,ok]) => ok).map(([id]) => [id,types[id] || id]);
  for (const h of config.harnesses || []) if (h.id) kinds.push([h.id,h.name || h.id]);
  $("kind").replaceChildren(...kinds.map(([id,label]) => new Option(label,id)));
  if (config.types?.shell) $("kind").value = "shell";
  $("cwd").value = folder || config.defaultDir;
  $("create-error").textContent = ""; show("new-dialog");
}
function clearWorkspace() {
  generation++;
  config = null; window.webLayouts?.reset();
  for (const tab of [...tabs.values()]) if (!tab.s.native) disposeTab(tab);
  sessions = []; sessionsSeq++; sessionPoll = null; gpuBusy = null; gpuState = null;
  selected = tabs.has(selected) ? selected : [...tabs.keys()].at(-1) || null;
  workbench.context(tabs.get(selected),true);
  renderSessions(); renderTabs(); panelState();
}
async function disconnect() {
  clearWorkspace();
  try { await invoke("disconnect"); } catch (e) { status(errorText(e)); return; }
  status("已断开，服务器上的任务继续运行。");
}
$("login-form").addEventListener("submit", async e => {
  e.preventDefault();
  const seq = ++generation;
  const input = $("address").value.trim(), source = existingLogin;
  const token = $("token").value;
  $("login").disabled = true; $("login-error").textContent = ""; status("正在连接…");
  try {
    const address = await invoke("normalize_address",{address:input});
    if (!await desktopDeploy.beforeLogin(address,seq,source)) return;
    const cfg = await invoke("connect", {address:input,token});
    if (seq !== generation) return;
    if (config) clearWorkspace();
    config = cfg; $("address").value = address;
    if (source) workbench.rememberEasyEndpoint(source,address);
    $("token").value = ""; $("connection-dialog").close();
    try { localStorage.setItem("vibe-address",address); } catch {}
    $("server-label").textContent = address; panelState(); status("已连接");
    workbench.connected(address); void loadSessions();
  } catch (err) {
    if (seq === generation) { $("login-error").textContent = errorText(err); status("连接失败"); }
  } finally { $("login").disabled = false; }
});
$("connection-dialog").addEventListener("close", () => {
  $("token").value = "";
  if (!config && $("login").disabled) { generation++; void invoke("disconnect").catch(status); }
});
$("create-form").addEventListener("submit", async e => {
  e.preventDefault(); const seq = generation;
  $("create").disabled = true; $("create-error").textContent = "";
  try {
    const tab = await invoke("new_session", {kind:$("kind").value,cwd:$("cwd").value});
    if (seq !== generation) return;
    sessionsSeq++;
    $("new-dialog").close(); openTab(tab); void loadSessions(true);
  } catch (err) { if (seq === generation) $("create-error").textContent = errorText(err); }
  finally { $("create").disabled = false; }
});

function sessionPollState() {
  if (sessionPoll?.generation !== generation) {
    sessionPoll = {generation, pending:null, lastSuccess:0, failures:0, retryAt:0, issue:"", denied:false};
  }
  return sessionPoll;
}
function acceptSessionList(items) {
  if (!Array.isArray(items) || !items.every(s => s && typeof s.id === "string" && typeof s.alive === "boolean")) {
    throw Error("服务返回的会话列表格式异常。");
  }
  sessions = items;
  Object.assign(sessionPollState(), {lastSuccess:Date.now(), failures:0, retryAt:0, issue:"", denied:false});
}
function loadSessions(force = false) {
  if (!config) return;
  const state = sessionPollState(), revision = sessionsSeq;
  if (state.pending?.revision === revision) return state.pending.promise;
  if (!force && Date.now() < state.retryAt) return;
  const pending = {revision};
  state.pending = pending;
  pending.promise = refreshSessionList(state, revision).finally(() => {
    if (state.pending === pending) state.pending = null;
  });
  return pending.promise;
}
async function refreshSessionList(state, revision) {
  try {
    const data = await read("sessions");
    if (generation !== state.generation || sessionsSeq !== revision) return;
    acceptSessionList(data?.sessions);
    for (const t of tabs.values()) {
      if (t.s.native) continue;
      const updated = sessions.find(s => s.id === t.s.id);
      if (updated) t.s = updated;
      if (!updated || !updated.alive) {
        t.s.alive = false; clearTimeout(t.retry);
        if (!t.ready) {
          if (t.note !== "会话已停止" && selected === t.s.id) status("会话已停止");
          t.note = "会话已停止";
        }
      }
    }
    renderSessions(); renderTabs();
  } catch (e) {
    if (generation !== state.generation || sessionsSeq !== revision) return;
    const reason = errorText(e);
    state.denied ||= /\bHTTP (401|403)\b/.test(reason);
    state.issue = state.denied ? "会话列表访问被拒绝，请检查登录状态或访问权限。" : "会话列表刷新失败 · " + reason;
    state.failures++;
    state.retryAt = Date.now() + Math.min(60000, 10000 * 2 ** Math.min(3, state.failures - 1));
    renderSessions();
  }
}
function renderSessions() {
  const list = $("sessions"), notice = $("session-list-status");
  const state = config ? sessionPollState() : null;
  let message = state?.issue || "";
  if (message && !state.denied) {
    if (state.lastSuccess) message += " · 上次成功 " + new Date(state.lastSuccess).toLocaleTimeString();
    message += " · 将自动重试";
  }
  if (notice.textContent !== message) notice.textContent = message;
  notice.hidden = !message;
  list.replaceChildren();
  if (!state || state.denied) return;
  if (!sessions.length) {
    if (state.lastSuccess || !message) list.append(empty(state.lastSuccess ? "当前没有会话。" : "正在读取会话…"));
    return;
  }
  for (const s of sessions) {
    const b = make("button","session" + (s.id === selected ? " current":""));
    b.disabled = !s.alive; b.title = (s.cwd || "") + (s.alive ? "" : " · 已停止");
    b.append(make("i","dot" + (s.alive ? " live":"")),make("span","session-name",liveName(s)),make("small","",(s.harnessName || types[s.type] || s.type || "") + (s.alive ? "" : " · 已停止")));
    b.onclick = () => { $("session-dialog").close(); openTab(s); }; list.append(b);
  }
}
function sessionCaption(session) {
  const name = liveName(session);
  if (session.native) return name;
  const peers = sessions.filter(s => liveName(s) === name).map(s => s.id).sort();
  const index = peers.indexOf(session.id);
  return peers.length > 1 && index >= 0 ? name + " · " + (index + 1) : name;
}
let lastVisibleTab = null;
function measureTabOverflow() {
  const list = $("tabs");
  if (!list.clientWidth) return;
  $("tabs-overflow").hidden = list.scrollWidth <= list.clientWidth + 1;
}
new ResizeObserver(measureTabOverflow).observe($("tabs"));
$("tabs").addEventListener("wheel", e => {
  const list = e.currentTarget;
  if (e.ctrlKey || e.shiftKey || !e.deltaY || list.scrollWidth <= list.clientWidth) return;
  list.scrollLeft += e.deltaY * (e.deltaMode === 1 ? 18 : 1);
  e.preventDefault();
},{passive:false});
action("tabs-overflow", () => {
  const buttons = [...$("tabs").querySelectorAll(".tab")].map(node => {
    const t = tabs.get(node.dataset.sid), b = make("button","",sessionCaption(t.s));
    b.setAttribute("aria-current",String(selected === t.s.id));
    b.onclick = () => { $("tab-list-dialog").close(); selectTab(t); };
    return b;
  });
  $("tab-list-items").replaceChildren(...buttons); show("tab-list-dialog");
});
function renderTabs() {
  const list = $("tabs");
  const remaining = new Map([...list.querySelectorAll(".tab")].map(node=>[node.dataset.sid,node]));
  const ordered = [];
  list.querySelector(".placeholder-tab")?.remove();
  const updateLabel = (t,box) => {
    box.classList.toggle("active",selected === t.s.id);
    box.querySelector(".dot").classList.toggle("live",t.ready);
    const title = box.querySelector(".tab-title"), caption = sessionCaption(t.s);
    title.textContent = caption; title.title = [caption,t.note].filter(Boolean).join("\n");
    title.setAttribute("aria-current",String(selected === t.s.id));
  };
  for (const t of tabs.values()) {
    if (!t.s.native && window.webLayouts?.ownsTab(t.s.id)) continue;
    const existing = remaining.get(t.s.id);
    if (existing) { updateLabel(t,existing); ordered.push(existing); remaining.delete(t.s.id); continue; }
    const box = make("div","tab"), name = make("button","tab-title");
    name.onclick = () => selectTab(t);
    const close = make("button","icon","×"); close.title = t.s.native ? "关闭终端" : "分离会话"; close.setAttribute("aria-label","分离 " + liveName(t.s));
    close.onclick = () => {
      window.webLayouts?.leave();
      const wasActive = selected === t.s.id;
      const other = splitPair?.find(id => id !== t.s.id);
      disposeTab(t);
      if (wasActive) {
        selected = null;
        const next = tabs.get(other) || [...tabs.values()].at(-1);
        if (next) selectTab(next); else { workbench.context(null,true); status(t.s.native ? "终端已关闭" : "已分离，服务器任务继续运行。"); }
      }
      renderSessions(); renderTabs();
    };
    box.dataset.sid = t.s.id;
    box.append(make("i","dot"),name,close); updateLabel(t,box); ordered.push(box);
  }
  for (const node of remaining.values()) node.remove();
  ordered.forEach((box,i)=>{ if(list.children[i]!==box) list.insertBefore(box,list.children[i] || null); });
  if (!list.children.length) list.append(make("span","placeholder-tab",window.webLayouts?.active() ? "网页分屏" : "终端工作区"));
  const active = list.querySelector(".tab.active");
  if (active && lastVisibleTab !== active.dataset.sid) active.scrollIntoView({block:"nearest",inline:"nearest"});
  lastVisibleTab = active?.dataset.sid;
  measureTabOverflow();
  for (const id of ["server-dot","footer-dot"]) $(id).classList.toggle("live",selected ? !!tabs.get(selected)?.ready : !!config);
  $("terminal-host").hidden = !tabs.size; $("welcome").hidden = !!tabs.size;
  $("terminal-host").classList.toggle("split", !!splitPair);
  $("split").disabled = $("split-rows").disabled = tabs.size < 2;
  $("split-three").disabled = tabs.size < 3;
  const focus=tabs.get(selected);
  $("terminal-repaint").disabled=!focus?.ready || !!focus.s.native || !focus.s.alive;
  $("terminal-host").classList.toggle("rows", !!splitPair && layoutKind === "rows");
  $("split").setAttribute("aria-pressed",String(!!splitPair));
  $("split").textContent = splitPair ? "合并视图" : "并排";
  for (const item of tabs.values()) {
    if (!window.webLayouts?.active()) item.surface.hidden = splitPair ? !splitPair.includes(item.s.id) : item.s.id !== selected;
    item.surface.style.order = splitPair ? splitPair.indexOf(item.s.id) : 0;
    item.surface.classList.toggle("focused",item.s.id === selected);
  }
  window.webLayouts?.render();
}
function disposeTab(t) {
  if (splitPair?.includes(t.s.id)) splitPair = null;
  tabs.delete(t.s.id); clearTimeout(t.retry); cancelAnimationFrame(t.fitFrame); t.observer.disconnect();
  const key = t.key; t.key = null; t.ready = false;
  if (key) void invoke("detach",{key}).catch(() => {});
  t.term.dispose(); t.surface.remove();
}
function selectTab(t) {
  window.webLayouts?.select(t);
  if (splitPair && !splitPair.includes(t.s.id)) {
    const slot = splitPair.indexOf(selected);
    splitPair[slot < 0 ? 0 : slot] = t.s.id;
  }
  selected = t.s.id;
  renderTabs(); renderSessions();
  requestAnimationFrame(() => {
    if (tabs.get(selected) !== t) return;
    fitTerminal(t); if (!document.querySelector("dialog[open]")) t.term.focus(); status(t.note);
  });
  workbench.context(t);
}
function send(t, message) {
  if (!t.ready) return;
  const key = t.key;
  t.queue = t.queue.then(() => {
    if (t.key === key && t.ready) return invoke("terminal_input",{key,message});
  }).catch(e => { if (t.key === key && selected === t.s.id) status(errorText(e)); });
}
function reportSize(t) {
  if (!t.ready || !t.mount.clientWidth || !t.mount.clientHeight) return;
  const {cols,rows} = t.term, last = t.sentSize;
  if (last?.key === t.key && last.cols === cols && last.rows === rows) return;
  t.sentSize = {key:t.key,cols,rows}; send(t,{type:"resize",cols,rows});
}
function fitTerminal(t) {
  if (tabs.get(t.s.id) !== t || t.mount.clientWidth < 40 || t.mount.clientHeight < 40) return false;
  const size = t.fit.proposeDimensions();
  if (!size || size.cols < 2 || size.rows < 2) return false;
  if (size.cols !== t.term.cols || size.rows !== t.term.rows) t.fit.fit();
  const paint = [t.mount.clientWidth,t.mount.clientHeight,devicePixelRatio,t.term.options.fontSize,t.term.cols,t.term.rows].join("/");
  if (paint !== t.lastPaint) { t.term.refresh(0,t.term.rows-1); t.lastPaint = paint; }
  reportSize(t); return true;
}
function scheduleFit(t) {
  if (t.fitFrame) return;
  t.fitFrame = requestAnimationFrame(() => {
    t.fitFrame = 0;
    if (tabs.get(t.s.id) !== t) return;
    const visible = fitTerminal(t);
    if (!t.started && (visible || t.s.native)) { t.started = true; connectTab(t); }
  });
}
function refitVisible() {
  for (const t of tabs.values()) if (!t.surface.hidden) scheduleFit(t);
}
window.addEventListener("resize",refitVisible);
document.fonts?.addEventListener("loadingdone",refitVisible);
function connectTab(t) {
  if (tabs.get(t.s.id) !== t || !t.s.alive) return;
  const key = crypto.randomUUID(), output = new Channel();
  t.key = key; t.queue = Promise.resolve(); t.note = "正在接回终端…";
  output.onmessage = packet => {
    if (t.key !== key) return;
    if (packet.type === "ready") {
      t.ready = true; t.delay = 1000; t.note = "已连接 · " + (t.s.native ? (t.s.sftp ? "SFTP" : t.s.profile?.kind === "local" ? "PowerShell" : "SSH") : "Easy 会话");
      fitTerminal(t);
      if (selected === t.s.id) { if (!document.querySelector("dialog[open]")) t.term.focus(); status(t.note); }
      renderTabs();
    } else if (packet.type === "bytes") {
      const bytes = Uint8Array.from(atob(packet.data), ch => ch.charCodeAt(0));
      if(t.s.deployment) desktopDeploy.packet(t,bytes);
      t.term.write(bytes, () => { if (t.key === key) send(t,{type:"painted"}); });
    }
  };
  (t.s.native ? invoke("native_attach",{key,target:t.s.native,sftp:!!t.s.sftp,deployment:t.s.deployment?.spec || null,output}) : invoke("attach",{key,sid:t.s.id,output})).catch(e => { if (t.key === key) t.note = errorText(e); }).finally(() => {
    if (t.key !== key || tabs.get(t.s.id) !== t) return;
    t.ready = false; t.key = null;
    if (t.s.native) { if(t.s.deployment) desktopDeploy.finished(t); t.s.alive = false; if (t.note.startsWith("已连接")) t.note = "终端已退出"; }
    else if (t.s.alive) {
      if (t.note.startsWith("已连接")) t.note = "终端连接已关闭";
      t.note += " · 正在重连";
      t.retry = setTimeout(() => {
        if (tabs.get(t.s.id) !== t || !t.s.alive) return;
        t.term.write("\x18", () => { if (tabs.get(t.s.id) === t) { t.term.reset(); connectTab(t); } });
      },t.delay);
      t.delay = Math.min(15000, t.delay * 2);
    } else { t.note = "会话已停止"; }
    if (selected === t.s.id) status(t.note);
    renderTabs(); void loadSessions();
  });
}
function openTab(s, background = false) {
  if (!background) workbench.page("desk");
  if (tabs.has(s.id)) { if (!background) selectTab(tabs.get(s.id)); return; }
  const surface = make("div","surface");
  $("terminal-host").hidden = false; $("terminal-host").append(surface);
  const term = new Terminal({cursorBlink:true, minimumContrastRatio:4.5, scrollback:5000, rescaleOverlappingGlyphs:true, letterSpacing:0, fontSize:workbench.fontSize(), fontFamily:'"Cascadia Mono",Consolas,"Microsoft YaHei UI",monospace',theme:webLayouts.terminalTheme()});
  const mount = make("div","terminal-mount"); surface.append(mount);
  const fit = new FitAddon.FitAddon(); term.loadAddon(fit); term.open(mount);
  const t = {s,surface,mount,term,fit,ready:false,key:null,delay:1000,note:"正在连接…",queue:Promise.resolve()};
  t.observer = new ResizeObserver(() => scheduleFit(t));
  t.observer.observe(mount); tabs.set(s.id,t);
  surface.addEventListener("focusin", () => { if ((splitPair || webLayouts.onScreen(s.id)) && selected !== s.id) selectTab(t); });
  term.onData(data => send(t,{type:"input",data}));
  term.onResize(() => reportSize(t));
  term.attachCustomKeyEventHandler(ev => {
    if (ev.type !== "keydown" || !ev.ctrlKey || !ev.shiftKey) return true;
    if (ev.code === "KeyC" && term.hasSelection()) { void navigator.clipboard.writeText(term.getSelection()).catch(status); return false; }
    if (ev.code === "KeyV") { void navigator.clipboard.readText().then(v => { if (v && tabs.get(selected) === t) term.paste(v); }).catch(status); return false; }
    return true;
  });
  let remainder = 0;
  term.attachCustomWheelEventHandler(ev => {
    if (s.native || term.modes.mouseTrackingMode !== "none" || ev.ctrlKey) return true;
    const rect = mount.querySelector(".xterm-screen").getBoundingClientRect();
    const height = Math.max(1,rect.height / term.rows);
    const delta = ev.deltaY * (ev.deltaMode === 1 ? 1 : ev.deltaMode === 2 ? term.rows : 1 / height);
    if (delta * remainder < 0) remainder = 0;
    remainder += delta; const whole = Math.trunc(remainder); remainder -= whole;
    const lines = Math.max(-120,Math.min(120,whole));
    const row = Math.max(1,Math.min(term.rows,Math.floor((ev.clientY-rect.top)/height)+1));
    if (lines) send(t,{type:"scroll",lines,row});
    ev.preventDefault(); return false;
  });
  if (!background) selectTab(t);
  scheduleFit(t);
}

function fileSize(n) {
  if (!Number.isFinite(n)) return "—";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n/1024).toFixed(1) + " KiB";
  return (n/1048576).toFixed(1) + " MiB";
}
let entries = [], fileSelection = null, activePreview = null;
function targetNow() { return tabs.get(selected)?.s.native || null; }
function shortPath(path) {
  const parts = (path || "").match(/[^\\/]+[\\/]*/g) || [];
  const separator = path?.includes("\\") ? "\\" : "/";
  return parts.length > 3 ? "…"+separator+parts.slice(-3).join("") : path;
}
function drawFiles() {
  const filter = $("file-filter").value.toLocaleLowerCase();
  const visible = entries.filter(f => f.name.toLocaleLowerCase().includes(filter));
  const rows = visible.map(f => {
    const dir = f.type === "dir", row = make("button","file-row" + (f.path === fileSelection?.path ? " selected" : ""));
    const name = make("span","file-name"); name.append(workbench.icon(dir ? "Folder" : "File"),make("span","file-basename",f.name));
    const mtime = Number(f.mtime);
    row.append(name,make("span","file-size",dir ? "—" : fileSize(f.size)),make("span","file-date",mtime > 0 ? new Date(mtime*1000).toLocaleString("zh-CN",{hour12:false}) : "—"));
    row.title = f.path;
    row.onclick = () => { fileSelection=f; for(const b of $("files").children) b.classList.toggle("selected", b===row); workbench.fileButtons(); };
    const open = () => dir ? loadFiles(f.path) : preview(f);
    row.ondblclick = open; row.onkeydown = e => { if(e.key==="Enter") {e.preventDefault();open();} };
    return row;
  });
  $("files").replaceChildren(...(rows.length ? rows : [empty(entries.length ? "没有匹配的文件" : "目录为空")]));
  $("file-count").textContent = (filter ? visible.length+" / "+entries.length : entries.length)+" 项"; workbench.fileButtons();
}
async function loadFiles(path) {
  const target=targetNow(), id=++fileSeq; if (!config && !target) return;
  try {
    const data=target ? await invoke("browse",{target,path,preview:false}) : await read("files",path);
    if (id !== fileSeq) return;
    const next=data.path || ""; workbench.recordFolder(folder,next);
    folder=next; parent=data.parent ?? null; fileSelection=null;
    $("folder").firstElementChild.textContent=shortPath(folder) || "根目录"; $("folder").title=folder; $("up").disabled=parent===null;
    entries=(data.entries || []).slice().sort((a,b)=>(b.type==="dir")-(a.type==="dir") || a.name.localeCompare(b.name,"zh-CN",{numeric:true}));
    drawFiles();
  } catch(e) { if(id===fileSeq) {entries=[]; fileSelection=null; workbench.fileFailure(); $("files").replaceChildren(empty(errorText(e)));} }
}
async function preview(f) {
  const id=++previewSeq,target=targetNow(); activePreview=null;
  $("preview-title").textContent=f.name; $("preview").textContent="读取中…"; $("preview-meta").textContent="";
  $("preview").hidden=false; $("editor").hidden=true; $("save-edit").hidden=true; $("begin-edit").hidden=true; show("preview-dialog");
  try {
    const d=target ? await invoke("browse",{target,path:f.path,preview:true}) : await read("preview",f.path);
    if (id!==previewSeq) return;
    $("preview").textContent=d.text || ""; $("preview-meta").textContent=[d.encoding,fileSize(f.size ?? d.size),d.truncated?"仅显示文件开头":""].filter(Boolean).join(" · ");
    activePreview={id,path:f.path}; $("begin-edit").hidden=!!target || !!d.truncated;
  } catch(e) {if(id===previewSeq) $("preview").textContent=errorText(e);}
}
function metric(card,label,value,percentage,cls) {
  const row = make("div","pair"); row.append(make("span","",label),make("b","",value)); card.append(row);
  if (Number.isFinite(percentage)) {
    const bar = make("progress",cls); bar.max = 100; bar.value = Math.max(0,Math.min(100,percentage));
    bar.setAttribute("aria-label",label); card.append(bar);
  }
}
function gpuHost(h, expanded) {
  const host = make("section","gpu-host"); host.append(make("div","host-head",h.name || h.addr || "GPU 主机"));
  if (!h.ok) { host.append(make("p","error",h.error || "采样失败")); return host; }
  if (!h.gpus?.length) host.append(empty("未检测到 GPU。"));
  for (const g of h.gpus || []) {
    const card = make("div","gpu-card"), head = make("div","gpu-title");
    head.append(make("span","gpu-index","#"+g.index),make("strong","",g.name || "GPU"));
    card.append(head);
    metric(card,"利用率",Number.isFinite(g.util)?g.util+"%":"—",g.util,"");
    metric(card,"显存",gb(g.mem_used)+" / "+gb(g.mem_total)+" GiB",g.mem_pct,"memory");
    const info = [({idle:"空闲",busy:"运行中",held:"显存占用"})[g.state],Number.isFinite(g.temp)?g.temp+" °C":"",Number.isFinite(g.power)?Math.round(g.power)+" W":""].filter(Boolean);
    if (info.length) card.append(make("div","gpu-extra",info.join(" · ")));
    if (g.procs?.length) {
      const details = make("details"), key = JSON.stringify([h.addr||h.name,g.index]);
      details.dataset.key = key; details.open = expanded.has(key);
      details.append(make("summary","",g.procs.length+" 个进程"));
      for (const p of g.procs) details.append(make("div","gpu-proc",[p.user,gb(p.mem)+" GiB",p.cmd].filter(Boolean).join(" · ")));
      card.append(details);
    }
    host.append(card);
  }
  return host;
}
function gpuTime(timestamp) {
  return new Date(timestamp).toLocaleTimeString("zh-CN",{hour12:false});
}
function renderGpu() {
  const state=gpuState;
  if(!config || targetNow() || state?.generation!==generation)return;
  const panel=$("gpu");
  const expanded=new Set([...panel.querySelectorAll("details[open]")].map(n=>n.dataset.key));
  const nodes=[];
  if(state.message){
    const banner=make("p","gpu-notice",state.message);
    banner.setAttribute("role","status"); nodes.push(banner);
  }
  for(const row of state.rows){
    const host=gpuHost(row.data,expanded);
    if(row.error)host.querySelector(".host-head").after(make("p","gpu-notice",row.error+" · 上次成功 "+gpuTime(row.at)));
    nodes.push(host);
  }
  panel.replaceChildren(...(nodes.length?nodes:[empty("服务端尚未配置 GPU 主机。")]));
  workbench.gpuSample(state.at ? (state.message?"GPU 上次成功 ":"GPU 最近获取 ")+gpuTime(state.at) : "GPU 尚无采样");
}
async function loadGpu(force = false) {
  if (!config || targetNow() || gpuBusy===generation) return;
  if(gpuState?.generation!==generation)gpuState={generation,rows:[],at:0,retryAt:0,failures:0,message:""};
  const state=gpuState, seq=generation;
  if(!force && (Date.now()<state.retryAt || (!state.failures && state.at && Date.now()-state.at<2000)))return;
  gpuBusy=seq;
  try {
    const data=await read("gpu","",force);
    if(seq!==generation)return;
    if(!Array.isArray(data?.hosts))throw Error("服务返回的 GPU 数据格式异常");
    const prior=new Map(state.rows.map(row=>[row.data.addr || row.data.name,row]));
    const at=Date.now();
    state.rows=data.hosts.map(host=>{
      const last=prior.get(host.addr || host.name);
      if(!host.ok && last?.data.ok)return {...last,error:host.error || "主机采样失败"};
      return {data:host,at,error:""};
    });
    Object.assign(state,{at,failures:0,retryAt:0,message:""});
  } catch(e) {
    if(seq!==generation)return;
    const reason=errorText(e), denied=/\bHTTP (401|403)\b/.test(reason), missing=/\bHTTP 404\b/.test(reason);
    if(denied || missing){state.rows=[];state.at=0;}
    state.failures++;
    const delay=denied || missing ? 60 : Math.min(30,5*2**Math.min(state.failures-1,3));
    state.retryAt=Date.now()+delay*1000;
    state.message=denied?"GPU 访问被拒绝，请检查登录状态或访问权限。":missing?"此服务未提供 GPU 接口。":
      reason+"。"+(state.at?"显示上次结果，":"")+delay+" 秒后自动重试。";
  } finally { if(gpuBusy===seq)gpuBusy=null; }
  renderGpu();
}
for (const b of document.querySelectorAll("[data-close]")) b.onclick = () => b.closest("dialog").close();
action("connection-button",() => config ? disconnect() : loginDialog());
action("welcome-action",() => config ? workbench.sessionPicker() : loginDialog());
action("new",() => { const t=tabs.get(selected); if(t?.s.native) workbench.nativeTab(t.s.profile,t.s.sftp); else if(config) createDialog(); else workbench.sessionPicker(); });
action("terminal-repaint",()=>{
  const t=tabs.get(selected);
  if(t?.ready && t.s.alive && !t.s.native)void invoke("detach",{key:t.key}).catch(e=>status(errorText(e)));
});
action("session-refresh",()=>loadSessions(true)); action("gpu-refresh",()=>workbench.refresh(true));
action("file-refresh",()=>loadFiles(folder)); action("up",()=>{ if(parent!==null) void loadFiles(parent); });
function setLayout(kind,count) {
  if (tabs.size<count || !tabs.has(selected)) return;
  window.webLayouts?.leave();
  const same=splitPair?.length===count && layoutKind===kind;
  layoutKind=kind; splitPair=same ? null : [selected,...[...tabs.keys()].filter(id=>id!==selected).slice(0,count-1)];
  selectTab(tabs.get(selected));
}
action("split",()=>setLayout("cols",2)); action("split-rows",()=>setLayout("rows",2)); action("split-three",()=>setLayout("cols",3));
try { $("address").value = localStorage.getItem("vibe-address") || $("address").value; } catch {}
setInterval(() => { if (config && !document.hidden) { void loadSessions(); } },10000);
panelState();
