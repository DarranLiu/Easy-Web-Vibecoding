"use strict";
const desktopUpdates = (() => {
  let version="", newest="", state="idle", message="", total=0, received=0, busy=false;
  function render() {
    const box=document.getElementById("update-box");
    if(!box)return;
    box.querySelector(".version-line").textContent="当前版本 "+(version || "…");
    box.querySelector(".update-message").textContent=message;
    const bar=box.querySelector("progress");bar.hidden=state!=="downloading";bar.max=total || 1;bar.value=received;
    const live=[...tabs.values()].filter(t=>t.s.alive);
    const native=live.filter(t=>t.s.native).length, remote=live.length-native;
    const notes=[];
    if(remote)notes.push(remote+" 个 Easy 终端可在重启后登录原服务接回，远端 tmux 任务继续运行。");
    if(native)notes.push(native+" 个本机或直接 SSH 终端将在重启时断开。");
    box.querySelector(".update-sessions").textContent=notes.join(" ");
    box.querySelector(".update-later").hidden=state!=="ready" || live.length===0;
    const primary=box.querySelector(".update-action");
    primary.disabled=busy || !version;
    primary.textContent=({available:"下载更新",downloading:"正在下载…",ready:"安装并重启",installing:"正在重启…",checking:"检查中…"})[state] || "检查更新";
    $("nav-settings").classList.toggle("update-available",["available","ready"].includes(state));
  }
  async function check() {
    if(busy)return;busy=true;state="checking";message="正在连接项目的 GitHub Releases…";render();
    try {
      const info=await invoke("check_update");version=info.current;newest=info.latest;total=info.size;
      state=info.available?"available":"current";
      message=info.available?"发现 "+newest+" · "+fileSize(total):"当前已是最新版本。";
      $("nav-settings").classList.toggle("update-available",info.available);
    } catch(e){state="error";message=errorText(e);}
    finally{busy=false;render();}
  }
  async function download(){
    busy=true;state="downloading";received=0;message="正在从官方发布页下载…";render();
    const progress=new Channel();progress.onmessage=p=>{received=p.received;total=p.total;message=fileSize(received)+" / "+fileSize(total);render();};
    try{newest=await invoke("download_update",{progress});state="ready";
      message=newest+" 已通过 SHA-256 校验，可选择重启时间。";}
    catch(e){state="available";message=errorText(e);}finally{busy=false;render();}
  }
  async function install(){
    busy=true;state="installing";message="正在准备替换客户端并重新启动…";render();
    try{await invoke("install_update");}catch(e){state="ready";message=errorText(e);busy=false;render();}
  }
  function panel() {
    const box=make("section","update-box");box.id="update-box";
    const head=make("div","dialog-head");head.append(make("h3","","客户端更新"),make("small","version-line"));
    const text=make("p","update-message"),bar=make("progress"),act=make("button","update-action");
    act.type="button";act.onclick=()=>{if(!busy)void(state==="ready"?install():state==="available"?download():check());};
    const label=make("label","update-auto"),auto=make("input");auto.type="checkbox";auto.checked=localStorage.getItem("ev-update-on-start")==="yes";
    auto.onchange=()=>localStorage.setItem("ev-update-on-start",auto.checked?"yes":"no");
    const sessions=make("p","update-sessions"),later=make("button","update-later","回到终端，稍后重启");
    later.type="button";later.hidden=true;later.onclick=()=>{$("tools-dialog").close();workbench.page("desk");};
    label.append(auto,document.createTextNode("启动时检查更新"));box.append(head,text,sessions,bar,act,later,label);
    queueMicrotask(render);return box;
  }
  action("footer-update",()=>{
    $("nav-settings").click();document.getElementById("update-box")?.scrollIntoView({block:"nearest"});
  });
  invoke("updater_ready").then(info=>{
    version=info.version;document.documentElement.dataset.clientVersion=version;
    if(info.message)status(info.message);
    render();if(localStorage.getItem("ev-update-on-start")==="yes")void check();
  }).catch(e=>{message=errorText(e);render();});
  return {panel};
})();
