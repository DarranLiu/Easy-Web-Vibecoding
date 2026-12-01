# Easy Vibe Desktop · Windows 预览版

在 Windows 10/11 x64 上运行的 Easy Web Vibecoding 客户端。服务端继续在 Linux 上运行。桌面工作区使用 Rust、Tauri 2 和 WebView2，终端使用仓库内的 xterm.js。

## 连接服务器

1. 在已有 Linux 服务端启动 Easy Web Vibecoding。需要连接的编码工具应已在该服务器配置完成。
2. 如果服务仅监听服务器本机，在 Windows PowerShell 中运行 `ssh -N -L 18000:127.0.0.1:8000 用户名@服务器`，使用期间保持此窗口打开。若已有 HTTPS 服务可直接使用其地址。
3. 解压 Windows x64 构建产物，启动 `easy-vibe-desktop.exe`。点击“连接服务器”，填入 `http://127.0.0.1:18000` 或 HTTPS 地址，以及服务签发的访问令牌。
4. 左栏选择运行中的会话，或点击“新建终端”。打开两个标签后可点击“并排”，分别在两个终端中输入。下栏可进入当前会话的目录并预览文本。右栏按服务端配置显示多主机、多卡的利用率、显存与进程。

退出桌面应用或关闭标签会分离客户端，服务器上的 tmux 任务继续运行。地址可以记住，访问令牌和登录 Cookie 仅保存在进程内存中。远程主机需要正常的 HTTPS 证书；本机回环地址支持 HTTP。

## 从源码运行

安装 Rust stable MSVC、Visual Studio C++ 生成工具和 Microsoft Edge WebView2 Evergreen Runtime。在完整仓库中运行：

```powershell
cd desktop
cargo run --release --locked
```

生成程序位于 `target/release/easy-vibe-desktop.exe`。通常 Windows 11 已安装 WebView2。便携版不包含运行时。使用 GitHub Actions 的 Windows desktop 工作流也可生成 ZIP，其中含有 EXE、许可证以及 SHA-256 校验值。

## 服务协议

Rust 先调用 `POST /api/login`，以本次登录的 Cookie 访问 HTTP 和终端 WebSocket。UI 通过类型受限的本地 IPC 使用会话、文件、GPU 和终端操作。终端输入与尺寸使用 JSON，输出保留原始字节交由 xterm.js 解码。GPU 数据来自服务端配置的采样主机。

Windows 工作流启动编译好的 EXE，并通过本机临时服务验证登录、WebSocket Cookie、分段中文输出、输入回传、窗口尺寸、双栏会话、带特殊字符的文件路径及多卡展示。工作流的预览图使用测试数据。
