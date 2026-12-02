// Exercise the packaged WebView2 window, Rust HTTP client, session cookie and WebSocket against a loopback fixture.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const fs = require("node:fs/promises");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {setTimeout:delay} = require("node:timers/promises");

async function until(fn, label, timeout=30000) {
  const deadline = Date.now()+timeout;
  let last;
  do { try { const value=await fn(); if (value) return value; } catch (e) { last=e; } await delay(200); } while (Date.now()<deadline);
  throw Error("Timed out: "+label+(last?" ("+last.message+")":""));
}
async function freePort() {
  const s=net.createServer(); s.listen(0,"127.0.0.1"); await once(s,"listening");
  const port=s.address().port; await new Promise(resolve=>s.close(resolve)); return port;
}
async function devtools(url) {
  const ws=new WebSocket(url); await once(ws,"open"); const pending=new Map(); let seq=0;
  ws.addEventListener("message", e=>{
    const m=JSON.parse(e.data), pair=pending.get(m.id); if (!pair) return;
    pending.delete(m.id); if (m.error) pair.reject(Error(m.error.message)); else pair.resolve(m.result);
  });
  const call=(method,params={})=>new Promise((resolve,reject)=>{
    const id=++seq; pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));
  });
  const evaluate=async expression=>{
    const m=await call("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});
    if (m.exceptionDetails) throw Error(m.exceptionDetails.exception?.description || m.exceptionDetails.text);
    return m.result.value;
  };
  return {call,evaluate,close:()=>ws.close()};
}
async function testSessionPolling({js, wait, click, profile, port, cookie, terminalText}) {
  const reads = async () => (await fetch("http://127.0.0.1:"+port+"/native-test/session-reads",{headers:{cookie}})).json();
  const marker = name => path.join(profile,"sessions-"+name);
  const key = await js("tabs.get(selected).key");
  const healthyStatus = await js("$('status').textContent");
  const cachedRows = await js("$('sessions').childElementCount");

  await fs.writeFile(marker("hold"),"1");
  await js("void loadSessions(true)");
  await until(()=>fs.access(marker("holding")).then(()=>true,()=>false),"list request reaches the slow endpoint");
  // Let the ten-second timer fire while the same request is still pending.
  const heldReads = await reads();
  assert.equal(await js("loadSessions(true) === loadSessions()"),true);
  await delay(10500);
  assert.equal(await reads(),heldReads,"a slow list request is shared across polling ticks");
  const beforeCompletion = await js("sessionPoll.lastSuccess");
  await fs.unlink(marker("hold"));
  await wait("!sessionPoll.pending && sessionPoll.lastSuccess > "+beforeCompletion,"slow list result is applied");

  await fs.writeFile(marker("drop"),"1");
  await js("loadSessions(true)");
  await wait("!$('session-list-status').hidden && $('session-list-status').textContent.includes('上次成功')","dropped HTTP response leaves a scoped stale-list notice");
  assert.equal(await js("$('sessions').childElementCount"),cachedRows);
  assert.equal(await js("$('status').textContent"),healthyStatus);
  assert.equal(await js("tabs.get(selected).key"),key);
  await js("send(tabs.get(selected),{type:'input',data:'poll-link-alive'})");
  await wait(terminalText+".includes('poll-link-alive')","same terminal echoes input during HTTP failure");
  const failedReads = await reads();
  await js("loadSessions()");
  assert.equal(await reads(),failedReads,"background retry observes backoff");

  await js("send(tabs.get(selected),{type:'input',data:'DESKTOP_FIXTURE_CLOSE_SOCKET'})");
  await wait("$('status').textContent.includes('正在重连')","real terminal disconnection remains visible");
  await wait("tabs.get(selected)?.ready && tabs.get(selected).key !== "+JSON.stringify(key)+" && $('status').textContent.includes('已连接')","socket reconnects independently of the failing list");
  await fs.unlink(marker("drop"));
  await wait("$('session-list-status').hidden && $('sessions').childElementCount === "+cachedRows,"automatic list recovery clears the warning");

  await fs.writeFile(marker("forbidden"),"1");
  await click("footer-agents");
  await wait("$('session-list-status').textContent.includes('访问被拒绝') && !$('sessions').childElementCount","permission failure hides cached list actions");
  await fs.unlink(marker("forbidden"));
  await click("session-refresh");
  await wait("$('session-list-status').hidden && $('sessions').childElementCount === "+cachedRows,"manual retry immediately restores the list");
  await js("document.querySelector('#session-dialog [data-close]').click()");
}
async function run() {
  const profile=await fs.mkdtemp(path.join(os.tmpdir(),"easy-vibe-webview-"));
  const service=spawn("python",["-u",path.join(__dirname,"service.py"),profile],{stdio:["ignore","pipe","inherit"],windowsHide:true});
  const sshServer=spawn("python",["-u",path.join(__dirname,"ssh_fixture.py"),profile],{stdio:["ignore","pipe","inherit"],windowsHide:true});
  const sshReady=Promise.race([once(createInterface({input:sshServer.stdout}),"line"),once(sshServer,"exit").then(()=>[])]);

  let app, cdp, peer;
  try {
    const lines=createInterface({input:service.stdout});
    const [serviceInfo]=await Promise.race([once(lines,"line"),once(service,"exit").then(()=>{throw Error("Fixture exited early");})]);
    const {port,address,token,otherKey}=JSON.parse(serviceInfo);
    const debugPort=await freePort();
    app=spawn(path.resolve(__dirname,"../target/release/easy-vibe-desktop.exe"),[],{env:{
      ...process.env, WEBVIEW2_USER_DATA_FOLDER:profile,
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:"--remote-debugging-port="+debugPort
    },windowsHide:false});
    let lastTargets="";
    const target=await until(async()=>{
      if (app.exitCode!==null) throw Error("Window exited "+app.exitCode);
      const list=await (await fetch("http://127.0.0.1:"+debugPort+"/json/list")).json();
      const targets=list.map(t=>[t.type,t.url]);
      if (JSON.stringify(targets)!==lastTargets) { console.log("WebView targets:",targets); lastTargets=JSON.stringify(targets); }
      return list.find(t=>t.type==="page"&&t.url.includes("tauri.localhost"));
    },"WebView2 desktop page",60000);
    cdp=await devtools(target.webSocketDebuggerUrl);
    const js=cdp.evaluate;
    const click=id=>js("document.getElementById("+JSON.stringify(id)+").click()");
    const fill=(id,v)=>js("document.getElementById("+JSON.stringify(id)+").value="+JSON.stringify(v));
    const wait=(expr,label)=>until(()=>js(expr),label);
    await wait("document.getElementById('welcome-action') && typeof config !== 'undefined'","workspace loaded");
    await wait("typeof workbench!=='undefined' && !document.getElementById('host-page').hidden && document.querySelectorAll('.host-row').length===2","host library");
    await js("document.querySelector('#host-page [data-web-layout]').click()");
    await wait("document.getElementById('session-dialog').open && document.getElementById('web-import').disabled && document.getElementById('web-import-state').textContent.includes('Key')","visible layout entry before login with eligibility reason");
    await js("document.querySelector('#session-dialog [data-close]').click()");
    const protectedAddress=address.replace("/forward/","/protected/");
    assert.equal(await js("invoke('probe_service',{address:"+JSON.stringify(protectedAddress)+"}).then(r=>r.state)"),"blocked");
    await click("nav-settings"); await wait("document.querySelector('.version-line')?.textContent.includes(document.documentElement.dataset.clientVersion) && !!document.documentElement.dataset.clientVersion","updater settings initialized");
    await js("document.querySelector('#tools-dialog [data-close]').click()");
    await click("add-host"); await fill("asset-name","Integration node"); await fill("asset-host","node.example");
    await js("document.getElementById('host-form').requestSubmit()");
    await wait("document.querySelectorAll('.host-row').length===3","saved SSH profile");
    await js("document.querySelector('.host-row.selected button').click()");
    await wait("JSON.parse(localStorage.getItem('ev-hosts')).some(h=>h.name==='Integration node'&&h.favorite)","favorite persists");
    await click("view-grid"); await wait("document.getElementById('host-rows').classList.contains('grid')","grid view"); await click("view-list");
    await click("command-search");await fill("palette-query","PowerShell");await js("document.getElementById('palette-query').dispatchEvent(new Event('input'))");
    await js("document.querySelector('#palette-items button').click()");
    await wait("tabs.get(selected)?.s.native && tabs.get(selected).ready && folder.length>1","real local PowerShell and local directory");
    const nativeText="Array.from({length:tabs.get(selected).term.buffer.active.length},(_,i)=>tabs.get(selected).term.buffer.active.getLine(i)?.translateToString(true)).join(' ')";
    await js("send(tabs.get(selected),{type:'input',data:'Write-Output (1234*45)\\r'})");
    await wait(nativeText+".includes('55530')","real PowerShell executes command");
    await wait("document.querySelectorAll('#system-cards .metric-card').length===4","local system counters");
    await click("nav-hosts");
    const hostShot=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../hosts-preview.png"),Buffer.from(hostShot.data,"base64"));
    await js("document.querySelector('.tab.active .icon').click()");
    const sshLine=(await sshReady)[0];assert.ok(sshLine,"SSH fixture started");const ssh=JSON.parse(sshLine);
    await click("add-host");await fill("asset-name","SSH integration");await fill("asset-host","127.0.0.1");
    await fill("asset-user","tester");await fill("asset-port",String(ssh.port));await fill("asset-identity",ssh.identity);await fill("asset-trust",ssh.trust);
    await js("document.getElementById('host-form').requestSubmit()");
    await js("document.querySelector('.host-row.selected').dispatchEvent(new MouseEvent('dblclick'))");
    await wait(nativeText+".includes('OpenSSH integration ready')","Windows OpenSSH authenticated terminal");
    await wait("entries.some(e=>e.name==='ssh-note.txt')","real SFTP directory");
    await js("[...document.querySelectorAll('.file-row')].find(b=>b.textContent.includes('ssh-note.txt')).dispatchEvent(new MouseEvent('dblclick'))");
    await wait("document.getElementById('preview').textContent==='SFTP round trip'","real SFTP file content");
    await js("document.querySelector('#preview-dialog [data-close]').click()");
    await click("file-touch");await fill("name-input","new-remote.txt");await js("document.getElementById('name-form').requestSubmit()");
    await wait("entries.some(e=>e.name==='new-remote.txt')","SFTP create");
    await js("[...document.querySelectorAll('.file-row')].find(b=>b.textContent.includes('new-remote.txt')).click()");
    await click("file-rename");await fill("name-input","renamed.txt");await js("document.getElementById('name-form').requestSubmit()");
    await wait("entries.some(e=>e.name==='renamed.txt')","SFTP rename");
    await js("document.querySelector('.tab.active .icon').click()");
    await click("welcome-action");
    await fill("address",address);await click("service-check");
    await wait("document.getElementById('login-error').textContent.includes('Easy 服务') && !document.getElementById('deploy-dialog').open","existing service offers login without provisioning");
    await fill("token","invalid"); await click("login");
    await wait("document.getElementById('login-error').textContent.includes('401')","reject invalid token");
    await fill("token",token); await click("login");
    await wait("document.querySelector('#sessions .session') && document.querySelectorAll('#system-cards .metric-card').length===4","authenticated system overview");
    await click("footer-gpu");
    await wait("document.querySelectorAll('.gpu-card').length===2","GPU view starts sampling immediately");
    assert.ok((await js("document.getElementById('gpu').innerText")).includes("采样超时"));
    await js("document.querySelector('#sessions .session').click()");
    const terminalText="Array.from({length:tabs.get(selected).term.rows},(_,i)=>tabs.get(selected).term.buffer.active.getLine(i)?.translateToString(true)).join(' ')";
    await wait(terminalText+".includes('研究任务已就绪')","split UTF-8 frames displayed through xterm");
    await cdp.call("Input.insertText",{text:"echo 训练任务"});
    await wait(terminalText+".includes('echo 训练任务')","native terminal input round trip");
    const rows=await fetch("http://127.0.0.1:"+port+"/api/login",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({token})});
    const cookie=rows.headers.get("set-cookie").split(";")[0];
    await testSessionPolling({js,wait,click,profile,port,cookie,terminalText});
    const counts=async()=>(await fetch("http://127.0.0.1:"+port+"/native-test/monitor-counts",{headers:{cookie}})).json();
    const gpuBefore=await counts();
    await js("workbench.refresh(true)");
    const gpuAfter=await counts();
    assert.ok(gpuAfter.gpu>gpuBefore.gpu && gpuBefore.system===gpuAfter.system && gpuAfter.disk===0,"GPU refresh requests only GPU sampling");
    await click("close-monitor");await wait("$('monitor-panel').hidden","monitor closed");
    await js("workbench.refresh(true)");
    assert.deepEqual(await counts(),gpuAfter,"closed monitor issues no sampling requests");
    await click("footer-gpu");
    assert.ok((await (await fetch("http://127.0.0.1:"+port+"/native-test/sizes",{headers:{cookie}})).json()).length,"server received terminal geometry");
    await js("[...document.querySelectorAll('.file-row')].find(b=>b.innerText.includes('日志')).dispatchEvent(new MouseEvent('dblclick'))");
    await wait("document.getElementById('preview').textContent==='epoch 17 · 完成'","encoded text preview path");
    await js("document.querySelector('#preview-dialog [data-close]').click()");
    await click("new"); await fill("kind","codex"); await click("create");
    await wait("selected==='codex-b' && tabs.get(selected).ready && tabs.size===2","new agent terminal");
    await click("split-rows");await wait("document.getElementById('terminal-host').classList.contains('rows')","vertical split");
    await click("split");
    await wait("document.querySelectorAll('.surface:not([hidden])').length===2 && tabs.get('shell-a').term.cols < 100","two live terminal panes refit");
    await js("tabs.get('shell-a').term.focus()");
    await wait("selected==='shell-a'","focus follows split pane");
    await js("tabs.get('codex-b').term.focus()");
    await wait("selected==='codex-b'","return focus to agent pane");
    await js("document.querySelector('.tab.active .icon').click()");
    await wait("selected==='shell-a' && tabs.size===1","detach preserves other tab");
    await wait("document.querySelector('#gpu details[data-key]')","restored GPU context");
    await js("document.querySelector('#gpu details[data-key]').open=true");
    await click("gpu-refresh");
    await wait("gpuBusy===null && document.querySelector('#gpu details[data-key]').open","GPU refresh preserves expanded processes");
    const drop=path.join(profile,"gpu-network-drop"), forbidden=path.join(profile,"gpu-forbidden");
    await fs.writeFile(drop,"1");await click("gpu-refresh");
    await wait("document.querySelector('#gpu .gpu-notice')?.innerText.includes('自动重试') && $('sample').innerText.includes('上次成功') && $('gpu').innerText.includes('87%') && document.querySelector('#gpu details[open]')","transport failure retains and marks last GPU readings and expanded processes");
    await fs.writeFile(path.join(profile,"gpu-recovered"),"1");await fs.unlink(drop);
    await wait("!document.querySelector('#gpu .gpu-notice') && $('gpu').innerText.includes('41%') && $('sample').innerText.includes('最近获取')","polling recovers with a new sample without reconnecting the terminal");
    await fs.writeFile(forbidden,"1");await click("gpu-refresh");
    await wait("document.querySelector('#gpu .gpu-notice')?.innerText.includes('访问被拒绝') && !document.querySelector('.gpu-card')","denied access clears cached GPU data");
    await fs.unlink(forbidden);await click("gpu-refresh");
    await wait("$('gpu').innerText.includes('41%') && document.querySelector('.gpu-card') && !document.querySelector('#gpu .gpu-notice')","manual retry bypasses backoff");
    const png=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../preview.png"),Buffer.from(png.data,"base64"));
    await wait("document.querySelector('#desk [data-web-layout]').textContent.includes('同步网页布局')","toolbar offers same-key layout");
    assert.equal(await js("read('web-layout-import','desktop_other').then(()=>false,()=>true)"),true);
    await js("document.querySelector('#desk [data-web-layout]').click()");
    const screenTab=name=>"[...document.querySelectorAll('#web-screens button')].find(b=>b.textContent.includes("+JSON.stringify(name)+"))";
    await wait("selected==='shell-a' && document.querySelectorAll('.web-grid .surface:not([hidden])').length===2 && document.querySelectorAll('.web-slot').length===2","import four original slots including empty and missing");
    const widths=await js("getComputedStyle(document.getElementById('terminal-host')).gridTemplateColumns.split(' ').map(parseFloat)");
    assert.ok(widths.length===2 && Math.abs(widths[0]/widths[1]-2)<0.03,"preserve 2:1 column ratio");
    await js(screenTab("实验记录")+".click()");
    await wait("!document.getElementById('web-unmaximize').hidden && document.querySelector('.web-slot').textContent.includes('会话已停止')","archived session stays stopped and maximized");
    await click("web-unmaximize");
    await wait("document.querySelectorAll('.web-slot').length===2","unmaximize restores both original slots");
    await js(screenTab("训练工作台")+".click()");
    await click("nav-settings");
    const appearance="document.querySelectorAll('.web-preferences select')";
    await js(appearance+"[0].value='web';"+appearance+"[0].dispatchEvent(new Event('change'))");
    await js(appearance+"[1].value='light';"+appearance+"[1].dispatchEvent(new Event('change'))");
    await js("document.querySelector('#tools-dialog [data-close]').click()");
    await wait("document.documentElement.dataset.ui==='bridge' && document.getElementById('web-tree').innerText.includes('视觉实验') && tabs.get('shell-a').ready && tabs.get('codex-b').ready","web theme keeps live terminals and workspace tree");
    await js(screenTab("四窗实验")+".click()");
    await cdp.call("Emulation.setDeviceMetricsOverride",{width:1200,height:820,deviceScaleFactor:1.5,mobile:false});
    const four="Array.from(document.querySelectorAll('.web-grid .surface:not([hidden])'))";
    await wait(four+".length===4 && ['render-1','render-2','render-3','render-4'].every(id=>tabs.get(id)?.ready)","four separate live sessions");
    assert.equal(await js("new Set("+four+".map(n=>n.dataset.caption)).size"),4);
    assert.equal(await js("document.querySelectorAll('#tabs [data-sid^=render-]').length"),0);
    assert.equal(await js("workbench.fontSize()"),12);
    await click("font-smaller");
    await wait("workbench.fontSize()===11 && [...tabs.values()].every(t=>t.term.options.fontSize===11)","visible font control updates all terminals");
    const fits=four+".every(n=>{const m=n.querySelector('.terminal-mount').getBoundingClientRect(),s=n.querySelector('.xterm-screen').getBoundingClientRect();return s.height>20 && s.bottom<=m.bottom+1 && s.right<=m.right+1;})";
    await wait(fits,"all xterm cells fit below captions at 150% DPI");
    await js("send(tabs.get(selected),{type:'input',data:'DESKTOP_FIXTURE_REDRAW'})");
    const visibleLines="(()=>{const t=tabs.get(selected).term,b=t.buffer.active;return Array.from({length:t.rows},(_,i)=>b.getLine(b.viewportY+i)?.translateToString(true).trim()||'')})()";
    await wait(visibleLines+".filter(l=>l==='最终状态').length===1 && "+visibleLines+".filter(l=>l==='重复日志').length===2 && !"+visibleLines+".some(l=>l.includes('旧状态'))","ANSI overwrite clears old CJK fragments and retains real repeated log visibleLines");
    await click("font-larger");await wait(fits,"larger font refits cells");
    const layoutShot=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../layout-preview.png"),Buffer.from(layoutShot.data,"base64"));
    await cdp.call("Emulation.clearDeviceMetricsOverride");
    await js(screenTab("训练工作台")+".click()");
    await click("nav-settings");
    await js(appearance+"[0].value='desktop';"+appearance+"[0].dispatchEvent(new Event('change'))");
    await js("document.querySelector('#tools-dialog [data-close]').click()");
    await wait("document.getElementById('web-tree').hidden && selected==='shell-a' && document.querySelectorAll('.web-slot').length===2","desktop theme keeps imported panes");
    const marker=path.join(profile,"crowded-workspace");
    await fs.writeFile(marker,"1");
    await js("loadSessions()");
    await js("sessions.filter(s=>s.id.startsWith('desk-')).forEach(s=>openTab(s,true));renderTabs()");
    await js(screenTab("三窗监控")+".click()");
    await cdp.call("Emulation.setDeviceMetricsOverride",{width:1200,height:820,deviceScaleFactor:1.5,mobile:false});
    await js("for(let i=0;i<22;i++)$('resize-files').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown'}))");
    await js("document.querySelector('[data-metric=overview]').click();workbench.refresh(true)");
    await wait("!$('tabs-overflow').hidden && !$('gpu').hidden && $('gpu').querySelectorAll('.gpu-card').length===2 && $('sample').textContent.includes('GPU')","crowded tabs and legacy GPU overview");
    await wait(four+".length===3 && "+fits,"three-pane viewport at 150% scale");
    const readableFiles="document.querySelectorAll('.file-row').length>=6 && $('files').clientHeight>=document.querySelector('.file-row').offsetHeight*3";
    await wait(readableFiles,"shallow saved file dock leaves at least three full rows");
    assert.ok(await js("[...document.querySelectorAll('#tabs .tab-title')].every(b=>b.clientWidth>=55 && b.title.startsWith(b.textContent))"));
    await click("tabs-overflow");
    await js("document.querySelector('#tab-list-items button:last-child').click()");
    await wait("selected==='desk-14' && document.querySelector('.tab.active').getBoundingClientRect().right<=$('tabs').getBoundingClientRect().right+1","picker reveals and selects last tab");
    await js("selectTab(tabs.get('shell-a'))");
    await js(screenTab("三窗监控")+".click()");
    await wait(four+".length===3 && "+fits+" && !$('gpu').hidden && $('gpu').innerText.includes('RTX A6000')","restored three-pane workspace");
    await cdp.call("Emulation.setDeviceMetricsOverride",{width:880,height:570,deviceScaleFactor:1.5,mobile:false});
    await wait(readableFiles+" && "+fits+" && document.documentElement.scrollWidth<=innerWidth","minimum window at high DPI keeps files and terminals usable");
    await cdp.call("Emulation.setDeviceMetricsOverride",{width:1200,height:820,deviceScaleFactor:1.5,mobile:false});
    await wait(fits+" && "+readableFiles,"restore wide docks");
    const legacyBefore=await counts();
    await js("workbench.refresh()");
    assert.equal((await counts()).system,legacyBefore.system,"legacy overview backs off after a missing system endpoint");
    const crowdedShot=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../workspace-preview.png"),Buffer.from(crowdedShot.data,"base64"));
    await js("document.querySelector('[data-metric=disk]').click()");
    const storage="document.querySelector('#disk-cards .volume-card')";
    await wait("$('gpu').hidden && $('sample').textContent.includes('存储最近获取') && "+storage+"?.querySelector('header span').textContent==='/projects'","dedicated multi-mount disk API works without system sampling");
    assert.deepEqual(await js("[..."+storage+".querySelectorAll('dd')].map(n=>n.textContent)"),["2.0 TiB","1.0 TiB","960.0 GiB"]);
    assert.ok(await js("document.querySelectorAll('.volume-current').length===1 && $('disk-cards').innerText.includes('采样超时')"));
    const diskShot=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../storage-preview.png"),Buffer.from(diskShot.data,"base64"));
    const noDisk=path.join(profile,"no-disk-api");
    await fs.writeFile(noDisk,"1");await click("gpu-refresh");
    await wait("$('disk-cards').innerText.includes('未提供存储或系统指标') && !"+storage,"both APIs absent clear the previous disks");
    await fs.unlink(marker);await click("gpu-refresh");
    await wait(storage+"?.querySelector('header span').textContent==='系统盘' && "+storage+".innerText.includes('614.4 GiB')","system-only service fallback");
    await fs.unlink(noDisk);await click("gpu-refresh");
    await wait("document.querySelectorAll('.volume-card').length===3","manual refresh recovers detailed disk view");
    await js("[...tabs.values()].filter(t=>t.s.id.startsWith('desk-')).forEach(disposeTab);renderTabs();loadSessions()");
    await cdp.call("Emulation.clearDeviceMetricsOverride");
    await js(screenTab("训练工作台")+".click()");
    await js(screenTab("桌面标签")+".click()");
    await wait("selected==='shell-a' && !document.querySelector('.web-grid') && tabs.get(selected).ready","return to pre-import desktop");
    // Two authenticated servers deliberately reuse shell-a. The selected host owns all actions.
    peer=spawn("python",["-u",path.join(__dirname,"service.py"),profile,"queue-peer"],{stdio:["ignore","pipe","inherit"],windowsHide:true});
    const [peerInfo]=await Promise.race([once(createInterface({input:peer.stdout}),"line"),once(peer,"exit").then(()=>{throw Error("Queue peer exited early");})]);
    const peerData=JSON.parse(peerInfo),peerAddress="http://127.0.0.1:"+peerData.port;
    await click("nav-tasks");await click("task-add");await fill("task-address",peerAddress);await fill("task-token",peerData.token);await click("task-submit");
    const row=(host,id)=>"[...document.querySelectorAll('.task-row')].find(r=>r.dataset.host==="+JSON.stringify(host)+" && r.dataset.sid==="+JSON.stringify(id)+")";
    const firstAddress=await js("document.getElementById('server-label').dataset.address");
    const peerShell=row(peerAddress,"shell-a"),recovery=row(peerAddress,"resume-c"),original=row(firstAddress,"shell-a");
    await wait("document.querySelectorAll('.task-row[data-sid=shell-a]').length===2","same session ID isolated by host");
    await fill("task-filter","attention");await js("document.getElementById('task-filter').dispatchEvent(new Event('change'))");
    await wait("document.querySelectorAll('.task-row').length===1 && "+peerShell,"attention filter");
    await fill("task-filter","");await js("document.getElementById('task-filter').dispatchEvent(new Event('change'))");
    await js(recovery+".querySelector('button').click()");
    await wait(recovery+"?.textContent.includes('已排队')","recovery submitted only to eligible peer");
    const queueImage=await cdp.call("Page.captureScreenshot",{format:"png"});
    await fs.writeFile(path.resolve(__dirname,"../tasks-preview.png"),Buffer.from(queueImage.data,"base64"));
    await js(peerShell+".querySelector('button').click()");
    await wait(terminalText+".includes('queue peer workspace')","attach to second host with duplicate ID");
    await click("nav-tasks");await wait(original+"?.querySelector('button')?.disabled===false","original task remains available");
    await js(original+".querySelector('button').click()");await wait(terminalText+".includes('training workspace')","return to original host");
    await click("nav-tasks");
    peer.kill();await once(peer,"exit");peer=null;
    await click("task-refresh");await wait("document.querySelector('.task-group>.error') && "+peerShell+"?.querySelector('button')?.disabled","offline peer is stale and cannot accept actions");
    await js(peerShell+".closest('section').querySelector('header button').click()");
    await wait("document.querySelectorAll('.task-group').length===1","disconnect background peer");
    await click("nav-terminal");
    await click("connection-button");
    await wait("tabs.size===0 && document.getElementById('new').disabled && !document.querySelector('.gpu-card')","disconnect clears remote data");
    assert.equal(await js("Object.values(localStorage).some(value=>value.includes("+JSON.stringify(token)+"))"),false);
    for (const [key,reason,suffix=""] of [[otherKey,"尚未绑定"],["","同步需要"],[token,"与当前 Key 的绑定不同","/?layoutDevice=copy_other"]]) {
      await click("welcome-action");await fill("address",address+suffix);await fill("token",key);await click("login");
      await wait("document.getElementById('session-dialog').open && document.getElementById('web-import-state').textContent.includes("+JSON.stringify(reason)+")","same URL rejects layout import without matching key");
      assert.equal(await js("document.getElementById('web-import').disabled && !document.getElementById('web-screens').textContent.includes('训练工作台')"),true);
      assert.equal(await js("read('web-layout-import','desktop_user_research').then(r=>!!r.layout,()=>false)"),false);
      await js("document.querySelector('#session-dialog [data-close]').click()");await click("connection-button");
      await wait("config===null","reset authenticated view");
    }
    async function inspectSource(){
      await click("welcome-action");await fill("address",address.replace("/forward/","/setup/"));await click("login");
      await wait("document.getElementById('deploy-dialog').open","missing service offers verified SSH deployment");
      await js("{const selector=document.getElementById('deploy-profile');selector.value=[...selector.options].find(o=>o.textContent.includes('SSH integration')).value;selector.dispatchEvent(new Event('change'));}");
    }
    await inspectSource();
    await fill("deploy-bind","127.0.0.1");await fill("deploy-port","19443");await js("document.getElementById('deploy-form').requestSubmit()");
    await wait("!document.getElementById('deploy-connect').hidden && !tabs.get(selected).s.alive","existing service result stays actionable after SSH check exits");
    assert.equal(await js("document.getElementById('deploy-confirm').hidden"),true);
    await click("deploy-connect");await fill("address",address.replace("/forward/","/setup/"));await click("login");
    await wait("document.getElementById('login-error').textContent.includes('当前入口未能验证') && !document.getElementById('deploy-dialog').open","existing service never re-enters deployment");
    await fill("address",address+"/?layoutDevice=user_research");await fill("token",token);await click("login");
    await wait("document.getElementById('session-dialog').open && !document.getElementById('web-import').disabled","copied browser URL reaches bound layout through the separate forwarded address");
    assert.equal(await js("JSON.parse(localStorage.getItem('ev-hosts')).find(h=>h.name==='SSH integration').easyUrl"),await js("document.getElementById('server-label').dataset.address"));
    await js("document.querySelector('#session-dialog [data-close]').click()");await click("connection-button");
    await js("document.querySelector('.tab.active .icon').click()");
    await wait("config===null && tabs.size===0","leave completed source check");
    await inspectSource();
    await fill("deploy-bind","127.0.0.1");await fill("deploy-port","18000");
    await js("document.getElementById('deploy-form').requestSubmit()");
    await wait("!document.getElementById('deploy-confirm').hidden && tabs.get(selected).ready","source confirmed absent before installation is offered");
    assert.equal((await js(nativeText)).includes("fixture sudo approval required"),false);
    await click("deploy-confirm");
    await wait(nativeText+".includes('fixture sudo approval required')","SSH deployment waits for interactive authorization");
    assert.equal(await fs.access(path.join(profile,"new-service-token")).then(()=>true,()=>false),false);
    await js("send(tabs.get(selected),{type:'input',data:'approve\\r'})");
    await wait("config!==null && document.getElementById('session-dialog').open","deployment rechecks endpoint and logs in after authorization");
    const generated=await fs.readFile(path.join(profile,"new-service-token"),"utf8");
    assert.equal(await js("Object.values(localStorage).some(value=>value.includes("+JSON.stringify(generated)+"))"),false);
    assert.equal((await js(nativeText)).includes(generated),false);
    console.log("Passed native login, terminal bytes/input/resize, session creation/detach, file preview, GPU refresh and disconnect.");
  } catch (e) {
    if(cdp) {
      const state=await cdp.evaluate(`({active:document.getElementById("server-label").dataset.address,selected,
        status:document.getElementById("status").textContent,feedback:document.getElementById("task-feedback").textContent,
        panels:[...document.querySelectorAll("dialog[open]")].map(d=>d.id),
        rows:[...document.querySelectorAll(".task-row")].map(r=>[r.dataset.host,r.dataset.sid,r.querySelector("button")?.disabled]),
        note:tabs.get(selected)?.note, ready:tabs.get(selected)?.ready,
        text:tabs.has(selected)?Array.from({length:Math.min(8,tabs.get(selected).term.buffer.active.length)},(_,i)=>tabs.get(selected).term.buffer.active.getLine(i)?.translateToString(true)).join("|").slice(0,400):""})`).catch(()=>null);
      console.error("Fixture window state",state);
    }
    throw e;
  } finally {
    cdp?.close(); if(app) app.kill(); service.kill(); sshServer.kill();peer?.kill();
    await fs.rm(profile,{force:true,recursive:true,maxRetries:5,retryDelay:200}).catch(()=>{});
  }
}
if(require.main===module)run().catch(e=>{console.error(e);process.exitCode=1;});
module.exports={until,freePort,devtools};
