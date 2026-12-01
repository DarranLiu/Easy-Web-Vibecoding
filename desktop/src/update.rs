use crate::server::Result;
use reqwest::{redirect::Policy, Client};
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    env, fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
    process::{Child, Command},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::{ipc::Channel, AppHandle, State};

const REPO: &str = "DarranLiu/Easy-Web-Vibecoding";
const ASSET: &str = "easy-vibe-desktop.exe";
const MAX_SIZE: u64 = 128 * 1024 * 1024;
const PREFIX: &str = ".easy-vibe-update-";
const HELPER: &str = "update-helper.exe";
const PAYLOAD: &str = "verified.exe";
const READY: &str = "started.ok";
const COMPLETE: &str = "install-complete.ok";

#[derive(Deserialize)]
struct Release { tag_name: String, draft: bool, assets: Vec<Asset> }
#[derive(Clone, Deserialize)]
struct Asset { name: String, size: u64, digest: Option<String>, browser_download_url: String }
#[derive(Clone)]
struct Candidate { version: Version, size: u64, digest: String, url: String }
#[derive(Serialize)]
pub struct Info { current: String, latest: String, available: bool, size: u64 }
#[derive(Clone, Serialize)]
pub struct Progress { received: u64, total: u64 }

fn fail(e: impl std::fmt::Display) -> String { e.to_string() }

fn client() -> Result<Client> {
    let redirects = Policy::custom(|next| {
        let url = next.url();
        if next.previous().len() >= 6 || url.scheme() != "https" || !matches!(url.host_str(),
            Some("github.com" | "api.github.com" | "release-assets.githubusercontent.com" | "objects.githubusercontent.com")) {
            return next.error("更新链接的重定向无效");
        }
        next.follow()
    });
    Client::builder().https_only(true).user_agent(concat!("Easy-Vibe-Desktop/",env!("CARGO_PKG_VERSION")))
        .connect_timeout(Duration::from_secs(10)).timeout(Duration::from_secs(150))
        .redirect(redirects).build().map_err(fail)
}

fn select(releases: Vec<Release>) -> Option<Candidate> {
    releases.into_iter().filter(|r| !r.draft).filter_map(|r| {
        let version = Version::parse(r.tag_name.strip_prefix("desktop-v")?).ok()?;
        let exact = format!("https://github.com/{REPO}/releases/download/{}/{ASSET}", r.tag_name);
        let asset = r.assets.into_iter().find(|a| a.name == ASSET && a.browser_download_url == exact && (1..=MAX_SIZE).contains(&a.size))?;
        let digest = asset.digest.as_deref()?.strip_prefix("sha256:")?;
        if digest.len() != 64 || !digest.bytes().all(|c| c.is_ascii_hexdigit()) { return None; }
        Some(Candidate {version, size:asset.size, digest:digest.to_ascii_lowercase(), url:exact})
    }).max_by(|a,b| a.version.cmp(&b.version))
}

async fn latest(client: &Client) -> Result<Option<Candidate>> {
    let response = client.get(format!("https://api.github.com/repos/{REPO}/releases?per_page=100"))
        .header("Accept","application/vnd.github+json").send().await.map_err(|e| format!("无法访问 GitHub：{}", e.without_url()))?;
    if !response.status().is_success() { return Err(format!("GitHub 返回 HTTP {}，请稍后重试。",response.status().as_u16())); }
    Ok(select(response.json().await.map_err(|_| "无法读取 GitHub 发布列表")?))
}
fn current() -> Version { Version::parse(env!("CARGO_PKG_VERSION")).expect("Cargo package version") }

#[tauri::command]
pub async fn check_update() -> Result<Info> {
    let current = current();
    let candidate = latest(&client()?).await?;
    let newest = candidate.as_ref().map(|c| &c.version).unwrap_or(&current);
    Ok(Info {current:current.to_string(), latest:newest.to_string(), available:newest > &current,
        size:candidate.as_ref().map_or(0, |c| c.size)})
}

struct Staging { path: PathBuf, keep: bool }
impl Staging {
    fn beside(exe: &Path) -> Result<Self> {
        let parent = exe.parent().ok_or("无法定位客户端所在目录")?;
        for counter in 0..16 {
            let time = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos();
            let path = parent.join(format!("{PREFIX}{}-{time}-{counter}",std::process::id()));
            match fs::create_dir(&path) {
                Ok(()) => return Ok(Self {path, keep:false}),
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(format!("客户端目录不可写。请把便携程序放入自己的可写目录后重试。{e}")),
            }
        }
        Err("无法创建临时更新目录".into())
    }
}
fn clean(dir: &Path) {
    if !dir.file_name().is_some_and(|n| n.to_string_lossy().starts_with(PREFIX)) { return; }
    for name in [HELPER, PAYLOAD, READY, COMPLETE, "restore.exe"] { let _ = fs::remove_file(dir.join(name)); }
    let _ = fs::remove_dir(dir);
}
impl Drop for Staging { fn drop(&mut self) { if !self.keep { clean(&self.path); } } }

struct Pending { stage: Staging, candidate: Candidate }
#[derive(Default)]
pub struct Updates { pending: tokio::sync::Mutex<Option<Pending>> }

fn check_file(path: &Path, size: u64, expected: &str) -> Result<()> {
    let mut f = File::open(path).map_err(fail)?;
    if f.metadata().map_err(fail)?.len() != size {return Err("安装文件长度不符".into());}
    let mut sha = Sha256::new();
    let mut buf = [0; 65536];
    loop {
        let n = f.read(&mut buf).map_err(fail)?;
        if n == 0 {break;}
        sha.update(&buf[..n]);
    }
    if hex::encode(sha.finalize()) != expected { return Err("安装文件 SHA-256 校验失败".into()); }
    Ok(())
}
async fn receive(client: &Client, asset: &Candidate, path: &Path, progress: &Channel<Progress>) -> Result<()> {
    let mut response = client.get(&asset.url).send().await.map_err(|e| e.without_url().to_string())?
        .error_for_status().map_err(|e| e.without_url().to_string())?;
    let mut file = File::create_new(path).map_err(fail)?;
    let mut sha = Sha256::new();
    let mut received = 0u64;
    let mut last_notice = 0u64;
    while let Some(chunk) = response.chunk().await.map_err(|e| e.without_url().to_string())? {
        received = received.checked_add(chunk.len() as u64).ok_or("下载大小错误")?;
        if received > asset.size {return Err("下载超过官方发布文件大小".into());}
        file.write_all(&chunk).map_err(fail)?;
        sha.update(&chunk);
        if received - last_notice >= 131072 || received == asset.size {
            progress.send(Progress {received,total:asset.size}).map_err(fail)?;
            last_notice = received;
        }
    }
    if received != asset.size || hex::encode(sha.finalize()) != asset.digest {return Err("下载不完整或 SHA-256 校验失败".into());}
    file.sync_all().map_err(fail)
}
#[tauri::command]
pub async fn download_update(progress: Channel<Progress>, state: State<'_, Updates>) -> Result<String> {
    let mut pending = state.pending.try_lock().map_err(|_|"另一个更新操作正在进行")?;
    let client = client()?;
    let candidate = latest(&client).await?.filter(|c| c.version > current()).ok_or("当前已是最新版本")?;
    let stage = Staging::beside(&env::current_exe().map_err(fail)?)?;
    receive(&client,&candidate,&stage.path.join(PAYLOAD),&progress).await?;
    let version = candidate.version.to_string();
    *pending = Some(Pending {stage,candidate});
    Ok(version)
}

#[tauri::command]
pub async fn install_update(state: State<'_, Updates>, app: AppHandle) -> Result<()> {
    let mut lock = state.pending.try_lock().map_err(|_|"另一个更新操作正在进行")?;
    let update = lock.as_mut().ok_or("请先下载并校验更新")?;
    let old = env::current_exe().map_err(fail)?;
    let stage = &update.stage.path;
    check_file(&stage.join(PAYLOAD),update.candidate.size,&update.candidate.digest)?;
    let helper = stage.join(HELPER);
    fs::copy(&old,&helper).map_err(fail)?;
    Command::new(helper).arg("--apply-desktop-update")
        .arg(old.file_name().ok_or("无法识别程序名")?).arg(update.candidate.size.to_string()).arg(&update.candidate.digest)
        .current_dir(stage).spawn().map_err(fail)?;
    update.stage.keep = true;
    lock.take();
    app.exit(0);
    Ok(())
}

fn stage_for(exe: &Path, directory: &Path) -> Option<PathBuf> {
    let dir = directory.canonicalize().ok()?;
    if !dir.file_name()?.to_string_lossy().starts_with(PREFIX) ||
        dir.parent()? != exe.canonicalize().ok()?.parent()? {return None;}
    Some(dir)
}

fn exchange(from: &Path, to: &Path) -> Result<()> {
    for attempt in 0..150 {
        match fs::rename(from,to) {
            Ok(()) => return Ok(()),
            Err(e) if attempt < 149 && matches!(e.raw_os_error(), Some(5 | 32 | 33)) => {
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(e) => return Err(format!("无法替换客户端：{e}")),
        }
    }
    Err("等待原有客户端退出超时".into())
}

fn launch(exe: &Path, stage: &Path, report: &str, wait_for_ready: bool) -> Result<Child> {
    let mut cmd = Command::new(exe);
    cmd.current_dir(exe.parent().ok_or("无法定位程序")?).env("EASY_VIBE_UPDATE_STAGE",stage)
        .env("EASY_VIBE_UPDATE_REPORT",report);
    if wait_for_ready {cmd.env("EASY_VIBE_UPDATE_VERIFY","1");} else {cmd.env_remove("EASY_VIBE_UPDATE_VERIFY");}
    cmd.spawn().map_err(fail)
}

fn apply_update(name: &std::ffi::OsStr, size: u64, digest: &str) -> Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    let helper = env::current_exe().map_err(fail)?;
    let stage = helper.parent().ok_or("更新目录无效")?;
    if helper.file_name() != Some(HELPER.as_ref()) || !stage.file_name().is_some_and(|s| s.to_string_lossy().starts_with(PREFIX))
        || Path::new(name).file_name() != Some(name) || !Path::new(name).extension().is_some_and(|e| e.eq_ignore_ascii_case("exe"))
        || !(1..=MAX_SIZE).contains(&size) || digest.len() != 64 {return Err("更新参数无效".into());}
    let parent = stage.parent().ok_or("客户端目录无效")?;
    let target = parent.join(name);
    let lock_path = parent.join(".easy-vibe-install.lock");
    let lock = OpenOptions::new().create(true).truncate(false).write(true).share_mode(0).open(&lock_path)
        .map_err(|e|format!("另一个安装操作正在进行或目录不可写：{e}"))?;
    let result = (|| -> Result<()> {
        let old = fs::read(&helper).map_err(fail)?;
        check_file(&target,old.len() as u64,&hex::encode(Sha256::digest(&old)))?;
        let payload = stage.join(PAYLOAD);
        check_file(&payload,size,digest)?;
        exchange(&payload,&target)?;
        let start = launch(&target,stage,"已安装更新",true);
        let mut child = match start {Ok(child)=>Some(child), Err(_)=>None};
        if let Some(ref mut child) = child {
            for _ in 0..240 {
                if stage.join(READY).is_file() {let _ = fs::write(stage.join(COMPLETE), b"installed"); return Ok(());}
                if child.try_wait().map_err(fail)?.is_some() {break;}
                std::thread::sleep(Duration::from_millis(250));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
        let restore = stage.join("restore.exe");
        fs::copy(&helper,&restore).map_err(fail)?;
        exchange(&restore,&target)?;
        Err("新版本未能启动，已恢复原版本。".into())
    })();
    drop(lock);
    let _ = fs::remove_file(lock_path);
    if let Err(message) = &result {
        let _ = fs::write(stage.join(COMPLETE), b"rolled back");
        let _ = launch(&target,stage,message,false);
    }
    result
}

pub fn run_helper() -> bool {
    let args: Vec<_> = env::args_os().collect();
    if args.get(1).and_then(|s| s.to_str()) != Some("--apply-desktop-update") {return false;}
    let result = if args.len() == 5 {
        args[3].to_str().and_then(|s| s.parse().ok()).zip(args[4].to_str())
            .ok_or_else(|| "无效的更新参数".to_string()).and_then(|(size,digest)| apply_update(&args[2],size,digest))
    } else { Err("无效的更新参数".into()) };
    if result.is_err() { std::process::exit(2); }
    true
}

#[derive(Serialize)]
pub struct Startup { version: &'static str, message: String }
#[tauri::command]
pub fn updater_ready() -> Startup {
    let mut message = String::new();
    if let (Ok(exe),Some(raw)) = (env::current_exe(),env::var_os("EASY_VIBE_UPDATE_STAGE")) {
        if let Some(dir) = stage_for(&exe,Path::new(&raw)) {
            message = env::var("EASY_VIBE_UPDATE_REPORT").unwrap_or_default();
            if env::var_os("EASY_VIBE_UPDATE_VERIFY").is_some() { let _ = fs::write(dir.join(READY),b"ready"); }
            std::thread::spawn(move || {
                // The helper is a running executable until it observes the new WebView's ready signal.
                for _ in 0..300 {
                    std::thread::sleep(Duration::from_millis(500));
                    if dir.join(COMPLETE).is_file() && (fs::remove_file(dir.join(HELPER)).is_ok() || !dir.join(HELPER).exists()) {clean(&dir);return;}
                }
            });
        }
    }
    Startup {version:env!("CARGO_PKG_VERSION"),message}
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn release(tag: &str, suffix: &str) -> Release {
        let url=format!("https://github.com/{REPO}/releases/download/{tag}/{ASSET}{suffix}");
        serde_json::from_value(json!({"tag_name":tag,"draft":false,"assets":[{"name":ASSET,"size":42,
            "digest":format!("sha256:{}","a".repeat(64)),"browser_download_url":url}]})).unwrap()
    }

    #[test]
    fn only_picks_desktop_releases_with_exact_assets_and_semantic_version_order() {
        let mut draft=release("desktop-v3.0.0","");draft.draft=true;
        let items=vec![release("v4.0.0",""),draft,release("desktop-v1.0.0","?alternate"),release("desktop-v0.1.0-preview.9",""),
            release("desktop-v0.1.0-preview.11","")];
        assert_eq!(select(items).unwrap().version.to_string(),"0.1.0-preview.11");
    }

    #[test]
    fn rejects_modified_or_incomplete_payloads() {
        let exe=env::current_exe().unwrap();let temp=Staging::beside(&exe).unwrap();let path=temp.path.join(PAYLOAD);
        fs::write(&path,b"original").unwrap();let digest=hex::encode(Sha256::digest(b"original"));
        assert!(check_file(&path,8,&digest).is_ok());
        fs::write(&path,b"tampered").unwrap();
        assert!(check_file(&path,8,&digest).is_err());assert!(check_file(&path,7,&digest).is_err());
    }
}
