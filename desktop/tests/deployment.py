"""Exercise the shipped Bash installer only on a disposable GitHub-hosted Linux runner."""
import errno
import http.cookiejar
import http.server
import json
import os
from pathlib import Path
import pty
import secrets
import select
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/install-desktop-service.sh"
REV = os.environ["EASY_VIBE_BACKEND_REV"]
TOKEN = secrets.token_hex(32)


def run(port, env=None, decision="INSTALL", on_missing=None):
    marker = secrets.token_hex(16)
    master, slave = pty.openpty()
    proc = subprocess.Popen(["bash", str(SCRIPT), "127.0.0.1", str(port), marker, REV],
                            stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    data = b""
    wrote = decided = False
    try:
        deadline = time.monotonic() + 700
        while time.monotonic() < deadline:
            if select.select([master], [], [], 1)[0]:
                try:
                    block = os.read(master, 8192)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not block:
                    break
                data += block
                if not decided and ("EV_MISSING_" + marker).encode() in data:
                    if on_missing:
                        on_missing()
                    os.write(master, (decision + "\n").encode())
                    decided = True
                if not wrote and ("EV_TOKEN_" + marker).encode() in data:
                    os.write(master, (TOKEN + "\n").encode())
                    wrote = True
            elif proc.poll() is not None:
                break
        else:
            raise TimeoutError("installer did not finish")
        code = proc.wait(timeout=15)
        assert TOKEN.encode() not in data, "service token appeared in terminal output"
        return code, wrote, data.decode(errors="replace")
    finally:
        os.close(master)
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def main():
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("EASY_VIBE_TEST_RUNNER") == "github-hosted"
    assert not (Path.home()/".local/share/easy-vibe-desktop-service").exists()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler) as other:
        threading.Thread(target=other.serve_forever, daemon=True).start()
        result, wrote, log = run(other.server_port)
        assert result and not wrote and "其他服务" in log, log
        other.shutdown()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code, wrote, log = run(port, decision="")
    assert not code and not wrote and "检测结束" in log and "sudo" not in log, log
    assert not (Path.home()/".local/share/easy-vibe-desktop-service").exists()

    class Existing(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"types":{"shell":true},"defaultDir":"/tmp"}')

    with http.server.ThreadingHTTPServer(("127.0.0.1", port), Existing, bind_and_activate=False) as server:
        def appeared():
            server.server_bind()
            server.server_activate()
            threading.Thread(target=server.serve_forever, daemon=True).start()
        code, wrote, log = run(port, on_missing=appeared)
        assert not code and not wrote and "EV_EXISTS_" in log and "sudo" not in log, log
        server.shutdown()
    with tempfile.TemporaryDirectory() as tmp:
        sudo = Path(tmp) / "sudo"
        sudo.write_text("#!/bin/sh\nexit 1\n")
        sudo.chmod(0o755)
        result, wrote, log = run(port, {**os.environ, "PATH": tmp + ":" + os.environ["PATH"]})
        assert result and not wrote and "sudo 未授权" in log, log
    result, wrote, log = run(port)
    assert not result and wrote and "EV_INSTALLED_" in log, log
    envfile = Path.home()/".config/easy-vibe-desktop/env"
    assert envfile.stat().st_mode & 0o777 == 0o600
    root = "http://127.0.0.1:" + str(port)
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request(root+"/api/login", data=json.dumps({"token":TOKEN}).encode(), headers={"Content-Type":"application/json"})
    assert json.load(client.open(request, timeout=10))["ok"]
    assert json.load(client.open(root+"/api/config", timeout=10))["types"]["shell"]
    again, wrote, log = run(port)
    assert not again and not wrote and "EV_EXISTS_" in log and "sudo" not in log, log
    with socket.socket() as other:
        other.bind(("127.0.0.1",0))
        different_port=other.getsockname()[1]
    code, wrote, log = run(different_port)
    assert not code and not wrote and "EV_ELSEWHERE_" in log, log
    subprocess.run(["systemctl","--user","stop","easy-vibe-desktop.service"],check=True,
                   env={**os.environ,"XDG_RUNTIME_DIR":f"/run/user/{os.getuid()}","DBUS_SESSION_BUS_ADDRESS":f"unix:path=/run/user/{os.getuid()}/bus"})
    code, wrote, log = run(port)
    assert not code and not wrote and "EV_ELSEWHERE_" in log and "EV_MISSING_" not in log and "sudo" not in log, log
    print("Verified collision handling, sudo denial, ordinary-user systemd installation, token login and existing-service reuse.")


if __name__ == "__main__":
    main()
