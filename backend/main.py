"""Web CC Terminal — FastAPI backend.

Stateless transport in front of tmux:
  * REST for directory browsing + tab management
  * WebSocket bridges xterm.js <-> `tmux attach` over a PTY

Tabs (store.py) are chat-like entries that outlive the tmux session. The
PTY/WebSocket are disposable: closing them detaches the tmux client but never
kills the session. Stopping a tab kills the session yet keeps the tab (grey,
restartable); deleting a tab removes it for good.
"""
import asyncio
import codecs
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import pty
import re
import secrets
import uuid
import shutil
import signal
import stat
import sqlite3
import struct
import termios
import time
from datetime import datetime
from pathlib import Path

from fastapi import (
    Depends, FastAPI, File, Form, HTTPException, Request, UploadFile,
    Response, WebSocket, WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from backend import codex_usage, config, custom_harnesses, disk, gpu, store, tmux_mgr
from backend import terminal_launch
from backend import agent_sessions, terminal_restart, terminal_permissions, terminal_recovery, agent_updates
from backend import terminal_lookup, terminal_continuity, session_clone
from backend import known_ips
from backend import workspaces, workspace_tools, agent_activity, reference_uploads
from backend import presence as presence_store
from backend import completion_notifications
from backend import background_jobs, terminal_flow
from backend.browser_security import BrowserSecurityMiddleware

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="Web CC Terminal")
app.add_middleware(BrowserSecurityMiddleware)
AUTH_COOKIE = "cc_web_token"
SESSION_MAX_AGE = 60 * 60 * 24 * 30


@app.middleware("http")
async def privacy_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(store.StoreUnavailable)
async def _unavailable_store(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Cache-Control": "no-store"})


async def _track_existing_conversations():
    while True:
        try:
            await asyncio.to_thread(background_jobs.run_due, "identity", 2, terminal_restart.snapshot_existing)
        except (OSError, RuntimeError, ValueError):
            pass
        await asyncio.sleep(1)


async def _restore_conversations():
    while True:
        try:
            await asyncio.to_thread(background_jobs.run_due, "continuity", 1, terminal_continuity.run_next)
        except (OSError, RuntimeError, ValueError):
            pass
        await asyncio.sleep(1)


async def _track_completions():
    while True:
        try:
            await asyncio.to_thread(background_jobs.run_due, "completions", 5, completion_notifications.collect)
        except Exception:
            logging.getLogger(__name__).exception("Completion collection failed")
        await asyncio.sleep(1)


@app.on_event("startup")
async def start_conversation_tracking():
    app.state.conversation_tracker = asyncio.create_task(_track_existing_conversations())
    app.state.continuity_worker = asyncio.create_task(_restore_conversations())
    app.state.completion_tracker = asyncio.create_task(_track_completions())


@app.on_event("shutdown")
async def stop_conversation_tracking():
    for name in ("conversation_tracker", "continuity_worker", "completion_tracker"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


# --- Auth -------------------------------------------------------------------
def _extract_bearer_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:]
    return ""


def _token_matches(token: str) -> bool:
    # Compare as bytes so a non-ASCII token (e.g. a phone autocorrecting "..."
    # into the "…" ellipsis char) just fails to match instead of crashing.
    try:
        return secrets.compare_digest((token or "").encode("utf-8"), config.TOKEN.encode("utf-8"))
    except Exception:
        return False


def _session_signature(payload: str) -> str:
    return hmac.new(
        config.TOKEN.encode("utf-8"),
        b"easy-web-vibecoding-session-v1:" + payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _new_session_cookie_value() -> str:
    payload = f"{int(time.time())}.{secrets.token_urlsafe(16)}"
    return f"{payload}.{_session_signature(payload)}"


def _session_cookie_matches(value: str) -> bool:
    try:
        issued_raw, nonce, supplied = (value or "").split(".", 2)
        issued = int(issued_raw)
        age = int(time.time()) - issued
        if not nonce or age < -300 or age > SESSION_MAX_AGE:
            return False
        expected = _session_signature(f"{issued_raw}.{nonce}")
        return secrets.compare_digest(supplied.encode("ascii"), expected.encode("ascii"))
    except (AttributeError, UnicodeError, ValueError):
        return False


def require_auth(request: Request):
    if not config.AUTH_ENABLED:
        return True
    bearer_ok = _token_matches(_extract_bearer_token(request))
    cookie = getattr(request, "cookies", {}).get(AUTH_COOKIE, "")
    if not bearer_ok and not _session_cookie_matches(cookie):
        raise HTTPException(status_code=401, detail="bad or missing token")
    return True


def check_ws_token(cookie_token: str = "") -> bool:
    if not config.AUTH_ENABLED:
        return True
    return _session_cookie_matches(cookie_token)


@app.post("/api/login")
async def login(request: Request, response: Response):
    if not config.AUTH_ENABLED:
        return {"ok": True, "auth": False}
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict) or not isinstance(body.get("token"), str):
        raise HTTPException(status_code=400, detail="token must be a string")
    token = body["token"].strip()
    if not _token_matches(token):
        raise HTTPException(status_code=401, detail="bad token")
    response.set_cookie(
        AUTH_COOKIE,
        _new_session_cookie_value(),
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        max_age=SESSION_MAX_AGE,
        path="/",
    )
    return {"ok": True, "auth": True}


# --- Directory browsing -----------------------------------------------------
def _safe_name(name: str) -> str:
    name = (name or "").strip()
    separators = tuple(sep for sep in (os.path.sep, os.path.altsep) if sep)
    if not name or name in (".", "..") or "\x00" in name or any(sep in name for sep in separators):
        raise HTTPException(status_code=400, detail="名称非法")
    return name


def _real_roots() -> list[str]:
    return [os.path.realpath(os.path.abspath(root)) for root in config.ROOTS]


def _path_is_allowed(path: str) -> bool:
    for root in _real_roots():
        try:
            if os.path.commonpath((root, path)) == root:
                return True
        except ValueError:
            continue
    return False


def safe_resolve(path: str) -> Path:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise HTTPException(status_code=400, detail="路径非法")
    try:
        resolved = os.path.realpath(os.path.abspath(path))
    except (OSError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="路径非法")
    if _path_is_allowed(resolved):
        return Path(resolved)
    raise HTTPException(status_code=403, detail="目录不在允许浏览的范围内")


def safe_resolve_entry(path: str) -> Path:
    """Resolve the parent while preserving the final component itself.

    Rename and delete must operate on an in-root symlink, not on its target.
    """
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise HTTPException(status_code=400, detail="路径非法")
    try:
        absolute = os.path.normpath(os.path.abspath(path))
    except (OSError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="路径非法")
    if absolute in _real_roots():
        return Path(absolute)
    name = _safe_name(os.path.basename(absolute))
    parent = os.path.realpath(os.path.dirname(absolute))
    if _path_is_allowed(parent):
        return Path(parent) / name
    raise HTTPException(status_code=403, detail="目录不在允许浏览的范围内")


def _is_root(path: Path) -> bool:
    return os.path.normpath(os.path.abspath(path)) in _real_roots()


def _is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _entry(e: Path) -> dict:
    """One listing row. stat() can fail on broken symlinks — never let that
    take down the whole directory."""
    d = _is_dir(e)
    row = {"name": e.name, "path": str(e), "type": "dir" if d else "file"}
    try:
        st = e.stat()
        row["size"] = 0 if d else st.st_size
        row["mtime"] = int(st.st_mtime)
    except OSError:
        row["size"] = None
        row["mtime"] = None
    return row


@app.get("/api/fs")
def fs(path: str = "", _=Depends(require_auth)):
    if not path:
        return {
            "path": "",
            "parent": None,
            "roots": config.ROOTS,
            "entries": [{"name": r, "path": r, "type": "dir"} for r in config.ROOTS],
        }

    p = safe_resolve(path)
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="不是一个目录")

    try:
        children = sorted(p.iterdir(), key=lambda x: (not _is_dir(x), x.name.lower()))
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有权限读取该目录")

    entries = [_entry(e) for e in children]
    parent = None if str(p) in config.ROOTS else str(p.parent)
    return {"path": str(p), "parent": parent, "roots": config.ROOTS, "entries": entries}


@app.get("/api/config")
def get_config(_=Depends(require_auth)):
    try:
        harnesses = custom_harnesses.list_harnesses()
    except custom_harnesses.HarnessError:
        harnesses = []
    return {
        "defaultDir": config.DEFAULT_DIR,
        "roots": config.ROOTS,
        "types": {
            "claude": config.CLAUDE_OK,
            "codex": config.CODEX_OK,
            "antigravity": config.ANTIGRAVITY_OK,
            "opencode": config.OPENCODE_OK,
            "shell": True,
        },
        "harnesses": harnesses,
    }


@contextmanager
def _harness_errors():
    try:
        yield
    except custom_harnesses.HarnessError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="自定义 Harness 存储暂不可用") from exc


@app.get("/api/harnesses")
def list_custom_harnesses(_=Depends(require_auth)):
    with _harness_errors():
        return JSONResponse({"harnesses": custom_harnesses.list_harnesses()},
                            headers={"Cache-Control": "private, no-store"})


@app.post("/api/harnesses")
async def create_custom_harness(request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    with _harness_errors():
        item = custom_harnesses.create_harness(body)
        return JSONResponse(item, headers={"Cache-Control": "private, no-store"})


@app.put("/api/harnesses/{hid}")
async def update_custom_harness(hid: str, request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    with _harness_errors():
        item = custom_harnesses.update_harness(hid, body)
        return JSONResponse(item, headers={"Cache-Control": "private, no-store"})


@app.delete("/api/harnesses/{hid}")
def remove_custom_harness(hid: str, _=Depends(require_auth)):
    with _harness_errors():
        custom_harnesses.delete_harness(hid)
        return JSONResponse({"ok": True}, headers={"Cache-Control": "private, no-store"})


@app.get("/api/fs/resolve")
def fs_resolve(path: str, base: str = "", _=Depends(require_auth)):
    raw = path.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        raw = raw[1:-1]
    if not raw or len(raw) > 4096 or any(ord(c) < 32 for c in raw):
        raise HTTPException(status_code=400, detail="请输入有效的服务器文件或文件夹路径")
    if "://" in raw or raw.startswith(("file:", "data:", "javascript:")) or (len(raw) > 1 and raw[1] == ":"):
        raise HTTPException(status_code=400, detail="这里只接受服务器路径，不接受网址或电脑本地路径")
    if raw == "~" or raw.startswith("~/"):
        raw = str(Path.home()) + raw[1:]
    elif raw.startswith("~"):
        raise HTTPException(status_code=400, detail="仅支持当前服务器用户的 ~/ 路径")
    try:
        candidate = Path(raw)
        if not candidate.is_absolute():
            directory = safe_resolve(base or config.DEFAULT_DIR)
            if not directory.is_dir():
                raise HTTPException(status_code=400, detail="相对路径的基准不是文件夹")
            candidate = directory / candidate
        p = safe_resolve(str(candidate))
        st = p.stat()
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise HTTPException(status_code=415, detail="仅支持普通文件和文件夹")
        return {**_entry(p), "parent": None if str(p) in config.ROOTS else str(p.parent)}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="路径不存在，或符号链接的目标已删除")
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有权限读取该路径")
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(status_code=400, detail="无法解析该路径")


@app.get("/api/codex/usage")
async def get_codex_usage(_=Depends(require_auth)):
    if not config.CODEX_OK:
        raise HTTPException(status_code=503, detail="Codex 命令当前不可用")
    try:
        return await asyncio.to_thread(codex_usage.get_usage, config.CODEX_BIN)
    except codex_usage.CodexUsageError:
        raise HTTPException(status_code=503, detail="Codex 用量暂时不可用")


@app.post("/api/fs/mkdir")
async def fs_mkdir(request: Request, _=Depends(require_auth)):
    return await run_in_threadpool(_fs_mkdir, await _workspace_body(request))


def _fs_mkdir(body):
    parent = safe_resolve(body.get("parent", ""))
    name = _safe_name(body.get("name", ""))
    target = parent / name
    if target.exists() or target.is_symlink():
        raise HTTPException(status_code=400, detail="已存在同名项")
    try:
        target.mkdir(parents=False)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True, "path": str(target)}


@app.post("/api/fs/rename")
async def fs_rename(request: Request, _=Depends(require_auth)):
    return await run_in_threadpool(_fs_rename, await _workspace_body(request))


def _fs_rename(body):
    raw = body.get("path", "")
    p = safe_resolve_entry(raw)
    if _is_root(p):
        raise HTTPException(status_code=400, detail="不能重命名根目录")
    name = _safe_name(body.get("name", ""))
    target = p.parent / name
    if target.exists() or target.is_symlink():
        raise HTTPException(status_code=400, detail="已存在同名项")
    try:
        p.rename(target)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True, "path": str(target)}


@app.post("/api/fs/delete")
async def fs_delete(request: Request, _=Depends(require_auth)):
    return await run_in_threadpool(_fs_delete, await _workspace_body(request))


def _fs_delete(body):
    raw = body.get("path", "")
    p = safe_resolve_entry(raw)
    if _is_root(p):
        raise HTTPException(status_code=400, detail="不能删除根目录")
    try:
        if p.is_symlink():
            p.unlink()  # remove the link itself, never recurse through it
        elif p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    except FileNotFoundError:
        pass
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True}


@app.post("/api/fs/touch")
async def fs_touch(request: Request, _=Depends(require_auth)):
    return await run_in_threadpool(_fs_touch, await _workspace_body(request))


def _fs_touch(body):
    parent = safe_resolve(body.get("parent", ""))
    name = _safe_name(body.get("name", ""))
    target = parent / name
    if target.exists() or target.is_symlink():
        raise HTTPException(status_code=400, detail="已存在同名项")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        os.close(fd)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True, "path": str(target)}


def _publish_upload(folder, name, source, *, private_folder=False):
    # Link a completed file without replacing a concurrently created target.
    # Keep the entire lifetime of the stream and directory fd on the worker.
    tmp = ".cc-upload-" + secrets.token_hex(16)
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if private_folder:
                os.fchmod(directory, 0o700)
            try:
                os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(source, out)
                    out.flush()
                    os.fsync(out.fileno())
                os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            finally:
                os.unlink(tmp, dir_fd=directory)
        finally:
            os.close(directory)
    except FileExistsError as exc:
        raise HTTPException(409, "已存在同名文件，原文件未覆盖") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(500, "文件未能写入，请检查存储空间和目录权限") from exc
    return {"ok": True, "path": str(folder / name), "name": name}


@app.post("/api/fs/upload")
async def fs_upload(parent: str = Form(...), file: UploadFile = File(...), _=Depends(require_auth)):
    name = _safe_name(os.path.basename(file.filename or ""))
    def write():
        folder = safe_resolve(parent)
        if not folder.is_dir():
            raise HTTPException(400, "上传目录不存在")
        return _publish_upload(folder, name, file.file)

    return await run_in_threadpool(write)


_IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".heic", ".heif"}
_CT_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/webp": ".webp", "image/bmp": ".bmp", "image/svg+xml": ".svg",
    "image/heic": ".heic", "image/heif": ".heif",
}


@app.post("/api/term/image")
def term_image(cwd: str = Form(...), file: UploadFile = File(...), _=Depends(require_auth)):
    """Save an image dropped/pasted/picked in the web UI into <cwd>/.cc-web-images/
    and return its absolute path, so the frontend can type that path into the
    terminal for claude/codex/antigravity to read."""
    base = safe_resolve(cwd)
    if not base.is_dir():
        raise HTTPException(status_code=400, detail="工作目录无效")
    ext = os.path.splitext(os.path.basename(file.filename or ""))[1].lower()
    if ext not in _IMG_EXTS:
        ext = _CT_EXT.get((file.content_type or "").lower(), "")
    if ext not in _IMG_EXTS:
        raise HTTPException(status_code=400, detail="仅支持图片文件")
    img_dir = base / ".cc-web-images"
    try:
        img_dir.mkdir(mode=0o700, exist_ok=True)
        if img_dir.is_symlink() or not img_dir.is_dir():
            raise HTTPException(status_code=400, detail="图片目录无效")
        fname = "img-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3) + ext
        return _publish_upload(img_dir, fname, file.file, private_folder=True)
    except OSError as exc:
        raise HTTPException(500, "图片目录暂时无法写入") from exc


@app.post("/api/term/reference")
async def term_reference(request: Request, _=Depends(require_auth)):
    try:
        return await reference_uploads.store(request, config.REFERENCE_UPLOAD_DIR, safe_resolve)
    except reference_uploads.UploadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/fs/download")
def fs_download(path: str, inline: int = 0, _=Depends(require_auth)):
    p = safe_resolve(path)
    if not p.is_file():
        raise HTTPException(status_code=400, detail="不是文件")
    # A `filename=` makes Starlette send Content-Disposition: attachment, which
    # downloads instead of rendering — preview needs the inline form. Range is
    # handled by FileResponse either way, which <video> seeking (and iOS
    # playback at all) depends on.
    media = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    native_media = media.startswith(("image/", "video/", "audio/")) or media == "application/pdf"
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
               "Cross-Origin-Resource-Policy": "same-origin"}
    # Keep active documents isolated without disabling the browser's PDF viewer.
    if not native_media or media == "image/svg+xml":
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    if inline:
        if not native_media:
            raise HTTPException(status_code=415, detail="此文件类型不支持内嵌预览")
        return FileResponse(str(p), media_type=media, headers=headers)
    return FileResponse(str(p), filename=p.name, headers=headers)


_TEXT_PREVIEW_MAX = 512 * 1024


@app.get("/api/fs/text")
def fs_text(path: str, _=Depends(require_auth)):
    """Head of a text file, for the preview pane."""
    p = safe_resolve(path)
    if not p.is_file():
        raise HTTPException(status_code=400, detail="不是文件")
    try:
        size = p.stat().st_size
        with p.open("rb") as stream:
            raw = stream.read(_TEXT_PREVIEW_MAX + 1)
    except OSError as e:
        raise HTTPException(status_code=500, detail=str(e))
    truncated = len(raw) > _TEXT_PREVIEW_MAX
    raw = raw[:_TEXT_PREVIEW_MAX]
    if b"\x00" in raw[:8192]:
        raise HTTPException(status_code=415, detail="这是二进制文件,无法按文本预览")
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            text = codecs.getincrementaldecoder(enc)().decode(raw, final=not truncated)
            return {"text": text, "encoding": enc, "truncated": truncated, "size": size}
        except UnicodeDecodeError:
            continue
    return {"text": raw.decode("utf-8", "replace"), "encoding": "utf-8?", "truncated": truncated, "size": size}


# --- Tabs / sessions --------------------------------------------------------
def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _title(cwd: str) -> str:
    n = Path(cwd).name
    return n or cwd


def _adopt_orphans(live: dict):
    """Pull in cc_ tmux sessions that exist but aren't in the store yet."""
    known = {t["id"] for t in store.list_tabs()}
    for sid, s in live.items():
        if sid in known or not agent_sessions.SID_RE.fullmatch(sid):
            continue
        try:
            with agent_sessions.observe_operation(sid):
                # The snapshot may predate a delete or be from halfway through
                # a new session. Never replace a full launch record with it.
                if not tmux_mgr.session_exists("=" + tmux_mgr.session_name(sid)):
                    continue
                store.add_tab({
                    "id": sid,
                    "cwd": s["cwd"] or "",
                    "type": s.get("type") or "claude",
                    "mode": s["mode"] or "new",
                    "created": s["created"] or _now(),
                    "title": _title(s["cwd"] or sid),
                })
        except BlockingIOError:
            continue


def _serialize(live: dict):
    tabs = store.list_tabs()
    try:
        harness_map = {h["id"]: h for h in custom_harnesses.list_harnesses()}
    except custom_harnesses.HarnessError:
        harness_map = {}
    out = []
    for t in tabs:
        alive = t["id"] in live
        record = agent_sessions.load(t["id"])
        ttype = t.get("type")
        extra = {}
        if custom_harnesses.is_custom(ttype):
            resolved = harness_map.get(ttype) or (t.get("harnessSnapshot") if isinstance(t.get("harnessSnapshot"), dict) else None)
            if resolved:
                extra["harnessName"] = resolved.get("name") or t.get("harnessName") or "自定义"
                extra["hasResumeTemplate"] = bool(resolved.get("resumeTemplate"))
                extra["quickCommands"] = resolved.get("quickCommands") or []
        out.append({**t, **extra, "alive": alive, "attached": live[t["id"]]["attached"] if alive else 0,
                    "resumeAgent": record.get("agent") if record.get("agent") in terminal_launch.AGENTS else None,
                    "codexScrollback": bool(alive and live[t["id"]].get("codexScrollback", False)),
                    "codexWheel": bool(alive and live[t["id"]].get("codexWheel")),
                    "continuity": terminal_continuity.status(t["id"], alive, record),
                    "activity": agent_activity.status(t["id"], alive, record)})
    out.sort(key=lambda x: x.get("created", ""), reverse=True)
    return out


@app.get("/api/sessions")
def list_sessions(_=Depends(require_auth)):
    try:
        live = {s["id"]: s for s in tmux_mgr.list_sessions()}
    except (OSError, RuntimeError) as exc:
        raise HTTPException(503, "终端状态暂不可用，请稍后重试；不会标记为已停止") from exc
    _adopt_orphans(live)
    return {"sessions": _serialize(live), "groups": store.get_groups(), "manualGroups": store.get_manual_groups()}


@app.get("/api/session-lookup")
def lookup_session(id: str, _=Depends(require_auth)):
    try:
        return JSONResponse(terminal_lookup.inspect(id, safe_resolve), headers={"Cache-Control": "private, no-store"})
    except terminal_restart.RestartError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(503, "本地会话记录暂时不可用") from exc


@app.get("/api/sessions/{sid}/identity")
def session_identity(sid: str, _=Depends(require_auth)):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(404, "没有这个标签")
    try:
        result = terminal_lookup.copy_identity(sid, tab, safe_resolve)
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    except terminal_restart.RestartError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(503, "暂时无法核对会话 ID，请稍后重试") from exc


@app.post("/api/session-lookup/open")
async def open_session_id(request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    try:
        result = await asyncio.to_thread(terminal_lookup.open_session, body, safe_resolve, _start_session)
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    except terminal_restart.RestartError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(503, "打开未完成，请重新查找窗口状态；不会自动重试") from exc


@contextmanager
def _workspace_errors():
    try:
        yield
    except workspaces.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="Workspace operation unavailable") from exc


async def _workspace_body(request):
    try:
        body = await request.json()
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "Invalid JSON request") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "Request must be a JSON object")
    return body


@app.get("/api/workspaces")
def workspace_list(_=Depends(require_auth)):
    with _workspace_errors():
        return {"workspaces": workspaces.listing(store.list_tabs())}


@app.post("/api/workspaces")
async def workspace_create(request: Request, _=Depends(require_auth)):
    return await run_in_threadpool(_workspace_create, await _workspace_body(request))


def _workspace_create(body):
    path = body.get("cwd") or config.DEFAULT_DIR
    if not isinstance(path, str):
        raise HTTPException(400, "Invalid workspace directory")
    cwd = safe_resolve(path)
    if not cwd.is_dir():
        raise HTTPException(400, "Workspace directory does not exist")
    members = body.get("members", [])
    with _workspace_errors():
        known = {t["id"] for t in store.list_tabs()}
        if not isinstance(members, list) or any(not isinstance(sid, str) or sid not in known for sid in members):
            raise workspaces.WorkspaceError("A selected terminal no longer exists", 409)
        return workspaces.create(body.get("name"), str(cwd), members)


def _with_tab_ids(operation, *args):
    # Read the manifest in the same worker as the SQLite operation; both
    # may wait for another web process to finish committing its changes.
    return operation(*args, {t["id"] for t in store.list_tabs()})


@app.patch("/api/workspaces/{wid}")
async def workspace_update(wid: str, request: Request, _=Depends(require_auth)):
    with _workspace_errors():
        return await run_in_threadpool(_with_tab_ids, workspaces.update, wid, await _workspace_body(request))


@app.post("/api/workspaces/{wid}/activate")
def workspace_activate(wid: str, _=Depends(require_auth)):
    with _workspace_errors():
        return workspaces.activate(wid)


@app.post("/api/workspaces/{wid}/move-session")
async def workspace_move_session(wid: str, request: Request, _=Depends(require_auth)):
    with _workspace_errors():
        return await run_in_threadpool(_with_tab_ids, workspaces.move_session, wid, await _workspace_body(request))


@app.delete("/api/workspaces/{wid}")
def workspace_delete(wid: str, revision: int, _=Depends(require_auth)):
    with _workspace_errors():
        workspaces.delete(wid, revision)
        return {"ok": True}


@app.get("/api/workspaces/{wid}/layout/{device}")
def workspace_layout(wid: str, device: str, _=Depends(require_auth)):
    with _workspace_errors():
        return workspaces.layout(wid, device)


@app.put("/api/workspaces/{wid}/layout/{device}")
async def workspace_save_layout(wid: str, device: str, request: Request, _=Depends(require_auth)):
    with _workspace_errors():
        return await run_in_threadpool(workspaces.layout, wid, device, await _workspace_body(request))


@app.get("/api/fleet")
def workspace_fleet(_=Depends(require_auth)):
    with _workspace_errors():
        tabs = _serialize({s["id"]: s for s in tmux_mgr.list_sessions()})
        statuses = {t["id"]: t["activity"] for t in tabs}
        return {"sessions": tabs, "events": workspaces.record_events(statuses)}


@app.get("/api/layout-binding/{kind}")
def token_layout_binding(kind: str, _=Depends(require_auth)):
    with _workspace_errors():
        value = workspaces.token_layout_binding(config.TOKEN, kind) if config.AUTH_ENABLED else {"enabled": False}
        return JSONResponse(value, headers={"Cache-Control": "private, no-store"})


@app.put("/api/layout-binding/{kind}")
async def save_token_layout_binding(kind: str, request: Request, _=Depends(require_auth)):
    if not config.AUTH_ENABLED:
        raise HTTPException(409, "Token layout binding requires authentication")
    with _workspace_errors():
        value = await run_in_threadpool(workspaces.token_layout_binding, config.TOKEN, kind, await _workspace_body(request))
        return JSONResponse(value, headers={"Cache-Control": "private, no-store"})


@app.get("/api/layouts")
def saved_device_layouts(kind: str = "desktop", _=Depends(require_auth)):
    with _workspace_errors():
        return {"layouts": workspaces.saved_layouts(kind)}


@app.get("/api/layouts/{device}")
def device_layout(device: str, _=Depends(require_auth)):
    with _workspace_errors():
        return workspaces.device_layout(device)


@app.put("/api/layouts/{device}")
async def save_device_layout(device: str, request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    with _workspace_errors():
        return await run_in_threadpool(_with_tab_ids, workspaces.device_layout, device, body)


@app.post("/api/fleet/ack")
async def workspace_ack(request: Request, _=Depends(require_auth)):
    with _workspace_errors():
        await run_in_threadpool(workspaces.acknowledge, (await _workspace_body(request)).get("ids"))
        return {"ok": True}


@app.get("/api/completions")
def completion_unread(_=Depends(require_auth)):
    with _workspace_errors():
        return JSONResponse(completion_notifications.unread(config.TOKEN if config.AUTH_ENABLED else "local"),
                            headers={"Cache-Control": "private, no-store"})


@app.post("/api/completions/ack")
async def completion_ack(request: Request, _=Depends(require_auth)):
    with _workspace_errors():
        await run_in_threadpool(completion_notifications.acknowledge, config.TOKEN if config.AUTH_ENABLED else "local",
                                (await _workspace_body(request)).get("ids"))
        return {"ok": True}


@app.get("/api/fs/edit")
def fs_edit(path: str, _=Depends(require_auth)):
    with _workspace_errors():
        return workspace_tools.read_text(safe_resolve(path))


@app.put("/api/fs/edit")
async def fs_save(request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    if not isinstance(body.get("path"), str) or not body["path"]:
        raise HTTPException(400, "File path is required")
    with _workspace_errors():
        return await run_in_threadpool(lambda: workspace_tools.write_text(safe_resolve(body["path"]), body))


@app.get("/api/git/status")
def git_status(path: str, _=Depends(require_auth)):
    with _workspace_errors():
        value = workspace_tools.git_status(safe_resolve(path))
        safe_resolve(value["root"])
        return value


@app.get("/api/git/diff")
def git_diff(path: str, file: str, staged: bool = False, _=Depends(require_auth)):
    with _workspace_errors():
        directory = safe_resolve(path)
        root, _ = workspace_tools.command([*workspace_tools.git_args(directory), "rev-parse", "--show-toplevel"], limit=8192)
        safe_resolve(os.fsdecode(root).strip())
        return workspace_tools.git_diff(directory, file, staged)


@app.get("/api/sessions/{sid}/history")
def terminal_history(sid: str, q: str, _=Depends(require_auth)):
    if not store.get_tab(sid):
        raise HTTPException(404, "Terminal not found")
    with _workspace_errors():
        return workspace_tools.history(tmux_mgr.session_name(sid), q)


@app.post("/api/groups")
async def set_group(request: Request, _=Depends(require_auth)):
    body = await request.json()
    await run_in_threadpool(store.set_group_label, body.get("cwd", ""), (body.get("label") or "").strip())
    return {"ok": True}


@app.post("/api/manual-groups")
async def manual_group_new(request: Request, _=Depends(require_auth)):
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="分组名不能为空")
    await run_in_threadpool(store.add_manual_group, name)
    return {"ok": True}


@app.post("/api/manual-groups/rename")
async def manual_group_rename(request: Request, _=Depends(require_auth)):
    body = await request.json()
    await run_in_threadpool(store.rename_manual_group, body.get("old", ""), (body.get("new") or "").strip())
    return {"ok": True}


@app.post("/api/manual-groups/delete")
async def manual_group_delete(request: Request, _=Depends(require_auth)):
    body = await request.json()
    await run_in_threadpool(store.remove_manual_group, body.get("name", ""))
    return {"ok": True}


@app.post("/api/sessions/{sid}/group")
async def assign_group(sid: str, request: Request, _=Depends(require_auth)):
    if not await run_in_threadpool(store.get_tab, sid):
        raise HTTPException(status_code=404, detail="没有这个标签")
    body = await request.json()
    await run_in_threadpool(store.update_tab, sid, group=(body.get("group") or "").strip())
    return {"ok": True}


def _launch_cmd(ttype: str, mode: str) -> str:
    setup = terminal_launch.shell_setup()
    if ttype == "shell":
        return setup
    if ttype == "codex":
        return setup + "; _cc_web_codex"
    if ttype == "opencode":
        return setup + "; _cc_web_opencode --port 0 --hostname 127.0.0.1"
    if ttype == "antigravity":
        modes = {
            "new": "_cc_web_antigravity",
            "continue": "_cc_web_antigravity --continue",
        }
        return setup + "; " + modes.get(mode, "_cc_web_antigravity")
    if ttype == "claude":
        modes = {
            "new": "_cc_web_claude",
            "continue": "_cc_web_claude --continue",
            "resume": "_cc_web_claude --resume",
        }
        return setup + "; " + modes.get(mode, "_cc_web_claude")
    raise ValueError(f"不支持的终端类型: {ttype}")


@app.post("/api/sessions")
async def create_session(request: Request, _=Depends(require_auth)):
    body = await request.json()
    return await asyncio.to_thread(_create_session, body)


def _create_session(body):
    cwd = body.get("cwd", "")
    ttype = body.get("type", "claude")
    mode = body.get("mode", "new")
    available = {
        "claude": config.CLAUDE_OK,
        "codex": config.CODEX_OK,
        "antigravity": config.ANTIGRAVITY_OK,
        "opencode": config.OPENCODE_OK,
        "shell": True,
    }
    harness = None
    if custom_harnesses.is_custom(ttype):
        with _harness_errors():
            harness = custom_harnesses.get_harness(ttype)
        if not harness:
            raise HTTPException(status_code=404, detail="未找到该自定义 Harness，请刷新后重试")
        if mode == "continue" and not harness.get("continueCommand"):
            raise HTTPException(status_code=400, detail="该自定义 Harness 未配置「续上次」命令")
    elif ttype not in available:
        raise HTTPException(status_code=400, detail=f"不支持的终端类型: {ttype}")
    elif not available[ttype]:
        raise HTTPException(status_code=503, detail=f"{ttype} 命令当前不可用")
    p = safe_resolve(cwd)
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="目标不是一个目录")
    sid = tmux_mgr.gen_id()
    tab = {"id": sid, "cwd": str(p), "type": ttype, "mode": mode, "created": _now(), "title": _title(str(p))}
    opts = {"type": ttype, "mode": mode, "web_scrollback": int(ttype == "codex" and config.CODEX_SCROLLBACK)}
    if harness:
        with _harness_errors():
            launch_cmd = custom_harnesses.build_launch_command(harness, mode)
        opts["alt_scroll"] = int(bool(harness.get("altScroll")))
        tab["harnessName"] = harness["name"]
        tab["harnessSnapshot"] = custom_harnesses.snapshot_for_tab(harness)
        tab["hasResumeTemplate"] = bool(harness.get("resumeTemplate"))
        tab["quickCommands"] = harness.get("quickCommands") or []
    else:
        launch_cmd = _launch_cmd(ttype, mode)
    try:
        tmux_mgr.launch_tab(tab, launch_cmd, opts)
    except store.StoreUnavailable:
        raise
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {**tab, "alive": True, "attached": 0, "codexScrollback": ttype == "codex" and config.CODEX_SCROLLBACK}


@app.post("/api/sessions/{sid}/stop")
def stop_session(sid: str, _=Depends(require_auth)):
    if not store.get_tab(sid):
        raise HTTPException(status_code=404, detail="没有这个标签")
    with _terminal_operation(sid):
        terminal_continuity.disarm(sid)
        record = agent_sessions.load(sid)
        if record.get("agent") == "codex" and agent_sessions.same_process(record):
            agent_sessions.refresh_codex(sid, record)
        elif record.get("agent") == "opencode" and agent_sessions.same_process(record):
            from backend import opencode_sessions
            opencode_sessions.refresh(sid, record)
        elif record.get("agent") == "antigravity" and agent_sessions.same_process(record):
            from backend import antigravity_sessions
            antigravity_sessions.refresh(sid, record)
        tmux_mgr.kill_session(tmux_mgr.session_name(sid))  # ok if already gone
    return {"ok": True, "alive": False}


@app.post("/api/sessions/{sid}/start")
def start_session(sid: str, _=Depends(require_auth)):
    with _terminal_operation(sid):
        return _start_session(sid)


@app.post("/api/sessions/{sid}/restore", status_code=202)
async def enqueue_session_restore(sid: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("expected"), str):
        raise HTTPException(400, "恢复请求无效")
    tab = await run_in_threadpool(store.get_tab, sid)
    if not tab:
        raise HTTPException(404, "没有这个标签")
    await run_in_threadpool(safe_resolve, tab["cwd"])
    try:
        return await asyncio.to_thread(terminal_continuity.enqueue, sid, body["expected"])
    except terminal_restart.RestartError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except BlockingIOError as exc:
        raise HTTPException(409, "此终端正在执行其他操作，请稍后刷新") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, "恢复队列暂不可用") from exc


@contextmanager
def _terminal_operation(sid):
    try:
        with agent_sessions.lock(sid, "operation", blocking=False):
            yield
    except BlockingIOError:
        raise HTTPException(status_code=409, detail="此终端正在执行其他管理操作")


def _start_session(sid):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    if not tmux_mgr.session_exists(tmux_mgr.session_name(sid)):
        if (tab.get("type") in terminal_launch.AGENTS
                or agent_sessions.recover_saved(sid).get("agent") in terminal_launch.AGENTS):
            try:
                preview = terminal_restart._inspect(sid, tab)
                if not preview.get("ready"):
                    raise terminal_restart.RestartError(preview["reason"])
                return terminal_restart.restart_locked(sid, tab, {
                    "requestId": str(uuid.uuid4()), "expected": preview["expected"], "confirmed": True,
                    "savedVersion": True,
                })
            except terminal_restart.RestartError as exc:
                raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        if not Path(tab["cwd"]).is_dir():
            raise HTTPException(status_code=400, detail="原目录已不存在，无法重启")
        ttype = tab.get("type", "claude")
        if custom_harnesses.is_custom(ttype):
            harness = custom_harnesses.resolve_for_tab(tab)
            if not harness:
                raise HTTPException(status_code=404, detail="未找到该自定义 Harness 的启动配置")
            bound_id = custom_harnesses.valid_session_id(tab.get("customSessionId"))
            with _harness_errors():
                if bound_id and harness.get("resumeTemplate"):
                    cmd = custom_harnesses.build_resume_command(harness, bound_id)
                    mode = "resume"
                else:
                    mode = "continue" if tab.get("mode") == "continue" and harness.get("continueCommand") else "new"
                    cmd = custom_harnesses.build_launch_command(harness, mode)
            try:
                tmux_mgr.start_session(sid, tab["cwd"], cmd, {
                    "type": ttype, "mode": mode, "web_scrollback": 0,
                    "alt_scroll": int(bool(harness.get("altScroll"))),
                })
            except RuntimeError as e:
                raise HTTPException(status_code=500, detail=str(e))
            store.update_tab(sid, mode=mode)
        else:
            if ttype == "claude":
                mode = "continue"
            else:
                mode = tab.get("mode", "new")
            cmd = _launch_cmd(ttype, mode)
            try:
                tmux_mgr.start_session(sid, tab["cwd"], cmd, {
                    "type": ttype, "mode": mode, "web_scrollback": int(ttype == "codex" and config.CODEX_SCROLLBACK),
                })
            except RuntimeError as e:
                raise HTTPException(status_code=500, detail=str(e))
            store.update_tab(sid, mode=mode)
    tab = store.get_tab(sid)
    scrollback = next((s.get("codexScrollback", False) for s in tmux_mgr.list_sessions() if s["id"] == sid), False)
    return {**tab, "alive": True, "attached": 0, "codexScrollback": scrollback}


@app.post("/api/sessions/{sid}/rename")
async def rename_tab(sid: str, request: Request, _=Depends(require_auth)):
    if not await run_in_threadpool(store.get_tab, sid):
        raise HTTPException(status_code=404, detail="没有这个标签")
    body = await request.json()
    name = (body.get("name") or "").strip()
    await run_in_threadpool(store.update_tab, sid, name=name)
    return {"ok": True, "name": name}


@app.get("/api/sessions/{sid}/restart")
def inspect_restart(sid: str, _=Depends(require_auth)):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    try:
        if custom_harnesses.is_custom(tab.get("type")) and agent_sessions.load(sid).get("agent") not in terminal_launch.AGENTS:
            return custom_harnesses.inspect_restart(sid, tab)
        return terminal_restart.inspect(sid, tab)
    except terminal_restart.RestartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/sessions/{sid}/permissions")
def inspect_permissions(sid: str, _=Depends(require_auth)):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    try:
        if custom_harnesses.is_custom(tab.get("type")) and agent_sessions.load(sid).get("agent") not in terminal_launch.AGENTS:
            return {
                "ready": False,
                "agent": tab["type"],
                "running": tmux_mgr.session_exists(tmux_mgr.session_name(sid)),
                "current": {"values": {}, "label": "自定义启动参数"},
                "reason": "自定义 Harness 的参数由启动命令决定，请在「新建终端 → 自定义 Harness」中修改",
            }
        return terminal_permissions.inspect(sid, tab)
    except terminal_restart.RestartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/sessions/{sid}/recovery")
def inspect_recovery(sid: str, q: str = "", offset: int = 0, _=Depends(require_auth)):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(404, "没有这个标签")
    safe_resolve(tab["cwd"])
    try:
        return terminal_recovery.inspect(sid, tab, q, offset)
    except terminal_restart.RestartError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.post("/api/sessions/{sid}/recovery/bind")
async def bind_recovery(sid: str, request: Request, _=Depends(require_auth)):
    body = await _workspace_body(request)
    with _terminal_operation(sid):
        tab = await run_in_threadpool(store.get_tab, sid)
        if not tab:
            raise HTTPException(404, "没有这个标签")
        await run_in_threadpool(safe_resolve, tab["cwd"])
        try:
            return await asyncio.to_thread(terminal_recovery.bind, sid, tab, body)
        except terminal_restart.RestartError as exc:
            raise HTTPException(exc.status, str(exc)) from exc


@app.post("/api/sessions/{sid}/restart/bind")
async def bind_restart(sid: str, request: Request, _=Depends(require_auth)):
    tab = await run_in_threadpool(store.get_tab, sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求内容无效")
    try:
        with agent_sessions.lock(sid, "operation", blocking=False):
            if custom_harnesses.is_custom(tab.get("type")) and agent_sessions.load(sid).get("agent") not in terminal_launch.AGENTS:
                return await asyncio.to_thread(custom_harnesses.bind_session, sid, tab, body.get("sessionId"))
            return await asyncio.to_thread(terminal_restart.bind, sid, tab, body.get("sessionId"))
    except BlockingIOError:
        raise HTTPException(status_code=409, detail="此终端正在执行其他操作")
    except terminal_restart.RestartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/api/sessions/{sid}/restart")
async def restart_session(sid: str, request: Request, _=Depends(require_auth)):
    tab = await run_in_threadpool(store.get_tab, sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求内容无效")
    try:
        if custom_harnesses.is_custom(tab.get("type")) and agent_sessions.load(sid).get("agent") not in terminal_launch.AGENTS:
            return await asyncio.to_thread(custom_harnesses.restart_session, sid, tab, body)
        return await asyncio.to_thread(terminal_restart.restart, sid, tab, body)
    except BlockingIOError:
        raise HTTPException(status_code=409, detail="此终端正在执行其他操作")
    except terminal_restart.RestartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/sessions/{sid}/clone")
def inspect_session_clone(sid: str, _=Depends(require_auth)):
    tab = store.get_tab(sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    try:
        result = session_clone.inspect_source(sid, tab, safe_resolve)
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    except session_clone.CloneError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="读取源会话上下文暂不可用") from exc


@app.post("/api/sessions/{sid}/clone")
async def create_session_clone(sid: str, request: Request, _=Depends(require_auth)):
    tab = await run_in_threadpool(store.get_tab, sid)
    if not tab:
        raise HTTPException(status_code=404, detail="没有这个标签")
    body = await _workspace_body(request)
    try:
        result = await asyncio.to_thread(session_clone.clone_session, sid, tab, body, safe_resolve)
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    except session_clone.CloneError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="克隆窗口创建未完成，请稍后重试") from exc


@app.get("/api/agents/versions")
def agent_versions(sid: str = "", _=Depends(require_auth)):
    if sid and (not agent_sessions.SID_RE.fullmatch(sid) or not store.get_tab(sid)):
        raise HTTPException(status_code=404, detail="没有这个终端")
    try:
        return agent_updates.overview(sid or None)
    except agent_updates.UpdateError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/api/agents/versions/check")
async def check_agent_versions(request: Request, _=Depends(require_auth)):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="检测请求无效")
    sid = body.get("sid")
    if sid is not None and (not isinstance(sid, str) or not agent_sessions.SID_RE.fullmatch(sid)
                            or not await run_in_threadpool(store.get_tab, sid)):
        raise HTTPException(status_code=404, detail="没有这个终端")
    try:
        return await asyncio.to_thread(agent_updates.overview, sid, True)
    except agent_updates.UpdateError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/agents/{agent}/update")
def get_agent_update(agent: str, _=Depends(require_auth)):
    try:
        agent_updates._agent(agent)
        return agent_updates.public_job(agent_updates._job(agent))
    except agent_updates.UpdateError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/api/agents/{agent}/update", status_code=202)
async def update_agent(agent: str, request: Request, _=Depends(require_auth)):
    try:
        return await asyncio.to_thread(agent_updates.start_update, agent, await request.json())
    except (agent_updates.UpdateError, terminal_restart.RestartError) as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/api/agents/{agent}/rollback")
async def rollback_agent(agent: str, request: Request, _=Depends(require_auth)):
    try:
        return await asyncio.to_thread(agent_updates.rollback, agent, await request.json())
    except (agent_updates.UpdateError, OSError, RuntimeError) as exc:
        raise HTTPException(status_code=getattr(exc, "status", 409), detail="回退未完成，请重新检测安装版本") from exc


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str, _=Depends(require_auth)):
    with _terminal_operation(sid):
        terminal_continuity.disarm(sid)
        name = tmux_mgr.session_name(sid)
        if tmux_mgr.session_exists(name):
            tmux_mgr.kill_session(name)
        store.remove_tab(sid)
    return {"ok": True}


# --- Presence (who is connected — leak monitoring) --------------------------
# Presence is shared across workers and authenticated entry points.
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _client_ip(headers, fallback: str) -> str:
    # Trust X-Forwarded-For only from a loopback peer, where a local reverse
    # proxy may be running. A direct remote client must not be able to forge
    # this header and poison the known-IP ledger.
    xff = headers.get("x-forwarded-for")
    if xff and fallback in _LOOPBACK:
        return xff.split(",")[0].strip()
    return fallback or "?"


def _client_scheme(request_or_ws, headers, peer: str) -> str:
    proto = headers.get("x-forwarded-proto") if peer in _LOOPBACK else None
    return (proto or request_or_ws.url.scheme or "").lower()


@app.post("/api/presence")
async def presence(request: Request, _=Depends(require_auth)):
    body = await request.json()
    cid = body.get("clientId") or secrets.token_hex(8)
    ip = _client_ip(request.headers, request.client.host if request.client else "?")
    ua = request.headers.get("user-agent", "")
    # A local HTTPS proxy represents a proxied visitor; plain loopback HTTP is
    # treated as a direct connection.
    via = "tunnel" if _client_scheme(request, request.headers, request.client.host if request.client else "?") in ("https", "wss") else "direct"
    await asyncio.to_thread(presence_store.touch_client, cid, ip, ua, via)
    return await asyncio.to_thread(presence_store.summary, ip, cid, via)


@app.get("/api/ips")
async def ips_list(_=Depends(require_auth)):
    return {"ips": await asyncio.to_thread(known_ips.list_all)}


@app.post("/api/ips")
async def ips_edit(request: Request, _=Depends(require_auth)):
    body = await request.json()
    ip = (body.get("ip") or "").strip()
    if not ip:
        raise HTTPException(status_code=400, detail="缺少 ip")
    if body.get("action") == "forget":
        await asyncio.to_thread(known_ips.forget, ip)
        return {"ok": True}
    entry = await asyncio.to_thread(known_ips.label, ip, body.get("name"), body.get("trust"))
    return {"ok": True, "entry": entry}


# --- Storage monitor ----------------------------------------------------------
@app.get("/api/disk")
async def disk_status(_=Depends(require_auth)):
    hosts = gpu.list_hosts()
    return {"hosts": await asyncio.to_thread(disk.snapshot, hosts)}


@app.get("/api/disk/usage")
async def disk_usage(addr: str = "local", path: str = "", refresh: int = 0, _=Depends(require_auth)):
    if not path:
        raise HTTPException(status_code=400, detail="缺少 path")
    return await asyncio.to_thread(disk.usage, addr, path, bool(refresh))


# --- GPU monitor -------------------------------------------------------------
@app.get("/api/gpu")
async def gpu_status(refresh: int = 0, _=Depends(require_auth)):
    # Probing shells out (ssh for remote hosts), so keep it off the event loop.
    hosts = await asyncio.to_thread(gpu.snapshot, bool(refresh))
    return {"hosts": hosts}


@app.get("/api/gpu/hosts")
async def gpu_hosts(_=Depends(require_auth)):
    return {"hosts": gpu.list_hosts()}


@app.post("/api/gpu/hosts")
async def gpu_hosts_edit(request: Request, _=Depends(require_auth)):
    body = await request.json()
    action = body.get("action", "add")
    try:
        if action == "del":
            hosts = gpu.del_host((body.get("addr") or "").strip())
        else:
            hosts = gpu.add_host(body.get("name", ""), body.get("addr", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"hosts": hosts}


# --- Terminal WebSocket ------------------------------------------------------
def _set_winsize(fd: int, rows: int, cols: int):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


async def _write_pty_input(fd: int, data: bytes):
    """Preserve every byte when a nonblocking terminal accepts a partial write."""
    pending = memoryview(data)
    loop = asyncio.get_running_loop()
    while pending:
        try:
            count = os.write(fd, pending)
            if count <= 0:
                raise OSError("Terminal input closed")
            pending = pending[count:]
        except InterruptedError:
            continue
        except BlockingIOError:
            ready = loop.create_future()
            def writable():
                if not ready.done():
                    ready.set_result(None)
            loop.add_writer(fd, writable)
            try:
                await ready
            finally:
                loop.remove_writer(fd)


_SGR_POINTER = re.compile(r"\x1b\[<([0-9]{1,3});[0-9]{1,5};[0-9]{1,5}[Mm]")


@app.websocket("/ws/term/{sid}")
async def ws_term(websocket: WebSocket, sid: str):
    if not check_ws_token(websocket.cookies.get(AUTH_COOKIE, "")):
        await websocket.close(code=4401)
        return

    name = tmux_mgr.session_name(sid)
    if not await asyncio.to_thread(tmux_mgr.session_exists, name):
        await websocket.close(code=4404)
        return

    notices = getattr(websocket, "query_params", {}).get("state") == "1"
    inherited = await asyncio.to_thread(tmux_mgr.history_state, name) if notices else None
    await websocket.accept()

    conn_id = secrets.token_hex(6)
    ws_ip = _client_ip(websocket.headers, websocket.client.host if websocket.client else "?")
    ws_peer = websocket.client.host if websocket.client else "?"
    ws_via = "tunnel" if _client_scheme(websocket, websocket.headers, ws_peer) in ("wss", "https") else "direct"
    presence_store.add_ws(conn_id, ws_ip, sid, ws_via, websocket.headers.get("user-agent", ""))

    pid, master_fd = pty.fork()
    if pid == 0:
        # tmux refuses to attach without a usable terminal definition; service
        # environments may inherit TERM=dumb, so force a capable value here.
        os.environ["TERM"] = "xterm-256color"
        os.execvp("tmux", ["tmux", "attach-session", "-t", name])
        os._exit(1)

    _set_winsize(master_fd, 24, 80)
    os.set_blocking(master_fd, False)

    loop = asyncio.get_running_loop()
    # Pause the attachment reader instead of accumulating unbounded output for
    # slow networks. The native tmux session is never stopped or recreated.
    out_queue: asyncio.Queue = asyncio.Queue(maxsize=16)
    # Opt-in keeps already-open pages and older clients compatible.
    flow = (terminal_flow.OutputWindow()
            if getattr(websocket, "query_params", {}).get("flow") == "1" else None)
    reading = True
    ended = False

    def on_readable():
        nonlocal reading, ended
        try:
            data = os.read(master_fd, 65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        out_queue.put_nowait(data if data else None)
        if not data or out_queue.full():
            ended = not data
            loop.remove_reader(master_fd)
            reading = False

    loop.add_reader(master_fd, on_readable)
    wide_cells = terminal_flow.WideCellRefresh(lambda: tmux_mgr.redraw_client(name, pid))

    async def pump_out():
        nonlocal reading
        try:
            while True:
                data = await out_queue.get()
                if not reading and not ended:
                    loop.add_reader(master_fd, on_readable)
                    reading = True
                if data is None:
                    break
                if flow:
                    await flow.reserve(len(data))
                await websocket.send_bytes(data)
                wide_cells.observe(data)
        except Exception:
            pass
        finally:
            try:
                await websocket.close()
            except Exception:
                pass

    sender = asyncio.create_task(pump_out())

    scrolled = False
    native_wheel = False
    history = bool(inherited and inherited[0])
    input_state = "ready"

    async def report_input(state):
        nonlocal input_state
        if notices and input_state != state:
            input_state = state
            await websocket.send_json({"type": "input_state", "state": state})
    scroll_state = tmux_mgr.ScrollState()
    input_queue = asyncio.Queue(maxsize=64) if flow else None
    pending_input_bytes = 0

    async def handle_input(obj):
        nonlocal scrolled, native_wheel, history
        t = obj.get("type")
        if t != "resize" and terminal_restart.is_mutating(sid):
            await report_input("locked")
            return
        if t == "input_status":
            await report_input("history" if history else "ready")
        elif t in {"input", "return_live"}:
            data = obj.get("data", "") if t == "input" else ""
            pointer = _SGR_POINTER.fullmatch(data)
            if pointer:
                if history:
                    return
                # Once a TUI exits, tmux itself can handle native wheel reports
                # and enter copy-mode. Check once on the next key, not per move.
                if int(pointer[1]) & 0xC0 == 64:
                    native_wheel = True
            else:
                scroll_state.reset()
            # Do not change a shared pane on attach. Only a deliberate action
            # can dismiss history while another client is still attached.
            if not pointer and (history or scrolled or native_wheel or t == "return_live"):
                explicit = t == "return_live" or scrolled or not notices
                if not await asyncio.to_thread(tmux_mgr.resume_history, name, explicit):
                    history = True
                    await report_input("shared_history")
                    return
                history = scrolled = native_wheel = False
            await report_input("ready")
            if t == "return_live":
                return
            await asyncio.wait_for(_write_pty_input(master_fd, data.encode()), timeout=30)
        elif t == "resize":
            scroll_state.reset()
            _set_winsize(master_fd, max(2, min(300, int(obj.get("rows", 24)))),
                         max(8, min(500, int(obj.get("cols", 80)))))
        elif t == "scroll":
            native = obj.get("codexWheel") is True
            if await asyncio.to_thread(tmux_mgr.scroll_session, name, int(obj.get("lines", 0)),
                                       scroll_state, obj.get("row", 2), codex_only=native) and not native:
                scrolled = True

    async def pump_input():
        nonlocal pending_input_bytes
        try:
            while True:
                obj, size = await input_queue.get()
                try:
                    await handle_input(obj)
                finally:
                    pending_input_bytes -= size
        except Exception:
            try:
                await websocket.close(code=1011)
            except Exception:
                pass

    receiver = asyncio.create_task(pump_input()) if flow else None
    try:
        if notices and terminal_restart.is_mutating(sid):
            await report_input("locked")
        elif history:
            await report_input("history")
        while True:
            msg = await websocket.receive_text()
            obj = json.loads(msg)
            t = obj.get("type")
            if t == "ack":
                if flow:
                    flow.acknowledge(obj.get("bytes"))
                continue
            if t not in {"input", "resize", "scroll"} and not (notices and t in {"return_live", "input_status"}):
                continue
            if not flow:
                await handle_input(obj)
                continue
            if t in {"input", "scroll"} and terminal_restart.is_mutating(sid):
                await report_input("locked")
                continue
            # ACKs must bypass a blocked PTY writer. Overload closes explicitly
            # instead of dropping input silently or creating an unbounded queue.
            size = len(msg.encode("utf-8"))
            if input_queue.full() or pending_input_bytes + size > 8 * 1024 * 1024:
                await websocket.close(code=1013)
                break
            pending_input_bytes += size
            input_queue.put_nowait((obj, size))
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        presence_store.drop_ws(conn_id)
        loop.remove_reader(master_fd)
        if receiver:
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
        sender.cancel()
        try:
            await sender
        except asyncio.CancelledError:
            pass
        await wide_cells.close()
        try:
            os.close(master_fd)
        except OSError:
            pass
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass


# --- Static frontend (mounted last so /api and /ws win) ---------------------
@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="static")
