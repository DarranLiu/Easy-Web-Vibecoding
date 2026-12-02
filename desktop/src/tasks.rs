use crate::{server::{self, Result, Server}, Desktop};
use serde_json::Value;
use std::sync::Arc;

#[derive(Clone)]
pub struct Host {
    server: Arc<Server>,
    config: Value,
}

impl Host {
    pub fn new(server: Arc<Server>, config: Value) -> Self { Self {server, config} }
}

fn host(state: &Desktop<'_>, address: &str) -> Result<Host> {
    state.lock().unwrap().hosts.get(address).cloned().ok_or_else(|| "主机已断开，请重新连接".into())
}

#[tauri::command]
pub fn task_hosts(state: Desktop<'_>) -> Vec<String> {
    let mut keys: Vec<_> = state.lock().unwrap().hosts.keys().cloned().collect();
    keys.sort();
    keys
}

#[tauri::command]
pub async fn task_watch(address: String, token: String, state: Desktop<'_>) -> Result<String> {
    let input = address;
    let address = server::normalize_address(input.clone())?;
    let (client, config) = Server::login(&input, &token).await?;
    let mut w = state.lock().unwrap();
    if w.address.as_deref() == Some(&address) {
        return Ok(address);
    }
    w.hosts.insert(address.clone(), Host::new(Arc::new(client), config));
    Ok(address)
}

#[tauri::command]
pub async fn task_snapshot(address: String, state: Desktop<'_>) -> Result<Value> {
    host(&state, &address)?.server.read("sessions","",false).await
}

#[tauri::command]
pub async fn task_restore(address: String, sid: String, expected: String, state: Desktop<'_>) -> Result<Value> {
    host(&state, &address)?.server.restore(&sid,&expected).await
}

#[tauri::command]
pub fn task_activate(address: String, state: Desktop<'_>) -> Result<Value> {
    let mut w = state.lock().unwrap();
    let target = w.hosts.get(&address).cloned().ok_or("主机已断开，请重新连接")?;
    w.generation += 1;
    w.links.retain(|_, link| link.native);
    w.server = Some(target.server);
    w.address = Some(address);
    Ok(target.config)
}

#[tauri::command]
pub fn task_forget(address: String, state: Desktop<'_>) -> Result<()> {
    let mut w = state.lock().unwrap();
    if w.address.as_deref() == Some(&address) {return Err("请从当前工作区断开连接".into());}
    w.hosts.remove(&address);
    Ok(())
}
