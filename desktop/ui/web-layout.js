"use strict";

window.webLayouts = (() => {
  const root = document.documentElement;
  const systemDark = matchMedia("(prefers-color-scheme: dark)");
  let theme = localStorage.getItem("ev-shell-theme") === "web" ? "web" : "desktop";
  let tone = localStorage.getItem("ev-web-tone") || "system";
  let offer = null, message = "", busy = false, request = 0;
  let screens = [], screen = null, previous = null, groups = [], treeSignature = "";
  const phases = {online:"在线", offline:"已停止", idle:"就绪", working:"处理中", needs_attention:"需要处理", complete:"已完成", error:"出错"};
  const validId = value => typeof value === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(value);

  function terminalTheme() {
    if (theme === "desktop") return {background:"#171719",foreground:"#dedee2",cursor:"#e0e3e8",selectionBackground:"#384c66"};
    return root.dataset.theme === "dark"
      ? {background:"#151517",foreground:"#efeeec",cursor:"#e8a33d",selectionBackground:"#35485d"}
      : {background:"#fafafa",foreground:"#242426",cursor:"#986313",selectionBackground:"#cbdff3"};
  }
  function appearance() {
    root.dataset.ui = theme === "web" ? "bridge" : "desktop";
    root.dataset.theme = tone === "system" ? (systemDark.matches ? "dark" : "light") : tone;
    $("web-tree").hidden = theme !== "web";
    for (const t of tabs.values()) t.term.options.theme = terminalTheme();
    renderTabs();
  }
  function settings() {
    const box = make("div","web-preferences");
    function choice(text, value, options, change) {
      const label = make("label","",text), input = make("select");
      for (const [key,name] of options) input.add(new Option(name,key));
      input.value = value; input.onchange = () => change(input.value); label.append(input); box.append(label);
      return label;
    }
    choice("工作台外观",theme,[["desktop","桌面工作台"],["web","网页工作台"]],value => {
      theme = value; localStorage.setItem("ev-shell-theme",theme); colors.hidden = theme !== "web"; appearance();
    });
    const colors = choice("网页版配色",tone,[["system","跟随系统"],["light","浅色"],["dark","深色"]],value => {
      tone = value; localStorage.setItem("ev-web-tone",tone); appearance();
    });
    colors.hidden = theme !== "web";
    return box;
  }
  function controls() {
    const eligible = !!(config && offer && !busy);
    const hint = config ? message : "连接 Easy 工作区并使用网页版相同的访问 Key 登录后可同步。";
    $("web-import").disabled = !eligible;
    $("web-import-state").textContent = hint;
    for (const entry of document.querySelectorAll("[data-web-layout]")) {
      entry.querySelector("span").textContent = eligible ? "同步网页布局" : "网页布局";
      entry.title = hint || "查看网页布局同步状态";
      entry.classList.toggle("available",eligible);
    }
    $("web-check").hidden = !config || busy;
  }
  function reset() {
    request++; offer = null; screens = []; screen = null; previous = null; groups = [];
    busy = false; message = ""; treeSignature = "";
    $("web-tree-search").value = ""; delete $("web-screens").dataset.signature; $("web-screens").replaceChildren();
    $("web-tree-list").replaceChildren(); $("web-screen-bar").hidden = true;
    clearGrid(); controls();
  }
  async function check() {
    if (!config) return;
    const seq = ++request, host = generation;
    offer = null; busy = true; message = "正在检查当前 Key 的网页布局…"; controls();
    try {
      const result = await read("web-layout-offer");
      if (seq !== request || host !== generation) return;
      offer = result.available ? result.device : null;
      message = offer ? "已找到此 Key 绑定的网页布局。" : result.reason;
    } catch (error) {
      if (seq === request && host === generation) {
        const reason = errorText(error);
        message = reason.includes("HTTP 404") ? "当前 Easy 服务未提供按 Key 读取布局的接口。请核对网页版所连接的服务及其版本。" : "无法读取布局绑定 · " + reason;
      }
    } finally {
      if (seq === request && host === generation) { busy = false; controls(); }
    }
  }
  function unpack(layout) {
    const source = Array.isArray(layout.screens) ? layout.screens : [{...layout,id:"screen1",name:"屏幕1"}];
    if (layout.screenSchema !== 1 || !source.length || source.length > 16) throw Error("网页布局版本或屏幕数量无效。");
    const ids = new Set();
    const result = source.map(s => {
      if (!s || !validId(s.id) || ids.has(s.id) || typeof s.name !== "string" || !s.name.trim() || s.name.length > 80 ||
          !Array.isArray(s.panes) || s.panes.length > 4 || s.panes.some(id => id !== null && !validId(id)) ||
          !["auto","row","col"].includes(s.direction)) throw Error("网页屏幕数据不完整。");
      ids.add(s.id);
      return {id:s.id,name:s.name,panes:[...s.panes],active:s.panes.includes(s.active) ? s.active : s.panes.find(Boolean) || null,
        direction:s.direction,ratios:s.ratios || {},maximized:Number.isInteger(s.maximized) && s.maximized >= 0 && s.maximized < s.panes.length ? s.maximized : null};
    });
    if (Array.isArray(layout.screens) && !ids.has(layout.activeScreen)) throw Error("网页布局缺少当前屏幕。");
    return result;
  }
  async function importLayout() {
    if (!offer || busy || !config) return;
    const expected = offer, seq = ++request, host = generation;
    busy = true; message = "正在读取屏幕与会话…"; controls();
    try {
      const [result,data] = await Promise.all([read("web-layout-import",expected),read("sessions")]);
      if (seq !== request || host !== generation) return;
      if (!result.available || result.device !== expected) throw Error(result.reason || "当前 Key 的布局绑定已变化。");
      const next = unpack(result.layout);
      if (!Array.isArray(data.sessions)) throw Error("无法读取当前服务的会话。");
      sessionsSeq++; sessions = data.sessions; screens = next;
      if ($("session-dialog").open) $("session-dialog").close();
      activate(next.find(s => s.id === result.layout.activeScreen) || next[0]);
      message = "已同步 " + screens.length + " 个屏幕。"; status(message);
    } catch (error) {
      if (seq === request && host === generation) { offer = null; message = errorText(error); }
    } finally {
      if (seq === request && host === generation) { busy = false; controls(); }
    }
  }
  function activate(next) {
    if (!screen) previous = {id:selected,split:splitPair?.slice(),kind:layoutKind};
    screen = next; splitPair = null;
    for (const id of screen.panes) {
      const session = sessions.find(s => s.id === id);
      if (session?.alive && !tabs.has(id)) openTab(session,true);
    }
    const id = screen.maximized === null ? screen.active : screen.panes[screen.maximized];
    const t = tabs.get(id);
    selected = t && !t.s.native && t.s.alive ? id : null;
    workbench.page("desk"); renderTabs(); renderSessions(); workbench.context(tabs.get(selected));
    requestAnimationFrame(() => { const focused = tabs.get(selected); if (focused && !focused.surface.hidden) focused.term.focus(); });
  }
  function leave() {
    if (!screen) return;
    screen = null; splitPair = null; clearGrid();
  }
  function freeTabs() {
    if (!screen) return;
    leave();
    const saved = previous; previous = null;
    const next = tabs.get(saved?.id) || tabs.get(selected) || [...tabs.values()].at(-1);
    if (saved?.split?.every(id => tabs.has(id))) { splitPair = saved.split; layoutKind = saved.kind; }
    if (next) selectTab(next);
    else { selected = null; renderTabs(); renderSessions(); workbench.context(null); }
  }
  function select(t) {
    if (!screen) return;
    const index = screen.panes.indexOf(t.s.id);
    if (index < 0 || t.s.native) { leave(); return; }
    if (screen.maximized !== null && screen.maximized !== index) screen.maximized = null;
    screen.active = t.s.id;
  }
  function clearGrid() {
    const host = $("terminal-host"); host.classList.remove("web-grid");
    host.style.removeProperty("grid-template-rows"); host.style.removeProperty("grid-template-columns");
    host.querySelectorAll(".web-slot").forEach(node => node.remove());
    for (const t of tabs.values()) { t.surface.style.removeProperty("grid-area"); delete t.surface.dataset.caption; }
  }
  function track(ratios,count) {
    return Array.from({length:count},(_,i) => {
      const value = ratios?.[i]; return "minmax(0," + (Number.isFinite(value) && value >= .05 && value <= 20 ? value : 1) + "fr)";
    }).join(" ");
  }
  function grid() {
    const host = $("terminal-host");
    host.hidden = false; $("welcome").hidden = true; host.classList.add("web-grid");
    const count = Math.max(1,screen.panes.length), max = screen.maximized !== null;
    const row = innerWidth > 560 && (screen.direction === "row" || (screen.direction === "auto" && innerWidth >= 1024 && host.clientWidth >= 480));
    const cols = max || !row || count === 1 ? 1 : 2, rows = max ? 1 : Math.ceil(count / cols);
    host.style.gridTemplateColumns = track(screen.ratios.cols,cols); host.style.gridTemplateRows = track(screen.ratios.rows,rows);
    const positions = new Map();
    (screen.panes.length ? screen.panes : [null]).forEach((id,i) => {
      if (max && i !== screen.maximized) return;
      const area = max ? "1 / 1" : cols === 2 && count === 3 ? ["1 / 1 / 3 / 2","1 / 2","2 / 2"][i] :
        (Math.floor(i / cols) + 1) + " / " + (i % cols + 1);
      const session = sessions.find(s => s.id === id), t = tabs.get(id);
      if (session?.alive && t && !t.s.native) positions.set(id,{area,caption:sessionCaption(session)});
      else {
        const slot = make("div","web-slot");
        slot.append(make("strong","",session ? liveName(session) : id || (screen.panes.length ? "空窗格" : "空屏幕")),
          make("small","",id ? (session ? "会话已停止" : "会话已移除") : ""));
        slot.classList.toggle("focused",!!id && screen.active === id);
        slot.style.gridArea = area; host.append(slot);
      }
    });
    for (const t of tabs.values()) {
      const cell = positions.get(t.s.id); t.surface.hidden = !cell;
      if (cell) { t.surface.style.gridArea = cell.area; t.surface.dataset.caption = cell.caption; }
    }
  }
  function screenButtons() {
    const strip = $("web-screens");
    const signature = JSON.stringify([theme,screen?.id,screens.map(s=>[s.id,s.name,s.panes.length])]);
    $("web-unmaximize").hidden = !screen || screen.maximized === null;
    if (signature === strip.dataset.signature) return;
    const prior = strip.scrollLeft;
    strip.dataset.signature = signature; strip.replaceChildren();
    $("web-screen-bar").hidden = !screens.length && theme !== "web";
    function tab(name,active,go,count) {
      const b = make("button"); b.append(make("span","screen-name",name)); b.title=name; b.type = "button"; b.setAttribute("role","tab"); b.setAttribute("aria-selected",String(active));
      if (count !== undefined) b.append(make("small","",String(count)));
      b.onclick = go; strip.append(b);
    }
    tab("桌面标签",!screen,freeTabs);
    for (const item of screens) tab(item.name,screen === item,() => activate(screens.find(s=>s.id===item.id)),item.panes.length);
    strip.scrollLeft=prior;
    strip.querySelector('[aria-selected="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
  }
  function tree() {
    if (theme !== "web") return;
    const filter = $("web-tree-search").value.trim().toLowerCase();
    const signature = JSON.stringify([groups,sessions.map(s => [s.id,liveName(s),s.cwd,s.alive,s.activity?.phase]),selected,filter]);
    if (treeSignature === signature) return;
    treeSignature = signature;
    const list = $("web-tree-list"), closed = new Set([...list.querySelectorAll("details:not([open])")].map(n => n.dataset.group));
    const seen = new Set(), nodes = [];
    function add(group,name,items) {
      const entries = items.filter(s => (liveName(s)+" "+(s.cwd || "")).toLowerCase().includes(filter));
      if (!entries.length) return;
      const box = make("details","web-group"); box.dataset.group = group; box.open = !!filter || !closed.has(group);
      box.append(make("summary","",name));
      for (const s of entries) {
        const b = make("button",s.id === selected ? "current" : ""); b.disabled = !s.alive;
        b.append(make("span","",liveName(s)),make("small","",phases[s.activity?.phase] || (s.alive ? "在线" : "已停止")));
        b.title = s.cwd || ""; b.onclick = () => openTab(s); box.append(b);
      }
      nodes.push(box);
    }
    for (const g of groups) {
      const members = (Array.isArray(g.members) ? g.members : []).map(id => sessions.find(s => s.id === id)).filter(Boolean);
      for (const s of members) seen.add(s.id);
      add(g.id,g.name,members);
    }
    const directories = new Map();
    for (const s of sessions.filter(s => !seen.has(s.id))) {
      const dir = s.cwd || "未分组"; if (!directories.has(dir)) directories.set(dir,[]); directories.get(dir).push(s);
    }
    for (const [dir,items] of directories) add(dir,dir.split("/").filter(Boolean).pop() || dir,items);
    list.replaceChildren(...(nodes.length ? nodes : [empty(config ? "没有匹配的会话" : "连接 Easy 工作区后显示会话")]));
  }
  function render() {
    screenButtons(); tree();
    if (screen) {
      $("terminal-host").querySelectorAll(".web-slot").forEach(n => n.remove());
      grid();
    }
  }
  function connected() {
    const host = generation;
    void check();
    read("workspaces").then(data => {
      if (host === generation && Array.isArray(data.workspaces)) { groups = data.workspaces; tree(); }
    }).catch(() => {});
  }
  for (const entry of document.querySelectorAll("[data-web-layout]")) entry.onclick = async () => {
    if (!config && desktopDeploy.useExisting(tabs.get(selected))) return;
    if (config && offer && !busy) {
      await importLayout();
      if (config && !offer && !busy) workbench.sessionPicker();
    } else {
      workbench.sessionPicker();
      controls();
    }
  };
  action("web-import",importLayout); action("web-check",check);
  action("web-unmaximize",() => { if (screen) { screen.maximized = null; activate(screen); } });
  $("web-tree-search").oninput = tree;
  systemDark.addEventListener("change",appearance);
  new ResizeObserver(() => { if (screen) render(); }).observe($("terminal-host"));
  controls(); appearance(); render();
  return {settings,terminalTheme,reset,connected,render,select,leave,active:() => !!screen,ownsTab:id => !!screen && screens.some(s => s.panes.includes(id)),onScreen:id => !!screen?.panes.includes(id)};
})();
