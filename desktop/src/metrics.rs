use crate::{active, native::Target, server::Result, Desktop};
use base64::{engine::general_purpose::STANDARD,Engine};
use serde_json::{json,Value};
use std::time::{Duration,SystemTime,UNIX_EPOCH};
use sysinfo::{Disks,Networks,System};


fn gpu_cards(text: &str) -> Result<Vec<Value>> {
    let mut cards = Vec::new();
    for line in text.lines().filter(|s| !s.trim().is_empty()) {
        let (index, rest) = line.split_once(',').ok_or("GPU 采样格式错误")?;
        let fields: Vec<_> = rest.rsplitn(6, ',').map(str::trim).collect();
        if fields.len() != 6 { return Err("GPU 采样字段不完整".into()); }
        let number = |i: usize| fields[i].parse::<f64>().ok().filter(|n| n.is_finite());
        let (used, total) = (number(3), number(2));
        let percent = used.zip(total).and_then(|(u,t)| (t > 0.0).then_some(100.0 * u / t));
        cards.push(json!({
            "index": index.trim(), "name": fields[5].trim_matches('"'), "util": number(4),
            "mem_used": used, "mem_total": total, "mem_pct": percent, "temp": number(1), "power": number(0)
        }));
    }
    Ok(cards)
}

async fn local_gpu() -> Result<Vec<Value>> {
    use std::{path::PathBuf, process::Stdio};
    let root = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    let drivers = std::env::var_os("ProgramFiles").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    let Some(program) = [root.join("System32/nvidia-smi.exe"), drivers.join("NVIDIA Corporation/NVSMI/nvidia-smi.exe")]
        .into_iter().find(|p| p.is_file()) else {return Err("此 Windows 主机未检测到 NVIDIA 采样工具。".into());};
    let mut cmd = tokio::process::Command::new(program);
    #[cfg(windows)] cmd.creation_flags(0x08000000);
    cmd.args(["--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw","--format=csv,noheader,nounits"])
        .stdin(Stdio::null()).kill_on_drop(true);
    let output = tokio::time::timeout(Duration::from_secs(4), cmd.output()).await
        .map_err(|_| "本机 GPU 采样超时")?.map_err(|e| e.to_string())?;
    if !output.status.success() {return Err("NVIDIA 驱动未返回 GPU 指标。".into());}
    gpu_cards(&String::from_utf8_lossy(&output.stdout))
}

#[tauri::command]
pub async fn sample(target:Option<Target>,state:Desktop<'_>)->Result<Value>{
    let Some(target)=target else{return active(&state)?.read("system","",false).await;};
    if target.local(){
        let counters = tokio::task::spawn_blocking(||{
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
                "disk_total":disk.map(|d|d.total_space()),"disk_available":disk.map(|d|d.available_space()),"disk_used":disk.map(|d|d.total_space()-d.available_space())})
        });
        let (snapshot, gpu) = tokio::join!(counters, local_gpu());
        let mut data = snapshot.map_err(|e|e.to_string())?;
        let host = match gpu {
            Ok(cards) => json!({"ok":true, "name":data["host"], "gpus":cards}),
            Err(message) => json!({"ok":false, "name":data["host"], "error":message}),
        };
        data["gpu"] = json!({"hosts":[host]});
        return Ok(data);
    }
    let script=STANDARD.encode(include_bytes!("../../backend/host_metrics.py"));
    let mut cmd=tokio::process::Command::from(target.ssh(false)?);
    cmd.arg(format!("python3 -c \"import base64;exec(base64.b64decode('{script}'))\""))
        .kill_on_drop(true).stdin(std::process::Stdio::null());
    let out=tokio::time::timeout(Duration::from_secs(16),cmd.output()).await.map_err(|_|"SSH 采样超时")?.map_err(|e|e.to_string())?;
    if !out.status.success(){return Err(format!("SSH 采样失败：{}",String::from_utf8_lossy(&out.stderr).trim()));}
    serde_json::from_slice(&out.stdout).map_err(|_|"主机没有返回可识别的指标，请确认安装了 Python 3。".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_nvidia_counters_and_preserves_unknown_values() {
        let data = gpu_cards("0, NVIDIA RTX A6000, 85, 24576, 49152, 60, [N/A]\n1, NVIDIA Test, Card, 0, 12, 24, -, 10").unwrap();
        assert_eq!(data[0]["mem_pct"], 50.0);
        assert!(data[0]["power"].is_null());
        assert_eq!(data[1]["name"], "NVIDIA Test, Card");
    }
}
