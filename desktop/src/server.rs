use std::{net::IpAddr, sync::Arc, time::Duration};

use reqwest::{
    cookie::{CookieStore, Jar},
    redirect::Policy,
    Client, RequestBuilder,
};
use serde_json::{json, Value};
use tokio_tungstenite::tungstenite::{client::IntoClientRequest, handshake::client::Request, http::header::COOKIE};
use url::{Host, Url};

pub type Result<T> = std::result::Result<T, String>;

pub struct Server {
    base: Url,
    client: Client,
    jar: Arc<Jar>,
}

fn server_url(address: &str) -> Result<Url> {
    let mut url = Url::parse(address.trim()).map_err(|_| "请输入完整的服务地址，例如 http://127.0.0.1:18000".to_string())?;
    let local = match url.host() {
        Some(Host::Domain(host)) => host.eq_ignore_ascii_case("localhost"),
        Some(Host::Ipv4(ip)) => IpAddr::V4(ip).is_loopback(),
        Some(Host::Ipv6(ip)) => IpAddr::V6(ip).is_loopback(),
        None => false,
    };
    if url.host().is_none() || !(url.scheme() == "https" || (url.scheme() == "http" && local)) {
        return Err("远程连接请使用 HTTPS，或通过 SSH 隧道连接本机回环地址。".into());
    }
    if !url.username().is_empty() || url.password().is_some() || url.query().is_some() || url.fragment().is_some() {
        return Err("服务地址不能含用户名、密码、查询参数或片段。".into());
    }
    if !url.path().ends_with('/') {
        url.path_segments_mut().map_err(|_| "无效地址")?.push("");
    }
    Ok(url)
}

async fn response(request: RequestBuilder) -> Result<Value> {
    let reply = request.send().await.map_err(|e| format!("连接失败：{}", e.without_url()))?;
    let status = reply.status();
    if !status.is_success() {
        let detail = reply.json::<Value>().await.ok().and_then(|v| v["detail"].as_str().map(str::to_owned));
        return Err(format!("HTTP {} · {}", status.as_u16(), detail.as_deref().unwrap_or("服务请求失败")));
    }
    reply.json().await.map_err(|_| "服务没有返回预期的 JSON 数据。".into())
}

impl Server {
    pub async fn login(address: &str, token: &str) -> Result<(Self, Value)> {
        let base = server_url(address)?;
        let jar = Arc::new(Jar::default());
        let client = Client::builder().cookie_provider(jar.clone()).redirect(Policy::none())
            .connect_timeout(Duration::from_secs(8)).timeout(Duration::from_secs(35))
            .build().map_err(|e| e.to_string())?;
        let server = Self { base, client, jar };
        response(server.client.post(server.url("api/login")?).json(&json!({"token":token.trim()}))).await?;
        let config = response(server.client.get(server.url("api/config")?)).await?;
        if !config["types"].is_object() || !config["defaultDir"].is_string() {
            return Err("该地址没有返回 Easy Web Vibecoding 的服务配置。".into());
        }
        Ok((server, config))
    }

    fn url(&self, path: &str) -> Result<Url> {
        self.base.join(path).map_err(|e| e.to_string())
    }

    pub async fn read(&self, resource: &str, path: &str, refresh: bool) -> Result<Value> {
        let route = match resource {
            "sessions" => "api/sessions",
            "gpu" => "api/gpu",
            "files" => "api/fs",
            "preview" => "api/fs/text",
            _ => return Err("未知资源".into()),
        };
        let mut url = self.url(route)?;
        match resource {
            "files" | "preview" => { url.query_pairs_mut().append_pair("path", path); }
            "gpu" if refresh => { url.query_pairs_mut().append_pair("refresh", "1"); }
            _ => {}
        }
        response(self.client.get(url)).await
    }

    pub async fn create(&self, kind: &str, cwd: &str) -> Result<Value> {
        response(self.client.post(self.url("api/sessions")?).json(&json!({"type":kind,"cwd":cwd,"mode":"new"}))).await
    }

    pub fn websocket(&self, sid: &str) -> Result<Request> {
        if sid.is_empty() || sid.len() > 128 || !sid.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
            return Err("无效的会话 ID".into());
        }
        let mut url = self.url(&format!("ws/term/{sid}"))?;
        let cookie = self.jar.cookies(&url);
        let scheme = if url.scheme() == "https" { "wss" } else { "ws" };
        url.set_scheme(scheme).map_err(|_| "无效的 WebSocket 地址")?;
        let mut request = url.as_str().into_client_request().map_err(|e| e.to_string())?;
        if let Some(cookie) = cookie {
            request.headers_mut().insert(COOKIE, cookie);
        }
        Ok(request)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn endpoint_preserves_prefix_and_restricts_plaintext() {
        assert_eq!(server_url("https://test.invalid/easy").unwrap().join("api/config").unwrap().path(), "/easy/api/config");
        for s in ["http://127.0.0.1:18000", "http://[::1]:8000", "https://test.invalid"] { assert!(server_url(s).is_ok()); }
        for s in ["http://test.invalid", "file:///C:/", "https://u:p@test.invalid", "https://test.invalid/?token=x"] { assert!(server_url(s).is_err()); }
    }
}
