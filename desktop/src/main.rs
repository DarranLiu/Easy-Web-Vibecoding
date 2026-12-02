#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod server;
mod tasks;
mod update;
mod native;
mod files;
mod sftp;
mod metrics;

use std::{collections::HashMap, sync::{Arc, Mutex}, time::Duration};
use base64::{engine::general_purpose::STANDARD, Engine};
use futures_util::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use server::{Result, Server};
use tauri::{ipc::Channel, State};
use tokio::sync::{mpsc, oneshot};
use tokio_tungstenite::{connect_async, tungstenite::Message};

#[derive(Default)]
struct Workspace {
    generation: u64,
    server: Option<Arc<Server>>,
    address: Option<String>,
    hosts: HashMap<String, tasks::Host>,
    links: HashMap<String, Link>,
}

struct Link {
    native: bool,
    input: mpsc::Sender<Input>,
    _cancel: oneshot::Sender<()>,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Input {
    Input { data: String },
    Resize { cols: u16, rows: u16 },
    Scroll { lines: i32, row: u16 },
    Painted,
}

#[derive(Serialize)]
#[serde(tag = "type", content = "data", rename_all = "lowercase")]
enum Output { Ready, Bytes(String) }

type Desktop<'a> = State<'a, Mutex<Workspace>>;

fn active(state: &Desktop<'_>) -> Result<Arc<Server>> {
    state.lock().unwrap().server.clone().ok_or_else(|| "请先连接服务器".into())
}

#[tauri::command]
async fn connect(address: String, token: String, state: Desktop<'_>) -> Result<Value> {
    let generation = {
        let mut w = state.lock().unwrap();
        w.generation += 1;
        w.generation
    };
    let input = address;
    let address = server::normalize_address(input.clone())?;
    let (server, config) = Server::login(&input, &token).await?;
    let mut w = state.lock().unwrap();
    if w.generation != generation { return Err("连接请求已取消".into()); }
    let server = Arc::new(server);
    w.links.retain(|_, link| link.native);
    w.hosts.insert(address.clone(), tasks::Host::new(server.clone(), config.clone()));
    w.address = Some(address);
    w.server = Some(server);
    Ok(config)
}

#[tauri::command]
fn disconnect(state: Desktop<'_>) {
    let mut w = state.lock().unwrap();
    w.generation += 1;
    w.links.retain(|_, link| link.native);
    w.server = None;
    if let Some(address) = w.address.take() { w.hosts.remove(&address); }
}

#[tauri::command]
async fn read_resource(resource: String, path: String, refresh: bool, state: Desktop<'_>) -> Result<Value> {
    active(&state)?.read(&resource, &path, refresh).await
}

#[tauri::command]
async fn new_session(kind: String, cwd: String, state: Desktop<'_>) -> Result<Value> {
    active(&state)?.create(&kind, &cwd).await
}

async fn pump(request: tokio_tungstenite::tungstenite::handshake::client::Request, mut input: mpsc::Receiver<Input>, output: Channel<Output>) -> Result<()> {
    let (socket, _) = tokio::time::timeout(Duration::from_secs(12), connect_async(request)).await
        .map_err(|_| "终端连接超时")?.map_err(|e| format!("终端握手失败：{e}"))?;
    let (mut writer, mut reader) = socket.split();
    output.send(Output::Ready).map_err(|e| e.to_string())?;
    let mut painting = false;
    loop {
        tokio::select! {
            value = input.recv() => match value {
                None => return Ok(()),
                Some(Input::Painted) => painting = false,
                Some(message) => {
                    let json = serde_json::to_string(&message).map_err(|e| e.to_string())?;
                    writer.send(Message::Text(json.into())).await.map_err(|e| e.to_string())?;
                }
            },
            event = reader.next(), if !painting => match event {
                Some(Ok(Message::Binary(b))) => {
                    output.send(Output::Bytes(STANDARD.encode(b))).map_err(|e| e.to_string())?;
                    painting = true;
                }
                Some(Ok(Message::Ping(p))) => writer.send(Message::Pong(p)).await.map_err(|e| e.to_string())?,
                Some(Ok(Message::Close(_))) | None => return Err("终端连接已关闭".into()),
                Some(Err(e)) => return Err(format!("终端连接中断：{e}")),
                _ => {}
            },
        }
    }
}

#[tauri::command]
async fn native_attach(key: String, target: native::Target, sftp: bool, deployment: Option<native::Deployment>, output: Channel<Output>, state: Desktop<'_>) -> Result<()> {
    let (tx, rx) = mpsc::channel(96);
    let (cancel, cancelled) = oneshot::channel();
    {
        let mut w = state.lock().unwrap();
        if w.links.contains_key(&key) { return Err("会话已打开".into()); }
        w.links.insert(key.clone(), Link { native: true, input: tx, _cancel: cancel });
    }
    let result = tokio::select! {
        r = native::terminal(target, sftp, deployment, rx, output) => r,
        _ = cancelled => Ok(()),
    };
    state.lock().unwrap().links.remove(&key);
    result
}

#[tauri::command]
async fn attach(key: String, sid: String, output: Channel<Output>, state: Desktop<'_>) -> Result<()> {
    let (tx, rx) = mpsc::channel(96);
    let (cancel, cancelled) = oneshot::channel();
    let request = {
        let mut w = state.lock().unwrap();
        let req = w.server.as_ref().ok_or("请先连接服务器")?.websocket(&sid)?;
        if w.links.contains_key(&key) { return Err("终端已连接".into()); }
        w.links.insert(key.clone(), Link { native: false, input: tx, _cancel: cancel });
        req
    };
    let result = tokio::select! {
        res = pump(request, rx, output) => res,
        _ = cancelled => Ok(()),
    };
    state.lock().unwrap().links.remove(&key);
    result
}

#[tauri::command]
async fn terminal_input(key: String, message: Input, state: Desktop<'_>) -> Result<()> {
    let tx = state.lock().unwrap().links.get(&key).map(|l| l.input.clone()).ok_or("终端已断开")?;
    tx.send(message).await.map_err(|_| "终端已断开".into())
}

#[tauri::command]
fn detach(key: String, state: Desktop<'_>) { state.lock().unwrap().links.remove(&key); }

#[tauri::command]
fn window_action(op: String, window: tauri::Window) -> Result<()> {
    let result = match op.as_str() {
        "min" => window.minimize(),
        "max" => if window.is_maximized().map_err(|e| e.to_string())? {window.unmaximize()} else {window.maximize()},
        "close" => window.close(),
        "drag" => window.start_dragging(),
        _ => return Err("未知窗口操作".into()),
    };
    result.map_err(|e| e.to_string())
}

fn main() {
    if update::run_helper() { return; }
    tauri::Builder::default()
        .manage(Mutex::new(Workspace::default()))
        .manage(update::Updates::default())
        .invoke_handler(tauri::generate_handler![connect, disconnect, tasks::task_hosts, tasks::task_watch, tasks::task_snapshot, tasks::task_activate, tasks::task_restore, tasks::task_forget, read_resource, new_session, attach, terminal_input, detach, native_attach, files::browse, files::change_file, files::transfer, metrics::sample, window_action, server::normalize_address, server::probe_service, update::updater_ready, update::check_update, update::download_update, update::install_update])
        .run(tauri::generate_context!())
        .expect("start Easy Vibe Desktop");
}
