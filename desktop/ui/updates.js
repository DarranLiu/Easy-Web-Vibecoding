"use strict";
const desktopUpdates = (() => {
  let version="", newest="", state="idle", message="", total=0, received=0, busy=false;
  function render() {
    const box=document.getElementById("update-box");
    if(!box)return;
    box.querySelector(".version-line").textContent="当前版本 "+(version || "…");
    box.querySelector(".update-message").textContent=message;
    const bar=box.querySelector("progress");bar.hidden=state!=="downloading";bar.max=total || 1;bar.value=received;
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
      message=newest+" 已通过 SHA-256 校验。重启会关闭本机和直接 SSH 终端，服务器上的 tmux 任务会继续。";}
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
    label.append(auto,document.createTextNode("启动时检查更新"));box.append(head,text,bar,act,label);
    queueMicrotask(render);return box;
  }
  invoke("updater_ready").then(info=>{
    version=info.version;document.documentElement.dataset.clientVersion=version;
    if(info.message)status(info.message);
    render();if(localStorage.getItem("ev-update-on-start")==="yes")void check();
  }).catch(e=>{message=errorText(e);render();});
  return {panel};
})();
