# Easy Vibe Desktop · Windows x64

解压 ZIP，双击 `easy-vibe-desktop.exe`。需要 Windows 10/11 x64 和 Microsoft Edge WebView2 Runtime。主机资料、布局、命令片段和笔记保存在此 Windows 用户的应用数据中。访问令牌和登录 Cookie 仅保存在本次连接的内存中。

## 三种连接

- **本机 PowerShell**：在主机库双击本机即可打开。文件区从 Windows 用户目录开始，监控显示本机 CPU、内存、网络和系统盘。
- **SSH**：选择「新建主机」，填写主机地址、用户名、端口和可选的私钥路径。交互终端使用 Windows OpenSSH，首次连接时请核对主机指纹。图形文件区使用 SFTP，后台文件和监控连接需要已经信任该主机，且通过密钥或 ssh-agent 免交互登录。在主机详情也可单独打开交互式 SFTP。SSH 系统指标需要远端 Linux 和 Python 3，NVIDIA GPU 读数还需要 nvidia-smi。
- **Easy 工作区**：连接运行 Easy Web Vibecoding 的 Linux 服务，填写局域网 IP 或内网穿透地址及服务端令牌。例如 `lab-node.local:8000` 或 `https://vibe.example/easy`。私网 IP 默认 HTTP，公网域名默认 HTTPS，也可显式填写协议。HTTP 明文连接适用于可信网络。服务端需监听可达的网卡，穿透服务需同时转发 HTTP 与 WebSocket 并保留路径前缀。使用 SSH 隧道时可先执行 `ssh -N -L 18000:127.0.0.1:8000 用户名@服务器`，再连接 `http://127.0.0.1:18000`。从会话选择器接回 tmux 或新建服务器支持的 Agent。关闭 Easy 标签后任务继续运行。关闭本机或直接 SSH 标签会结束该终端连接。

## 使用工作台

主机可收藏、分组、加标签和搜索。双击连接，Ctrl+K 可搜索主机、会话、命令片段和笔记。打开多个标签后选择并排、上下或三栏。拖动文件区上沿或监控区左沿可调整大小。单击文件以选择，双击目录以进入、双击文本以预览。文件工具栏支持上传、下载、新建和重命名。Easy 工作区支持带版本检查的文本保存。

监控显示当前主机的实测指标。「GPU」页在 Easy 模式下保留服务端的多节点、多卡及进程明细。在已有服务端查看 CPU、内存和网络趋势需要带 `/api/system` 的后端。旧服务仍可用原有会话、文件和 GPU 接口。Windows 本机装有 NVIDIA 驱动和 nvidia-smi 时，还能查看本机每张卡的利用率、显存、温度和功耗。直接 SSH 会话与图形文件区的目录可分别导航。

## 缺少服务时部署

连接 Easy 工作区会先检测所填入口。直接连接 SSH 主机也会后台检查该主机默认的 8000 端口。入口未就绪时，选择对应的 SSH 主机并确认监听 IP、端口，然后在 SSH 终端亲自授权 sudo。内网穿透域名对应的源站 SSH 地址需要你指定。客户端会在该主机上复核端口；已有 Easy 服务会保留原令牌，其他程序占用端口时会停止。

自动安装支持 Debian/Ubuntu、Python 3.10+ 和 systemd，使用普通 SSH 用户。sudo 用于系统软件包和用户服务持久运行。服务源码固定到项目的一个提交，远端需要能访问 GitHub、软件包源和 Python 包索引。服务由 SSH 用户运行，认证凭据仅保存在该账户的 `~/.config/easy-vibe-desktop/env`（0600）。安装成功后客户端会重新检测并登录；取消 sudo 或连接失败会在终端中显示原因。重新打开客户端后可用远端保存的令牌登录。服务日志可用 `journalctl --user -u easy-vibe-desktop.service` 查看。

## 在线更新

打开左下角「工作台设置」，依次选择「检查更新」「下载更新」「安装并重启」。桌面端识别本项目 GitHub 发布页的 `desktop-v` 标签，从官方 EXE 资产下载并校验 SHA-256，在原位置替换便携程序。请将客户端放在当前用户可写的目录中。新窗口启动失败会恢复旧版本。主机资料、片段和笔记保存在用户数据目录中。旧的 Preview 1 和 2 首次需要手动下载，之后可在应用内更新。

## 开发

安装 Rust stable MSVC、Visual Studio C++ 生成工具和 WebView2，在完整仓库的 `desktop` 目录执行 `cargo run --release --locked`。Windows Actions 编译最终 EXE，并通过 WebView2 操作真实窗口。CI 截图里的远程会话和 GPU 数值来自测试服务。
