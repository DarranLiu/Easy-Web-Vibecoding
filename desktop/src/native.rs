use crate::{Input, Output};
use crate::server::Result;
use base64::{engine::general_purpose::STANDARD, Engine};
use portable_pty::{native_pty_system, CommandBuilder, PtySize};
use serde::{Deserialize, Serialize};
use std::{env, io::{Read, Write}, path::PathBuf, process::{Child, Command, Stdio}};
use tauri::ipc::Channel;
use tokio::sync::mpsc;

#[derive(Clone, Deserialize, Serialize)]
pub struct Target {
    pub kind: String,
    #[serde(default)] pub host: String,
    #[serde(default)] pub user: String,
    #[serde(default = "default_port")] pub port: u16,
    #[serde(default)] pub identity: String,
    #[serde(default)] pub known_hosts: String,
}
fn default_port() -> u16 { 22 }

impl Target {
    pub fn local(&self) -> bool { self.kind == "local" }
    fn destination(&self) -> Result<String> {
        let host = self.host.trim();
        if self.kind != "ssh" || self.port == 0 || host.is_empty() || host.starts_with('-')
            || !host.bytes().all(|b| b.is_ascii_alphanumeric() || b".-_:[]".contains(&b))
            || self.user.starts_with('-') || !self.user.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)) {
            return Err("请检查 SSH 主机名、用户名和端口。".into());
        }
        Ok(if self.user.is_empty() { host.to_owned() } else { format!("{}@{}", self.user, host) })
    }
    fn known_hosts_option(&self) -> Result<String> {
        if self.known_hosts.contains(['"', '%', ' -> Result<Command> {
        let dest = self.destination()?;
        let mut cmd = Command::new(system_program("OpenSSH/ssh.exe"));
        #[cfg(windows)] {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        cmd.args(["-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=8",
            "-oServerAliveInterval=12", "-oServerAliveCountMax=2", "-p", &self.port.to_string()]);
        if !self.known_hosts.is_empty() { cmd.arg("-o").arg(self.known_hosts_option()?); }
        if !self.identity.is_empty() {cmd.arg("-i").arg(&self.identity);}
        if subsystem { cmd.arg("-s"); }
        cmd.arg(dest);
        Ok(cmd)
    }
    pub fn ssh_child(&self, subsystem: bool, command: &str) -> Result<Child> {
        self.ssh(subsystem)?.arg(command).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
            .spawn().map_err(|e| format!("启动 Windows OpenSSH 失败：{e}"))
    }
}

fn system_program(name: &str) -> PathBuf {
    PathBuf::from(env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into())).join("System32").join(name)
}

struct Running(Box<dyn portable_pty::Child + Send + Sync>);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

pub async fn terminal(target: Target, sftp: bool, mut input: mpsc::Receiver<Input>, output: Channel<Output>) -> Result<()> {
    let mut command = if target.local() {
        let mut c = CommandBuilder::new(system_program("WindowsPowerShell/v1.0/powershell.exe"));
        c.args(["-NoLogo"]); c
    } else {
        let dest = target.destination()?;
        let mut c = CommandBuilder::new(system_program(if sftp {"OpenSSH/sftp.exe"} else {"OpenSSH/ssh.exe"}));
        c.arg(if sftp {"-P"} else {"-p"}); c.arg(target.port.to_string());
        if !target.known_hosts.is_empty() { c.arg("-o"); c.arg(target.known_hosts_option()?); }
        if !target.identity.is_empty() {c.arg("-i");c.arg(&target.identity);}
        if !sftp {c.arg("-tt");}
        c.arg(dest); c
    };
    if let Some(home) = env::var_os("USERPROFILE") { command.cwd(home); }
    let (mut guard, master, mut writer, mut reader) = tokio::task::spawn_blocking(move || -> Result<_> {
        let pair = native_pty_system().openpty(PtySize::default()).map_err(|e|e.to_string())?;
        let mut guard = Running(pair.slave.spawn_command(command).map_err(|e|e.to_string())?);
        let reader = pair.master.try_clone_reader().map_err(|e|e.to_string())?;
        let writer = pair.master.take_writer().map_err(|e|e.to_string())?;
        let _ = guard.0.try_wait();
        Ok((guard, pair.master, writer, reader))
    }).await.map_err(|e|e.to_string())??;
    let (bytes, mut chunks) = mpsc::channel::<Vec<u8>>(8);
    std::thread::spawn(move || {
        let mut buf = [0u8; 16384];
        while let Ok(n) = reader.read(&mut buf) {
            if n == 0 || bytes.blocking_send(buf[..n].to_vec()).is_err() {break;}
        }
    });
    output.send(Output::Ready).map_err(|e|e.to_string())?;
    let mut painting = false;
    loop {
        tokio::select! {
            chunk = chunks.recv(), if !painting => match chunk {
                Some(chunk) => {output.send(Output::Bytes(STANDARD.encode(chunk))).map_err(|e|e.to_string())?; painting = true;}
                None => {let _ = guard.0.try_wait(); return Ok(());}
            },
            cmd = input.recv() => match cmd {
                None => return Ok(()),
                Some(Input::Painted) => painting = false,
                Some(Input::Input{data}) => {writer.write_all(data.as_bytes()).and_then(|_| writer.flush()).map_err(|e|e.to_string())?;}
                Some(Input::Resize{cols,rows}) => master.resize(PtySize{cols:cols.max(2),rows:rows.max(2),..PtySize::default()}).map_err(|e|e.to_string())?,
                Some(Input::Scroll{..}) => {}
            }
        }
    }
}
]) || self.known_hosts.chars().any(char::is_control) {
            return Err("无效的 known_hosts 路径".into());
        }
        Ok(format!("UserKnownHostsFile=\"{}\"", self.known_hosts.replace('\\', "/")))
    }
    pub fn ssh(&self, subsystem: bool) -> Result<Command> {
        let dest = self.destination()?;
        let mut cmd = Command::new(system_program("OpenSSH/ssh.exe"));
        #[cfg(windows)] {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        cmd.args(["-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=8",
            "-oServerAliveInterval=12", "-oServerAliveCountMax=2", "-p", &self.port.to_string()]);
        if !self.known_hosts.is_empty() { cmd.arg("-o").arg(self.known_hosts_option()?); }
        if !self.identity.is_empty() {cmd.arg("-i").arg(&self.identity);}
        if subsystem { cmd.arg("-s"); }
        cmd.arg(dest);
        Ok(cmd)
    }
    pub fn ssh_child(&self, subsystem: bool, command: &str) -> Result<Child> {
        self.ssh(subsystem)?.arg(command).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
            .spawn().map_err(|e| format!("启动 Windows OpenSSH 失败：{e}"))
    }
}

fn system_program(name: &str) -> PathBuf {
    PathBuf::from(env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into())).join("System32").join(name)
}

struct Running(Box<dyn portable_pty::Child + Send + Sync>);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

pub async fn terminal(target: Target, sftp: bool, mut input: mpsc::Receiver<Input>, output: Channel<Output>) -> Result<()> {
    let mut command = if target.local() {
        let mut c = CommandBuilder::new(system_program("WindowsPowerShell/v1.0/powershell.exe"));
        c.args(["-NoLogo"]); c
    } else {
        let dest = target.destination()?;
        let mut c = CommandBuilder::new(system_program(if sftp {"OpenSSH/sftp.exe"} else {"OpenSSH/ssh.exe"}));
        c.arg(if sftp {"-P"} else {"-p"}); c.arg(target.port.to_string());
        if !target.identity.is_empty() {c.arg("-i");c.arg(&target.identity);}
        if !sftp {c.arg("-tt");}
        c.arg(dest); c
    };
    if let Some(home) = env::var_os("USERPROFILE") { command.cwd(home); }
    let (mut guard, master, mut writer, mut reader) = tokio::task::spawn_blocking(move || -> Result<_> {
        let pair = native_pty_system().openpty(PtySize::default()).map_err(|e|e.to_string())?;
        let mut guard = Running(pair.slave.spawn_command(command).map_err(|e|e.to_string())?);
        let reader = pair.master.try_clone_reader().map_err(|e|e.to_string())?;
        let writer = pair.master.take_writer().map_err(|e|e.to_string())?;
        let _ = guard.0.try_wait();
        Ok((guard, pair.master, writer, reader))
    }).await.map_err(|e|e.to_string())??;
    let (bytes, mut chunks) = mpsc::channel::<Vec<u8>>(8);
    std::thread::spawn(move || {
        let mut buf = [0u8; 16384];
        while let Ok(n) = reader.read(&mut buf) {
            if n == 0 || bytes.blocking_send(buf[..n].to_vec()).is_err() {break;}
        }
    });
    output.send(Output::Ready).map_err(|e|e.to_string())?;
    let mut painting = false;
    loop {
        tokio::select! {
            chunk = chunks.recv(), if !painting => match chunk {
                Some(chunk) => {output.send(Output::Bytes(STANDARD.encode(chunk))).map_err(|e|e.to_string())?; painting = true;}
                None => {let _ = guard.0.try_wait(); return Ok(());}
            },
            cmd = input.recv() => match cmd {
                None => return Ok(()),
                Some(Input::Painted) => painting = false,
                Some(Input::Input{data}) => {writer.write_all(data.as_bytes()).and_then(|_| writer.flush()).map_err(|e|e.to_string())?;}
                Some(Input::Resize{cols,rows}) => master.resize(PtySize{cols:cols.max(2),rows:rows.max(2),..PtySize::default()}).map_err(|e|e.to_string())?,
                Some(Input::Scroll{..}) => {}
            }
        }
    }
}
