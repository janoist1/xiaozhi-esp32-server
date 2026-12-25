"""Public board routes, independent of the admin listener. A page only reads, except for two things: it says whether it can be seen, and it may tap a move
in the game of chess that it shows (core/kids/chess_board.py), the latter only where a chess service is configured.
Where the chooser of the LED bags is configured, the page gets their pictures from here, too: it never sees where they come from."""
import asyncio
import json
import logging
import re
import sys
import threading
from collections import Counter
from pathlib import Path

from aiohttp import WSMsgType, web

if sys.version_info >= (3, 11):
    from asyncio import timeout
else:
    from async_timeout import timeout

from core.households import normalize
from core.kids import chess, chess_board

from . import UINT32, bag_api, chess_view, faces, hub, poses
from .links import links
from .validation import ART, HALF_MOVES, POSITION, UCI, unique_object

STATIC = Path(__file__).parent / "static"
MOODS = faces.moods(ART)
MADE = MOODS | poses.pictures(ART, MOODS)  # every picture drawn from art/ at start
SCOPES = web.AppKey("board_scopes", object)
CHESS = web.AppKey("board_chess", dict)  # the configuration of the server, if it has a chess service, else empty
PER_BOARD = 3
GLOBAL_LIMIT = 32
LOOKUP_LIMIT = 16
DEADLINE = 5
HEARTBEAT = 15
slots = Counter()
pending_lookups = set()


def headers(request, frames=False):
    """frames: for the page itself, which shows the chess board in a frame. Also without a chess service: a page that is open when
    the service comes would block the frame until somebody reloads it."""
    host = request.host
    sockets, framed = "", "frame-src 'self'; " if frames else ""
    if re.fullmatch(r"(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\])(?::\d+)?", host):
        sockets = f" ws://{host} wss://{host}"
    return {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; manifest-src 'self'; "
            f"connect-src 'self'{sockets}; {framed}frame-ancestors 'none'; base-uri 'none'; "
            "object-src 'none'; form-action 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    }


def control(data, taps=False):
    """(name, value) of a message of the page, or None. taps: a game of chess can be on this board."""
    try:
        obj = json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return None
    if isinstance(obj, dict) and type(obj.get("v")) is int and obj["v"] == 1:
        for key in ("ack", "resume"):
            n = obj.get(key)
            if len(obj) == 2 and type(n) is int and 0 <= n <= UINT32:
                return key, n
        if obj.keys() == {"v", "seen"} and type(obj["seen"]) is int and obj["seen"] in (0, 1):
            return "seen", obj["seen"]
        if (taps and obj.keys() == {"v", "tap", "n", "pos"} and isinstance(obj["tap"], str) and UCI.fullmatch(obj["tap"])
                and type(obj["n"]) is int and 0 <= obj["n"] <= HALF_MOVES and isinstance(obj["pos"], str) and POSITION.fullmatch(obj["pos"])):
            return "tap", (obj["tap"], obj["n"], obj["pos"])
    return None


async def send(ws, viewer, board):
    while not viewer.closed.is_set():
        msg = await viewer.queue.get()
        session = board.session
        if isinstance(msg, int):
            # Read the bounded log directly. Live batches arriving during replay
            # still have just eight slots and a stuck socket can be cancelled.
            viewer.discard()
            frames = board.replay(msg)
            # Resume carries no session ID. At equal counters, a duplicate
            # lets the page detect a changed session after a server restart.
            if msg and msg == board.seq:
                frames = [board.log[-1][2]]
        else:
            frames = (msg,)
        for frame in frames:
            async with timeout(DEADLINE):
                if viewer.generation != board.generation:
                    viewer.close_code = 4001
                    viewer.discard()
                    board.disconnect(viewer)
                    return
                if session != board.session or viewer.closed.is_set():
                    break
                viewer.sent = frame
                await ws.send_str(frame)


async def receive(ws, viewer, board, chess_table=None):
    """chess_table: (place, find) for core/kids/chess_board.py, where there is a chess service."""
    messages = aiter(ws)
    pinged = False
    while True:
        try:
            # Bound even the automatic close aiohttp sends on protocol errors.
            async with timeout(DEADLINE if pinged else HEARTBEAT):
                msg = await anext(messages)
        except StopAsyncIteration:
            return
        except asyncio.TimeoutError:
            if pinged or ws.closed:
                raise
            await asyncio.wait_for(ws.ping(), DEADLINE)
            pinged = True
            continue
        pinged = False
        if msg.type == WSMsgType.PING:
            await asyncio.wait_for(ws.pong(msg.data), DEADLINE)
            continue
        if msg.type == WSMsgType.PONG:
            continue
        cmd = control(msg.data, taps=chess_table is not None) if msg.type == WSMsgType.TEXT else None
        if not cmd:
            return
        key, n = cmd
        if key == "ack":
            if n <= board.seq:
                viewer.ack = max(viewer.ack, n)
        elif key == "seen":
            if not viewer.in_sight(n):
                viewer.close_code = 4008
                return
        elif key == "tap":
            if not viewer.allow_tap():
                viewer.close_code = 4008
                return
            if board.revoked or viewer.generation != board.generation:
                viewer.close_code = 4001
                return
            place, find = chess_table
            chess_board.tapped(place, board, viewer, *n, find)
        else:
            if not viewer.allow_resume() or not board.allow_resume():
                viewer.close_code = 4008
                return
            if n and not board.seq:
                viewer.close_code = 4001
                return
            viewer.discard()
            viewer.queue.put_nowait(n)
            if chess_table:
                chess_board.look(*chess_table)


async def close(request, ws, code):
    try:
        await asyncio.wait_for(ws.close(code=code), DEADLINE)
    except (asyncio.TimeoutError, ConnectionError):
        if request.transport:
            request.transport.abort()


async def live(request, device, binding):
    async def subscribe():
        # Do not yield between validating the upgraded socket and subscribing.
        if await links.resolve(request.match_info["token"], request.app[SCOPES]) != (device, binding):
            return None
        board = hub.board(device, binding)
        return board, board.subscribe()

    def discard_late_result(task):
        if not task.cancelled() and task.exception() is None and task.result():
            board, viewer = task.result()
            board.disconnect(viewer)

    ws = web.WebSocketResponse(max_msg_size=128, autoping=False, autoclose=False,
                               compress=False, timeout=DEADLINE)
    ws.headers.update(headers(request))
    if not ws.can_prepare(request).ok:
        return web.Response(status=400, headers=headers(request))
    # Count pending upgrades and closing transports as well as active viewers.
    if slots[device] >= PER_BOARD or sum(slots.values()) >= GLOBAL_LIMIT:
        return web.Response(status=429, headers=headers(request))
    slots[device] += 1
    try:
        try:
            async with timeout(DEADLINE):
                await ws.prepare(request)
        except asyncio.TimeoutError:
            if request.transport:
                request.transport.abort()
            return web.Response(status=504)
        # A cancelled lookup can still be waiting for an atomic write to finish.
        # Release the socket slot independently of that cleanup.
        lookup = asyncio.create_task(subscribe())
        try:
            target = await asyncio.wait_for(asyncio.shield(lookup), DEADLINE)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            lookup.cancel()
            lookup.add_done_callback(discard_late_result)
            if request.transport:
                request.transport.abort()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return ws
        if target is None:
            await close(request, ws, 4001)
            return ws
        board, viewer = target
        table, place, scopes, config = None, (device, binding), request.app[SCOPES], request.app.get(CHESS)
        if config:
            table = place, lambda: chess_board.seat(place, scopes, config)
        tasks = [asyncio.create_task(task) for task in (
            send(ws, viewer, board), receive(ws, viewer, board, table), viewer.closed.wait()
        )]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if any(isinstance(t.exception(), asyncio.TimeoutError) for t in done if not t.cancelled()):
                if request.transport:
                    request.transport.abort()
        finally:
            board.disconnect(viewer)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await close(request, ws, viewer.close_code)
            if viewer.tapped:
                logging.getLogger(__name__).info("Chess: %d taps from a board page", viewer.tapped)
        return ws
    finally:
        slots[device] -= 1
        if not slots[device]:
            del slots[device]


def lookup_finished(task):
    pending_lookups.discard(task)
    if not task.cancelled():
        task.exception()  # Cleanup can fail after the request deadline.


def manifest(request):
    """For the board on a home screen, without browser bars. It names the secret address, so only that address has it."""
    page = f"/board/{request.match_info['token']}"
    return web.json_response({
        "name": "Mikrobi táblája", "short_name": "Mikrobi", "lang": "hu", "start_url": page, "scope": page, "display": "standalone",
        "background_color": "#edf3ef", "theme_color": "#edf3ef",
        "icons": [{"src": "/board/static/icon.png", "sizes": "512x512", "type": "image/png"}],
    }, content_type="application/manifest+json", headers=headers(request))


async def handle(request):
    key = request.match_info.get("key")
    if key is not None and not any(key in board.pictures for board in hub.boards.values()):
        return web.Response(status=404, headers=headers(request))
    if key is None and len(pending_lookups) >= LOOKUP_LIMIT:
        return web.Response(status=503, headers=headers(request))
    lookup = asyncio.create_task(links.resolve(request.match_info["token"], request.app[SCOPES]))
    if key is None:  # A page asks for six pictures at once. Only who knows their random keys comes this far, so they take no place from the pages.
        pending_lookups.add(lookup)
    lookup.add_done_callback(lookup_finished)
    try:
        target = await asyncio.wait_for(asyncio.shield(lookup), DEADLINE)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        # A cancelled writer can still hold the lock. Count it until cleanup finishes.
        lookup.cancel()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return web.Response(status=503, headers=headers(request))
    if target is None:
        return web.Response(status=404, headers=headers(request))
    if key is not None:
        return await picture(request, key, *target)
    if request.path.endswith("/live"):
        return await live(request, *target)
    if request.path.endswith("/manifest.webmanifest"):
        return manifest(request)
    return web.FileResponse(STATIC / "index.html", headers=headers(request, frames=True))


async def picture(request, key, device, binding):
    """A picture of a bag. Only the keys that the server has put on this very board lead anywhere."""
    def known():
        board = hub.boards.get(normalize(device))
        return board.pictures.get(key) if board and board.binding == binding and not board.revoked else None

    found = known()
    body = await bag_api.gif(found) if found else None
    if body is None or known() is None:  # The link may have been taken back while the picture was loading.
        return web.Response(status=404, headers=headers(request))
    return web.Response(body=body, headers={**headers(request), "Content-Type": "image/gif"})


async def asset(request):
    name = request.match_info["name"]
    if name not in ("board.css", "board.js", "icon.png"):
        return web.Response(status=404, headers=headers(request))
    return web.FileResponse(STATIC / name, headers=headers(request))


async def art(request):
    name = request.match_info["name"]
    path = ART.get(name)
    if path is None and name not in MADE:
        return web.Response(status=404, headers=headers(request))
    # The same public pictures for everyone. A changed picture reaches an open tablet within the hour.
    about = {**headers(request), "Content-Type": "image/svg+xml", "Cache-Control": "public, max-age=3600"}
    return web.FileResponse(path, headers=about) if path else web.Response(body=MADE[name].encode(), headers=about)


async def view(request):
    """A file of the chess board for the frame on the page. The policy keeps it without an origin also when somebody opens it alone."""
    name = request.match_info["name"] or "index.html"
    if name not in chess_view.NAMES:
        return web.Response(status=404, headers=headers(request))
    body = await chess_view.file(chess.url_of(request.app[CHESS]), name)
    if body is None:
        return web.Response(status=503, headers=headers(request))
    return web.Response(body=body, headers={
        **headers(request), "Content-Type": chess_view.NAMES[name], "Cache-Control": "no-store" if name == "index.html" else "public, max-age=600",
        "Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                   "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"})


async def watch_assignments(app):
    scopes = app[SCOPES]
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    changes = asyncio.Queue()

    def on_reload(resolve):
        links.fence(resolve, loop=None if threading.get_ident() == loop_thread else loop)
        loop.call_soon_threadsafe(changes.put_nowait, scopes.resolve_robot)

    scopes.on_allowlist_reload = on_reload

    async def watch():
        resolve = scopes.resolve_robot
        while resolve is not None:
            try:
                await links.reconcile(resolve)
            except (OSError, ValueError):
                logging.getLogger(__name__).warning("Could not reconcile board assignments")
            # Also check idle sockets when no other request reads the allowlist.
            try:
                resolve = await asyncio.wait_for(changes.get(), 1)
            except asyncio.TimeoutError:
                resolve = scopes.resolve_robot

    task = asyncio.create_task(watch())
    try:
        yield
    finally:
        scopes.on_allowlist_reload = None
        changes.put_nowait(None)
        await task


def register(app, scopes=None, config=None):
    app[SCOPES] = scopes
    app[CHESS] = config if chess.url_of(config) else {}
    if scopes is not None:
        app.cleanup_ctx.append(watch_assignments)
    app.router.add_get("/board/static/{name}", asset)
    app.router.add_get("/board/static/art/{name}.svg", art)
    if app[CHESS]:
        app.router.add_get("/board/chess/{name:.*}", view)
    if bag_api.api(config):
        app.router.add_get("/board/{token}/pic/{key}.gif", handle)
    app.router.add_get("/board/{token}", handle)
    app.router.add_get("/board/{token}/manifest.webmanifest", handle)
    app.router.add_get("/board/{token}/live", handle, allow_head=False)
