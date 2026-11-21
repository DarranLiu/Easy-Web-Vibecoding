"""Configuration for Web CC Terminal.

All values can be overridden via environment variables so nothing is hard-coded
to one machine. Defaults stay inside the current user's home directory.
"""
import os
import secrets
import shutil
from pathlib import Path

# --- Auth -------------------------------------------------------------------
# Simple shared-token authentication. Set CC_WEB_TOKEN to pin it,
# otherwise a random token is generated and printed at startup.
# Set CC_WEB_AUTH=0 to disable auth entirely (ONLY safe on localhost).
TOKEN = os.environ.get("CC_WEB_TOKEN") or "dev-" + secrets.token_hex(8)
AUTH_ENABLED = os.environ.get("CC_WEB_AUTH", "1") != "0"

# --- Network ----------------------------------------------------------------
# Bind to localhost only; put an HTTPS reverse proxy or secure tunnel in front.
HOST = os.environ.get("CC_WEB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CC_WEB_PORT", "8000"))

# --- Directory browsing whitelist ------------------------------------------
_DEFAULT_ROOTS = [str(Path.home())]
ROOTS = [
    str(Path(p).resolve())
    for p in os.environ.get("CC_WEB_ROOTS", ",".join(_DEFAULT_ROOTS)).split(",")
    if p.strip()
]

# --- Claude binary ----------------------------------------------------------
# Resolved from the server's PATH at import time; override with CC_WEB_CLAUDE.
CLAUDE_BIN = os.environ.get("CC_WEB_CLAUDE") or shutil.which("claude") or "claude"

# --- Default directory the file picker opens at -----------------------------
DEFAULT_DIR = os.environ.get("CC_WEB_DEFAULT_DIR", str(Path.home()))
REFERENCE_UPLOAD_DIR = Path(os.environ.get("CC_WEB_UPLOAD_DIR") or
                            str(Path(DEFAULT_DIR) / ".cc-web-uploads")).expanduser().absolute()

# --- Agent binaries + terminal-type availability ----------------------------
CODEX_BIN = os.environ.get("CC_WEB_CODEX") or shutil.which("codex") or "codex"
CODEX_SCROLLBACK = os.environ.get("CC_WEB_CODEX_SCROLLBACK", "1") != "0"
# A web terminal must not attach to an unrelated, older shared Codex daemon.
CODEX_NO_DAEMON = True
TERMINAL_LAUNCHER_DIR = Path(os.environ.get(
    "CC_WEB_TERMINAL_LAUNCHER_DIR", str(Path.home() / ".cache" / "cc-web-terminal" / "bin")
)).expanduser()
AGENT_RUNTIME_DIR = Path(os.environ.get(
    "CC_WEB_AGENT_RUNTIME_DIR", str(Path.home() / ".cache" / "cc-web-terminal" / "sessions")
)).expanduser()
AGENT_UPDATE_DIR = Path(os.environ.get(
    "CC_WEB_AGENT_UPDATE_DIR", str(Path.home() / ".cache" / "cc-web-terminal" / "updates")
)).expanduser()
# Follow the actual executable selected for each launch, not a stale shell cache.
CODEX_MODEL_CATALOG = os.environ.get("CC_WEB_CODEX_MODEL_CATALOG", "auto").strip()
_DEFAULT_CODEX_STATUS_LINE = [
    "model-with-reasoning",
    "run-state",
    "context-remaining",
]
_CODEX_STATUS_LINE_OVERRIDE = os.environ.get("CC_WEB_CODEX_STATUS_LINE")
CODEX_STATUS_LINE = (
    [item.strip() for item in _CODEX_STATUS_LINE_OVERRIDE.split(",") if item.strip()]
    if _CODEX_STATUS_LINE_OVERRIDE is not None
    else _DEFAULT_CODEX_STATUS_LINE
)
_OPENCODE_USER_BIN = Path.home() / ".opencode" / "bin" / "opencode"
OPENCODE_BIN = (
    os.environ.get("CC_WEB_OPENCODE")
    or shutil.which("opencode")
    or (str(_OPENCODE_USER_BIN) if _OPENCODE_USER_BIN.is_file() else "opencode")
)


_ANTIGRAVITY_USER_BIN = Path.home() / ".local" / "bin" / "agy"
ANTIGRAVITY_BIN = (
    os.environ.get("CC_WEB_ANTIGRAVITY")
    or shutil.which("agy")
    or (str(_ANTIGRAVITY_USER_BIN) if _ANTIGRAVITY_USER_BIN.is_file() else "agy")
)


def _bin_ok(b: str) -> bool:
    if not b:
        return False
    if os.path.sep in b:
        return os.path.isfile(b) and os.access(b, os.X_OK)
    return bool(shutil.which(b))


CLAUDE_OK = _bin_ok(CLAUDE_BIN)
CODEX_OK = _bin_ok(CODEX_BIN)
OPENCODE_OK = _bin_ok(OPENCODE_BIN)
ANTIGRAVITY_OK = _bin_ok(ANTIGRAVITY_BIN)
