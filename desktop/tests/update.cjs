// Exercise the portable installer in an isolated writable directory on a real Windows runner.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const crypto=require("node:crypto");
const fs=require("node:fs/promises");
const path=require("node:path");
const os=require("node:os");
const {once}=require("node:events");
const {createInterface}=require("node:readline");
const {until,freePort,devtools}=require("./native.cjs");
const hash=bytes=>crypto.createHash("sha256").update(bytes).digest("hex");

async function attach(port,version){
  return until(async()=>{
    const list=await (await fetch("http://127.0.0.1:"+port+"/json/list")).json();
    const target=list.find(t=>t.type==="page"&&t.url.includes("tauri.localhost"));
    if(!target)return false;
    const client=await devtools(target.webSocketDebuggerUrl);
    if(await client.evaluate("document.documentElement.dataset.clientVersion")===version)return client;
    client.close();return false;
  },"client window "+version,90000);
}
async function closeWindow(client){
  await client.call("Runtime.evaluate",{expression:"setTimeout(()=>document.getElementById('win-close').click(),50); true"}).catch(()=>{});
  client.close();
}
async function closed(port){
  await until(async()=>{try{await fetch("http://127.0.0.1:"+port+"/json/version");return false;}catch{return true;}},"closed previous WebView");
}
// Keep one Easy server alive across the client process replacement. Re-login
// with the same key and read history from that same server-side session.
async function openEasy(client,service){
  await client.evaluate("document.getElementById('nav-terminal').click();document.getElementById('welcome-action').click()");
  await client.evaluate("document.getElementById('address').value="+JSON.stringify("http://127.0.0.1:"+service.port)+
    ";document.getElementById('token').value="+JSON.stringify(service.token)+";document.getElementById('login-form').requestSubmit()");
  await until(()=>client.evaluate("document.getElementById('session-dialog').open && document.querySelector('#sessions .session:not(:disabled)')!==null"),"authenticated Easy sessions");
  await client.evaluate("document.querySelector('#sessions .session:not(:disabled)').click()");
  await until(()=>client.evaluate("selected==='shell-a' && tabs.get(selected)?.ready"),"attach to original Easy terminal");
}
function containsOutput(client,marker){
  return client.evaluate("(()=>{const b=tabs.get(selected)?.term.buffer.active;return b && Array.from({length:b.length},(_,i)=>b.getLine(i)?.translateToString(true)).join(' ').includes("+JSON.stringify(marker)+");})()");
}
async function main(){
  const original=path.resolve(__dirname,"../target/release/easy-vibe-desktop.exe");
  const configured=JSON.parse(await fs.readFile(path.resolve(__dirname,"../tauri.conf.json"),"utf8")).version;
  const version=process.argv[2]==="official" && process.env.EV_UPDATE_BASELINE_VERSION || configured;
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),"Easy Vibe update "));
  const name="My Easy Vibe.exe",exe=path.join(dir,name),port=await freePort();
  const env={...process.env,WEBVIEW2_USER_DATA_FOLDER:path.join(dir,"webview"),
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:"--remote-debugging-port="+port};
  await fs.copyFile(original,exe);
  const fixture=spawn("python",["-u",path.join(__dirname,"service.py"),dir],{stdio:["ignore","pipe","inherit"],windowsHide:true});
  const ready=Promise.race([once(createInterface({input:fixture.stdout}),"line"),once(fixture,"exit").then(()=>{throw Error("Easy fixture ended early");})]);
  const marker="update-"+crypto.randomBytes(6).toString("hex");
  let app=spawn(exe,[],{env}),client;
  const exited=once(app,"exit");
  try {
    client=await attach(port,version);
    const service=JSON.parse((await ready)[0]);
    await openEasy(client,service);
    await client.evaluate("send(tabs.get(selected),{type:'input',data:"+JSON.stringify(marker)+"})");
    await until(()=>containsOutput(client,marker),"terminal active before update");
    await client.evaluate("localStorage.setItem('ev-update-test','keep')");
    if(process.argv[2]==="official"){
      const wanted=process.argv[3],digest=process.argv[4];
      await client.evaluate("document.getElementById('nav-settings').click()");
      await client.evaluate("document.querySelector('.update-action').click()");
      await until(()=>client.evaluate("document.querySelector('.update-action').textContent==='下载更新'"),"official update check",90000);
      await client.evaluate("document.querySelector('.update-action').click()");
      await until(()=>client.evaluate("document.querySelector('.update-action').textContent==='安装并重启'"),"official asset download and SHA-256 check",180000);
      assert.equal(await client.evaluate("tabs.get(selected)?.ready"),true,"terminal remains attached during update download");
      await client.call("Runtime.evaluate",{expression:"setTimeout(()=>document.querySelector('.update-action').click(),50); true"});
      client.close();client=null;await exited;
      client=await attach(port,wanted);
      assert.equal(hash(await fs.readFile(exe)),digest);
      assert.equal(await client.evaluate("localStorage.getItem('ev-update-test')"),"keep");
      await openEasy(client,service);
      await until(()=>containsOutput(client,marker),"prior Easy session history after official upgrade");
      console.log("Verified active Easy terminal reattachment and live GitHub update from",version,"to",wanted,"at original renamed path; saved data retained.");
    }else{
      const incoming=Buffer.concat([await fs.readFile(original),Buffer.from(" update test overlay")]);
      const stage=path.join(dir,".easy-vibe-update-local-test");
      async function helper(bytes){
        await fs.mkdir(stage);await fs.copyFile(exe,path.join(stage,"update-helper.exe"));
        await fs.writeFile(path.join(stage,"verified.exe"),bytes);
        const p=spawn(path.join(stage,"update-helper.exe"),["--apply-desktop-update",name,String(bytes.length),hash(bytes)],{env});
        const done=once(p,"exit");await closeWindow(client);client=null;return (await done)[0];
      }
      assert.equal(await helper(incoming),0);
      client=await attach(port,version);
      assert.equal(hash(await fs.readFile(exe)),hash(incoming));
      assert.equal(await client.evaluate("localStorage.getItem('ev-update-test')"),"keep");
      await openEasy(client,service);
      await until(()=>containsOutput(client,marker),"prior Easy session history after staged update");
      await until(async()=>{try{await fs.access(stage);return false;}catch{return true;}},"completed update cleanup");
      assert.equal(await helper(Buffer.from("not a Windows executable")),2);
      client=await attach(port,version);
      assert.equal(hash(await fs.readFile(exe)),hash(incoming));
      assert.equal(await client.evaluate("localStorage.getItem('ev-update-test')"),"keep");
      console.log("Verified in-place replacement of a running renamed EXE, relaunch and rollback of an unbootable candidate.");
    }
  }finally{
    fixture.kill();
    if(client)await closeWindow(client);
    if(app.exitCode===null)app.kill();
    await closed(port).catch(()=>{});
    await fs.rm(dir,{recursive:true,force:true,maxRetries:8,retryDelay:250}).catch(()=>{});
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
