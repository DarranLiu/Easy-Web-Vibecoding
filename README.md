<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

<h1 align="center">Easy Web Vibecoding</h1>

<p align="center"><strong>Run coding agents in your browser with saved multi-screen splits, conversation recovery, cross-agent context handoff, CLI updates, file uploads and previews, resource monitoring, and mobile controls.</strong></p>

<p align="center">
  <a href="https://github.com/DarranLiu/Easy-Web-Vibecoding/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/DarranLiu/Easy-Web-Vibecoding/tests.yml?label=tests" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-blue" alt="Python 3.10+">
</p>

## Windows desktop preview

[Download Preview 12 for Windows x64](https://github.com/DarranLiu/Easy-Web-Vibecoding/releases/tag/desktop-v0.1.0-preview.12) · [Source and build guide](https://github.com/DarranLiu/Easy-Web-Vibecoding/blob/desktop/windows-rust/desktop/README.md) · [Share feedback](https://github.com/DarranLiu/Easy-Web-Vibecoding/discussions/8)

First install: download the ZIP from the release assets, extract it, and run `easy-vibe-desktop.exe`. Requires Windows 10/11 x64 and Microsoft Edge WebView2 Runtime. Already installed? Open **Client Update** at the bottom of the app.

Testers and Rust/WebView2 contributors are welcome. Share setup feedback in the discussion, or open an issue or PR to help improve the desktop app.

![Three terminals, screen tabs and the workspace tree](docs/images/en/workspace.png)

**Claude Code · Codex · Antigravity · OpenCode · Custom CLIs · Shell**

CC Terminal connects your browser to real programs through **tmux + FastAPI + xterm.js**. Close a tab or restart the web backend without stopping the tmux job. It is not a model API proxy.

**Latest on main · web build v139:** Switch panes without waiting for a save, keep typing after an upload, and read long replies on a small screen. [What changed and how to upgrade](docs/releases/v139.md).

Earlier updates: [v0.4.0 agent handoff and custom CLIs](docs/releases/v0.4.0.md), v0.3.0 workbench, and v0.2.0 CLI updates and recovery.

> Screenshots use the actual frontend with isolated synthetic data, not a private deployment. English preview labels are translated for documentation; the shipped interface is primarily Chinese.

## Quick start

On a Linux server with Python 3.10+ and tmux:

```bash
git clone https://github.com/DarranLiu/Easy-Web-Vibecoding.git
cd Easy-Web-Vibecoding
mkdir -p "$HOME/projects"
export CC_WEB_ROOTS="$HOME/projects"
export CC_WEB_DEFAULT_DIR="$HOME/projects"
./run.sh
```

First launch installs dependencies and creates an access token. Interactive launches print it; non-interactive launches store it in `~/.cc-web-token` with owner-only permissions. Install and sign in to your chosen agents separately.

The default address is `http://127.0.0.1:8000`. For a remote server, run this **on your own computer**:

```bash
ssh -N -L 18000:127.0.0.1:8000 your-user@your-server
```

Keep SSH connected, open `http://127.0.0.1:18000`, and enter the server's token. Read the [deployment guide](docs/DEPLOYMENT.en.md) before using a public reverse proxy or tunnel.

## Keep your workspace

Each screen holds up to four resizable panes. Name and reorder screens, move terminals between them, and split sessions from different projects. The sidebar expands into individual sessions and follows the focused pane.

If a split would be too small to read, temporary tabs take its place. Widen the window or close the inspector to restore the split and its proportions. Choose compact or comfortable UI spacing separately from terminal font size.

Saved screens, pane sizes and focus follow the same token and selected profile. Desktop and mobile layouts are separate. Conflicting edits preserve a recovery copy instead of silently overwriting another layout. Wait for **Saved** before closing; sudden power loss can lose the last unsynced change.

Finished replies leave an unread dot and steady green pane outline. Focus that terminal to clear it. Closing a pane hides it; the explicit stop action terminates its background job.

## Hand a task to another agent

Click **Clone**, choose a target agent, and open it beside the source or on a new screen. The new window keeps the source directory and joins its workspace without interrupting the source process.

![Hand off Codex context to another agent](docs/images/en/session-clone.png)

The app writes a private Markdown snapshot from available conversation records and recent terminal output. Auto-sync asks the new agent to read it, report its understanding and wait.

**This starts a new conversation with a bounded snapshot, not a lossless native-session fork.** Long histories can be truncated. Check the handoff before continuing important work. The target agent may send snapshot content to its configured model provider. [Behavior and privacy](docs/AGENTS.md).

## Bring your own CLI

Open **New terminal → Custom Harness**. Enter a name and launch command. Optional settings add continue/resume commands, an initial-prompt template, mobile shortcuts and fullscreen wheel forwarding.

![Custom CLI presets and launch settings](docs/images/en/custom-harnesses.png)

Presets are shared across devices. Existing windows retain their launch snapshot if a preset changes or is removed. Exact recovery requires a resume template and bound session ID; the app does not invent IDs for unknown tools.

Commands execute with the service account's permissions. Shell syntax is supported intentionally; this is not a sandbox. Avoid credentials in commands. [Custom CLI guide](docs/AGENTS.md).

## Update tools, restore the original conversation

Compare the **running**, **shared installed**, and **official latest** versions. Update the installation without restarting existing windows, or explicitly restart the selected window into its recorded conversation.

![Version checks, updates and original-session recovery](docs/images/en/updates.png)

| Action | Result |
| --- | --- |
| Check latest | Reads release metadata; no installation or restart. |
| Update only | Updates the shared installation; existing processes keep running. |
| Update & restore | Updates, restarts the selected agent, and checks its original session. |
| Restart & restore | Restores the selected conversation without an installation update. |

Hot update **does not upgrade code inside** a running CLI. Restart can interrupt work or discard unsent input. It restores saved history, not RAM or an in-progress computation. Other windows are left alone.

Codex, Claude Code and OpenCode use the web updater. Antigravity shows local/running versions and uses native `agy update`. Custom CLI upgrades remain your responsibility. [Update and recovery guide](docs/UPDATES.en.md).

## Files stay close to the terminal

Upload references, paste screenshots or drop files. The app saves them privately and inserts paths into the captured terminal without pressing Enter. Reference uploads support 10 files per batch, 100 MiB each.

In the file browser, upload several files to one directory. If a name is taken, skip that file or choose another name. Navigating away does not redirect the batch or overwrite an existing file.

Paste a server path to browse directories or preview Markdown, text, JSON, CSV, images, audio, video, PDF and sandboxed HTML. Edit UTF-8 files with conflict detection, or inspect Git changes without committing.

![Preview a project file inside the workbench](docs/images/en/file-preview.png)

GPU and storage panels show resource usage. Connection records identify shared-token devices. Codex usage is a small toolbar battery with a reset countdown; requests share a ten-minute server cache.

## Work from your phone

Recent sessions, swipe scrolling and native slash-command shortcuts reduce keyboard use. Esc, Tab, arrows and Enter let you handle model menus and confirmations.

Expand a pane to read more lines without losing the terminal keys. Exit reading mode to bring the workspace controls back. This does not change the desktop layout.

<p align="center"><img src="docs/images/en/mobile-commands.png" width="390" alt="Mobile terminal with native command shortcuts"></p>

Ctrl+C / Ctrl+Shift+C / Cmd+C copy selected text instead of interrupting the agent. Use the explicit interrupt action to cancel. Bundled fonts, IME handling and terminal-aware scrolling address common Windows and mobile issues.

## Configuration and security

| Setting | Purpose |
| --- | --- |
| `CC_WEB_ROOTS` / `CC_WEB_DEFAULT_DIR` | Allowed file roots and initial directory. |
| `CC_WEB_UPLOAD_DIR` | Reference-file cache inside an allowed root. |
| `CC_WEB_TOKEN` | Pin a strong, stable shared token. |
| `CC_WEB_CLAUDE` / `CC_WEB_CODEX` / `CC_WEB_OPENCODE` / `CC_WEB_ANTIGRAVITY` | Override executable paths. |

This is a **remote terminal for trusted operators**, not multi-tenant hosting. A profile is not a separate user account. Token holders can generally act as the service user.

Keep authentication enabled; prefer a VPN, SSH tunnel or identity-aware HTTPS proxy. File allowlists protect file APIs, not terminal commands. Signed expiring HttpOnly cookies, private state files and sandboxed previews remain enabled. Never publish credentials, private transcripts, uploads or deployment backups. [Security policy](SECURITY.md).

## Development and details

```bash
python -m unittest discover -s tests -v
python scripts/check_release.py
npm ci
npx playwright install chromium
npm run test:browser
```

[Deployment](docs/DEPLOYMENT.en.md) · [Updates](docs/UPDATES.en.md) · [Agent handoff](docs/AGENTS.md) · [Problems solved](docs/PROBLEMS_SOLVED.en.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Discussions](https://github.com/DarranLiu/Easy-Web-Vibecoding/discussions)

**MIT licensed.** See [third-party notices](THIRD_PARTY_NOTICES.md) and the [project identity policy](TRADEMARKS.md). A star helps others discover the project.
