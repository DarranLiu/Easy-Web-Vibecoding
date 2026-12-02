"use strict";
const desktopDeploy = (() => {
  let pageProbe=0, loginProbe=0, background=null, wizard=null;
  const newToken=()=>Array.from(crypto.getRandomValues(new Uint8Array(32)),n=>n.toString(16).padStart(2,"0")).join("");
  const nonce=()=>crypto.randomUUID().replaceAll("-","");
  const isPrivate=h=>/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)/.test(h)||/^(fc|fd|fe[89ab])/i.test(h)&&h.includes(":");
  const hostname=url=>new URL(url).hostname.replace(/^\[|\]$/g,"");
  const serviceAddress=h=>{if(h.easyUrl)return h.easyUrl;const name=h.host.includes(":")&&!h.host.startsWith("[")?"["+h.host+"]":h.host;return "http://"+name+":8000";};
  const probe=address=>invoke("probe_service",{address});
  function openLogin(address,token="",source=null){$("address").value=address;$("token").value=token;loginDialog(source);}
  const entryHelp="请粘贴浏览器中可以打开的 Easy 网页地址（含对外端口或穿透路径），再输入原网页 Key。";
  const entryFailed="当前入口未能验证。"+entryHelp;
  function useExisting(t){
    const d=t?.s.deployment;if(!d?.existing)return false;
    openLogin(t.s.profile.easyUrl || (d.elsewhere ? "" : d.address),"",t.s.profile);
    $("login-error").textContent="源站已有 Easy 服务或安装记录。"+entryHelp;
    $("address").focus();return true;
  }
  $("deploy-connect").onclick=()=>useExisting(tabs.get(selected));
  function selectedProfile(){return workbench.sshProfiles().find(h=>h.id===$("deploy-profile").value) || wizard?.temporary;}
  function fillProfile(){
    const h=selectedProfile();
    $("deploy-host").value=h?.host || "";$("deploy-user").value=h?.user || "";$("deploy-ssh-port").value=h?.port || 22;
  }
  function offer(address,reason,profile){
    const u=new URL(address),host=hostname(address),direct=isPrivate(host),profiles=workbench.sshProfiles();
    const matched=profile || profiles.find(h=>h.host===host);
    wizard={address,temporary:matched&&!profiles.some(h=>h.id===matched.id)?matched:{host:direct?host:"",user:"",port:22}};
    $("deploy-profile").replaceChildren(new Option("指定 SSH 主机",""),...profiles.map(h=>new Option(h.name+" · "+h.host,h.id)));
    $("deploy-profile").value=matched?.id || "";fillProfile();
    $("deploy-url").value=address;$("deploy-bind").value=direct?host:"127.0.0.1";
    $("deploy-port").value=direct&&Number(u.port)>=1024?u.port:8000;
    $("deploy-reason").textContent=reason;$("deploy-error").textContent="";
    if($("connection-dialog").open)$("connection-dialog").close();
    show("deploy-dialog");
  }
  $("deploy-profile").onchange=fillProfile;
  $("deploy-form").onsubmit=async e=>{
    e.preventDefault();if(!wizard)return;
    const prior=selectedProfile() || {},host=$("deploy-host").value.trim(),user=$("deploy-user").value.trim();
    if(!/^[a-z0-9_.:\[\]-]+$/i.test(host)||host.startsWith("-")||!/^([a-z0-9_.][a-z0-9_.-]*)?$/i.test(user)){
      $("deploy-error").textContent="请检查 SSH 地址和用户名。";return;
    }
    const addr=$("deploy-bind").value.trim();
    if(addr!=="127.0.0.1"&&addr!=="::1"&&!isPrivate(addr)){$("deploy-error").textContent="请输入源站的私网或回环 IP。";return;}
    const profile={...prior,id:prior.id||"deploy-"+nonce(),name:prior.name||host,kind:"ssh",host,user,port:Number($("deploy-ssh-port").value)};
    const target=wizard, submit=$("deploy-form").querySelector("button[type=submit],button.primary");
    if(submit.disabled)return;
    submit.disabled=true;$("deploy-error").textContent="正在复核 Easy 入口…";
    try {
      const latest=await probe(target.address);
      if(wizard!==target||!$("deploy-dialog").open)return;
      if(latest.state!=="check_host"){
        $("deploy-dialog").close();openLogin(target.address);$("login-error").textContent=latest.detail;return;
      }
    } catch(err){$("deploy-error").textContent=errorText(err);return;}
    finally{submit.disabled=false;}
    const deploy={address:target.address,token:newToken(),spec:{bind:addr,port:Number($("deploy-port").value),nonce:nonce()},
      tail:"",decoder:new TextDecoder(),sent:false,done:false};
    $("deploy-dialog").close();workbench.nativeTab(profile,false,deploy);
  };
  async function beforeLogin(address,generationAtStart,source) {
    const id=++loginProbe;
    $("login-error").textContent="正在检测 Easy 服务…";
    const res=await probe(address);
    if(id!==loginProbe||generationAtStart!==generation||!$("connection-dialog").open)return false;
    if(res.state==="check_host"){
      if(source)throw Error(entryFailed);
      offer(address,res.detail,null);return false;
    }
    if(res.state==="blocked")throw Error(res.detail);
    $("login-error").textContent="";return true;
  }
  $("service-check").onclick=async()=>{
    const id=++loginProbe;
    try{const address=await invoke("normalize_address",{address:$("address").value}),res=await probe(address);
      if(id!==loginProbe||!$("connection-dialog").open)return;
      if(res.state==="check_host" && existingLogin)$("login-error").textContent=entryFailed;
      else if(res.state==="check_host")offer(address,res.detail,null);
      else $("login-error").textContent=res.detail;}
    catch(e){if(id===loginProbe)$("login-error").textContent=errorText(e);}
  };
  function fromHost(profile){
    const address=serviceAddress(profile);
    openLogin(address,"",profile.easyUrl ? profile : null);
    const id=++loginProbe;
    probe(address).then(res=>{
      if(id!==loginProbe||!$("connection-dialog").open||$("address").value!==address)return;
      if(res.state==="check_host" && profile.easyUrl)$("login-error").textContent=entryFailed;
      else if(res.state==="check_host")offer(address,res.detail,profile);else $("login-error").textContent=res.detail;
    }).catch(err=>{if(id===loginProbe)$("login-error").textContent=errorText(err);});
  }
  function confirmation(t){
    const d=t?.s.deployment;
    $("deploy-connect").hidden=!d?.existing;
    $("deploy-confirm").hidden=!(d?.missing && !d.confirmed && !d.done && t.s.alive);
  }
  $("deploy-confirm").onclick=()=>{
    const t=tabs.get(selected), d=t?.s.deployment;
    if(!t?.ready||!d?.missing||d.confirmed||d.done)return;
    d.confirmed=true;confirmation(t);send(t,{type:"input",data:"INSTALL\r"});
  };
  function context(t){
    confirmation(t);
    const id=++pageProbe;const control=$("service-state");
    background=null;control.hidden=!t?.s.native||t.s.native.kind!=="ssh"||!!t.s.deployment||!!t.s.sftp;
    if(control.hidden)return;
    const h=t.s.profile,address=serviceAddress(h);control.textContent="检测 Easy 服务…";control.disabled=true;
    probe(address).then(res=>{
      if(id!==pageProbe)return;background={address,h,res};control.disabled=false;
      control.textContent=res.state==="check_host"&&!h.easyUrl?"Easy 服务 · 核查源站":res.state==="blocked"||res.state==="check_host"?"Easy 入口 · 待核对":"Easy 服务 · 登录";
      control.title=res.detail;
    }).catch(e=>{if(id===pageProbe){control.disabled=false;control.textContent="Easy 服务";control.title=errorText(e);background={address,h};}});
  }
  $("service-state").onclick=()=>{
    if(!background)return;const {address,h,res}=background;
    if(res?.state==="check_host"&&!h.easyUrl)offer(address,res.detail,h);else openLogin(address,"",h);
  };
  async function reconnect(t,token){
    const d=t.s.deployment;
    for(let i=0;i<8;i++){
      if(!tabs.has(t.s.id))return;
      try{const res=await probe(d.address);
        if(["auth","present"].includes(res.state)){
          if(selected!==t.s.id || document.querySelector("dialog[open]")){t.note="服务已就绪 · "+d.address;if(selected===t.s.id)status(t.note);return;}
          openLogin(d.address,token,t.s.profile);
          if(token)$("login-form").requestSubmit();else $("login-error").textContent="已保留原服务，请使用已有令牌登录。";
          return;
        }
      }catch{}
      await new Promise(r=>setTimeout(r,1200));
    }
    if(selected===t.s.id)status("远端服务已启动，当前入口尚未接通。请核对源站端口和穿透路径。");
  }
  function packet(t,bytes){
    const d=t.s.deployment;if(d.done)return;
    d.tail=(d.tail+d.decoder.decode(bytes,{stream:true})).slice(-8192);
    const clean=d.tail.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,"").replace(/[\r\n]/g,""),key=d.spec.nonce;
    if(!d.missing && clean.includes("EV_MISSING_"+key)){
      d.missing=true;if(selected===t.s.id){confirmation(t);status("源站未发现 Easy 服务，可选择确认部署。");}
    }
    if(!d.confirmed && clean.includes("EV_CONFIRMED_"+key)){
      d.confirmed=true;if(selected===t.s.id)confirmation(t);
    }
    if(!d.sent&&clean.includes("EV_TOKEN_"+key)){d.sent=true;send(t,{type:"input",data:d.token+"\r"});}
    if(clean.includes("EV_ELSEWHERE_"+key)){
      d.done=true;d.existing=true;d.elsewhere=true;d.token="";d.tail="";
      t.note="已发现现有 Easy 服务或安装记录，点击「连接已有 Easy 服务」填写网页入口。";
      if(selected===t.s.id){confirmation(t);status(t.note);}
      return;
    }
    const fresh=clean.includes("EV_INSTALLED_"+key);
    if(fresh||clean.includes("EV_EXISTS_"+key)){
      d.done=true;d.existing=true;if(selected===t.s.id)confirmation(t);
      const token=fresh&&d.sent?d.token:"";d.token="";d.tail="";void reconnect(t,token);
    }
  }
  function finished(t){
    const d=t.s.deployment;d.token="";d.tail="";d.missing=false;
    if(selected===t.s.id)confirmation(t);
    if(!d.done)t.note="源站检测或部署已结束，请查看 SSH 终端输出。";
  }
  return {beforeLogin,context,fromHost,packet,finished,useExisting};
})();
