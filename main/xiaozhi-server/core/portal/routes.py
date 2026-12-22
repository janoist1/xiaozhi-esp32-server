"""Public family portal. Robot and admin credentials have no role here."""
import asyncio
import json
import time
from collections import deque
from pathlib import Path

from aiohttp import web

from core.board import unique_object
from core.board.links import links, public_base, qr_svg
from core.board.routes import headers
from core.log_privacy import private_logs
from . import SESSION_TTL, content, origin

STATIC = Path(__file__).parent / "static"
COOKIE = "__Host-mikrobi_portal"
BODY_LIMIT = 16 * 1024
WORKERS = 8
LOGIN_LIMIT = 10
SELECTORS = {"scope", "device", "device_id", "device-id", "household", "profile", "session_id"}


def error(status):
    message = {
        400: "Ellenőrizd a megadott adatokat.",
        401: "A belépés lejárt. Kérj új belépési linket!",
        403: "A kérés nem engedélyezett.",
        404: "Nem található.",
        405: "Ez a művelet nem érhető el.",
        413: "Túl hosszú az üzenet.",
        415: "Hibás formátum.",
        429: "Próbáld újra egy perc múlva!",
    }.get(status, "Most nem sikerült. Próbáld újra később!")
    return web.json_response({"error": message}, status=status)


async def read_body(request, base):
    if (request.headers.getall("Origin", []) != [base]
            or request.headers.getall("X-Mikrobi-Portal", []) != ["1"]):
        raise web.HTTPForbidden()
    if (request.content_type != "application/json" or len(request.headers.getall("Content-Type")) != 1
            or "Content-Encoding" in request.headers):
        raise web.HTTPUnsupportedMediaType()
    if (request.content_length or 0) > BODY_LIMIT:
        raise web.HTTPRequestEntityTooLarge(max_size=BODY_LIMIT, actual_size=request.content_length)
    raw = bytearray()
    while chunk := await request.content.readany():
        if len(raw) + len(chunk) > BODY_LIMIT:
            raise web.HTTPRequestEntityTooLarge(max_size=BODY_LIMIT, actual_size=len(raw) + len(chunk))
        raw.extend(chunk)
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(body, dict) or SELECTORS.intersection(body):
        raise ValueError()
    return body


async def board(scope, scopes, base, action):
    if not base:
        return web.json_response({"url": None}) if action == "board" else error(404)
    token = await links.token(scope.device_id, action == "board/rotate", scopes=scopes, scope=scope)
    if not token:
        return error(503) if action == "board/qr" else web.json_response({"url": None, "rotate": True})
    url = f"{base}/board/{token}"
    if action == "board/qr":
        svg = await asyncio.to_thread(qr_svg, url)
        return web.Response(text=svg, content_type="image/svg+xml") if svg else error(404)
    return web.json_response({"url": url})


def register(app, config, scopes):
    base = origin(config)
    if not base or not scopes or not scopes.portal:
        return False
    _mount(app, scopes, base, public_base(config))
    return True


def _mount(app, scopes, base, board_base):
    # Only the standalone demo passes a loopback origin. Config goes through origin().
    demo = base.startswith("http://127.0.0.1:")
    cookie = "mikrobi_portal_demo" if demo else COOKIE
    sessions = scopes.portal
    attempts = deque()
    pending = set()

    async def watch(app):
        async def reconcile():
            while True:
                try:
                    await asyncio.to_thread(sessions.reconcile)
                except (ValueError, TypeError, OSError, RecursionError):
                    pass  # The request path also fails closed on every read.
                await asyncio.sleep(1)

        task = asyncio.create_task(reconcile())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, *pending, return_exceptions=True)

    app.cleanup_ctx.append(watch)

    async def page(request):
        name = request.match_info.get("name", "index.html")
        if name not in ("index.html", "portal.css", "portal.js"):
            return error(404)
        return web.FileResponse(STATIC / name)

    for path in ("/portal", "/portal/", "/portal/login", "/portal/static/{name}"):
        app.router.add_get(path, page)

    def serve(scope, action, params):
        service = scopes.services_for(scope)
        if service.scope != scope:
            raise ValueError()
        result = content.ACTIONS[action](service, scope, params)
        return web.json_response(result if result is not None else {"ok": True})

    async def dispatch(request, action, params):
        _, name = action
        if name == "login":
            session = await asyncio.to_thread(sessions.login, params.get("token"))
            if not session:
                return error(401)
            response = web.json_response({"ok": True})
            response.set_cookie(cookie, session, max_age=SESSION_TTL, path="/", httponly=True,
                                secure=not demo, samesite="Strict")
            return response

        token = request.cookies.get(cookie)
        scope = await asyncio.to_thread(sessions.resolve, token, logout=name == "logout")
        if not scope:
            return error(401)
        if name in ("logout", "logout-all"):
            if name == "logout-all":
                await asyncio.to_thread(sessions.logout_all, scope)
            response = web.json_response({"ok": True})
            response.set_cookie(cookie, "", max_age=0, path="/", httponly=True, secure=not demo, samesite="Strict")
            return response

        if name.startswith("board"):
            response = await board(scope, scopes, board_base, name)
        else:
            response = await asyncio.to_thread(serve, scope, action, params)
        # Discard in-flight reads if logout or reassignment happened during I/O.
        return response if await asyncio.to_thread(sessions.resolve, token) == scope else error(401)

    async def handle(request):
        action = request.method, request.path.removeprefix("/portal/api/")
        if action[1] == "login":
            now = time.monotonic()
            while attempts and attempts[0] <= now - 60:
                attempts.popleft()
            if len(attempts) >= LOGIN_LIMIT:
                return error(429)
            attempts.append(now)
        if SELECTORS.intersection(request.query):
            return error(400)
        params = dict(request.query) if request.method == "GET" else await read_body(request, base)
        if len(pending) >= WORKERS:
            return error(503)
        # Keep counting a cancelled request until its worker actually finishes.
        task = asyncio.create_task(dispatch(request, action, params))
        pending.add(task)
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    def finished(task):
        pending.discard(task)
        if not task.cancelled():
            task.exception()

    @web.middleware
    async def protect(request, handler):
        if request.path != "/portal" and not request.path.startswith("/portal/"):
            return await handler(request)
        marker = private_logs.set(True)
        try:
            if demo and (request.remote != "127.0.0.1" or "http://" + request.host != base):
                raise web.HTTPForbidden()
            response = await handler(request)
        except web.HTTPException as exc:
            response = error(exc.status)
        except KeyError:
            response = error(404)
        except (ValueError, TypeError, OverflowError, RecursionError):
            response = error(400)
        except Exception:
            response = error(503)
        finally:
            private_logs.reset(marker)
        response.headers.update(headers(request))
        return response

    app.middlewares.append(protect)
    for method, name in content.ACTIONS:
        app.router.add_route(method, "/portal/api/" + name, handle)
    for name in ("login", "logout", "logout-all", "board/rotate"):
        app.router.add_post("/portal/api/" + name, handle)
    for name in ("board", "board/qr"):
        app.router.add_get("/portal/api/" + name, handle, allow_head=False)
