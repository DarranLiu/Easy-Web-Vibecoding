# Agent Handoff and Custom CLIs / Agent 接力与自定义 CLI

## Context handoff

1. Focus a source terminal and click the CopyPlus clone icon. Stopped windows can also be selected from session actions.
2. Choose an installed agent or custom preset. The working directory stays locked to the source directory.
3. Choose a split or a new screen. Auto-sync is enabled by default; uncheck it to avoid sending an initial instruction.
4. Review the target's summary before continuing. The source is read-only throughout this operation.

The target is a **new native conversation**, not the same conversation ID. The snapshot contains available local transcript content and recent terminal output, with size limits: large JSONL logs use a 128 KiB head and 384 KiB tail, individual extracted turns can be shortened, and the assembled body is capped around 160,000 characters. OpenCode extraction is limited to 400 messages. Formats and CLI versions may expose less history. A terminal-only source cannot provide hidden native history.

Snapshots use owner-only files under `.cc-web-uploads/context-clones/` in the configured allowed upload area, or `.cc-web-clones/` in the project. They can contain private prompts, paths and outputs. They are not automatically deleted, encrypted, or separated between users sharing the service account. The target CLI may transmit them to its configured provider. Choose a trusted target and review sensitive content first.

Built-in agents receive the initial instruction via their native launch arguments. Custom presets can use `{prompt}`; without that template the application attempts delayed terminal input after detecting a foreground child. Foreground detection does not prove that every custom TUI is ready. Inspect its prompt if the handoff does not appear. Restarting a built-in clone removes the initial handoff arguments rather than sending them again.

## Custom presets

Open New terminal, then Custom Harness. A preset requires a name and launch command, for example `my-agent --interactive`. Optional fields:

| Field | Purpose |
| --- | --- |
| Continue command | An argument suffix such as `--continue`, or an explicit command supported by that CLI. |
| Resume template | An argument suffix or command containing `{id}`. Bind the exact native ID before requesting recovery. |
| Initial prompt template | A suffix or command containing `{prompt}` for clone handoff. Confirm it starts an interactive session for your CLI. |
| Quick commands | Native slash commands exposed on mobile. |
| Alternate-screen scrolling | Forward SGR wheel events to a fullscreen TUI. |

Commands are deliberately shell-capable and run as the service user. Syntax validation is not a security sandbox. Do not add untrusted commands or embed credentials in presets. Presets are private server-side JSON, shared across authenticated devices. Existing windows keep their saved preset snapshot. A custom tool without a native ID binding exposes the web window ID, clearly identified as such.

Antigravity is built in rather than a custom preset. Install `agy` separately or set `CC_WEB_ANTIGRAVITY`. Its version panel does not claim to check an official remote release; use `agy update`. Agent support does not imply affiliation or bundled accounts/models.

## 中文说明

在源窗口点击克隆图标，选择目标 Agent 或自定义预设，以及当前分屏或新屏幕。新窗口保持相同目录，源窗口不中断；可以关闭默认开启的自动同步，避免自动发送首条指令。

这是**生成快照后新开对话**，不是复制原生会话 ID，也不能保证所有历史都在里面。大 JSONL 记录只读取开头 128 KiB 与结尾 384 KiB，单条长消息会截断，组装正文约限制为 16 万字符；OpenCode 最多提取 400 条消息。没有落盘或格式不支持的内容无法恢复。接力后请先核对目标 Agent 的理解，再继续重要任务。

快照以仅当前用户可读的文件保存，目录为允许上传区域的 `.cc-web-uploads/context-clones/`，或项目下的 `.cc-web-clones/`。其中可能包含私人提示词、路径和输出；不会自动清理，不提供加密或共享账号下的用户隔离。目标 CLI 可能把内容发给它的模型服务，请只交给可信目标。

自定义 Harness 只需名称和启动命令。可选配置续上次命令、包含 `{id}` 的恢复模板、包含 `{prompt}` 的克隆首条指令模板、手机快捷命令及全屏滚轮。没有首条指令模板时会尝试在检测到前台子进程后输入，不能保证所有第三方界面的就绪时机，需自行确认结果。

预设支持 Shell 语法，以服务用户权限执行，不是安全沙盒，不要写入密钥。更改或删除预设不会改写已有窗口保存的配置。恢复需要精确会话 ID；未知工具未绑定时只能复制网页窗口 ID，不会冒充原生 ID。Antigravity 使用独立安装的 `agy`，通过 `agy update` 更新。
