"""Public read-only board routes, independent of the admin listener."""
import asyncio
import json
import re
from pathlib import Path

from aiohttp import WSMsgType, web

from . import UINT32, hub
from .links import links
from .validation import unique_object

STATIC = Path(__file__).parent / "static"


def headers(request):
    host = request.host
    sockets = ""
    if re.fullmatch(r"(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?", host):
        sockets = f" ws://{host} wss://{host}"
    return {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
            f"connect-src 'self'{sockets}; frame-ancestors 'none'; base-uri 'none'; "
            "object-src 'none'; form-action 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    }


def control(data):
    try:
        obj = json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return None
    if isinstance(obj, dict) and type(obj.get("v")) is int and obj["v"] == 1:
        for key in ("ack", "resume"):
            n = obj.get(key)
            if len(obj) == 2 and type(n) is int and 0 <= n <= UINT32:
                return key, n
    return None


async def send(ws, viewer, board):
    while not viewer.closed.is_set():
        msg = await viewer.queue.get()
        if isinstance(msg, int):
            # Read the bounded log directly. Live batches arriving during replay
            # still have just eight slots and a stuck socket can be cancelled.
            session = board.session
            viewer.discard()
            frames = board.replay(msg)
            # Resume carries no session ID. At equal counters, a duplicate
            # lets the page detect a changed session after a server restart.
            if msg and msg == board.seq:
                frames = [board.log[-1][2]]
            for frame in frames:
                if session != board.session or viewer.closed.is_set():
                    break
                await ws.send_str(frame)
        else:
            await ws.send_str(msg)


async def receive(ws, viewer, board):
    async for msg in ws:
        cmd = control(msg.data) if msg.type == WSMsgType.TEXT else None
        if not cmd:
            return
        key, n = cmd
        if key == "ack":
            if n <= board.seq:
                viewer.ack = max(viewer.ack, n)
        else:
            if n and not board.seq:
                await ws.close(code=4001)
                return
            viewer.discard()
            viewer.queue.put_nowait(n)


async def live(request, device):
    ws = web.WebSocketResponse(max_msg_size=128, heartbeat=15, compress=False)
    ws.headers.update(headers(request))
    if not ws.can_prepare(request).ok:
        return web.Response(status=400, headers=headers(request))
    await ws.prepare(request)
    # Rotation may have happened while the upgrade was in flight.
    if links.resolve(request.match_info["token"]) != device:
        await ws.close()
        return ws
    board = hub.board(device)
    viewer = board.subscribe()
    tasks = [asyncio.create_task(task) for task in (
        send(ws, viewer, board), receive(ws, viewer, board), viewer.closed.wait()
    )]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        board.disconnect(viewer)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws.close(code=viewer.close_code)
    return ws


async def handle(request):
    device = links.resolve(request.match_info["token"])
    if device is None:
        return web.Response(status=404, headers=headers(request))
    if request.path.endswith("/live"):
        return await live(request, device)
    return web.FileResponse(STATIC / "index.html", headers=headers(request))


async def asset(request):
    name = request.match_info["name"]
    if name not in ("board.css", "board.js"):
        return web.Response(status=404, headers=headers(request))
    return web.FileResponse(STATIC / name, headers=headers(request))


def register(app):
    app.router.add_get("/board/static/{name}", asset)
    app.router.add_get("/board/{token}", handle)
    app.router.add_get("/board/{token}/live", handle, allow_head=False)
