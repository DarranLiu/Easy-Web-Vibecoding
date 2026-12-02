use std::{net::{Ipv4Addr, Ipv6Addr}, sync::Arc, time::Duration};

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
    authenticated_key: bool,
    requested_layout: Option<String>,
}

fn private_v4(ip: Ipv4Addr) -> bool {
    let [a, b, _, _] = ip.octets();
    ip.is_private() || ip.is_loopback() || ip.is_link_local() || (a == 100 && (64..128).contains(&b))
}

fn connection_target(address: &str) -> Result<(Url, Option<String>)> {
    let raw = address.trim();
    if raw.is_empty() || raw.starts_with('/') || raw.contains('\\') || raw.chars().any(char::is_whitespace) {
        return Err("请填写服务地址，例如 192.168.1.20:8000 或 https://my-tunnel.example/workspace".into());
    }
    let explicit = raw.contains("://");
    let normalized = if explicit { raw.to_owned() } else if let Ok(ip) = raw.parse::<Ipv6Addr>() {
        format!("https://[{ip}]")
    } else { format!("https://{raw}") };
    let mut url = Url::parse(&normalized).map_err(|_| "请检查地址、端口与路径。".to_string())?;
    if url.host().is_none() || !matches!(url.scheme(), "http" | "https") || raw.contains('@') {
        return Err("服务地址须使用 HTTP 或 HTTPS，凭据请填入登录框。".into());
    }
    if !explicit {
        let private = match url.host() {
            Some(Host::Domain(name)) => name == "localhost" || !name.contains('.') || name.ends_with(".local"),
            Some(Host::Ipv4(ip)) => private_v4(ip),
            Some(Host::Ipv6(ip)) => ip.is_loopback() || ip.is_unique_local() || ip.is_unicast_link_local() || ip.to_ipv4_mapped().is_some_and(private_v4),
            None => false,
        };
        if private { url = Url::parse(&normalized.replacen("https://", "http://", 1)).map_err(|_| "无效的 HTTP 地址")?; }
    }
    if !url.username().is_empty() || url.password().is_some() || url.fragment().is_some() {
        return Err("请使用不含凭据或片段的 Easy 网页地址。".into());
    }
    let mut layout = None;
    for (key, value) in url.query_pairs() {
        let identifier = !value.is_empty() && value.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
        match key.as_ref() {
            "layoutDevice" if layout.is_none() && identifier && value.len() <= 48 => layout = Some(format!("desktop_{value}")),
            "layoutUser" if layout.is_none() && identifier && value.len() <= 40 && value.as_bytes()[0].is_ascii_alphanumeric() => layout = Some(format!("desktop_user_{}", value.to_ascii_lowercase())),
            "restoreLayout" if value == "1" => {},
            "ui" if value == "bridge" || value == "legacy" => {},
            _ => return Err("网页链接包含不支持的参数。请只填写服务地址，并在 Key 栏输入令牌。".into()),
        }
    }
    url.set_query(None);
    if !url.path().ends_with('/') {
        url.path_segments_mut().map_err(|_| "无效地址")?.push("");
    }
    Ok((url, layout))
}

fn server_url(address: &str) -> Result<Url> {
    connection_target(address).map(|(url, _)| url)
}


#[derive(serde::Serialize)]
pub struct Probe { state: &'static str, detail: String }

async fn probe_json(mut response: reqwest::Response) -> Result<Value> {
    let mut payload=Vec::new();
    while let Some(chunk)=response.chunk().await.map_err(|e|e.without_url().to_string())? {
        if payload.len()+chunk.len()>768*1024 {return Ok(Value::Null);}
        payload.extend_from_slice(&chunk);
    }
    Ok(serde_json::from_slice(&payload).unwrap_or(Value::Null))
}

#[tauri::command]
pub async fn probe_service(address: String) -> Result<Probe> {
    use std::error::Error;
    let base = server_url(&address)?;
    let client = Client::builder().connect_timeout(Duration::from_secs(4)).timeout(Duration::from_secs(7))
        .redirect(Policy::none()).build().map_err(|e|e.to_string())?;
    let result = |state, detail: &str| Ok(Probe {state,detail:detail.into()});
    let response = match client.get(base.join("api/config").map_err(|e|e.to_string())?).send().await {
        Ok(response) => response,
        Err(error) => {
            let mut cause: Option<&(dyn Error + 'static)> = Some(&error);
            while let Some(e) = cause {
                if e.downcast_ref::<std::io::Error>().is_some_and(|io| io.kind() == std::io::ErrorKind::ConnectionRefused) {
                    return result("check_host","入口拒绝连接，需要在目标 SSH 主机上确认服务是否已安装。");
                }
                cause = e.source();
            }
            return result("blocked",&format!("无法验证服务入口，请检查网络、域名或 TLS 证书：{}",error.without_url()));
        }
    };
    let status=response.status().as_u16();
    match status {
        401 => {
            if response.headers().contains_key(reqwest::header::WWW_AUTHENTICATE) {
                return result("blocked","入口要求网关认证，请核对代理和访问策略。");
            }
            if probe_json(response).await?["detail"]=="bad or missing token" {
                return result("auth","已检测到 Easy 服务，请输入其访问令牌。");
            }
            let schema_url=base.join("openapi.json").map_err(|e|e.to_string())?;
            if let Ok(reply)=client.get(schema_url).send().await {
                if reply.status().is_success() {
                    let schema=probe_json(reply).await?;
                    if schema["info"]["title"]=="Web CC Terminal" && ["/api/login","/api/config","/api/sessions","/api/gpu"]
                        .iter().all(|path| schema["paths"][*path].is_object()) {
                        return result("auth","已检测到 Easy 服务，请输入其访问令牌。");
                    }
                }
            }
            result("blocked","此入口返回了身份认证要求，但尚未识别出 Easy 服务。请核对转发路径。")
        }
        403 | 407 => result("blocked","网关拒绝访问，请先检查代理或访问策略。"),
        404 | 502 | 503 | 504 => result("check_host","入口没有返回 Easy 服务，请在对应的 SSH 主机上确认安装状态。"),
        200 => {
            let cfg=probe_json(response).await?;
            if cfg["types"].is_object() && cfg["defaultDir"].is_string() {result("present","Easy 服务已就绪。")}
            else {result("blocked","此地址返回了其他服务，请核对端口或反向代理路径。")}
        }
        _ => result("blocked",&format!("服务入口返回 HTTP {status}，请检查地址和转发设置。")),
    }
}

#[tauri::command]
pub fn normalize_address(address: String) -> Result<String> {
    server_url(&address).map(|u| u.as_str().trim_end_matches('/').to_string())
}

async fn response(request: RequestBuilder) -> Result<Value> {
    let reply = request.send().await.map_err(|error| {
        if error.is_timeout() { "服务请求超时".to_owned() }
        else if error.is_connect() { "无法连接到服务，请检查主机或隧道连接".to_owned() }
        else { "请求未完成，连接可能已中断".to_owned() }
    })?;
    let status = reply.status();
    if !status.is_success() {
        let detail = reply.json::<Value>().await.ok().and_then(|v| v["detail"].as_str().map(str::to_owned));
        return Err(format!("HTTP {} · {}", status.as_u16(), detail.as_deref().unwrap_or("服务请求失败")));
    }
    reply.json().await.map_err(|error| if error.is_timeout() { "读取服务响应超时".into() }
        else if error.is_body() { "读取服务响应时连接中断".into() }
        else { "服务没有返回预期的 JSON 数据。".into() })
}

impl Server {
    pub async fn login(address: &str, token: &str) -> Result<(Self, Value)> {
        let (base, requested_layout) = connection_target(address)?;
        let jar = Arc::new(Jar::default());
        let client = Client::builder().cookie_provider(jar.clone()).redirect(Policy::none())
            .connect_timeout(Duration::from_secs(8)).timeout(Duration::from_secs(35))
            .build().map_err(|e| e.to_string())?;
        let login_url = base.join("api/login").map_err(|e| e.to_string())?;
        let login = response(client.post(login_url).json(&json!({"token":token.trim()}))).await?;
        let authenticated_key = !token.trim().is_empty() && login["ok"] == true && login["auth"] == true;
        let server = Self { base, client, jar, authenticated_key, requested_layout };
        let config = response(server.client.get(server.url("api/config")?)).await?;
        if !config["types"].is_object() || !config["defaultDir"].is_string() {
            return Err("该地址没有返回 Easy Web Vibecoding 的服务配置。".into());
        }
        Ok((server, config))
    }

    fn url(&self, path: &str) -> Result<Url> {
        self.base.join(path).map_err(|e| e.to_string())
    }

    // The web service scopes this binding to the authenticated access key. The
    // renderer may confirm an offered source but cannot supply the source URL.
    async fn web_layout(&self, expected: Option<&str>) -> Result<Value> {
        if !self.authenticated_key {
            return Ok(json!({"available":false,"reason":"同步需要使用网页版的访问 Key 登录。"}));
        }
        let url = self.url("api/layout-binding/desktop")?;
        let binding = response(self.client.get(url.clone())).await?;
        let Some(device) = binding["device"].as_str().filter(|_| binding["enabled"] == true) else {
            return Ok(json!({"available":false,"reason":"当前 Key 尚未绑定网页版桌面布局。"}));
        };
        let valid = device.strip_prefix("desktop_").is_some_and(|name| !name.is_empty() && name.len() <= 48 &&
            name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-'));
        if !valid || binding["revision"].as_u64().unwrap_or(0) == 0 {
            return Err("服务返回了无效的布局绑定。".into());
        }
        if self.requested_layout.as_deref().is_some_and(|linked| linked != device) {
            return Ok(json!({"available":false,"reason":"网页链接所指的布局与当前 Key 的绑定不同。请在网页版切换并保存该布局，或用不带参数的服务地址重新登录以同步当前绑定。"}));
        }
        if expected.is_some_and(|offered| offered != device) {
            return Err("当前 Key 的布局绑定已变化，请重新检查。".into());
        }
        let layout = response(self.client.get(self.url(&format!("api/layouts/{device}"))?)).await?;
        if layout["revision"].as_u64().unwrap_or(0) == 0 {
            return Ok(json!({"available":false,"reason":"此 Key 的网页布局尚未保存。"}));
        }
        if layout["screenSchema"] != 1 || !layout["panes"].is_array() {
            return Err("此版本的网页布局暂不支持迁移。".into());
        }
        if response(self.client.get(url)).await? != binding {
            return Err("读取期间布局绑定已变化，请重新检查。".into());
        }
        Ok(if expected.is_some() { json!({"available":true,"device":device,"layout":layout}) }
           else { json!({"available":true,"device":device}) })
    }

    pub async fn read(&self, resource: &str, path: &str, refresh: bool) -> Result<Value> {
        match resource {
            "web-layout-offer" => return self.web_layout(None).await,
            "web-layout-import" => return self.web_layout(Some(path)).await,
            _ => {}
        }
        let route = match resource {
            "sessions" => "api/sessions",
            "workspaces" => "api/workspaces",
            "gpu" => "api/gpu",
            "files" => "api/fs",
            "preview" => "api/fs/text",
            "disk" => "api/disk",
            "system" => "api/system",
            "edit" => "api/fs/edit",
            _ => return Err("未知资源".into()),
        };
        let mut url = self.url(route)?;
        match resource {
            "files" | "preview" | "edit" => { url.query_pairs_mut().append_pair("path", path); }
            "gpu" if refresh => { url.query_pairs_mut().append_pair("refresh", "1"); }
            _ => {}
        }
        response(self.client.get(url)).await
    }

    pub async fn modify(&self, op:&str, path:&str, name:&str, data:&str, etag:&str) -> Result<Value> {
        let (route,body)=match op {
            "mkdir" | "touch" => (format!("api/fs/{op}"), json!({"parent": path,"name": name})),
            "rename" => ("api/fs/rename".into(),json!({"path":path,"name":name})),
            "save" => return response(self.client.put(self.url("api/fs/edit")?).json(&json!({"path":path,"text":data,"etag":etag}))).await,
            _ => return Err("未知文件操作".into()),
        };
        response(self.client.post(self.url(&route)?).json(&body)).await
    }

    pub async fn upload(&self, parent:&str, file:&std::path::Path) -> Result<()> {
        let part=reqwest::multipart::Part::file(file).await.map_err(|e|e.to_string())?;
        let form=reqwest::multipart::Form::new().text("parent",parent.to_owned()).part("file",part);
        response(self.client.post(self.url("api/fs/upload")?).timeout(Duration::from_secs(1800)).multipart(form)).await?;
        Ok(())
    }

    pub async fn download(&self, path:&str, out:&mut std::fs::File) -> Result<()> {
        use std::io::Write;
        let mut url=self.url("api/fs/download")?;
        url.query_pairs_mut().append_pair("path",path);
        let mut res=self.client.get(url).timeout(Duration::from_secs(1800)).send().await.map_err(|e|e.without_url().to_string())?
            .error_for_status().map_err(|e|e.without_url().to_string())?;
        while let Some(chunk)=res.chunk().await.map_err(|e|e.to_string())? {
            out.write_all(&chunk).map_err(|e|e.to_string())?;
        }
        Ok(())
    }

    pub async fn create(&self, kind: &str, cwd: &str) -> Result<Value> {
        response(self.client.post(self.url("api/sessions")?).json(&json!({"type":kind,"cwd":cwd,"mode":"new"}))).await
    }

    fn validate_sid(sid: &str) -> Result<()> {
        if sid.is_empty() || sid.len() > 128 || !sid.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
            return Err("无效的会话 ID".into());
        }
        Ok(())
    }

    pub async fn restore(&self, sid: &str, expected: &str) -> Result<Value> {
        Self::validate_sid(sid)?;
        let route = format!("api/sessions/{sid}/restore");
        response(self.client.post(self.url(&route)?).json(&json!({"expected":expected}))).await
    }

    pub fn websocket(&self, sid: &str) -> Result<Request> {
        Self::validate_sid(sid)?;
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
    fn copied_browser_link_keeps_entry_path_and_constrains_layout() {
        let (url, layout) = connection_target("http://lab.local:9001/easy/?layoutDevice=copy_demo").unwrap();
        assert_eq!(url.as_str(), "http://lab.local:9001/easy/");
        assert_eq!(layout.as_deref(), Some("desktop_copy_demo"));
        assert_eq!(connection_target("https://example.test/?restoreLayout=1&layoutUser=Lab&ui=bridge").unwrap().1.as_deref(), Some("desktop_user_lab"));
        for bad in ["?layoutDevice=a&layoutDevice=b", "?layoutDevice=a%2Fb", "?layoutDevice=ok&token=x", "#secret"] {
            assert!(connection_target(&format!("http://lab.local/{bad}")).is_err());
        }
    }

    #[test]
    fn endpoint_preserves_tunnel_prefixes_and_recognizes_lan_addresses() {
        assert_eq!(server_url("https://test.invalid/easy").unwrap().join("api/config").unwrap().path(), "/easy/api/config");
        for s in ["http://127.0.0.1:18000", "http://[::1]:8000", "https://test.invalid", "http://public-tunnel.example:41080", "10.1.2.3:8000"] { assert!(server_url(s).is_ok()); }
        for (input, expected) in [
            ("192.168.10.12:8000", "http://192.168.10.12:8000/"),
            ("my-server.local:8080/ws", "http://my-server.local:8080/ws/"),
            ("100.85.1.1:8000", "http://100.85.1.1:8000/"),
            ("[fd00::2]:8000", "http://[fd00::2]:8000/"),
            ("tunnel.example/prefix", "https://tunnel.example/prefix/"),
            ("https://10.0.0.8:8443", "https://10.0.0.8:8443/"),
        ] { assert_eq!(server_url(input).unwrap().as_str(), expected); }
        for s in ["ftp://test.invalid", "", "file:///C:/", "https://u:p@test.invalid", "https://test.invalid/?token=x"] { assert!(server_url(s).is_err()); }
    }
}
