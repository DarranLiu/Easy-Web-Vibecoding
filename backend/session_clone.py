"""Cross-agent / cross-harness session context cloning and self-sync launcher."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import threading
import time

from backend import (
    agent_sessions as sessions,
    config,
    custom_harnesses,
    store,
    terminal_launch,
    terminal_restart as restart,
    tmux_mgr,
)

MAX_TRANSCRIPT_HEAD = 128 * 1024
MAX_TRANSCRIPT_TAIL = 384 * 1024
MAX_MARKDOWN_CHARS = 160_000
MAX_TURN_CHARS = 4_000
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)")

AGENT_LABELS = {
    "claude": "Claude Code",
    "antigravity": "Antigravity",
    "codex": "Codex",
    "opencode": "OpenCode",
    "shell": "普通终端",
}


class CloneError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _agent_label(agent_type: str, tab: dict | None = None) -> str:
    if custom_harnesses.is_custom(agent_type):
        resolved = custom_harnesses.resolve_for_tab(tab or {"type": agent_type})
        return (resolved and resolved.get("name")) or (tab and tab.get("harnessName")) or "自定义 Harness"
    return AGENT_LABELS.get(agent_type, agent_type or "终端")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _truncate_middle(text: str, limit: int = MAX_TURN_CHARS) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    half = limit // 2 - 24
    return f"{text[:half]}\n...[已省略中间 {len(text) - 2 * half} 字符]...\n{text[-half:]}"


def _capture_scrollback(sid: str, lines: int = 500) -> list[str]:
    name = tmux_mgr.session_name(sid)
    if not tmux_mgr.session_exists("=" + name):
        return []
    res = tmux_mgr._tmux(["capture-pane", "-p", "-S", f"-{int(lines)}", "-t", "=" + name])
    if res.returncode != 0:
        return []
    cleaned = [_strip_ansi(line).rstrip() for line in res.stdout.splitlines()]
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    return cleaned


def _resolve_source_identity(sid: str, tab: dict) -> dict:
    pane = restart._existing_pane(sid)
    foreground = None
    if pane:
        try:
            foreground = restart._foreground(pane)
        except restart.RestartError:
            foreground = None

    record = sessions.load(sid)
    if not record or (not foreground and not record.get("session_id")):
        saved = sessions.recover_saved(sid)
        if saved:
            record = saved

    if foreground and foreground["comm"] in terminal_launch.AGENTS:
        agent = foreground["comm"]
        if record.get("pid") != foreground["pid"] or record.get("start") != foreground["start"]:
            try:
                args = restart._arguments(foreground["pid"])
                record = sessions.record_process(
                    sid, agent, foreground["pid"], args, pane["cwd"], sessions.environment(foreground["pid"])
                )
            except restart.RestartError:
                pass
        if agent == "codex":
            record = sessions.refresh_codex(sid, record)
        elif agent == "opencode":
            from backend import opencode_sessions
            record = opencode_sessions.refresh(sid, record)
        elif agent == "antigravity":
            from backend import antigravity_sessions
            record = antigravity_sessions.refresh(sid, record)
        elif agent == "claude":
            record = sessions.refresh_claude_transcript(sid, record)
    elif record.get("agent") == "claude":
        record = sessions.refresh_claude_transcript(sid, record)
    elif record.get("agent") == "opencode" and not foreground:
        from backend import opencode_sessions
        record = opencode_sessions.refresh(sid, record, final=True)

    source_agent = (
        record.get("agent")
        if record.get("agent") in terminal_launch.AGENTS
        else (tab.get("type") or "shell")
    )
    native_id = None
    transcript = None

    if source_agent in terminal_launch.AGENTS:
        cand = sessions.native_id(source_agent, record.get("session_id"))
        if cand:
            native_id = cand
            if source_agent == "opencode" and record.get("home"):
                db_file = Path(record["home"]) / "opencode.db"
                if db_file.is_file():
                    transcript = str(db_file)
            elif record.get("transcript") and Path(record["transcript"]).is_file():
                transcript = str(record["transcript"])
            elif source_agent == "antigravity" and record.get("home"):
                from backend import antigravity_sessions
                tp = antigravity_sessions.transcript_path(record["home"], cand)
                if tp.is_file():
                    transcript = str(tp)
    elif custom_harnesses.is_custom(source_agent):
        native_id = custom_harnesses.valid_session_id(tab.get("customSessionId"))

    scrollback = _capture_scrollback(sid)
    return {
        "alive": pane is not None,
        "sourceAgent": source_agent,
        "sourceLabel": _agent_label(source_agent, tab),
        "nativeSessionId": native_id,
        "transcriptPath": transcript,
        "scrollback": scrollback,
    }


def _read_jsonl_head_tail(path: Path) -> list[dict]:
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            if size <= MAX_TRANSCRIPT_HEAD + MAX_TRANSCRIPT_TAIL:
                raw_lines = stream.read().splitlines()
            else:
                head_chunk = stream.read(MAX_TRANSCRIPT_HEAD)
                head_end = head_chunk.rfind(b"\n")
                head_lines = head_chunk[: head_end if head_end != -1 else len(head_chunk)].splitlines()
                stream.seek(max(MAX_TRANSCRIPT_HEAD, size - MAX_TRANSCRIPT_TAIL))
                stream.readline()  # discard partial line
                tail_lines = stream.read().splitlines()
                raw_lines = [*head_lines, b'{"_clone_gap": true}', *tail_lines]
    except OSError:
        return []

    items = []
    for raw in raw_lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(obj, dict):
                items.append(obj)
        except ValueError:
            continue
    return items


def _extract_codex_turns(path: Path) -> list[str]:
    turns = []
    for obj in _read_jsonl_head_tail(path):
        if obj.get("_clone_gap"):
            turns.append("> ...[中间较早轮次已折叠，保留首尾关键上下文]...")
            continue
        kind = obj.get("type")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if kind == "response_item":
            p_type = payload.get("type")
            if p_type == "message" and payload.get("role") in {"user", "assistant"}:
                role = "User" if payload["role"] == "user" else "Assistant"
                texts = []
                for block in payload.get("content") or []:
                    if isinstance(block, dict) and isinstance(block.get("text"), str):
                        t = block["text"].strip()
                        if role == "User" and (
                            t.startswith("<environment_context>")
                            or t.startswith("<permissions instructions>")
                            or t.startswith("# AGENTS.md")
                        ):
                            continue
                        if t:
                            texts.append(t)
                if texts:
                    turns.append(f"### [{role}]\n{_truncate_middle(chr(10).join(texts))}")
            elif p_type == "function_call" and payload.get("name"):
                turns.append(f"- Tool Call: `{payload['name']}`")
    return turns


def _extract_claude_turns(path: Path) -> list[str]:
    turns = []
    for obj in _read_jsonl_head_tail(path):
        if obj.get("_clone_gap"):
            turns.append("> ...[中间较早轮次已折叠，保留首尾关键上下文]...")
            continue
        kind = obj.get("type")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        if kind not in {"user", "assistant"}:
            continue
        role = "User" if kind == "user" else "Assistant"
        content = msg.get("content")
        texts = []
        tools = []
        if isinstance(content, str) and content.strip():
            texts.append(content.strip())
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                    texts.append(block["text"].strip())
                elif block.get("type") == "tool_use" and block.get("name"):
                    tools.append(str(block["name"]))
        if texts:
            turns.append(f"### [{role}]\n{_truncate_middle(chr(10).join(texts))}")
        if tools:
            turns.append("- Tool Calls: " + ", ".join(f"`{t}`" for t in tools[:12]))
    return turns


def _extract_antigravity_turns(path: Path) -> list[str]:
    turns = []
    for obj in _read_jsonl_head_tail(path):
        if obj.get("_clone_gap"):
            turns.append("> ...[中间较早轮次已折叠，保留首尾关键上下文]...")
            continue
        kind = obj.get("type")
        content = (obj.get("content") or "").strip() if isinstance(obj.get("content"), str) else ""
        if kind == "USER_INPUT" and content:
            turns.append(f"### [User]\n{_truncate_middle(content)}")
        elif kind == "PLANNER_RESPONSE":
            tools = [
                tc.get("name")
                for tc in (obj.get("tool_calls") or [])
                if isinstance(tc, dict) and tc.get("name")
            ]
            if content:
                turns.append(f"### [Assistant]\n{_truncate_middle(content)}")
            if tools:
                turns.append("- Tool Calls: " + ", ".join(f"`{t}`" for t in tools[:12]))
    return turns


def _extract_opencode_turns(db_path: Path, session_id: str) -> list[str]:
    turns = []
    for uri_suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            with sqlite3.connect(db_path.as_uri() + uri_suffix, uri=True, timeout=0.8) as db:
                tables = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "part" in tables:
                    cols = {row[1] for row in db.execute("PRAGMA table_info(part)").fetchall()}
                    if {"session_id", "data"}.issubset(cols):
                        rows = db.execute(
                            "SELECT data FROM part WHERE session_id = ? ORDER BY rowid ASC LIMIT 400",
                            (session_id,),
                        ).fetchall()
                        for (raw_data,) in rows:
                            try:
                                p = json.loads(raw_data) if isinstance(raw_data, str) else {}
                            except ValueError:
                                continue
                            if p.get("type") == "text" and isinstance(p.get("text"), str) and p["text"].strip():
                                turns.append(f"### [Message]\n{_truncate_middle(p['text'])}")
                            elif p.get("type") == "tool" and p.get("tool"):
                                turns.append(f"- Tool Call: `{p['tool']}`")
                break
        except sqlite3.Error:
            continue
    return turns


def available_targets() -> list[dict]:
    targets = [
        {"type": "claude", "label": "Claude Code", "available": bool(config.CLAUDE_OK), "delivery": "native-flag"},
        {"type": "antigravity", "label": "Antigravity", "available": bool(config.ANTIGRAVITY_OK), "delivery": "native-flag"},
        {"type": "codex", "label": "Codex", "available": bool(config.CODEX_OK), "delivery": "native-flag"},
        {"type": "opencode", "label": "OpenCode", "available": bool(config.OPENCODE_OK), "delivery": "native-flag"},
    ]
    try:
        for h in custom_harnesses.list_harnesses():
            targets.append({
                "type": h["id"],
                "label": h["name"],
                "available": True,
                "delivery": "native-flag" if h.get("promptTemplate") else "pty-send",
            })
    except custom_harnesses.HarnessError:
        pass
    targets.append({"type": "shell", "label": "普通终端", "available": True, "delivery": "shell"})
    return targets


def inspect_source(sid: str, tab: dict, resolve) -> dict:
    try:
        cwd = str(resolve(tab.get("cwd", "")))
    except Exception as exc:
        raise CloneError("源窗口目录不在允许范围内，无法克隆", 403) from exc
    if not Path(cwd).is_dir():
        raise CloneError("源窗口工作目录已不存在，无法克隆", 400)

    info = _resolve_source_identity(sid, tab)
    return {
        "id": sid,
        "name": tab.get("name") or tab.get("title") or ("cc_" + sid),
        "cwd": cwd,
        "alive": info["alive"],
        "sourceAgent": info["sourceAgent"],
        "sourceLabel": info["sourceLabel"],
        "nativeSessionId": info["nativeSessionId"],
        "hasTranscript": bool(info["transcriptPath"]),
        "scrollbackLines": len(info["scrollback"]),
        "targets": available_targets(),
    }


def _choose_clone_dir(cwd: str, resolve) -> Path:
    try:
        upload_base = Path(config.REFERENCE_UPLOAD_DIR).expanduser()
        upload_parent = upload_base if upload_base.exists() else upload_base.parent
        resolve(str(upload_parent))
        base = upload_base / "context-clones"
    except Exception:
        base = Path(cwd) / ".cc-web-clones"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    if base.is_symlink():
        raise CloneError("克隆快照目录不安全（禁止符号链接）", 503)
    try:
        base.chmod(0o700)
    except OSError:
        pass
    return base


def write_handoff_file(sid: str, tab: dict, cwd: str, info: dict, resolve) -> Path:
    turns = []
    tpath = Path(info["transcriptPath"]) if info.get("transcriptPath") else None
    agent = info["sourceAgent"]
    if tpath and tpath.is_file():
        if agent == "codex":
            turns = _extract_codex_turns(tpath)
        elif agent == "claude":
            turns = _extract_claude_turns(tpath)
        elif agent == "antigravity":
            turns = _extract_antigravity_turns(tpath)
        elif agent == "opencode" and info.get("nativeSessionId"):
            turns = _extract_opencode_turns(tpath, info["nativeSessionId"])

    header_lines = [
        f"# Web CC Terminal 会话上下文克隆快照",
        "",
        f"- **源窗口名称**: {tab.get('name') or tab.get('title') or ('cc_' + sid)} (`cc_{sid}`)",
        f"- **源程序类型**: {info['sourceLabel']} (`{agent}`)",
        f"- **工作目录 (cwd)**: `{cwd}`",
        f"- **导出时间**: {datetime.now().isoformat(timespec='seconds')}",
    ]
    if info.get("nativeSessionId"):
        header_lines.append(f"- **源原生会话 ID**: `{info['nativeSessionId']}`")
    if info.get("transcriptPath"):
        header_lines.append(f"- **源本地会话记录路径**: `{info['transcriptPath']}`")
    header_lines.append("")

    body_parts = []
    if turns:
        body_parts.append("## 一、已提取的历史对话与操作记录\n")
        body_parts.append("\n\n".join(turns))
    if info.get("scrollback"):
        tail = "\n".join(info["scrollback"][-250:])
        body_parts.append("\n\n## 二、源终端最近屏幕输出快照\n\n```text\n" + _truncate_middle(tail, 24_000) + "\n```")
    if not turns and not info.get("scrollback"):
        body_parts.append("## 一、上下文状态说明\n\n源窗口暂无已落盘对话轮次，请直接在当前工作目录熟悉项目结构。")

    full_body = "\n".join(body_parts)
    if len(full_body) > MAX_MARKDOWN_CHARS:
        head_keep = 36_000
        tail_keep = MAX_MARKDOWN_CHARS - head_keep - 120
        full_body = (
            full_body[:head_keep]
            + "\n\n> ...[历史记录较长，中间部分已省略，可按需查阅上方源本地会话记录路径]...\n\n"
            + full_body[-tail_keep:]
        )

    markdown = "\n".join(header_lines) + "\n" + full_body + "\n"
    clone_dir = _choose_clone_dir(cwd, resolve)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = clone_dir / f"clone-{sid}-{stamp}-{secrets.token_hex(3)}.md"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(markdown)
        stream.flush()
        os.fsync(stream.fileno())
    return target


def build_sync_prompt(info: dict, cwd: str, handoff_path: Path, note: str = "") -> str:
    source_desc = f"{info['sourceLabel']}"
    if info.get("nativeSessionId"):
        source_desc += f"（原会话 ID: {info['nativeSessionId']}"
        if info.get("transcriptPath"):
            source_desc += f"，本地原记录: {info['transcriptPath']}"
        source_desc += "）"
    parts = [
        f"请同步来自 {source_desc} 的完整交互历史上下文：",
        f"1) 请先读取本地克隆快照文件 {handoff_path}（需要更多细节时可结合原会话记录），完整掌握此前需求、已完成改动与上下文状态；",
        f"2) 确认并熟悉当前项目目录 {cwd}；",
        "3) 同步完成后请简要汇报你已掌握的上下文与当前项目状态，并等待我的下一步指令（在收到新指令前请勿擅自修改文件或重复执行旧命令）。",
    ]
    clean_note = " ".join((note or "").split()).strip()
    if clean_note:
        parts.append(f"补充说明：{clean_note[:400]}")
    # Single-line prompt avoids premature Enter splitting across any CLI or TUI
    return " ".join(" ".join(parts).split())


def _deliver_custom_prompt_when_ready(new_sid: str, prompt_text: str):
    """For custom harnesses without {prompt} flag: wait for foreground TUI child, then send."""
    name = tmux_mgr.session_name(new_sid)
    deadline = time.monotonic() + 8.0
    ready = False
    while time.monotonic() < deadline:
        try:
            pane = restart._existing_pane(new_sid)
            if pane and custom_harnesses._pane_running_child(pane):
                time.sleep(0.8)  # allow TUI input loop to mount
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.25)
    if not ready or not tmux_mgr.session_exists("=" + name):
        return
    tmux_mgr._tmux(["send-keys", "-t", "=" + name, "-l", "--", prompt_text])
    tmux_mgr._tmux(["send-keys", "-t", "=" + name, "Enter"])


def clone_session(sid: str, tab: dict, body: dict, resolve) -> dict:
    if not isinstance(body, dict):
        raise CloneError("请求内容无效")
    try:
        cwd = str(resolve(tab.get("cwd", "")))
    except Exception as exc:
        raise CloneError("源窗口目录不在允许范围内，无法克隆", 403) from exc
    if not Path(cwd).is_dir():
        raise CloneError("源窗口工作目录已不存在，无法克隆", 400)

    target_type = str(body.get("targetType") or "").strip() or (tab.get("type") or "claude")
    auto_sync = body.get("autoSync", True) is not False
    note = str(body.get("note") or "").strip()
    if len(note) > 500:
        raise CloneError("补充说明不能超过 500 个字符")

    builtin_avail = {
        "claude": config.CLAUDE_OK,
        "codex": config.CODEX_OK,
        "antigravity": config.ANTIGRAVITY_OK,
        "opencode": config.OPENCODE_OK,
        "shell": True,
    }
    target_harness = None
    if custom_harnesses.is_custom(target_type):
        target_harness = custom_harnesses.get_harness(target_type)
        if not target_harness:
            raise CloneError("未找到所选的自定义 Harness，请刷新后重试", 404)
    elif target_type not in builtin_avail:
        raise CloneError(f"不支持的目标程序类型: {target_type}")
    elif not builtin_avail[target_type]:
        raise CloneError(f"目标程序 {target_type} 当前未安装或不可用", 503)

    info = _resolve_source_identity(sid, tab)
    handoff_path = write_handoff_file(sid, tab, cwd, info, resolve)
    sync_prompt = build_sync_prompt(info, cwd, handoff_path, note)

    setup = terminal_launch.shell_setup()
    needs_pty_send = False
    quoted_prompt = shlex.quote(sync_prompt)

    if target_type == "shell":
        banner = f"# [已克隆上下文] 源: {info['sourceLabel']} | 目录: {cwd} | 历史快照: {handoff_path}"
        launch_cmd = f"{setup}; printf '%s\\n' {shlex.quote(banner)}"
    elif not auto_sync:
        if target_harness:
            launch_cmd = custom_harnesses.build_launch_command(target_harness, "new")
        elif target_type == "codex":
            launch_cmd = f"{setup}; _cc_web_codex"
        elif target_type == "opencode":
            launch_cmd = f"{setup}; _cc_web_opencode --port 0 --hostname 127.0.0.1"
        elif target_type == "antigravity":
            launch_cmd = f"{setup}; _cc_web_antigravity"
        else:
            launch_cmd = f"{setup}; _cc_web_claude"
    else:
        if target_harness:
            by_flag = custom_harnesses.build_prompt_command(target_harness, sync_prompt)
            if by_flag:
                launch_cmd = by_flag
            else:
                launch_cmd = custom_harnesses.build_launch_command(target_harness, "new")
                needs_pty_send = True
        elif target_type == "codex":
            launch_cmd = f"{setup}; _cc_web_codex -- {quoted_prompt}"
        elif target_type == "opencode":
            launch_cmd = f"{setup}; _cc_web_opencode --port 0 --hostname 127.0.0.1 --prompt {quoted_prompt}"
        elif target_type == "antigravity":
            launch_cmd = f"{setup}; _cc_web_antigravity --prompt-interactive {quoted_prompt}"
        else:
            launch_cmd = f"{setup}; _cc_web_claude -- {quoted_prompt}"

    new_sid = tmux_mgr.gen_id()
    opts = {
        "type": target_type,
        "mode": "new",
        "web_scrollback": int(target_type == "codex" and config.CODEX_SCROLLBACK),
    }
    if target_harness:
        opts["alt_scroll"] = int(bool(target_harness.get("altScroll")))

    src_name = (tab.get("name") or tab.get("title") or Path(cwd).name or new_sid).strip()
    base_name = re.sub(r"\s*·\s*克隆.*$", "", src_name)[:36] or src_name[:36]
    target_label = _agent_label(target_type, {"type": target_type, "harnessSnapshot": target_harness} if target_harness else None)
    clone_name = str(body.get("name") or "").strip()[:48] or f"{base_name} · {target_label}"

    new_tab = {
        "id": new_sid,
        "cwd": cwd,
        "type": target_type,
        "mode": "new",
        "name": clone_name,
        "created": datetime.now().isoformat(timespec="seconds"),
        "title": Path(cwd).name or cwd,
        "clonedFrom": {
            "id": sid,
            "agent": info["sourceAgent"],
            "sessionId": info["nativeSessionId"],
            "handoffFile": str(handoff_path),
        },
    }
    if target_harness:
        new_tab["harnessName"] = target_harness["name"]
        new_tab["harnessSnapshot"] = custom_harnesses.snapshot_for_tab(target_harness)
        new_tab["hasResumeTemplate"] = bool(target_harness.get("resumeTemplate"))
        new_tab["quickCommands"] = target_harness.get("quickCommands") or []

    try:
        tmux_mgr.launch_tab(new_tab, launch_cmd, opts)
    except store.StoreUnavailable:
        raise
    except RuntimeError as exc:
        raise CloneError(f"启动克隆终端失败: {exc}", 500) from exc
    if needs_pty_send and auto_sync:
        threading.Thread(
            target=_deliver_custom_prompt_when_ready,
            args=(new_sid, sync_prompt),
            daemon=True,
        ).start()
    return {
        **new_tab,
        "alive": True,
        "attached": 0,
        "codexScrollback": target_type == "codex" and config.CODEX_SCROLLBACK,
        "handoffFile": str(handoff_path),
        "syncPrompt": sync_prompt,
        "sourceSessionId": info["nativeSessionId"],
    }
