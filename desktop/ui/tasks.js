"use strict";
const taskBoard = (() => {
  const list = $("task-list"), feedback = $("task-feedback");
  const hosts = new Map(), pending = new Set();
  const labels = {working:"工作中",idle:"空闲",online:"在线",complete:"本轮已完成",error:"出错",needs_attention:"待处理",
    available:"可恢复",queued:"已排队",restoring:"恢复中",attention:"需检查",offline:"已停止"};
  let inventory = 0, actionBusy = false;
  function phase(s) {
    const recovery = s.continuity?.state;
    if (["queued","restoring","attention"].includes(recovery)) return recovery;
    if (!s.alive) return s.continuity?.eligible ? "available" : "offline";
    return labels[s.activity?.phase] ? s.activity.phase : "online";
  }
  function matches(s, address, name) {
    const text = $("task-search").value.trim().toLowerCase();
    const search = [liveName(s),s.type,s.cwd,s.id,address,name].join(" ").toLowerCase();
    const value=phase(s), filter=$("task-filter").value;
    const groups={attention:["attention","error","needs_attention"],working:["working"],restore:["available","queued","restoring","attention"],offline:["offline","available"]};
    return search.includes(text) && (!filter || groups[filter].includes(value));
  }
  function control(text,fn,disabled=false) {
    const b=make("button","task-action",text); b.disabled=disabled;
    b.onclick=async()=>{try{await fn();}catch(e){feedback.textContent=errorText(e);}};
    return b;
  }
  function render() {
    if ($("tasks-page").hidden) return;
    const groups=[];let count=0;
    const current=config ? $("server-label").dataset.address : null;
    const profiles=workbench.easyProfiles();
    for(const [address,group] of hosts) {
      const name=profiles.find(p=>p.url===address)?.name || address;
      const section=make("section","task-group"), head=make("header","task-group-head");
      const shown=group.items.filter(s=>matches(s,address,name));count+=shown.length;
      const meta=group.error?"刷新失败":group.time?"更新于 "+new Date(group.time).toLocaleTimeString("zh-CN",{hour12:false}):"正在读取";
      head.append(workbench.icon("Server"),make("strong","",name),make("small","",meta),make("span","spacer"));
      if(current===address)head.append(make("small","","当前工作区"));
      else head.append(control("断开",async()=>{await invoke("task_forget",{address});hosts.delete(address);await refresh();},actionBusy));
      section.append(head);
      if(name!==address)section.append(make("small","task-address",address));
      if(group.error)section.append(make("p","error",group.error+(group.time?" · 以下为上次读取结果":"")));
      for(const s of shown) {
        const row=make("div","task-row"),desc=make("div","task-desc"),state=phase(s);
        row.dataset.sid=s.id;row.dataset.host=address;
        desc.append(make("strong","",liveName(s)),make("small","",[s.harnessName||types[s.type]||s.type,s.cwd].filter(Boolean).join(" · ")));
        if(s.continuity?.message && ["attention","restoring","queued"].includes(state))desc.append(make("small","",s.continuity.message));
        const chip=make("span","task-phase",labels[state]);chip.dataset.phase=state;
        row.append(desc,chip);
        const disabled=actionBusy||!!group.error||pending.has(JSON.stringify([address,s.id]));
        if(s.alive)row.append(control(address===current?"接回终端":"切换并接回",()=>attach(address,s.id),disabled));
        else if(s.continuity?.eligible && s.continuity.expected && state==="available"){
          row.append(control("加入恢复队列",()=>restore(address,s),disabled));
        } else row.append(make("span","task-end","—"));
        section.append(row);
      }
      if(!shown.length && !group.error)section.append(empty(group.time?"没有符合条件的任务":"正在读取会话…"));
      groups.push(section);
    }
    $("task-count").textContent=hosts.size+" 台已连接主机 · "+count+" 个会话";
    list.replaceChildren(...(groups.length?groups:[empty("连接 Easy 工作区后，已有的 Agent 和 Shell 会话会出现在这里。")]));
  }
  async function update(address,group) {
    if(group.request)return group.request;
    group.request=(async()=>{
      try{
        const data=await invoke("task_snapshot",{address});
        if(!Array.isArray(data.sessions))throw Error("服务没有返回会话列表");
        group.items=data.sessions;group.time=Date.now();group.error="";
      }catch(e){group.error=errorText(e);}
      finally{group.request=null;if(hosts.get(address)===group)render();}
    })();
    return group.request;
  }
  async function refresh() {
    if($("tasks-page").hidden)return;
    const seq=++inventory;
    render();
    try {
      const addresses=await invoke("task_hosts");if(seq!==inventory)return;
      for(const address of hosts.keys())if(!addresses.includes(address))hosts.delete(address);
      for(const address of addresses)if(!hosts.has(address))hosts.set(address,{items:[],time:0,error:"",request:null});
      render();await Promise.all([...hosts].map(([address,h])=>update(address,h)));
    }catch(e){feedback.textContent=errorText(e);}
  }
  async function restore(address,s) {
    const key=JSON.stringify([address,s.id]);if(pending.has(key))return;
    const group=hosts.get(address);
    pending.add(key);render();feedback.textContent="";
    try{
      await invoke("task_restore",{address,sid:s.id,expected:s.continuity.expected});
      feedback.textContent="已提交恢复；进度由目标主机报告。";
    }finally{
      if(group.request)await group.request;
      await update(address,group);pending.delete(key);render();
    }
  }
  async function attach(address,id) {
    if(actionBusy)return;
    actionBusy=true;render();feedback.textContent="";
    try{
      const data=await invoke("task_snapshot",{address});
      const s=data.sessions.find(item=>item.id===id);
      if(!s?.alive){await refresh();throw Error("此会话已停止");}
      if(!config || $("server-label").dataset.address!==address){
        const cfg=await invoke("task_activate",{address});
        clearWorkspace();config=cfg;panelState();
        workbench.connected(address,false);void loadSessions();
      }
      openTab(s);
    }finally{actionBusy=false;render();}
  }
  action("nav-tasks",()=>{feedback.textContent="";workbench.page("tasks");});
  action("task-refresh",refresh);
  $("task-search").oninput=render;$("task-filter").onchange=render;
  action("task-add",()=>{
    const known=workbench.easyProfiles();$("task-known").replaceChildren(...known.map(h=>new Option(h.name,h.url)));
    $("task-address").value="";$("task-token").value="";$("task-error").textContent="";show("task-login");$("task-address").focus();
  });
  $("task-login").addEventListener("close",()=>{$("task-token").value="";});
  $("task-login-form").onsubmit=async e=>{
    e.preventDefault();if($("task-submit").disabled)return;
    $("task-submit").disabled=true;$("task-error").textContent="";
    const input=$("task-address").value,token=$("task-token").value;
    try{
      const address=await invoke("normalize_address",{address:input});
      const probe=await invoke("probe_service",{address});
      if(!["auth","present"].includes(probe.state))throw Error(probe.detail);
      if(!$("task-login").open)return;
      await invoke("task_watch",{address,token});$("task-login").close();await refresh();
    }catch(err){$("task-error").textContent=errorText(err);}
    finally{$("task-submit").disabled=false;}
  };
  setInterval(()=>{if(!document.hidden && !$("tasks-page").hidden)void refresh();},8000);
  return {refresh};
})();
