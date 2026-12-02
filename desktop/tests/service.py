"""A loopback-only Easy Web Vibecoding protocol fixture for the native Windows test."""
import asyncio
import secrets
import sys
from pathlib import Path
import socket
from ipaddress import ip_address
from aiohttp import ClientSession, DummyCookieJar, WSMsgType, web
from yarl import URL

COOKIE = secrets.token_hex(24)
TOKEN = secrets.token_urlsafe(24)
OTHER_KEY = secrets.token_urlsafe(24)
OTHER_COOKIE = secrets.token_hex(24)
GUEST_COOKIE = secrets.token_hex(24)
ROOT = "/projects/vision"
SOURCE = ROOT + "/日志 #1.txt"
SESSIONS = [{"id": "shell-a", "type": "shell", "title": "训练终端", "cwd": ROOT, "alive": True}]

SECOND = "queue-peer" in sys.argv[2:]
if SECOND:
    SESSIONS[0]["title"] = "第二节点终端"
    SESSIONS[0]["activity"] = {"phase":"needs_attention"}
    SESSIONS.append({"id":"resume-c","title":"恢复实验","type":"codex","cwd":ROOT,"alive":False,
                     "continuity":{"state":"available","eligible":True,"expected":"fixture-signature"}})

else:
    SESSIONS.extend({"id":f"render-{i}","type":"shell","title":name,"cwd":ROOT,"alive":True}
                    for i,name in enumerate(["实验日志","训练输出","实验日志","验证结果"],1))

def crowded_workspace():
    return (Path(sys.argv[1]) / "crowded-workspace").is_file()

def active_sessions():
    if SECOND or not crowded_workspace():
        return SESSIONS
    return [*SESSIONS, *({"id": f"desk-{n}", "title": f"推理实验记录 · 第 {n:02} 组",
                          "type":"shell","cwd":ROOT,"alive":True} for n in range(1, 15))]

@web.middleware
async def authorize(request, handler):
    if request.path != "/api/login" and request.cookies.get("cc_web_token") not in {COOKIE, OTHER_COOKIE, GUEST_COOKIE}:
        return web.json_response({"detail": "bad or missing token"}, status=401)
    return await handler(request)

routes = web.RouteTableDef()

@routes.post("/api/login")
async def login(request):
    supplied = (await request.json()).get("token")
    provisioned = Path(sys.argv[1]) / "new-service-token" if len(sys.argv)>1 else None
    additional = provisioned.read_text() if provisioned and provisioned.exists() else None
    if supplied not in (TOKEN, OTHER_KEY, "") and (not additional or supplied != additional):
        return web.json_response({"detail": "bad token"}, status=401)
    res = web.json_response({"ok": True, "auth": bool(supplied)})
    cookie = GUEST_COOKIE if not supplied else OTHER_COOKIE if supplied == OTHER_KEY else COOKIE
    res.set_cookie("cc_web_token", cookie, httponly=True, samesite="Strict")
    return res

@routes.get("/api/config")
async def config(request):
    return web.json_response({"defaultDir": ROOT, "roots": [ROOT], "types": {"shell": True, "codex": True}})

@routes.get("/api/layout-binding/desktop")
async def binding(request):
    cookie = request.cookies.get("cc_web_token")
    if cookie == GUEST_COOKIE:
        raise AssertionError("unauthenticated clients must not request layout bindings")
    if cookie == OTHER_COOKIE or SECOND:
        return web.json_response({"enabled": True, "revision": 0, "device": None})
    return web.json_response({"enabled": True, "revision": 1, "device": "desktop_user_research"})


@routes.get("/api/layouts/{device}")
async def saved_screen(request):
    if request.cookies.get("cc_web_token") != COOKIE or request.match_info["device"] != "desktop_user_research":
        raise web.HTTPForbidden()
    first = {"id":"screen1", "name":"训练工作台", "panes":["shell-a","codex-b",None,"removed"],
             "active":"shell-a", "direction":"row", "ratios":{"cols":[2,1],"rows":[1,2]}, "maximized":None}
    second = {"id":"screen2", "name":"实验记录", "panes":["stopped",None],
              "active":"stopped", "direction":"col", "ratios":{}, "maximized":0}
    dense = {"id":"screen3","name":"四窗实验","panes":[f"render-{n}" for n in range(1,5)],
             "active":"render-1","direction":"row","ratios":{},"maximized":None}
    triple = {**dense, "id":"screen4", "name":"三窗监控", "panes":dense["panes"][:3]}
    return web.json_response({**first,"screenSchema":1,"screens":[second,first,dense,triple],"activeScreen":"screen1","revision":5})


@routes.get("/api/workspaces")
async def workspace_tree(request):
    return web.json_response({"workspaces":[{"id":"vision","name":"视觉实验","members":["shell-a","codex-b"]}]})


@routes.get("/api/sessions")
async def sessions(request):
    archived = {"id":"stopped","title":"已归档实验","alive":False,"cwd":ROOT,"type":"codex"}
    return web.json_response({"sessions": SESSIONS if SECOND else [*active_sessions(),archived]})

@routes.post("/api/sessions/{sid}/restore")
async def restore(request):
    item = next((s for s in SESSIONS if s["id"] == request.match_info["sid"]), None)
    if not item or not item.get("continuity", {}).get("eligible") or (await request.json()) != {"expected":"fixture-signature"}:
        raise web.HTTPConflict()
    item["continuity"] = {"state":"queued","eligible":False,"message":"等待恢复"}
    return web.json_response(item["continuity"], status=202)


@routes.post("/api/sessions")
async def create(request):
    body = await request.json()
    if body != {"type": "codex", "cwd": ROOT, "mode": "new"}:
        raise web.HTTPBadRequest()
    item = {"id": "codex-b", "type": "codex", "title": "Codex", "cwd": ROOT, "alive": True}
    SESSIONS.append(item)
    return web.json_response(item)

@routes.get("/api/fs")
async def files(request):
    if request.query.get("path") != ROOT:
        return web.json_response({"path": "", "parent": None, "entries": [{"path":ROOT,"name":ROOT,"type":"dir"}]})
    return web.json_response({"path": ROOT, "parent": None, "entries": [
        {"name": "checkpoints", "type": "dir", "path": ROOT + "/checkpoints"},
        {"name": "日志 #1.txt", "type": "file", "path": SOURCE, "size": 128},
        *({"name":f"run-{n}.log", "type":"file", "path":ROOT+f"/run-{n}.log", "size":512*n}
          for n in range(1,5))
    ]})

@routes.get("/api/fs/text")
async def preview(request):
    if request.query.get("path") != SOURCE:
        raise web.HTTPNotFound()
    return web.json_response({"text": "epoch 17 · 完成", "encoding": "utf-8", "truncated": False, "size": 128})

@routes.get("/api/disk")
async def disk(request):
    request.app["monitor_counts"]["disk"] += 1
    if (Path(sys.argv[1]) / "no-disk-api").exists():
        raise web.HTTPNotFound()
    gib = 1024 ** 3
    def mount(target, size, used, avail):
        return {"target":target, "source":"fixture", "fstype":"ext4",
                "size":size*gib, "used":used*gib, "avail":avail*gib}
    return web.json_response({"hosts":[
        {"name":"研究节点", "addr":"local", "ok":True, "mounts":[
            mount("/",256,64,180),mount("/project",128,32,92),mount("/projects",2048,1024,960)]},
        {"name":"备用节点", "addr":"fixture-peer", "ok":False, "error":"采样超时"}]})

@routes.get("/api/system")
async def system(request):
    request.app["monitor_counts"]["system"] += 1
    import time
    if crowded_workspace():
        raise web.HTTPNotFound()
    return web.json_response({"host":"vision-node","os":"Linux","cores":32,"time":time.time(),"cpu":12.5,
        "memory_total":137438953472,"memory_available":89764816486,"rx":12000000,"tx":6500000,
        "disk_total":1099511627776,"disk_used":329853488332,"disk_available":659706976665})

@routes.get("/api/gpu")
async def gpu(request):
    request.app["monitor_counts"]["gpu"] += 1
    return web.json_response({"hosts": [
        {"addr":"local","name":"训练节点","ok":True,"gpus":[
            {"index":0,"name":"RTX A6000","state":"busy","util":41 if (Path(sys.argv[1])/"gpu-recovered").exists() else 87,"mem_used":32768,"mem_total":49152,"mem_pct":66.7,"temp":63,"power":218,
             "procs":[{"user":"research","cmd":"python train.py","mem":32768}]},
            {"index":1,"name":"RTX A6000","state":"idle","util":0,"mem_used":512,"mem_total":49152,"mem_pct":1,"temp":32,"power":28,"procs":[]}]},
        {"addr":"offline","name":"备用节点","ok":False,"error":"采样超时"}]})

@routes.get("/ws/term/{sid}")
async def terminal(request):
    if request.match_info["sid"] not in {s["id"] for s in active_sessions()}:
        raise web.HTTPNotFound()
    socket = web.WebSocketResponse()
    await socket.prepare(request)
    greeting = ("\x1b[38;5;114mEasy Vibe Desktop\x1b[0m\r\n"
                "Connected to training workspace\r\n"
                "研究任务已就绪\r\n\r\nresearch@node:~/vision$ ").encode()
    sid = request.match_info["sid"]
    if sid.startswith("render-"):
        title = next(item["title"] for item in SESSIONS if item["id"] == sid)
        summary = {"render-1":"数据读取完成 · 1024 个样本","render-2":"epoch 08/20 · loss 0.128",
                   "render-3":"评估完成 · accuracy 92.4%","render-4":"已保存验证结果"}[sid]
        greeting = (f"\x1b[38;5;114m{title}\x1b[0m\r\n研究任务已就绪\r\n\r\n{summary}\r\n$ ").encode()
    if SECOND:
        greeting = greeting.replace(b"training workspace",b"queue peer workspace")
    split = greeting.index("研".encode()) + 1
    await socket.send_bytes(greeting[:split])
    await socket.send_bytes(greeting[split:])
    if sid in request.app["history"]:
        await socket.send_bytes(request.app["history"][sid])
    async for packet in socket:
        if packet.type == web.WSMsgType.TEXT:
            msg = packet.json()
            if msg["type"] == "input":
                if msg["data"] == "DESKTOP_FIXTURE_CLOSE_SOCKET":
                    await socket.close()
                    return socket
                if msg["data"] == "DESKTOP_FIXTURE_REDRAW":
                    # One TUI status row rewritten repeatedly, plus two legitimate identical log lines.
                    frame = b"\x1b[2J\x1b[H" + ("\x1b[2;1H\x1b[2K旧状态" * 6).encode()
                    await socket.send_bytes(frame + "\x1b[2;1H\x1b[2K最终状态\x1b[3;1H重复日志\x1b[4;1H重复日志".encode())
                    continue
                chunk = msg["data"].encode()
                request.app["history"][sid] = (request.app["history"].get(sid, b"") + chunk)[-8192:]
                await socket.send_bytes(chunk)
            elif msg["type"] == "resize" and msg["cols"] >= 8 and msg["rows"] >= 2:
                request.app["sizes"].append((msg["cols"],msg["rows"]))
    return socket

@routes.get("/native-test/monitor-counts")
async def monitor_counts(request):
    return web.json_response(request.app["monitor_counts"])

@routes.get("/native-test/session-reads")
async def session_reads(request):
    return web.json_response(request.app["session_counts"]["reads"])

@routes.get("/native-test/sizes")
async def sizes(request):
    return web.json_response(request.app["sizes"])

async def reverse_proxy(request):
    """Strip a deployment prefix and forward HTTP and WebSocket traffic."""
    if request.method == "GET" and request.path.endswith("/api/sessions"):
        request.app["session_counts"]["reads"] += 1
        profile = Path(sys.argv[1])
        if (profile / "sessions-drop").exists():
            request.transport.abort()
            return web.Response(status=503)
        if (profile / "sessions-forbidden").exists():
            return web.Response(status=403)
        if (profile / "sessions-hold").exists():
            (profile / "sessions-holding").touch()
            while (profile / "sessions-hold").exists():
                await asyncio.sleep(0.05)
    if request.path.endswith("/api/gpu"):
        if (Path(sys.argv[1]) / "gpu-network-drop").exists():
            request.transport.abort()
            return web.Response(status=503)
        if (Path(sys.argv[1]) / "gpu-forbidden").exists():
            return web.json_response({"detail":"fixture permission denied"},status=403)
    if request.raw_path.startswith("/protected/"):
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="test gateway"'})
    bootstrap = request.raw_path.startswith("/setup/easy/")
    if bootstrap and not (Path(sys.argv[1]) / "new-service-token").is_file():
        return web.Response(status=503)
    prefix = "/setup/easy" if bootstrap else "/forward/easy"
    upstream = URL(request.app["origin"] + request.raw_path.removeprefix(prefix), encoded=True)
    headers = {k: request.headers[k] for k in ("Cookie", "Content-Type") if k in request.headers}
    client = request.app["client"]
    if request.headers.get("Upgrade", "").lower() == "websocket":
        async with client.ws_connect(upstream, headers=headers) as remote:
            local = web.WebSocketResponse()
            await local.prepare(request)
            async def forward(src, dst):
                async for packet in src:
                    if packet.type == WSMsgType.BINARY:
                        await dst.send_bytes(packet.data)
                    elif packet.type == WSMsgType.TEXT:
                        await dst.send_str(packet.data)
                await dst.close()
            left = asyncio.create_task(forward(local, remote))
            right = asyncio.create_task(forward(remote, local))
            _, pending = await asyncio.wait({left, right}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(left, right, return_exceptions=True)
            return local
    async with client.request(request.method, upstream, headers=headers, data=await request.read(), allow_redirects=False) as reply:
        outgoing = {k: reply.headers[k] for k in ("Content-Type", "Set-Cookie") if k in reply.headers}
        return web.Response(status=reply.status, headers=outgoing, body=await reply.read())


async def main():
    app = web.Application(middlewares=[authorize])
    app["sizes"] = []
    app["session_counts"] = {"reads":0}
    app["monitor_counts"] = {"gpu":0, "system":0, "disk":0}
    app["history"] = {}
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner,"127.0.0.1",0)
    await site.start()
    port = runner.addresses[0][1]
    candidates = {item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    lan = next((ip for ip in sorted(candidates) if ip_address(ip).is_private and not ip_address(ip).is_loopback), None)
    if lan is None:
        raise RuntimeError("A private IPv4 interface is required to verify LAN login")
    proxy = web.Application()
    proxy["session_counts"] = app["session_counts"]
    proxy["origin"] = f"http://127.0.0.1:{port}"
    async with ClientSession(cookie_jar=DummyCookieJar()) as client:
        proxy["client"] = client
        proxy.router.add_route("*", "/forward/easy/{tail:.*}", reverse_proxy)
        proxy.router.add_route("*", "/setup/easy/{tail:.*}", reverse_proxy)
        proxy.router.add_route("*", "/protected/easy/{tail:.*}", reverse_proxy)
        gateway = web.AppRunner(proxy)
        await gateway.setup()
        await web.TCPSite(gateway, lan, 0).start()
        import json
        print(json.dumps({"port":port,"address":f"{lan}:{gateway.addresses[0][1]}/forward/easy","token":TOKEN,"otherKey":OTHER_KEY}), flush=True)
        await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
