"""User-defined Custom Harness configurations, validation, and session lifecycle."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import stat
import subprocess
import threading
import time

from backend import agent_sessions as sessions
from backend import store, terminal_launch, tmux_mgr

HARNESS_ID_RE = re.compile(r"custom_[a-f0-9]{8}\Z")
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
MAX_HARNESSES = 32
MAX_QUICK_COMMANDS = 12
_mem_lock = threading.RLock()


class HarnessError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def store_path() -> Path:
    raw = os.environ.get(
        "CC_WEB_CUSTOM_HARNESSES",
        str(Path.home() / ".cache" / "cc-web-terminal" / "custom-harnesses.json"),
    )
    return Path(raw).expanduser().absolute()


def is_custom(ttype) -> bool:
    return isinstance(ttype, str) and bool(HARNESS_ID_RE.fullmatch(ttype))


def valid_session_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if SESSION_ID_RE.fullmatch(cleaned) else None


@contextmanager
def _locked_store():
    path = store_path()
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if parent.is_symlink() or (path.exists() and path.is_symlink()):
        raise HarnessError("自定义 Harness 存储路径不安全（禁止符号链接）", 503)
    if parent.stat().st_uid != os.getuid():
        raise HarnessError("自定义 Harness 存储目录归属异常", 503)
    if parent.stat().st_mode & 0o777 != 0o700:
        parent.chmod(0o700)
    lock_file = parent / (path.name + ".lock")
    with _mem_lock:
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield path
        finally:
            os.close(fd)


def _read_unlocked(path: Path) -> list[dict]:
    if not path.exists():
        return []
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise HarnessError("自定义 Harness 配置文件状态异常", 503)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            data = json.loads(stream.read(512 * 1024))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HarnessError("自定义 Harness 配置文件格式损坏", 503) from exc
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and is_custom(item.get("id"))]


def _write_unlocked(path: Path, items: list[dict]):
    tmp_name = f".{path.name}.{secrets.token_hex(6)}.tmp"
    tmp_path = path.parent / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(items, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _clean_single_line(value, field_label: str, max_len: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise HarnessError(f"{field_label}必须是字符串")
    text = value.strip()
    if required and not text:
        raise HarnessError(f"{field_label}不能为空")
    if len(text) > max_len:
        raise HarnessError(f"{field_label}长度不能超过 {max_len} 个字符")
    if any(ch in text for ch in ("\r", "\n", "\x00")) or any(ord(ch) < 32 and ch != "\t" for ch in text):
        raise HarnessError(f"{field_label}不能包含换行或控制字符")
    return text


def _check_shell_syntax(cmd: str, field_label: str):
    if not cmd:
        return
    try:
        res = subprocess.run(
            ["bash", "-n", "-c", f"( {cmd} )"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if res.returncode != 0:
        raise HarnessError(f"{field_label}存在 Shell 语法错误（请检查引号或括号是否闭合）")


def parse_quick_commands(raw) -> list[dict]:
    if not raw:
        return []
    entries = []
    if isinstance(raw, str):
        parts = [part.strip() for part in re.split(r"[\r\n,，]+", raw) if part.strip()]
        for part in parts:
            tokens = part.split(None, 1)
            cmd = tokens[0].strip()
            label = tokens[1].strip() if len(tokens) > 1 else cmd.lstrip("/") or cmd
            entries.append({"command": cmd, "label": label})
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                tokens = item.strip().split(None, 1)
                cmd = tokens[0]
                label = tokens[1] if len(tokens) > 1 else cmd.lstrip("/") or cmd
                entries.append({"command": cmd, "label": label})
            elif isinstance(item, dict):
                cmd = str(item.get("command") or "").strip()
                label = str(item.get("label") or "").strip() or (cmd.lstrip("/") or cmd)
                if cmd:
                    entries.append({"command": cmd, "label": label})
    else:
        raise HarnessError("快捷命令格式无效")

    cleaned = []
    seen = set()
    for item in entries:
        cmd = _clean_single_line(item["command"], "快捷命令", 80, required=True)
        label = _clean_single_line(item["label"], "快捷命令说明", 32, required=True)
        if cmd in seen:
            continue
        seen.add(cmd)
        cleaned.append({"command": cmd, "label": label})
        if len(cleaned) > MAX_QUICK_COMMANDS:
            raise HarnessError(f"快捷命令最多支持 {MAX_QUICK_COMMANDS} 条")
    return cleaned


def expand_subcommand(base_command: str, extra: str) -> str:
    if not extra:
        return base_command
    if extra.startswith("-"):
        return f"{base_command} {extra}"
    return extra


def validate_payload(body: dict) -> dict:
    if not isinstance(body, dict):
        raise HarnessError("请求内容必须是 JSON 对象")
    name = _clean_single_line(body.get("name"), "名称", 40, required=True)
    command = _clean_single_line(body.get("command"), "启动命令", 1000, required=True)
    continue_cmd = _clean_single_line(body.get("continueCommand"), "续上次参数/命令", 1000, required=False)
    resume_tpl = _clean_single_line(body.get("resumeTemplate"), "按 ID 恢复模板", 1000, required=False)
    prompt_tpl = _clean_single_line(body.get("promptTemplate"), "初始指令模板", 1000, required=False)
    if resume_tpl and "{id}" not in resume_tpl:
        raise HarnessError("按 ID 恢复模板必须包含 {id} 占位符（例如 --resume {id}）")
    if prompt_tpl and "{prompt}" not in prompt_tpl:
        raise HarnessError("初始指令模板必须包含 {prompt} 占位符（例如 --prompt {prompt}）")
    alt_scroll = bool(body.get("altScroll", False))
    quick_commands = parse_quick_commands(body.get("quickCommands"))

    _check_shell_syntax(command, "启动命令")
    if continue_cmd:
        _check_shell_syntax(expand_subcommand(command, continue_cmd), "续上次参数/命令")
    if resume_tpl:
        _check_shell_syntax(
            expand_subcommand(command, resume_tpl).replace("{id}", "demo_session_01"),
            "按 ID 恢复模板",
        )
    if prompt_tpl:
        _check_shell_syntax(
            expand_subcommand(command, prompt_tpl).replace("{prompt}", "'demo prompt'"),
            "初始指令模板",
        )

    return {
        "name": name,
        "command": command,
        "continueCommand": continue_cmd,
        "resumeTemplate": resume_tpl,
        "promptTemplate": prompt_tpl,
        "altScroll": alt_scroll,
        "quickCommands": quick_commands,
    }


def list_harnesses() -> list[dict]:
    with _locked_store() as path:
        return _read_unlocked(path)


def get_harness(hid: str) -> dict | None:
    if not is_custom(hid):
        return None
    for item in list_harnesses():
        if item["id"] == hid:
            return item
    return None


def create_harness(body: dict) -> dict:
    validated = validate_payload(body)
    with _locked_store() as path:
        items = _read_unlocked(path)
        if len(items) >= MAX_HARNESSES:
            raise HarnessError(f"自定义 Harness 数量已达上限（{MAX_HARNESSES} 个）")
        existing_ids = {item["id"] for item in items}
        hid = "custom_" + secrets.token_hex(4)
        while hid in existing_ids:
            hid = "custom_" + secrets.token_hex(4)
        entry = {"id": hid, **validated, "updatedAt": time.time()}
        items.append(entry)
        _write_unlocked(path, items)
        return entry


def update_harness(hid: str, body: dict) -> dict:
    if not is_custom(hid):
        raise HarnessError("自定义 Harness ID 无效")
    validated = validate_payload(body)
    with _locked_store() as path:
        items = _read_unlocked(path)
        for index, item in enumerate(items):
            if item["id"] == hid:
                updated = {"id": hid, **validated, "updatedAt": time.time()}
                items[index] = updated
                _write_unlocked(path, items)
                return updated
        raise HarnessError("未找到该自定义 Harness", 404)


def delete_harness(hid: str) -> bool:
    if not is_custom(hid):
        raise HarnessError("自定义 Harness ID 无效")
    with _locked_store() as path:
        items = _read_unlocked(path)
        remaining = [item for item in items if item["id"] != hid]
        if len(remaining) == len(items):
            raise HarnessError("未找到该自定义 Harness", 404)
        _write_unlocked(path, remaining)
        return True


def snapshot_for_tab(harness: dict) -> dict:
    return {
        "id": harness["id"],
        "name": harness["name"],
        "command": harness["command"],
        "continueCommand": harness.get("continueCommand", ""),
        "resumeTemplate": harness.get("resumeTemplate", ""),
        "promptTemplate": harness.get("promptTemplate", ""),
        "altScroll": bool(harness.get("altScroll", False)),
        "quickCommands": list(harness.get("quickCommands") or []),
    }


def resolve_for_tab(tab: dict) -> dict | None:
    if not isinstance(tab, dict):
        return None
    ttype = tab.get("type")
    if not is_custom(ttype):
        return None
    live = get_harness(ttype)
    if live:
        return live
    snap = tab.get("harnessSnapshot")
    if isinstance(snap, dict) and snap.get("command"):
        return {"id": ttype, **snap}
    return None


def build_launch_command(harness: dict, mode: str = "new") -> str:
    setup = terminal_launch.shell_setup()
    base = harness["command"]
    if mode == "continue":
        cont = harness.get("continueCommand") or ""
        if not cont:
            raise HarnessError("此自定义 Harness 未配置「续上次」命令")
        raw = expand_subcommand(base, cont)
    else:
        raw = base
    return f"{setup}; ( {raw} )"


def build_resume_expression(harness: dict, session_id: str) -> str:
    clean_id = valid_session_id(session_id)
    if not clean_id:
        raise HarnessError("会话编号格式无效（仅支持字母、数字及 . _ : -）")
    tpl = harness.get("resumeTemplate") or ""
    if not tpl or "{id}" not in tpl:
        raise HarnessError("此自定义 Harness 未配置按 ID 恢复模板")
    expanded = expand_subcommand(harness["command"], tpl)
    return expanded.replace("{id}", shlex.quote(clean_id))


def build_prompt_command(harness: dict, prompt_text: str) -> str | None:
    tpl = harness.get("promptTemplate") or ""
    if not tpl or "{prompt}" not in tpl:
        return None
    setup = terminal_launch.shell_setup()
    expanded = expand_subcommand(harness["command"], tpl).replace("{prompt}", shlex.quote(prompt_text))
    return f"{setup}; ( {expanded} )"


def build_resume_command(harness: dict, session_id: str) -> str:
    setup = terminal_launch.shell_setup()
    expr = build_resume_expression(harness, session_id)
    return f"{setup}; ( {expr} )"


def _pane_running_child(pane: dict | None) -> bool:
    if not pane:
        return False
    root = sessions.process(pane["pid"])
    if not root:
        return False
    if root["pgid"] != root["foreground"]:
        return True
    return len(sessions.descendants(root["pid"])) > 1


def _stop_pane_children(pane: dict):
    root_pid = pane["pid"]
    children = [pid for pid in sessions.descendants(root_pid) if pid != root_pid]
    if not children:
        return
    for pid in reversed(children):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        alive = [pid for pid in children if sessions.process(pid) is not None]
        if not alive:
            return
        time.sleep(0.05)
    for pid in reversed(children):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _expected_digest(sid: str, pane: dict | None, session_id: str, harness: dict) -> str:
    payload = [
        sid,
        pane["pid"] if pane else None,
        session_id,
        harness.get("command"),
        harness.get("resumeTemplate"),
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def inspect_restart(sid: str, tab: dict) -> dict:
    from backend import terminal_restart

    harness = resolve_for_tab(tab)
    if not harness:
        raise terminal_restart.RestartError("未找到此自定义 Harness 的启动配置", 404)
    if not Path(tab.get("cwd", "")).is_dir():
        raise terminal_restart.RestartError("原会话目录已不存在")
    pane = terminal_restart._existing_pane(sid)
    running = _pane_running_child(pane)
    if not harness.get("resumeTemplate"):
        return {
            "ready": False,
            "canBind": False,
            "running": running,
            "stopped": pane is None,
            "agent": tab["type"],
            "reason": "此自定义 Harness 未配置「按 ID 恢复模板」；停止后可直接点击窗口在原目录重新运行启动命令",
        }
    bound_id = valid_session_id(tab.get("customSessionId"))
    if not bound_id:
        return {
            "ready": False,
            "canBind": True,
            "running": running,
            "stopped": pane is None,
            "agent": tab["type"],
            "reason": "尚未绑定会话编号，请先输入会话编号后再按模板恢复",
        }
    return {
        "ready": True,
        "canBind": False,
        "running": running,
        "stopped": pane is None,
        "agent": tab["type"],
        "sessionId": bound_id,
        "expected": _expected_digest(sid, pane, bound_id, harness),
    }


def bind_session(sid: str, tab: dict, raw_identifier) -> dict:
    from backend import terminal_restart

    harness = resolve_for_tab(tab)
    if not harness or not harness.get("resumeTemplate"):
        raise terminal_restart.RestartError("此自定义 Harness 未配置「按 ID 恢复模板」，不支持绑定会话编号", 400)
    clean_id = valid_session_id(raw_identifier)
    if not clean_id:
        raise terminal_restart.RestartError("请输入有效的会话编号（1–64 位字母、数字及 . _ : -）", 400)
    store.update_tab(sid, customSessionId=clean_id)
    updated = store.get_tab(sid) or {**tab, "customSessionId": clean_id}
    return inspect_restart(sid, updated)


def restart_session(sid: str, tab: dict, body: dict) -> dict:
    from backend import terminal_restart

    if not isinstance(body, dict) or body.get("confirmed") is not True:
        raise terminal_restart.RestartError("重启需要明确确认", 400)
    request_id = sessions.conversation_id(body.get("requestId"))
    if not request_id:
        raise terminal_restart.RestartError("请求编号无效", 400)
    if body.get("permissions") is not None:
        raise terminal_restart.RestartError("自定义 Harness 请在配置中调整启动命令，不支持内置权限覆写", 400)

    with sessions.lock(sid, "operation", blocking=False):
        preview = inspect_restart(sid, tab)
        if not preview.get("ready"):
            raise terminal_restart.RestartError(preview.get("reason") or "此窗口尚未绑定可恢复的会话编号")
        if body.get("expected") != preview.get("expected"):
            raise terminal_restart.RestartError("窗口状态已变化，请重新确认后再恢复")
        harness = resolve_for_tab(tab)
        bound_id = preview["sessionId"]
        pane = terminal_restart._existing_pane(sid)
        name = tmux_mgr.session_name(sid)
        if pane is None:
            cmd = build_resume_command(harness, bound_id)
            tmux_mgr.start_session(
                sid,
                tab["cwd"],
                cmd,
                {
                    "type": tab["type"],
                    "mode": "resume",
                    "alt_scroll": int(bool(harness.get("altScroll"))),
                },
            )
        else:
            _stop_pane_children(pane)
            tmux_mgr.exit_copy_mode(name)
            expr = build_resume_expression(harness, bound_id)
            inline_cmd = f"cd -- {shlex.quote(tab['cwd'])} && ( {expr} )"
            tmux_mgr._tmux(["set-option", "-t", name, "@alt_scroll", str(int(bool(harness.get("altScroll"))))])
            tmux_mgr._tmux(["send-keys", "-t", name, inline_cmd, "Enter"])
        updated = store.get_tab(sid) or tab
        return {
            **updated,
            "alive": True,
            "attached": 1 if pane else 0,
            "resumed": True,
            "sessionId": bound_id,
        }
