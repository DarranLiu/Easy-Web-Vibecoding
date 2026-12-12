<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong></p>

<h1 align="center">Easy Web Vibecoding</h1>

<p align="center"><strong>在浏览器里使用编程 Agent，支持多屏分屏与布局保存、原会话恢复、跨 Agent 上下文接力、CLI 更新、文件上传预览、资源监控和手机操作。</strong></p>

<p align="center">
  <a href="https://github.com/DarranLiu/Easy-Web-Vibecoding/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/DarranLiu/Easy-Web-Vibecoding/tests.yml?label=tests" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-blue" alt="Python 3.10+">
</p>

## Windows 桌面预览版

[下载 Windows x64 Preview 12](https://github.com/DarranLiu/Easy-Web-Vibecoding/releases/tag/desktop-v0.1.0-preview.12) · [源码与构建指南](https://github.com/DarranLiu/Easy-Web-Vibecoding/blob/desktop/windows-rust/desktop/README.md) · [试用反馈](https://github.com/DarranLiu/Easy-Web-Vibecoding/discussions/8)

首次使用：在发行页的 Assets 下载 ZIP，解压后运行 `easy-vibe-desktop.exe`。需要 Windows 10/11 x64 和 Microsoft Edge WebView2 Runtime。已有客户端可从底部的 **客户端更新** 检查新版。

欢迎试用和参与 Rust / WebView2 开发。安装或使用体验可以发到讨论区，也欢迎开 Issue 或提交 PR 一起完善客户端。

![多终端工作台、屏幕标签与工作区会话树](docs/images/workspace.png)

**Claude Code · Codex · Antigravity · OpenCode · 自定义 CLI · 普通终端**

界面叫 **CC Terminal**，通过 **tmux + FastAPI + xterm.js** 连接服务器上真正运行的程序。关闭网页或重启 Web 后端，不会停止 tmux 中的任务。它不是模型 API 中转站。

**主分支更新 · 网页版 v139：** 切窗不用等布局保存，上传后可以接着输入，手机放大终端能看更多行。[改动和升级方法](docs/releases/v139.md)。

此前更新：[v0.4.0 跨 Agent 接力与自定义 CLI](docs/releases/v0.4.0.md)、v0.3.0 紧凑工作台、v0.2.0 CLI 更新与会话恢复。

> 截图由真实前端和隔离的虚构数据生成，不包含私人部署信息。英文 README 使用英文预览；实际应用当前以中文界面为主。

## 快速开始

服务器需有 Python 3.10+ 和 tmux，推荐 Linux：

```bash
git clone https://github.com/DarranLiu/Easy-Web-Vibecoding.git
cd Easy-Web-Vibecoding
mkdir -p "$HOME/projects"
export CC_WEB_ROOTS="$HOME/projects"
export CC_WEB_DEFAULT_DIR="$HOME/projects"
./run.sh
```

首次运行安装依赖并生成访问 Token。交互启动在终端显示；非交互启动保存在仅当前用户可读的 `~/.cc-web-token`。需要自行安装并登录想使用的 Agent。

默认只监听 `http://127.0.0.1:8000`。如果部署在远程服务器，在**你自己的电脑**上执行：

```bash
ssh -N -L 18000:127.0.0.1:8000 your-user@your-server
```

保持 SSH 连接，浏览器打开 `http://127.0.0.1:18000`，输入服务器生成的 Token。公网穿透或反向代理部署请先看[部署指南](docs/DEPLOYMENT.md)。

## 多个项目，不用来回找窗口

每个屏幕最多四个分屏，支持多个屏幕、改名、排序、调整比例、跨屏移动窗口，也能把不同项目的终端放在一起。左侧工作区展开后直接选择会话，点击终端时会定位对应条目。

分屏太小时，网页会临时改用标签显示。拉宽窗口或收起检查器，原来的分屏和比例就会回来。界面密度可以选“紧凑”或“舒适”，不影响终端字号。

屏幕、分屏位置、比例和焦点随相同 Token 与选定布局档案保存，手机和电脑分别保存。多浏览器冲突时保留恢复副本，不静默覆盖。关闭前等待“已保存”；突然断电仍可能丢失最后未同步的修改。

回复完成后出现未读点和持续绿色窗格边框，进入对应终端即可清除。关闭分屏只隐藏窗口，明确点击停止才结束后台会话。

## 让另一个 Agent 接着做

点击**克隆**图标，选择目标 Agent，在当前屏幕分屏或新屏幕打开。新窗口沿用原目录，加入同一工作区，不中断源任务。

![把 Codex 上下文交给另一个 Agent](docs/images/session-clone.png)

程序从可用的本地对话记录和终端历史生成私密 Markdown 快照。自动同步会让目标 Agent 读取快照、汇报理解到的状态，再等待你的下一步指令。

**这是带着上下文新开对话，不是原生会话的无损复制。** 长历史会截断，没有落盘的内容无法找回。重要任务请先核对接力结果。目标 Agent 可能把快照内容发给它配置的模型服务。[行为与隐私说明](docs/AGENTS.md)。

## 接入你自己的 CLI

在“新建终端”里打开**自定义 Harness**，填写名称和启动命令即可。按需配置续上次、按 ID 恢复、克隆首条消息、手机快捷命令和全屏滚轮转发。

![管理自定义 CLI 与启动设置](docs/images/custom-harnesses.png)

预设保存在服务端，电脑和手机共享。修改或删除预设后，已有窗口仍保留自己的启动配置。精确恢复需要恢复模板和绑定的会话 ID，不会替未知工具猜会话。

启动命令按服务账号权限执行，支持 Shell 语法，但**不是沙盒**。不要把凭据直接写进命令。[自定义 CLI 说明](docs/AGENTS.md)。

## 更新程序，再回到原来的对话

版本面板显示**当前窗口、共享安装、官方最新**。可以只更新安装、不动工作中的窗口；也可以明确选择重启某个窗口并恢复原会话。

![检查版本、更新与恢复原会话](docs/images/updates.png)

| 操作 | 会发生什么 |
| --- | --- |
| 检测最新版本 | 只查版本，不安装、不重启。 |
| 仅更新 | 更新共享安装，已有进程保持原样。 |
| 更新并恢复 | 更新后重启选中窗口，核对原会话是否加载。 |
| 重启并恢复 | 不安装更新，恢复选中窗口的原会话。 |

“热更新”不等于替换运行中 CLI 的内存代码。重启可能中断工作或丢失未发送草稿，恢复的是已保存对话，不是计算进程或内存。其他窗口不会一起重启。

Codex、Claude Code 和 OpenCode 支持网页更新。Antigravity 展示本地与运行版本，通过原生 `agy update` 更新；自定义 CLI 自行管理升级。[更新与恢复指南](docs/UPDATES.md)。

## 文件和终端放在一起

上传参考文件、粘贴截图或拖入文件后，文件被私密保存，路径插入刚才选中的终端，不自动回车。参考文件每次最多 10 个，每个不超过 100 MiB。

在“浏览文件”里可以一次上传多个文件。遇到同名文件可跳过或另存为，不会覆盖原文件。上传途中切换目录，也不会改变这批文件的保存位置。

输入服务器路径即可浏览目录，预览 Markdown、文本、JSON、CSV、图片、音视频、PDF 和沙盒 HTML。支持 UTF-8 编辑与保存冲突检测，也能只读查看 Git 修改。

![不用离开工作台即可预览项目文件](docs/images/file-preview.png)

资源面板查看 GPU 和存储，连接记录帮助识别共用 Token 的设备。Codex 用量以小电量图标和重置倒计时显示，多个入口共享十分钟请求缓存。

## 手机上也能操作

最近会话、触摸滚动和斜杠快捷命令减少反复选窗口。配合 Esc、Tab、方向键和回车，不必一直打开软键盘就能操作模型菜单与确认提示。

点终端标题栏的放大按钮，即可暂时收起管理栏，保留常用终端按键。再点一次回到原界面，不修改电脑上的布局。

<p align="center"><img src="docs/images/mobile-commands.png" width="390" alt="手机终端与原生快捷命令"></p>

Ctrl+C / Ctrl+Shift+C / Cmd+C 复制选中文字，不会作为中断发给 Agent；取消任务请用明确的中断按钮。项目也处理了中文输入法、终端滚轮和 Windows 缺少符号字体等常见问题。

## 配置与安全

| 设置 | 用途 |
| --- | --- |
| `CC_WEB_ROOTS` / `CC_WEB_DEFAULT_DIR` | 文件允许目录与默认项目目录。 |
| `CC_WEB_UPLOAD_DIR` | 允许目录内的参考文件缓存。 |
| `CC_WEB_TOKEN` | 固定一个足够强的共享 Token。 |
| `CC_WEB_CLAUDE` / `CC_WEB_CODEX` / `CC_WEB_OPENCODE` / `CC_WEB_ANTIGRAVITY` | 指定原生程序路径。 |

这是**给可信使用者的远程终端**，不是多租户托管平台。布局档案不是独立账号，持有 Token 的人通常可以服务账号身份执行操作。

不要关闭认证，优先使用 VPN、SSH 隧道或带身份验证的 HTTPS 代理。文件白名单只约束文件接口，不约束终端命令。保留签名过期 Cookie、私密状态文件和沙盒预览；不要公开凭据、对话、上传文件或部署备份。[安全说明](SECURITY.md)。

## 开发与更多说明

```bash
python -m unittest discover -s tests -v
python scripts/check_release.py
npm ci
npx playwright install chromium
npm run test:browser
```

[部署](docs/DEPLOYMENT.md) · [更新恢复](docs/UPDATES.md) · [Agent 接力](docs/AGENTS.md) · [解决过的问题](docs/PROBLEMS_SOLVED.md) · [更新记录](CHANGELOG.md) · [参与贡献](CONTRIBUTING.md) · [讨论区](https://github.com/DarranLiu/Easy-Web-Vibecoding/discussions)

**MIT 开源。** 组件许可证见[第三方声明](THIRD_PARTY_NOTICES.md)，项目名称使用遵循[标识政策](TRADEMARKS.md)。觉得有用，可以点个 Star，让更多人发现它。
