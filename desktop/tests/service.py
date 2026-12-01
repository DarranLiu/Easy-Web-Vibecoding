"""A loopback-only Easy Web Vibecoding protocol fixture for the native Windows test."""
import asyncio
import secrets
from aiohttp import web

COOKIE = secrets.token_hex(24)
ROOT = "/projects/vision"
SOURCE = ROOT + "/日志 #1.txt"
SESSIONS = [{"id": "shell-a", "type": "shell", "title": "训练终端", "cwd": ROOT, "alive": True}]

@web.middleware
async def authorize(request, handler):
    if request.path != "/api/login" and request.cookies.get("cc_web_token") != COOKIE:
        return web.json_response({"detail": "bad token"}, status=401)
    return await handler(request)

routes = web.RouteTableDef()

@routes.post("/api/login")
async def login(request):
    if (await request.json()).get("token") != "fixture-token":
        return web.json_response({"detail": "bad token"}, status=401)
    res = web.json_response({"ok": True, "auth": True})
    res.set_cookie("cc_web_token", COOKIE, httponly=True, samesite="Strict")
    return res

@routes.get("/api/config")
async def config(request):
    return web.json_response({"defaultDir": ROOT, "roots": [ROOT], "types": {"shell": True, "codex": True}})

@routes.get("/api/sessions")
async def sessions(request):
    return web.json_response({"sessions": SESSIONS})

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
        {"name": "日志 #1.txt", "type": "file", "path": SOURCE, "size": 128}
    ]})

@routes.get("/api/fs/text")
async def preview(request):
    if request.query.get("path") != SOURCE:
        raise web.HTTPNotFound()
    return web.json_response({"text": "epoch 17 · 完成", "encoding": "utf-8", "truncated": False, "size": 128})

@routes.get("/api/system")
async def system(request):
    import time
    return web.json_response({"host":"vision-node","os":"Linux","cores":32,"time":time.time(),"cpu":12.5,
        "memory_total":137438953472,"memory_available":89764816486,"rx":12000000,"tx":6500000,
        "disk_total":1099511627776,"disk_used":329853488332})

@routes.get("/api/gpu")
async def gpu(request):
    return web.json_response({"hosts": [
        {"addr":"local","name":"训练节点","ok":True,"gpus":[
            {"index":0,"name":"RTX A6000","state":"busy","util":87,"mem_used":32768,"mem_total":49152,"mem_pct":66.7,"temp":63,"power":218,
             "procs":[{"user":"research","cmd":"python train.py","mem":32768}]},
            {"index":1,"name":"RTX A6000","state":"idle","util":0,"mem_used":512,"mem_total":49152,"mem_pct":1,"temp":32,"power":28,"procs":[]}]},
        {"addr":"offline","name":"备用节点","ok":False,"error":"采样超时"}]})

@routes.get("/ws/term/{sid}")
async def terminal(request):
    if request.match_info["sid"] not in {s["id"] for s in SESSIONS}:
        raise web.HTTPNotFound()
    socket = web.WebSocketResponse()
    await socket.prepare(request)
    greeting = ("\x1b[38;5;114mEasy Vibe Desktop\x1b[0m\r\n"
                "Connected to training workspace\r\n"
                "研究任务已就绪\r\n\r\nresearch@node:~/vision$ ").encode()
    split = greeting.index("研".encode()) + 1
    await socket.send_bytes(greeting[:split])
    await socket.send_bytes(greeting[split:])
    async for packet in socket:
        if packet.type == web.WSMsgType.TEXT:
            msg = packet.json()
            if msg["type"] == "input":
                await socket.send_bytes(msg["data"].encode())
            elif msg["type"] == "resize" and msg["cols"] >= 8 and msg["rows"] >= 2:
                request.app["sizes"].append((msg["cols"],msg["rows"]))
    return socket

@routes.get("/native-test/sizes")
async def sizes(request):
    return web.json_response(request.app["sizes"])

async def main():
    app = web.Application(middlewares=[authorize])
    app["sizes"] = []
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner,"127.0.0.1",0)
    await site.start()
    print(runner.addresses[0][1], flush=True)
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
