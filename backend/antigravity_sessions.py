"""Process-bound Antigravity CLI (agy) session identity, history, and activity."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import urllib.parse

if __package__:
    from backend import agent_sessions as sessions
else:
    import agent_sessions as sessions

_GUARDIAN_RE = re.compile(
    r"\[PolicyGuardian\] Created new Guardian for conversation ([0-9a-fA-F-]{36})\b"
)
_IGNORED_CONV_RE = re.compile(
    r"Conversation ([0-9a-fA-F-]{36}) not found, ignoring --conversation flag"
)
_WORKSPACE_LINE_RE = re.compile(r"^-\s+(/[^\r\n]+)$", re.M)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def home_dir(env=None):
    env = env if env is not None else os.environ
    explicit = env.get("ANTIGRAVITY_CLI_HOME")
    if explicit:
        return Path(explicit).expanduser().absolute()
    base = Path(env.get("HOME") or Path.home()).expanduser()
    return (base / ".gemini" / "antigravity-cli").absolute()


def database(home):
    return Path(home) / "conversation_summaries.db"


def transcript_path(home, identifier):
    return Path(home) / "brain" / identifier / ".system_generated" / "logs" / "transcript.jsonl"


def state_path(home, identifier):
    return Path(home) / "conversations" / (identifier + ".pb")


def _regular_under(path, root, allow_empty=False):
    try:
        path = Path(path)
        info = path.lstat()
        path.resolve().relative_to(Path(root).resolve())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return None
        if not allow_empty and info.st_size <= 0:
            return None
        return info
    except (OSError, ValueError):
        return None


def parse_timestamp(value, default=None):
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return default
    text = value.strip()
    if " m=" in text:
        text = text.split(" m=", 1)[0].strip()
    if text.endswith(" UTC"):
        text = text[:-4].strip() + "+00:00"
    elif re.search(r"\s+[+-]\d{4}(?:\s+[A-Z]{2,5})?$", text):
        text = re.sub(
            r"\s+([+-]\d{2})(\d{2})(?:\s+[A-Z]{2,5})?$",
            r"\1:\2",
            text,
        )
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"\.(\d{6})\d+", r".\1", text)
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return default


def parse_workspace_uris(raw):
    items = []
    if isinstance(raw, list):
        items = [x for x in raw if isinstance(x, str)]
    elif isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = [x for x in parsed if isinstance(x, str)]
            except ValueError:
                items = []
        if not items:
            items = [part.strip() for part in re.split(r"[\n,]+", text) if part.strip()]
    resolved = []
    for item in items:
        candidate = None
        if item.startswith("file://"):
            parsed = urllib.parse.urlsplit(item)
            if parsed.scheme == "file" and parsed.path:
                candidate = urllib.parse.unquote(parsed.path)
        elif item.startswith("/"):
            candidate = item
        if candidate:
            try:
                norm = str(Path(candidate).resolve())
                if norm not in resolved:
                    resolved.append(norm)
            except (OSError, RuntimeError, ValueError):
                continue
    return resolved


def _connect_ro(dbpath):
    uri = Path(dbpath).as_uri()
    try:
        return sqlite3.connect(uri + "?mode=ro", uri=True, timeout=0.5)
    except sqlite3.OperationalError:
        return sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True, timeout=0.5)


def summary_row(home, identifier):
    home = Path(home)
    dbpath = database(home)
    if not _regular_under(dbpath, home, allow_empty=False):
        return None
    try:
        with _connect_ro(dbpath) as db:
            row = db.execute(
                "SELECT title, workspace_uris, parent_conversation_id, last_modified_time "
                "FROM conversation_summaries WHERE conversation_id = ?",
                (identifier,),
            ).fetchone()
            parent = row[2] if row and row[2] else ""
            if not parent:
                try:
                    prow = db.execute(
                        "SELECT parent_id FROM conversation_parents WHERE conversation_id = ?",
                        (identifier,),
                    ).fetchone()
                    if prow and prow[0]:
                        parent = prow[0]
                except sqlite3.Error:
                    try:
                        prow = db.execute(
                            "SELECT parent_conversation_id FROM conversation_parents "
                            "WHERE child_conversation_id = ?", (identifier,),
                        ).fetchone()
                        if prow and prow[0]:
                            parent = prow[0]
                    except sqlite3.Error:
                        pass
        if not row:
            return {"exists": False, "parent": parent, "workspaces": [], "title": "", "updated_at": None}
        return {
            "exists": True,
            "title": str(row[0] or "")[:120],
            "workspaces": parse_workspace_uris(row[1]),
            "parent": str(parent or ""),
            "updated_at": parse_timestamp(row[3], 0.0),
        }
    except (sqlite3.Error, OSError, ValueError):
        return None


def _transcript_workspaces(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            head = stream.read(65536).decode("utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for line in head.splitlines()[:20]:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        cwd = obj.get("cwd") or obj.get("workspace")
        if isinstance(cwd, str) and cwd.startswith("/"):
            found.extend(parse_workspace_uris([cwd]))
        content = obj.get("content")
        if isinstance(content, str) and "Active Workspaces:" in content:
            for match in _WORKSPACE_LINE_RE.findall(content):
                found.extend(parse_workspace_uris([match.strip()]))
    deduped = []
    for item in found:
        if item not in deduped:
            deduped.append(item)
    return deduped


def exists(record, check_cwd=False):
    identifier = sessions.conversation_id(record.get("session_id"))
    if not identifier or not record.get("home"):
        return False
    home = Path(record["home"])
    summary = summary_row(home, identifier)
    if summary and summary.get("parent"):
        return False
    tpath = Path(record.get("transcript") or transcript_path(home, identifier))
    has_transcript = (
        tpath.name == "transcript.jsonl"
        and _regular_under(tpath, home / "brain" / identifier) is not None
    )
    if not has_transcript:
        canonical = transcript_path(home, identifier)
        has_transcript = _regular_under(canonical, home / "brain" / identifier) is not None
        if has_transcript:
            tpath = canonical
    has_pb = _regular_under(state_path(home, identifier), home / "conversations") is not None
    if not (has_transcript or has_pb):
        return False
    if check_cwd:
        try:
            target_cwd = str(Path(record.get("cwd") or "").resolve())
        except (OSError, RuntimeError, ValueError):
            return False
        workspaces = (summary.get("workspaces") if summary else None) or (
            _transcript_workspaces(tpath) if has_transcript else []
        )
        if target_cwd not in workspaces:
            return False
    return True


def explicit_conversation_arg(args):
    if not isinstance(args, list):
        return None
    index = 0
    found = None
    while index < len(args):
        arg = args[index]
        if arg == "--":
            break
        if arg == "--conversation" and index + 1 < len(args):
            found = sessions.conversation_id(args[index + 1])
            index += 2
            continue
        if isinstance(arg, str) and arg.startswith("--conversation="):
            found = sessions.conversation_id(arg.partition("=")[2])
        index += 1
    return found


def _read_log_tail(path, home):
    info = _regular_under(path, home, allow_empty=True)
    if info is None:
        return ""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            offset = max(0, info.st_size - 256 * 1024)
            stream.seek(offset)
            if offset:
                stream.readline(8192)
            return stream.read(256 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _presence_id(descriptor, target, home, pid):
    """Accept only a live, exclusively locked presence file owned by this PID."""
    root = home / "presence"
    if target.parent != root or target.suffix != ".lock":
        return None
    cid = sessions.conversation_id(target.stem)
    if not cid:
        return None
    info = _regular_under(target, root, allow_empty=True)
    if info is None:
        return None
    try:
        opened = descriptor.stat()
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            return None
        fdinfo = descriptor.parent.parent / "fdinfo" / descriptor.name
        for line in fdinfo.read_text().splitlines():
            fields = line.split()
            if (len(fields) == 9 and fields[0] == "lock:"
                    and fields[2:6] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]
                    and fields[7:] == ["0", "EOF"]):
                device = fields[6].split(":")
                if (len(device) == 3 and int(device[0], 16) == os.major(info.st_dev)
                        and int(device[1], 16) == os.minor(info.st_dev)
                        and int(device[2]) == info.st_ino
                        and os.readlink(descriptor) == str(target)):
                    return cid
    except (OSError, ValueError):
        pass
    return None


def discover(record):
    """Identify the active root conversation owned by this exact agy process tree."""
    if not sessions.same_process(record):
        return None
    home = Path(record["home"])
    log_files = []
    open_ids = set()
    presence_ids = set()
    saw_runtime_fd = False
    for pid in sessions.descendants(record["pid"]):
        info = sessions.process(pid)
        if not info or info["comm"] not in {"agy", "antigravity"}:
            continue
        for descriptor in Path(f"/proc/{pid}/fd").glob("*"):
            try:
                raw_target = os.readlink(descriptor)
                target = Path(raw_target.removesuffix(" (deleted)"))
            except OSError:
                continue
            if sessions._under(target, home):
                saw_runtime_fd = True
            if not raw_target.endswith(" (deleted)"):
                cid = _presence_id(descriptor, target, home, pid)
                if cid:
                    presence_ids.add(cid)
            if sessions._under(target, home / "log") and target.suffix == ".log":
                if target not in log_files:
                    log_files.append(target)
                continue
            if sessions._under(target, home / "brain"):
                try:
                    rel = target.resolve().relative_to((home / "brain").resolve())
                    cid = sessions.conversation_id(rel.parts[0]) if rel.parts else None
                    if cid:
                        open_ids.add(cid)
                except (OSError, ValueError):
                    pass
            elif sessions._under(target, home / "conversations") and target.suffix == ".pb":
                cid = sessions.conversation_id(target.stem)
                if cid:
                    open_ids.add(cid)

    # Current process-held locks outrank historical log entries and launch args.
    # An unverified current root must not fall back to a different old conversation.
    roots = []
    for cid in sorted(presence_ids):
        summary = summary_row(home, cid)
        if summary and summary.get("parent"):
            continue
        roots.append(cid)
    if roots:
        identity = {"session_id": None, "transcript": None, "ambiguous": len(roots) > 1}
        if len(roots) == 1 and sessions.same_process(record):
            cid = roots[0]
            candidate = {**record, "session_id": cid, "transcript": str(transcript_path(home, cid))}
            summary = summary_row(home, cid)
            if summary and summary.get("exists") and exists(candidate, check_cwd=True):
                identity.update(session_id=cid, transcript=candidate["transcript"], cwd=record["cwd"])
        return identity

    ignored = set()
    logged_root_ids = []
    for log_path in log_files:
        text = _read_log_tail(log_path, home / "log")
        if not text:
            continue
        for match in _IGNORED_CONV_RE.findall(text):
            cid = sessions.conversation_id(match)
            if cid:
                ignored.add(cid)
        for match in _GUARDIAN_RE.findall(text):
            cid = sessions.conversation_id(match)
            if not cid:
                continue
            summary = summary_row(home, cid)
            if summary and summary.get("parent"):
                continue
            logged_root_ids.append(cid)

    for cid in reversed(logged_root_ids):
        candidate = {**record, "session_id": cid, "transcript": str(transcript_path(home, cid))}
        if exists(candidate):
            summary = summary_row(home, cid)
            workspaces = summary.get("workspaces", []) if summary else []
            cwd = record["cwd"]
            if workspaces and str(Path(cwd).resolve()) not in workspaces:
                cwd = workspaces[0]
            return {
                "session_id": cid,
                "transcript": str(transcript_path(home, cid)),
                "cwd": cwd,
                "ambiguous": False,
            }

    valid_open = []
    for cid in sorted(open_ids):
        if cid in ignored:
            continue
        summary = summary_row(home, cid)
        if summary and summary.get("parent"):
            continue
        candidate = {**record, "session_id": cid, "transcript": str(transcript_path(home, cid))}
        if exists(candidate):
            valid_open.append(cid)
    if len(valid_open) > 1:
        return {"session_id": None, "transcript": None, "ambiguous": True}
    if len(valid_open) == 1:
        cid = valid_open[0]
        return {
            "session_id": cid,
            "transcript": str(transcript_path(home, cid)),
            "cwd": record["cwd"],
            "ambiguous": False,
        }

    explicit = explicit_conversation_arg(record.get("args", []))
    if explicit and explicit not in ignored:
        ready = saw_runtime_fd or (time.time() - float(record.get("launched_at") or 0) >= 0.2)
        candidate = {**record, "session_id": explicit, "transcript": str(transcript_path(home, explicit))}
        if ready and exists(candidate):
            return {
                "session_id": explicit,
                "transcript": str(transcript_path(home, explicit)),
                "cwd": record["cwd"],
                "ambiguous": False,
            }
    return None


def refresh(sid, record, root=None):
    identity = discover(record)
    if identity is not None:
        with sessions.lock(sid, root=root):
            latest = sessions.load(sid, root)
            if latest.get("run") != record.get("run"):
                return latest
            if all(latest.get(key) == value for key, value in identity.items()) and latest.get("identity_seen"):
                return latest
            latest.update(identity)
            latest["identity_seen"] = True
            sessions.remember(sid, latest, root)
            return latest
    return record


def scan_history(home, cwd=None, identifier=None, limit=10000):
    home = Path(home)
    target_cwd = str(Path(cwd).resolve()) if cwd else None
    candidates = {}
    truncated = False
    dbpath = database(home)
    if _regular_under(dbpath, home, allow_empty=False):
        try:
            with _connect_ro(dbpath) as db:
                sql = (
                    "SELECT conversation_id, title, workspace_uris, last_modified_time "
                    "FROM conversation_summaries WHERE parent_conversation_id = ''"
                )
                params = []
                if identifier:
                    sql += " AND conversation_id = ?"
                    params.append(identifier)
                rows = db.execute(
                    sql + " ORDER BY last_modified_time DESC LIMIT ?",
                    [*params, limit + 1],
                ).fetchall()
            if len(rows) > limit:
                truncated = True
                rows = rows[:limit]
            for raw_id, title, workspace_uris, modified in rows:
                cid = sessions.conversation_id(raw_id)
                if not cid:
                    continue
                workspaces = parse_workspace_uris(workspace_uris)
                tpath = transcript_path(home, cid)
                if not workspaces and _regular_under(tpath, home / "brain" / cid):
                    workspaces = _transcript_workspaces(tpath)
                if target_cwd and target_cwd not in workspaces:
                    continue
                if not exists({"home": str(home), "session_id": cid, "transcript": str(tpath)}):
                    continue
                updated = parse_timestamp(modified, None)
                if updated is None:
                    info = _regular_under(tpath, home / "brain" / cid) or _regular_under(
                        state_path(home, cid), home / "conversations"
                    )
                    updated = info.st_mtime if info else 0.0
                candidates[cid] = {
                    "sessionId": cid,
                    "title": str(title or cid)[:120],
                    "updatedAt": float(updated),
                    "candidateKey": _digest(["antigravity-db", cid, workspaces, str(modified)]),
                    "transcript": str(tpath),
                    "workspaces": workspaces,
                }
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise RuntimeError("无法读取本地 Antigravity 历史，请检查记录格式和文件权限") from exc

    brain_dir = home / "brain"
    if brain_dir.is_dir() and not brain_dir.is_symlink():
        dirs = [brain_dir / identifier] if identifier else list(brain_dir.iterdir())
        count = len(candidates)
        for entry in dirs:
            cid = sessions.conversation_id(entry.name)
            if not cid or cid in candidates:
                continue
            count += 1
            if count > limit:
                truncated = True
                break
            summary = summary_row(home, cid)
            if summary and summary.get("parent"):
                continue
            tpath = transcript_path(home, cid)
            info = _regular_under(tpath, home / "brain" / cid)
            if info is None:
                continue
            workspaces = (summary.get("workspaces") if summary else None) or _transcript_workspaces(tpath)
            if target_cwd and target_cwd not in workspaces:
                continue
            title = (summary.get("title") if summary else "") or cid
            candidates[cid] = {
                "sessionId": cid,
                "title": str(title)[:120],
                "updatedAt": float(info.st_mtime),
                "candidateKey": _digest([str(tpath), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]),
                "transcript": str(tpath),
                "workspaces": workspaces,
            }
    return list(candidates.values()), truncated


def _step_phase(step):
    status = step.get("status")
    kind = step.get("type")
    if status == "ERROR":
        return "error"
    if kind == "USER_INPUT":
        return "working"
    if kind == "PLANNER_RESPONSE":
        calls = step.get("tool_calls")
        if isinstance(calls, list) and calls:
            if any(isinstance(call, dict) and call.get("name") == "ask_question" for call in calls):
                return "needs_attention"
            return "working"
        if status == "DONE":
            return "complete"
        return "working"
    if kind == "GENERIC":
        return "working"
    return None


def activity(record, started_at, cache):
    identifier = sessions.conversation_id(record.get("session_id"))
    if not identifier or not record.get("home"):
        return None
    home = Path(record["home"])
    path = Path(record.get("transcript") or transcript_path(home, identifier))
    info = _regular_under(path, home / "brain" / identifier)
    if info is None:
        return None
    key = (record.get("run"), str(path), info.st_ino, info.st_size, info.st_mtime_ns)
    if key in cache:
        return cache[key]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            offset = max(0, info.st_size - 128 * 1024)
            stream.seek(offset)
            if offset:
                stream.readline(65536)
            rows = stream.read(128 * 1024).splitlines()
    except OSError:
        return None
    latest = None
    for row in rows:
        try:
            step = json.loads(row)
        except ValueError:
            continue
        if not isinstance(step, dict):
            continue
        phase = _step_phase(step)
        stamp = parse_timestamp(step.get("created_at"), None)
        if phase and stamp is not None and stamp >= started_at:
            idx = step.get("step_index", "")
            latest = {
                "phase": phase,
                "updatedAt": stamp,
                "source": "antigravity-transcript",
                "eventKey": f'{record.get("run")}:{step.get("type")}:{idx}:{stamp}',
            }
    if len(cache) >= 128:
        cache.clear()
    cache[key] = latest
    return latest


def collect_completions(db, sid, record, started_at, record_receipt, chunk_size=512 * 1024):
    identifier = sessions.conversation_id(record.get("session_id"))
    if not identifier or not record.get("home"):
        return
    home = Path(record["home"])
    path = Path(record.get("transcript") or transcript_path(home, identifier))
    if _regular_under(path, home / "brain" / identifier) is None:
        return
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        identity = json.dumps([record.get("run"), str(path), info.st_dev, info.st_ino])
        cursor = db.execute("SELECT identity,offset FROM completion_cursors WHERE sid=?", (sid,)).fetchone()
        if cursor and cursor["identity"] == identity and cursor["offset"] <= info.st_size:
            offset = cursor["offset"]
            if offset == info.st_size:
                return
            stream.seek(offset)
        else:
            stream.seek(max(0, info.st_size - chunk_size))
            if stream.tell():
                stream.readline(chunk_size)
            offset = stream.tell()
        data = stream.read(chunk_size)
        end = data.rfind(b"\n") + 1
        for row in data[:end].splitlines():
            try:
                step = json.loads(row)
                if not isinstance(step, dict) or _step_phase(step) != "complete":
                    continue
                stamp = parse_timestamp(step.get("created_at"), None)
                if stamp is not None and stamp >= started_at:
                    idx = step.get("step_index", "")
                    record_receipt(db, sid, f'{record.get("run")}:antigravity_complete:{idx}:{stamp}', stamp)
            except (ValueError, KeyError, TypeError):
                continue
        if not end and len(data) == chunk_size:
            stream.readline(chunk_size)
            end = stream.tell() - offset
        db.execute("INSERT OR REPLACE INTO completion_cursors VALUES(?,?,?)", (sid, identity, offset + end))
