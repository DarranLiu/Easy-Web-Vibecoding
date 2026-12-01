use crate::{active, native::Target, server::Result, Desktop};
use base64::{engine::general_purpose::STANDARD,Engine};
use serde_json::{json,Value};
use std::time::{Duration,SystemTime,UNIX_EPOCH};
use sysinfo::{Disks,Networks,System};

#[tauri::command]
pub async fn sample(target:Option<Target>,state:Desktop<'_>)->Result<Value>{
    let Some(target)=target else{return active(&state)?.read("system","",false).await;};
    if target.local(){
        return tokio::task::spawn_blocking(||{
            let mut system=System::new();
            system.refresh_cpu_usage();
            std::thread::sleep(sysinfo::MINIMUM_CPU_UPDATE_INTERVAL);
            system.refresh_cpu_usage();
            system.refresh_memory();
            let networks=Networks::new_with_refreshed_list();
            let disks=Disks::new_with_refreshed_list();
            let system_drive=std::env::var("SystemDrive").unwrap_or_else(|_|"C:".into());
            let disk=disks.list().iter().find(|d|d.mount_point().to_string_lossy().starts_with(&system_drive));
            json!({"host":System::host_name(),"os":System::long_os_version(),"cores":system.cpus().len(),
                "cpu":system.global_cpu_usage(),"time":SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64(),
                "memory_total":system.total_memory(),"memory_available":system.available_memory(),
                "rx":networks.values().map(|n|n.total_received()).sum::<u64>(),
                "tx":networks.values().map(|n|n.total_transmitted()).sum::<u64>(),
                "disk_total":disk.map(|d|d.total_space()),"disk_used":disk.map(|d|d.total_space()-d.available_space())})
        }).await.map_err(|e|e.to_string());
    }
    let script=STANDARD.encode(include_bytes!("../../backend/host_metrics.py"));
    let mut cmd=tokio::process::Command::from(target.ssh(false)?);
    cmd.arg(format!("python3 -c \"import base64;exec(base64.b64decode('{script}'))\""))
        .kill_on_drop(true).stdin(std::process::Stdio::null());
    let out=tokio::time::timeout(Duration::from_secs(16),cmd.output()).await.map_err(|_|"SSH 采样超时")?.map_err(|e|e.to_string())?;
    if !out.status.success(){return Err(format!("SSH 采样失败：{}",String::from_utf8_lossy(&out.stderr).trim()));}
    serde_json::from_slice(&out.stdout).map_err(|_|"主机没有返回可识别的指标，请确认安装了 Python 3。".into())
}
