"use strict";
const workbench = (() => {
  function stored(key,fallback) {
    try {return JSON.parse(localStorage.getItem("ev-"+key)) ?? fallback;} catch {return fallback;}
  }
  function save(key,value) {localStorage.setItem("ev-"+key,JSON.stringify(value));}
  function icon(name) {
    const glyph=window.lucide?.icons?.[name] || window.lucide?.[name];
    if(glyph && window.lucide.createElement) return window.lucide.createElement(glyph);
    return make("span","",({Folder:"▸",File:"·",Star:"☆",Server:"▤",Terminal:"❯"})[name] || "·");
  }
  function button(label,fn,cls) {const b=make("button",cls,label);b.type="button";b.onclick=fn;return b;}
  function wire(id,fn) {action(id,()=>Promise.resolve().then(fn).catch(e=>status(errorText(e))));}
  const initial=[
    {id:"local",kind:"local",name:"本机 PowerShell",group:"本机",tags:["Windows"],host:"localhost"},
    {id:"easy",kind:"easy",name:"Easy 工作区",group:"工作区",tags:["Agent","GPU"],url:localStorage.getItem("vibe-address") || "http://127.0.0.1:18000"}
  ];
  let hosts=stored("hosts",initial), activeHost=hosts[0]?.id, filter="all", editing=null, waitingProfile=null;
  let grid=stored("host-grid",false), sortAsc=true, metricTab="overview", contextKey=null, epoch=0, busy=null;
  let missingSystem=null;
  let systemMissing=false, systemStamp="", gpuStamp="", sampleHint="尚无采样";
  let diskCache=null, diskStamp="", systemDisk=null;
  let lastSample=null, history={}, pathHistory=[], backNavigation=false, directoryReady=false, currentScreen="hosts";
  let visibleFiles=stored("files-open",true), visibleMonitor=stored("monitor-open",true);
  let fileHeight=stored("file-height",38), monitorWidth=stored("monitor-width",28), editOp=null;
  const protocol=h=>({local:"PowerShell",ssh:"SSH",easy:"Easy 工作区"})[h.kind];
  const address=h=>h.kind==="local"?"localhost":h.kind==="easy"?h.url:(h.user?h.user+"@":"")+h.host+(h.port&&h.port!==22?":"+h.port:"");
  const labelTime=t=>t?new Date(t).toLocaleDateString("zh-CN",{month:"2-digit",day:"2-digit"}):"—";
  const byId=id=>hosts.find(h=>h.id===id);
  const persist=()=>save("hosts",hosts);
  function page(name) {
    const returning=name==="desk" && currentScreen!==name;
    currentScreen=name;
    $("tasks-page").hidden=name!=="tasks";$("nav-tasks").classList.toggle("active",name==="tasks");
    $("desk").hidden=name!=="desk";$("host-page").hidden=name!=="hosts";
    $("nav-hosts").classList.toggle("active",name==="hosts");$("nav-terminal").classList.toggle("active",name==="desk");
    if(name==="hosts") renderHosts();
    else if(name==="tasks")void taskBoard.refresh();
    else for(const t of tabs.values())if(!t.surface.hidden)scheduleFit(t);
    if(returning)queueMicrotask(()=>refresh());
  }
  function listFilter(id,title,count,where,symbol) {
    const b=button("",()=>{filter=id;renderHosts();},filter===id?"active":"");
    b.append(icon(symbol),document.createTextNode(title),make("span","",count));$(where).append(b);
  }
  function hostForm(h) {
    editing=h?.id || null;$("host-form").reset();$("asset-error").textContent="";
    $("host-form-title").textContent=h?"编辑主机":"新建主机";
    for(const [id,v] of Object.entries({name:h?.name,kind:h?.kind || "ssh",host:h?.host,user:h?.user,port:h?.port || 22,identity:h?.identity,trust:h?.known_hosts,endpoint:h?.easyUrl,url:h?.url,group:h?.group,tags:h?.tags?.join(", ")}))
      $("asset-"+id).value=v ?? "";
    typeFields();show("host-dialog");$("asset-name").focus();
  }
  function typeFields() {
    const kind=$("asset-kind").value;
    $("ssh-fields").hidden=kind!=="ssh";$("easy-field").hidden=kind!=="easy";
    $("asset-url").required=kind==="easy";$("asset-host").required=kind==="ssh";
  }
  $("asset-kind").onchange=typeFields;
  $("host-form").onsubmit=async e=>{
    e.preventDefault();const val=k=>$("asset-"+k).value.trim(),kind=val("kind"),prior=byId(editing);
    const h={id:editing || crypto.randomUUID(),kind,name:val("name"),group:val("group") || "未分组",
      tags:[...new Set(val("tags").split(/[,，]/).map(t=>t.trim()).filter(Boolean))],favorite:prior?.favorite,last:prior?.last};
    try {
      if(!h.name)throw Error("请填写显示名称");
      if(kind==="ssh") {Object.assign(h,{host:val("host"),port:Number(val("port")),user:val("user"),identity:val("identity"),known_hosts:val("trust")});
        if(!/^[a-z0-9_.:[\]-]+$/i.test(h.host) || h.host.startsWith("-") || !/^[a-z0-9_.-]*$/i.test(h.user) || h.user.startsWith("-")) throw Error("请检查主机地址与用户名");
        if(val("endpoint"))h.easyUrl=await invoke("normalize_address",{address:val("endpoint")});}
      if(kind==="easy") h.url=await invoke("normalize_address",{address:val("url")});
      hosts=prior?hosts.map(p=>p.id===h.id?h:p):[...hosts,h];persist();activeHost=h.id;filter="all";
      $("host-filter").value="";$("filter-protocol").value="";$("host-dialog").close();renderHosts();
    }catch(err){$("asset-error").textContent=errorText(err);}
  };
  function favorite(h){h.favorite=!h.favorite;persist();renderHosts();}
  function renderHosts() {
    for(const id of ["library-filters","group-list","tag-list"]) $(id).replaceChildren();
    listFilter("all","全部主机",hosts.length,"library-filters","Server");listFilter("fav","收藏",hosts.filter(h=>h.favorite).length,"library-filters","Star");
    listFilter("recent","最近连接",hosts.filter(h=>h.last).length,"library-filters","Clock");
    for(const group of new Set(hosts.map(h=>h.group || "未分组")))listFilter("g:"+group,group,hosts.filter(h=>h.group===group).length,"group-list","Folder");
    for(const tag of new Set(hosts.flatMap(h=>h.tags || [])))listFilter("t:"+tag,tag,hosts.filter(h=>h.tags?.includes(tag)).length,"tag-list","Tag");
    const query=$("host-filter").value.trim().toLowerCase(),kind=$("filter-protocol").value;
    const found=hosts.filter(h=>(!kind||h.kind===kind)&&[h.name,address(h),h.group,...(h.tags || [])].join(" ").toLowerCase().includes(query)&&
      (filter==="all"||filter==="fav"&&h.favorite||filter==="recent"&&h.last||filter==="g:"+h.group||filter.startsWith("t:")&&h.tags?.includes(filter.slice(2))));
    found.sort((a,b)=>filter==="recent"?(b.last || 0)-(a.last || 0):(sortAsc?1:-1)*a.name.localeCompare(b.name,"zh-CN",{numeric:true}));
    if(!found.some(h=>h.id===activeHost))activeHost=found[0]?.id;
    $("hosts-title").textContent=({all:"全部主机",fav:"收藏",recent:"最近连接"})[filter] || filter.slice(2);
    $("hosts-count").textContent=found.length+" 台主机";$("host-columns").hidden=grid;$("host-rows").classList.toggle("grid",grid);
    $("view-grid").classList.toggle("active",grid);$("view-list").classList.toggle("active",!grid);
    $("host-rows").replaceChildren(...found.map(h=>{
      const row=make("div","host-row"+(activeHost===h.id?" selected":""));row.tabIndex=0;row.dataset.id=h.id;
      const name=make("span","host-ident"),star=button("",e=>{e.stopPropagation();favorite(h);},"icon"+(h.favorite?" favorite":""));
      star.append(icon("Star"));star.title=h.favorite?"取消收藏":"收藏主机";star.setAttribute("aria-label",star.title);
      name.append(star,make("strong","",h.name));row.append(name,make("span","host-address",address(h)),make("span","muted",(h.tags || []).join(" · ") || protocol(h)),make("span","host-last",labelTime(h.last)));
      row.onclick=()=>{activeHost=h.id;for(const n of $("host-rows").children)n.classList.toggle("selected",n===row);hostDetail();};
      row.ondblclick=()=>connectHost(h);row.onkeydown=e=>{if(e.target===row&&e.key==="Enter")connectHost(h);};return row;
    }));if(!found.length)$("host-rows").append(empty("没有匹配的主机"));hostDetail();
  }
  function hostDetail(){
    const h=byId(activeHost),el=$("host-detail");el.replaceChildren();$("edit-host").disabled=!h;if(!h)return;
    const chip=make("b","host-chip");chip.append(icon(h.kind==="local"?"Terminal":"Server"));
    const buttons=make("div","detail-actions");buttons.append(button("连接",()=>connectHost(h),"primary"));
    if(h.kind==="ssh")buttons.append(button("交互式 SFTP",()=>connectHost(h,true)),button("Easy 服务",()=>desktopDeploy.fromHost(h)));
    const line=(k,v)=>{const r=make("div","detail-line");r.append(make("span","",k),make("span","",v || "—"));return r;};
    el.append(chip,make("h2","host-detail-title",h.name),make("small","",address(h)),buttons,line("连接类型",protocol(h)),line("分组",h.group),line("标签",h.tags?.join(" · ")),line("上次连接",h.last?new Date(h.last).toLocaleString("zh-CN"):"—"));
    if(h.kind==="ssh"){
      el.append(line("认证",h.identity ? "指定 SSH 私钥文件" : "系统 OpenSSH 配置"));
      if(h.easyUrl)el.append(line("Easy 网页入口",h.easyUrl));
    }
    el.append(button("移除主机",()=>{if(!window.confirm("从本机资料库移除「"+h.name+"」？"))return;hosts=hosts.filter(p=>p.id!==h.id);persist();renderHosts();}));
  }
  function stamp(h){const saved=byId(h.id);if(saved){saved.last=Date.now();persist();}}
  function rememberEasyEndpoint(profile,url){
    const host=byId(profile.id);
    if(!host || host.kind!=="ssh" || host.host!==profile.host || host.port!==profile.port || host.user!==profile.user)return;
    host.easyUrl=url;
    for(const t of tabs.values())if(t.s.profile?.id===host.id)t.s.profile.easyUrl=url;
    persist();if(currentScreen==="hosts")hostDetail();
  }
  function nativeTab(h,sftp=false,deployment=null){
    const target={kind:h.kind,host:h.host || "",user:h.user || "",port:h.port || 22,identity:h.identity || "",known_hosts:h.known_hosts || ""};
    openTab({id:"native-"+crypto.randomUUID(),title:(deployment?"服务检测 · ":sftp?"SFTP · ":"")+h.name,native:target,profile:{...h},sftp,deployment,alive:true,type:h.kind});
  }
  function connectHost(h,sftp=false){
    if(h.kind==="easy"){
      if(config && $("server-label").dataset.address===h.url){page("desk");sessionPicker();return;}
      waitingProfile=h;$("address").value=h.url;loginDialog();return;
    }
    stamp(h);nativeTab(h,sftp);
  }
  function sessionPicker(){show("session-dialog");if(config)void loadSessions();
    if(!config)$("sessions").replaceChildren(button("连接 Easy 工作区",()=>{$("session-dialog").close();loginDialog();},"session"));}
  function connected(addressValue,pick=true){
    if(waitingProfile?.url===addressValue)stamp(waitingProfile);
    waitingProfile=null;$("server-label").dataset.address=addressValue;page("desk");
    context(tabs.get(selected),true);renderTabs();window.webLayouts?.connected();if(pick)sessionPicker();
  }
  wire("add-host",()=>hostForm());wire("edit-host",()=>hostForm(byId(activeHost)));
  $("host-filter").oninput=renderHosts;$("filter-protocol").onchange=renderHosts;
  $("host-columns").firstElementChild.replaceChildren(button("名称 ↕",()=>{sortAsc=!sortAsc;renderHosts();}));
  for(const [id,value] of [["view-grid",true],["view-list",false]])wire(id,()=>{grid=value;save("host-grid",grid);renderHosts();});
  wire("nav-hosts",()=>page("hosts"));wire("nav-terminal",()=>page("desk"));
  for(const id of ["session-picker","tabs-add","footer-agents"])wire(id,sessionPicker);
  wire("local-terminal",()=>{$("session-dialog").close();nativeTab(byId("local")?.kind==="local"?byId("local"):initial[0]);});
  wire("agent-new",()=>{$("session-dialog").close();if(config)createDialog();else loginDialog();});
  function docks() {
    $("file-panel").hidden=$("resize-files").hidden=!visibleFiles;
    $("monitor-panel").hidden=$("resize-monitor").hidden=!visibleMonitor;
    document.documentElement.style.setProperty("--file-height",fileHeight+"%");
    document.documentElement.style.setProperty("--monitor",monitorWidth+"%");
    $("toggle-files").classList.toggle("active",visibleFiles);$("toggle-monitor").classList.toggle("active",visibleMonitor);
  }
  function openFiles(open){visibleFiles=open;save("files-open",open);docks();}
  function openMonitor(open){visibleMonitor=open;save("monitor-open",open);docks();if(open)refresh();}
  wire("toggle-files",()=>openFiles(!visibleFiles));wire("close-files",()=>openFiles(false));
  wire("toggle-monitor",()=>openMonitor(!visibleMonitor));wire("close-monitor",()=>openMonitor(false));
  for(const id of ["nav-files","footer-files"])wire(id,()=>{page("desk");openFiles(true);});
  wire("nav-monitor",()=>{page("desk");openMonitor(true);});wire("footer-gpu",()=>{page("desk");metricPage("gpu");openMonitor(true);});
  wire("expand-files",()=>{fileHeight=fileHeight>=65?38:72;save("file-height",fileHeight);docks();});
  function resizer(id,vertical) {
    const el=$(id), bounds=()=>document.querySelector(vertical?"#working":".docks").getBoundingClientRect();
    const adjust=value=>{
      if(vertical)fileHeight=Math.max(18,Math.min(75,value));else monitorWidth=Math.max(18,Math.min(46,value));docks();
    };
    el.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();el.setPointerCapture(e.pointerId);};
    el.onpointermove=e=>{if(!el.hasPointerCapture(e.pointerId))return;const r=bounds();
      adjust(vertical?(r.bottom-e.clientY)/r.height*100:(r.right-e.clientX)/r.width*100);};
    const persistSize=()=>save(vertical?"file-height":"monitor-width",vertical?fileHeight:monitorWidth);
    el.onpointerup=e=>{if(el.hasPointerCapture(e.pointerId)){el.releasePointerCapture(e.pointerId);persistSize();}};
    el.onkeydown=e=>{const inc=vertical?{ArrowUp:3,ArrowDown:-3}:{ArrowLeft:3,ArrowRight:-3};if(inc[e.key]){e.preventDefault();adjust((vertical?fileHeight:monitorWidth)+inc[e.key]);persistSize();}};
  }
  resizer("resize-files",true);resizer("resize-monitor",false);
  function fileButtons() {
    directoryReady=!!(targetNow()||config)&&$("folder").dataset.loaded==="yes";
    for(const id of ["file-upload","file-mkdir","file-touch"])$(id).disabled=!directoryReady;
    $("file-download").disabled=!fileSelection||fileSelection.type==="dir";$("file-rename").disabled=!fileSelection;
    $("file-copy").disabled=!fileSelection&&!directoryReady;$("file-back").disabled=!pathHistory.length;
  }
  function recordFolder(previous,next){if(directoryReady&&!backNavigation&&previous!==next)pathHistory.push(previous);
    backNavigation=false;$("folder").dataset.loaded="yes";const t=tabs.get(selected);if(t)t.lastDirectory=next;}
  function fileFailure(){backNavigation=false;$("folder").dataset.loaded="no";$("file-count").textContent="读取失败";fileButtons();}
  wire("file-back",async()=>{if(pathHistory.length){backNavigation=true;await loadFiles(pathHistory.pop());}});
  $("file-filter").oninput=drawFiles;
  wire("file-copy",()=>navigator.clipboard.writeText(fileSelection?.path || folder));
  for(const [id,op,label] of [["file-mkdir","mkdir","新建文件夹"],["file-touch","touch","新建文件"],["file-rename","rename","重命名"]]){
    wire(id,()=>{editOp={op,target:targetNow(),path:op==="rename"?fileSelection.path:folder,epoch};
      $("name-title").textContent=label;$("name-input").value=op==="rename"?fileSelection.name:"";$("name-error").textContent="";show("name-dialog");$("name-input").select();});
  }
  $("name-form").onsubmit=async e=>{e.preventDefault();const op=editOp;if(!op||op.epoch!==epoch)return;
    const submit=e.submitter;if(submit)submit.disabled=true;
    try{await invoke("change_file",{op:op.op,target:op.target,path:op.path,name:$("name-input").value,data:"",etag:""});
      if(op.epoch===epoch){$("name-dialog").close();await loadFiles(folder);}}
    catch(err){$("name-error").textContent=errorText(err);}finally{if(submit)submit.disabled=false;}};
  for(const [id,upload] of [["file-upload",true],["file-download",false]])wire(id,async()=>{
    const scope=epoch,path=upload?folder:fileSelection?.path;if(!upload&&!path)return;
    const result=await invoke("transfer",{target:targetNow(),path,upload});if(scope!==epoch||result.cancelled)return;
    status((upload?"上传完成 · ":"下载完成 · ")+result.name);if(upload)await loadFiles(folder);
  });
  wire("begin-edit",async()=>{const p=activePreview;if(!p||p.id!==previewSeq)return;
    try{const data=await read("edit",p.path);if(p.id!==previewSeq)return;p.etag=data.etag;
      $("editor").value=data.text;$("preview").hidden=true;$("editor").hidden=false;$("begin-edit").hidden=true;$("save-edit").hidden=false;$("editor").focus();}
    catch(e){$("preview-meta").textContent=errorText(e);}});
  wire("save-edit",async()=>{const p=activePreview;if(!p||p.id!==previewSeq||!p.etag)return;$("save-edit").disabled=true;
    try{await invoke("change_file",{op:"save",target:null,path:p.path,name:"",data:$("editor").value,etag:p.etag});
      if(p.id===previewSeq){$("preview-dialog").close();status("已保存");await loadFiles(folder);}}
    catch(e){$("preview-meta").textContent=errorText(e);}finally{$("save-edit").disabled=false;}});
  $("preview-dialog").onclose=()=>{previewSeq++;activePreview=null;};
  function context(t,force=false) {
    const key=t?.s.id || (config?"easy:"+generation:"offline");if(!force&&key===contextKey)return;
    desktopDeploy.context(t);contextKey=key;epoch++;fileSeq++;previewSeq++;busy=null;lastSample=null;history={};pathHistory=[];backNavigation=false;
    folder="";parent=null;entries=[];fileSelection=null;activePreview=null;editOp=null;
    for(const id of ["preview-dialog","name-dialog"])if($(id).open)$(id).close();
    $("folder").title=$("folder").firstElementChild.textContent="";$("folder").dataset.loaded="no";$("term-path").textContent="";$("file-filter").value="";$("up").disabled=true;
    $("file-count").textContent="";fileButtons();
    const endpoint = $("server-label").dataset.address;
    let host = "";
    if (config && endpoint) { try { host = new URL(endpoint).host; } catch {} }
    const caption = t ? sessionCaption(t.s) : host || "尚未连接";
    $("server-label").title = $("server-label").textContent = caption;
    $("term-path").textContent=shortPath(t?.s.cwd || ""); $("term-path").title=t?.s.cwd || "";
    $("metric-host").textContent=t?.s.profile?.name || host || "当前主机";
    $("metric-host").title=$("metric-host").textContent;
    status(t?.note || (config ? "已连接 · "+host : "尚未连接"));
    $("metric-os").textContent=t?.s.profile?protocol(t.s.profile):config?"Easy 工作区":"等待连接";
    const checking=!!t?.s.deployment;
    if(diskCache?.generation!==generation)diskCache=null;
    if(missingSystem?.generation!==generation)missingSystem=null;
    systemDisk=null; diskStamp=""; systemMissing=!t?.s.native && !!missingSystem; systemStamp=gpuStamp=""; sampleHint=checking?"服务检测标签":"尚无采样"; metricPage(metricTab);
    const waiting=checking?"切换到主 SSH 标签或连接 Easy 工作区后可查看。":t||config?"读取中…":"连接后显示数据";
    for(const id of ["files","system-cards","gpu","disk-cards"])$(id).replaceChildren(empty(waiting));
    panelState(); if(!t?.s.deployment)renderGpu();
    if((t||config)&&!t?.s.deployment){void loadFiles(t?.lastDirectory ?? t?.s.cwd ?? (t?.s.native?"":config?.defaultDir || ""));void refresh();}
  }
  function metricPage(tab){
    metricTab=tab;for(const b of $("monitor-tabs").children)b.classList.toggle("active",b.dataset.metric===tab);
    const showFallback=tab==="overview" && systemMissing;
    $("system-cards").hidden=tab!=="overview"; $("gpu").hidden=tab!=="gpu" && !showFallback; $("disk-cards").hidden=tab!=="disk";
    const stamp=tab==="disk" ? diskStamp : tab==="gpu" || showFallback ? gpuStamp : systemStamp;
    $("sample").textContent=stamp || sampleHint;
  }
  for(const b of $("monitor-tabs").children)b.onclick=()=>{
    metricPage(b.dataset.metric);
    void refresh();
  };
  const num=Number.isFinite, percent=v=>num(v)?v.toFixed(1)+"%":"—";
  function bytes(n){if(!num(n))return "—";const units=["B","KiB","MiB","GiB","TiB"];let i=0;
    while(n>=1024&&i<units.length-1){n/=1024;i++;}return n.toFixed(i?1:0)+" "+units[i];}
  function chart(canvas,points,color){
    const w=280,h=24;canvas.width=w;canvas.height=h;const ctx=canvas.getContext("2d");
    ctx.strokeStyle="#35353b";ctx.beginPath();ctx.moveTo(0,h-1);ctx.lineTo(w,h-1);ctx.stroke();if(!points.length)return;
    const hi=Math.max(100,...points);ctx.strokeStyle=color;ctx.lineWidth=1.5;ctx.beginPath();
    points.forEach((v,i)=>{const x=w-(points.length-1-i)*w/30-2,y=h-2-Math.max(0,v)/hi*(h-4);
      if(!i)ctx.moveTo(x-1,y);ctx.lineTo(x,y);});ctx.stroke();
  }
  function card(label,value,detail,key,number,color) {
    const node=make("section","metric-card"),head=make("header");head.append(make("span","",label),make("b","",value));node.append(head);
    if(detail)node.append(make("small","",detail));
    if(key){const points=history[key] ||= [];if(num(number)){points.push(number);if(points.length>31)points.shift();}
      const c=make("canvas");node.append(c);chart(c,points,color);}
    return node;
  }
  const sampleTime=()=>new Date().toLocaleTimeString("zh-CN",{hour12:false});
  function volumeCard(mount,current=false){
    const pct=num(mount.used) && mount.size>0 ? 100*mount.used/mount.size : null;
    const node=card(mount.target,percent(pct));
    node.classList.add("volume-card");
    node.querySelector("header span").title=mount.target;
    if(current)node.append(make("small","volume-current","当前工作目录所在盘"));
    if(num(pct)){
      const bar=make("progress"); bar.max=100; bar.value=Math.max(0,Math.min(100,pct));
      bar.setAttribute("aria-label","磁盘使用率"); node.append(bar);
    }
    const values=make("dl","volume-sizes");
    for(const [label,value] of [["总量",mount.size],["已用",mount.used],["可用",mount.avail]]){
      values.append(make("dt","",label),make("dd","",bytes(value)));
    }
    node.append(values);
    const source=[mount.source,mount.fstype].filter(Boolean).join(" · ");
    if(source)node.append(make("small","volume-source",source));
    return node;
  }
  function diskHost(host,cwd){
    const section=make("section","disk-host");
    section.append(make("h3","",host.name || host.addr || "主机"));
    if(!host.ok){section.append(make("p","error",host.error || "磁盘采样失败"));return section;}
    const mounts=Array.isArray(host.mounts)?host.mounts.filter(m=>typeof m?.target==="string" && m.target):[];
    const current=host.addr==="local" && cwd?.startsWith("/") ? mounts.filter(m=>
      m.target===cwd || cwd.startsWith(m.target.replace(/\/$/,"")+"/")
    ).sort((a,b)=>b.target.length-a.target.length)[0] : null;
    if(current)section.append(volumeCard(current,true));
    for(const m of mounts)if(m!==current)section.append(volumeCard(m));
    if(!mounts.length)section.append(empty("此主机未返回可显示的挂载点。"));
    return section;
  }
  function renderDisks(){
    const list=$("disk-cards"), state=diskCache, native=!!targetNow();
    if(native || state?.missing){
      if(systemDisk){
        list.replaceChildren(volumeCard(systemDisk));
        diskStamp=systemStamp;
      }else{
        const hint=systemMissing?"此版本服务未提供存储或系统指标。":systemStamp.startsWith("最近采样")?"系统采样未返回磁盘容量。":systemStamp || "正在读取系统盘…";
        list.replaceChildren(empty(hint));
        diskStamp=systemStamp;
      }
    }else if(state?.hosts){
      const cwd=tabs.get(selected)?.s.cwd || config?.defaultDir;
      const nodes=state.hosts.map(host=>diskHost(host,cwd));
      list.replaceChildren(...(nodes.length?nodes:[empty("服务端没有配置存储监控主机。")]));
      diskStamp=state.stamp;
    }else{
      list.replaceChildren(empty(state?.error || "正在读取磁盘…"));
      diskStamp=state?.error?"存储获取失败":"正在读取磁盘…";
    }
    metricPage(metricTab);
  }
  async function loadDisks(force=false){
    if(!config || targetNow() || !visibleMonitor || metricTab!=="disk")return;
    if(diskCache?.generation!==generation)diskCache={generation,checked:0};
    const state=diskCache;
    if(state.pending || (!force && Date.now()-state.checked<60000)){
      if(!state.rendered || state.rendered!==epoch){renderDisks();state.rendered=epoch;}
      return;
    }
    state.pending=true;
    try{
      const data=await read("disk");
      if(!Array.isArray(data?.hosts))throw Error("无法识别服务返回的存储数据。");
      state.hosts=data.hosts;state.missing=false;state.error="";
      state.stamp="存储最近获取 "+sampleTime();
    }catch(err){
      state.error=errorText(err);state.missing=/\b404\b/.test(state.error);state.hosts=null;
    }finally{
      state.checked=Date.now();state.pending=false;
      if(state===diskCache && state.generation===generation && !targetNow() && config){
        renderDisks(); state.rendered=epoch;
      }
    }
  }
  function gpuSample(stamp){
    gpuStamp=stamp;
    metricPage(metricTab);
  }
  function displaySample(d){
    systemMissing=false;
    const dt=lastSample?d.time-lastSample.time:0, ticks=lastSample?d.cpu_ticks-lastSample.cpu_ticks:0;
    const cpu=num(d.cpu)?d.cpu:(ticks>0?Math.min(100,Math.max(0,(1-(d.idle_ticks-lastSample.idle_ticks)/ticks)*100)):null);
    const mem=d.memory_total>0&&num(d.memory_available)?100*(1-d.memory_available/d.memory_total):null;
    const rate=k=>dt>0&&num(d[k])&&num(lastSample?.[k])&&d[k]>=lastSample[k]?(d[k]-lastSample[k])/dt:null;
    const rx=rate("rx"),tx=rate("tx");$("metric-host").textContent=d.host || $("server-label").textContent;
    $("metric-host").title=$("metric-host").textContent;
    $("metric-os").textContent=[d.os,d.cores?d.cores+" 个逻辑核心":""].filter(Boolean).join(" · ");
    $("system-cards").replaceChildren(card("CPU",percent(cpu),num(cpu)?"利用率":"等待相邻两次采样","cpu",cpu,"#66a5ef"),
      card("内存",percent(mem),bytes(num(mem)?d.memory_total-d.memory_available:null)+" / "+bytes(d.memory_total),"memory",mem,"#a095de"),
      card("网络接收",num(rx)?bytes(rx)+"/s":"—","累计 "+bytes(d.rx),"rx",rx,"#6aa9ba"),
      card("网络发送",num(tx)?bytes(tx)+"/s":"—","累计 "+bytes(d.tx),"tx",tx,"#83b998"));
    systemDisk=d.disk_total>0?{target:"系统盘",size:d.disk_total,used:d.disk_used,avail:d.disk_available}:null;
    if(targetNow()) {
      const expanded=new Set([...$("gpu").querySelectorAll("details[open]")].map(n=>n.dataset.key));
      $("gpu").replaceChildren(...(d.gpu?.hosts?.map(h=>gpuHost(h,expanded)) || [empty("主机尚未提供 GPU 指标。")]));
    }
    systemStamp="最近采样 "+sampleTime(); if(targetNow())gpuStamp=systemStamp;
    if(targetNow() || diskCache?.missing)renderDisks();else metricPage(metricTab);
    lastSample=d;
  }
  function monitorVisible(){
    return visibleMonitor && currentScreen==="desk" && !document.hidden;
  }
  async function refresh(force=false){
    if(!monitorVisible() || tabs.get(selected)?.s.deployment || (!targetNow()&&!config))return;
    const id=epoch;
    if(!targetNow()){
      if(metricTab==="gpu"){await loadGpu(force);return;}
      if(metricTab==="disk"){
        await loadDisks(force);
        if(id!==epoch || !monitorVisible() || metricTab!=="disk" || !diskCache?.missing)return;
      }
      if(!force && missingSystem?.generation===generation && Date.now()<missingSystem.retryAt){
        systemMissing=true;systemStamp="服务未提供系统采样";
        if(metricTab==="disk")renderDisks();
        else{
          if(!$("system-cards").querySelector(".capability-note"))$("system-cards").replaceChildren(make("p","capability-note","系统指标不可用 · GPU 监控"));
          metricPage(metricTab);await loadGpu();
        }
        return;
      }
    }
    if(busy===id)return;busy=id;
    try{const data=await invoke("sample",{target:targetNow()});if(id===epoch){
      if(!targetNow())missingSystem=null;
      displaySample(data);
    }}
    catch(e){if(id===epoch){
      const msg=errorText(e); systemMissing=!targetNow() && /\b404\b/.test(msg);
      if(!targetNow())missingSystem=systemMissing?{generation,retryAt:Date.now()+60000}:null;
      systemStamp=systemMissing?"服务未提供系统采样":"系统采样失败";
      $("system-cards").replaceChildren(make("p",systemMissing?"capability-note":"error",systemMissing?"系统指标不可用 · GPU 监控":msg));
      systemDisk=null;
      if(targetNow() || diskCache?.missing)renderDisks();
      if(targetNow()){$("gpu").replaceChildren(empty(msg));gpuStamp="GPU 获取失败";}
      metricPage(metricTab);
      if(systemMissing && metricTab==="overview" && monitorVisible())void loadGpu(force);
    }}
    finally{if(busy===id)busy=null;}
  }
  setInterval(()=>void refresh(),5000);
  document.addEventListener("visibilitychange",()=>{if(monitorVisible())void refresh();});
  function tools(title,...children){$("tools-title").textContent=title;$("tools-body").replaceChildren(...children);show("tools-dialog");}
  function notes(){const field=make("textarea");field.value=stored("notes","");field.placeholder="记下项目路径、运行参数或排查记录";field.setAttribute("aria-label","本机笔记");
    field.oninput=()=>save("notes",field.value);tools("笔记",field);field.focus();}
  function snippets(){
    const all=stored("snippets",[]),list=make("div"),name=make("input"),code=make("textarea");
    name.placeholder="片段名称";code.placeholder="命令内容";for(const [i,item] of all.entries()){
      const row=make("div","session-actions"),insert=button(item.name,()=>{const t=tabs.get(selected);
        if(!t?.ready){status("请先打开一个终端");return;}send(t,{type:"input",data:item.code.replace(/[\r\n]+$/,"")});$("tools-dialog").close();t.term.focus();},"palette-item");
      insert.disabled=!tabs.get(selected)?.ready;insert.title="插入到当前终端";row.append(insert,button("移除",()=>{all.splice(i,1);save("snippets",all);snippets();}));list.append(row);}
    tools("命令片段",list,name,code,button("保存片段",()=>{if(!name.value.trim()||!code.value.trim())return;
      all.push({name:name.value.trim(),code:code.value});save("snippets",all);snippets();},"primary"));
  }
  function fontSize(){return Math.max(8,Math.min(26,Number(stored("font",12)) || 12));}
  function setFont(value){
    const next=Math.max(8,Math.min(26,Math.round(Number(value)||12)));save("font",next);
    for(const t of tabs.values()){t.term.options.fontSize=next;scheduleFit(t);}
    updateFontControls();
  }
  function updateFontControls(){
    const size=fontSize();$("font-size-value").textContent=size;$("font-smaller").disabled=size<=8;$("font-larger").disabled=size>=26;
  }
  wire("font-smaller",()=>setFont(fontSize()-1));wire("font-larger",()=>setFont(fontSize()+1));updateFontControls();
  function density(value){document.documentElement.dataset.density=value==="standard"?"standard":"compact";}
  density(stored("density","compact"));
  function settings(){
    const label=make("label","","终端字号"),size=make("input");size.type="number";size.min=8;size.max=26;size.value=fontSize();label.append(size);
    const display=make("label","","界面密度"),choice=make("select");choice.add(new Option("紧凑","compact"));choice.add(new Option("标准","standard"));
    choice.value=document.documentElement.dataset.density;display.append(choice);choice.onchange=()=>{save("density",choice.value);density(choice.value);};
    tools("工作台设置",webLayouts.settings(),display,label,button("保存",()=>{setFont(size.value);$("tools-dialog").close();},"primary"),desktopUpdates.panel());
  }
  function palette(){ $("palette-query").value="";paletteResults();show("palette");$("palette-query").focus();}
  function paletteResults(){
    const query=$("palette-query").value.trim().toLowerCase(),note=stored("notes","");
    const items=[...hosts.map(h=>[h.name,protocol(h),()=>connectHost(h),address(h)]),
      ...sessions.filter(s=>s.alive).map(s=>[liveName(s),"Agent / Shell",()=>openTab(s),s.cwd]),
      ...[...tabs.values()].filter(t=>t.s.native).map(t=>[liveName(t.s),"已打开",()=>openTab(t.s),""]),
      ...stored("snippets",[]).map(s=>[s.name,"命令片段",snippets,s.code]),
      ["主机管理","页面",()=>page("hosts")],["新建主机","操作",()=>hostForm()],["笔记","本机",notes,note],["工作台设置","操作",settings]];
    const found=items.filter(([name,type,,extra])=>[name,type,extra].join(" ").toLowerCase().includes(query));
    $("palette-items").replaceChildren(...found.slice(0,60).map(([name,type,fn])=>{const b=button("",()=>{$("palette").close();fn();},"palette-item");
      b.append(make("span","",name),make("small","",type));return b;}));if(!found.length)$("palette-items").append(empty("没有匹配项"));
  }
  $("palette-query").oninput=paletteResults;$("palette-query").onkeydown=e=>{if(e.key==="Enter")$("palette-items").querySelector("button")?.click();
    else if(e.key==="ArrowDown")$("palette-items").querySelector("button")?.focus();};
  wire("command-search",palette);wire("nav-search",palette);wire("nav-notes",notes);wire("nav-snippets",snippets);wire("nav-settings",settings);
  let findAt=-1,findTerm="",findQuery="";
  wire("term-search",()=>{$("terminal-find").hidden=false;$("find-text").focus();$("find-text").select();});
  function findNext(){const t=tabs.get(selected),q=$("find-text").value.toLocaleLowerCase();if(!t||!q)return;
    if(findTerm!==selected||findQuery!==q){findAt=-1;findTerm=selected;findQuery=q;}
    const buf=t.term.buffer.active;for(let n=1;n<=buf.length;n++){const i=(findAt+n)%buf.length;
      const col=buf.getLine(i)?.translateToString(true).toLocaleLowerCase().indexOf(q) ?? -1;
      if(col>=0){findAt=i;t.term.scrollToLine(i);t.term.select(col,i,q.length);return;}}status("终端中没有匹配文字");}
  wire("find-next",findNext);wire("find-close",()=>{$("terminal-find").hidden=true;tabs.get(selected)?.term.focus();});
  $("find-text").onkeydown=e=>{if(e.key==="Enter")findNext();if(e.key==="Escape")$("find-close").click();};
  document.addEventListener("keydown",e=>{if(e.ctrlKey&&e.code==="KeyK"){e.preventDefault();if(!$("palette").open)palette();}
    if(e.ctrlKey&&e.shiftKey&&e.code==="KeyF"&&!$("desk").hidden){e.preventDefault();$("term-search").click();}});
  for(const id of ["min","max","close"])wire("win-"+id,()=>invoke("window_action",{op:id}));
  document.querySelector(".titlebar").onmousedown=e=>{if(e.button===0&&!e.target.closest("button")){
    void invoke("window_action",{op:e.detail===2?"max":"drag"}).catch(status);}};
  for(const node of document.querySelectorAll("[data-symbol]"))node.replaceWith(icon(node.dataset.symbol));
  docks();metricPage(metricTab);page("hosts");fileButtons();
  return {easyProfiles:()=>hosts.filter(h=>h.kind==="easy"),page,connected,context,sessionPicker,nativeTab,rememberEasyEndpoint,sshProfiles:()=>hosts.filter(h=>h.kind==="ssh"),icon,fontSize,refresh,gpuSample,recordFolder,fileFailure,fileButtons};
})();
