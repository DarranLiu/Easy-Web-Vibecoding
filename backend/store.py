"""Persistent tab store.

A "tab" is a chat-like entry for one CC terminal. It outlives the tmux session:
killing the session leaves the tab behind (shown grey, restartable) until the
user deletes it explicitly. The tmux session itself is the live process; this
store only remembers the metadata needed to list and restart tabs.
"""
import fcntl
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from backend.private_files import open_private, write_private_json

STORE = Path(os.environ.get("CC_WEB_STORE", str(Path.home() / ".cc-web-tabs.json")))
_lock = threading.RLock()


class StoreUnavailable(RuntimeError):
    pass


@contextmanager
def _writing():
    # HTTP and TLS workers update the same files. Lock the entire read/modify/
    # publish sequence on a separate inode (the data inode is replaced).
    with _lock:
        fd = open_private(STORE.with_name(STORE.name + ".lock"), os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _read(path, kind):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not path.is_symlink():
            return kind()
        raise StoreUnavailable("窗口记录链接无效")
    except (OSError, ValueError) as exc:
        raise StoreUnavailable("窗口记录无法读取，未覆盖原文件") from exc
    if not isinstance(data, kind):
        raise StoreUnavailable("窗口记录格式异常，未覆盖原文件")
    return data


def _load():
    tabs = _read(STORE, list)
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
           or not row["id"].strip() for row in tabs):
        raise StoreUnavailable("窗口记录不完整，未覆盖原文件")
    if len({row["id"] for row in tabs}) != len(tabs):
        raise StoreUnavailable("窗口编号重复，未覆盖原文件")
    return tabs


def _save(tabs):
    write_private_json(STORE, tabs, indent=2)


def list_tabs():
    with _lock:
        return _load()


def get_tab(tid):
    with _lock:
        for t in _load():
            if t["id"] == tid:
                return t
        return None


def add_tab(tab):
    with _writing():
        tabs = _load()
        if any(t["id"] == tab["id"] for t in tabs):
            return tab
        tabs.append(tab)
        _save(tabs)
        return tab


def update_tab(tid, **fields):
    with _writing():
        tabs = _load()
        for t in tabs:
            if t["id"] == tid:
                t.update(fields)
        _save(tabs)


def remove_tab(tid):
    with _writing():
        _save([t for t in _load() if t["id"] != tid])


# --- Group (per-directory) display aliases ----------------------------------
# A display-only label for a project/cwd group. Does NOT touch the filesystem.
GROUPS = Path(os.environ.get("CC_WEB_GROUPS", str(Path.home() / ".cc-web-groups.json")))


def get_groups() -> dict:
    return _read(GROUPS, dict)


def set_group_label(cwd: str, label: str):
    with _writing():
        g = get_groups()
        if label:
            g[cwd] = label
        else:
            g.pop(cwd, None)
        write_private_json(GROUPS, g, indent=2)


# --- Manual (user-created) groups -------------------------------------------
# A list of named groups; terminals can be assigned to one via tab["group"].
# Persisted so empty groups still show.
MANUAL = Path(os.environ.get("CC_WEB_MANUAL", str(Path.home() / ".cc-web-manual-groups.json")))


def get_manual_groups() -> list:
    return _read(MANUAL, list)


def _save_manual(lst):
    write_private_json(MANUAL, lst, indent=2)


def add_manual_group(name):
    with _writing():
        g = get_manual_groups()
        if name and name not in g:
            g.append(name)
            _save_manual(g)


def rename_manual_group(old, new):
    with _writing():
        if not new:
            return
        g = get_manual_groups()
        out = []
        for x in g:
            x2 = new if x == old else x
            if x2 not in out:
                out.append(x2)
        tabs = _load()
        _save_manual(out)
        for t in tabs:
            if t.get("group") == old:
                t["group"] = new
        _save(tabs)


def remove_manual_group(name):
    with _writing():
        tabs = _load()
        _save_manual([x for x in get_manual_groups() if x != name])
        for t in tabs:
            if t.get("group") == name:
                t["group"] = ""
        _save(tabs)
