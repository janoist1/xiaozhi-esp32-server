"""Public family portal. Robot and admin credentials have no role here."""
import asyncio
import json
import math
import re
from pathlib import Path

from aiohttp import web

from core.board import unique_object
from core.board.links import links, public_base, qr_svg
from core.board.routes import headers
from core.device_auth import _client_ip
from core.log_privacy import private_logs
from . import SESSION_TTL, NeedsApproval, OtherSession, content, origin
from .limits import Limiter

STATIC = Path(__file__).parent / "static"
COOKIE = "__Host-mikrobi_portal"
BODY_LIMIT = 16 * 1024
WORKERS = 8
BODY_WAIT = 10  # seconds
FAILED = "A kód vagy a szám nem jó, vagy a szám már lejárt. Kérj újat Mikrobitól!"
LIMITED = ("login", "signin", "approve")
SESSION = "X-Mikrobi-Session"  # Which session the page was opened with. Tabs share the cookie, so it alone cannot tell.
FIRST = "GET", "overview"  # A page starts with this, and learns the session from the answer. Everything else must name it.
SELECTORS = {"scope", "device", "device_id", "device-id", "household", "profile", "session_id"}


def error(status, message=None, **extra):
    message = message or {
        400: "Ellenőrizd a megadott adatokat.",
        401: "A belépés lejárt. Kérj új belépési linket!",
        403: "A kérés nem engedélyezett.",
        404: "Nem található.",
        405: "Ez a művelet nem érhető el.",
        409: "Közben újra beléptek ebben a böngészőben. Nézd át, melyik Mikrobi oldala ez!",
        413: "Túl hosszú az üzenet.",
        415: "Hibás formátum.",
        429: "Túl sok próbálkozás. Várj tíz percet!",
    }.get(status, "Most nem sikerült. Próbáld újra később!")
    return web.json_response({"error": message, **extra}, status=status)


def browser_name(agent):
    """Coarse on purpose: "Telefon, Chrome". The User-Agent itself is not stored."""
    kind = "Táblagép" if re.search(r"iPad|Tablet|Android(?!.*Mobile)", agent) else "Telefon" if re.search(r"Mobi|iPhone|Android", agent) else "Számítógép"
    names = (("Edg", "Edge"), ("OPR|Opera", "Opera"), ("SamsungBrowser", "Samsung"), ("Firefox|FxiOS", "Firefox"), ("Chrome|CriOS", "Chrome"), ("Safari", "Safari"))
    return f"{kind}, {next((name for pattern, name in names if re.search(pattern, agent)), 'böngésző')}"


def own_cookie(request, name):
    """The value of exactly this cookie, or None if there is none or more than one.

    request.cookies strips any Unicode white space from names and keeps the last of them. Another page of the domain can set such a look-alike,
    which a browser does not protect like a __Host- name."""
    pairs = (part.partition("=") for line in request.headers.getall("Cookie", []) for part in line.split(";"))
    found = [value.strip(" \t") for key, _, value in pairs if key.strip(" \t") == name]
    return found[0] if len(found) == 1 else None


async def read_json(request, base, limit, wait):
    if request.headers.getall("Origin", []) != [base]:
        raise web.HTTPForbidden()
    if (request.content_type != "application/json" or len(request.headers.getall("Content-Type")) != 1
            or "Content-Encoding" in request.headers):
        raise web.HTTPUnsupportedMediaType()
    if (request.content_length or 0) > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    raw = bytearray()

    async def read():
        while chunk := await request.content.readany():
            if len(raw) + len(chunk) > limit:
                raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(raw) + len(chunk))
            raw.extend(chunk)

    try:
        await asyncio.wait_for(read(), wait)
    except asyncio.TimeoutError:
        raise web.HTTPRequestTimeout()
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(body, dict):
        raise ValueError()
    return body


async def read_body(request, base):
    if request.headers.getall("X-Mikrobi-Portal", []) != ["1"]:
        raise web.HTTPForbidden()
    body = await read_json(request, base, BODY_LIMIT, BODY_WAIT)
    if SELECTORS.intersection(body):
        raise ValueError()
    return body


async def board(scope, scopes, base, action):
    making = action in ("board/create", "board/rotate")
    if not base:
        if making:
            return error(404, "Ezen a szerveren nincs beállítva a tábla címe.")
        return web.json_response({"url": None}) if action == "board" else error(404)
    token = await links.token(scope.device_id, action == "board/rotate", scopes=scopes, scope=scope, create=making)
    if not token:  # "rotate": the link store is damaged, only a new link helps.
        return web.json_response({"url": None, "rotate": True} if making else {"url": None})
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
    limiter = Limiter()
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

    # Kept in memory: file work for anonymous visitors would share its threads with the robots.
    pages = {name: ((STATIC / name).read_bytes(), kind) for name, kind in
             (("index.html", "text/html"), ("portal.css", "text/css"), ("portal.js", "text/javascript"))}

    async def page(request):
        name = request.match_info.get("name", "index.html")
        if name not in pages:
            return error(404)
        body, kind = pages[name]
        return web.Response(body=body, content_type=kind, charset="utf-8")

    for path in ("/portal", "/portal/", "/portal/login", "/portal/static/{name}"):
        app.router.add_get(path, page)

    def serve(scope, action, params):
        service = scopes.services_for(scope)
        if service.scope != scope:
            raise ValueError()
        result = content.ACTIONS[action](service, scope, params)
        return web.json_response(result if result is not None else {"ok": True})

    async def dispatch(request, action, params, number=None):
        method, name = action
        token = own_cookie(request, cookie)
        if name in ("login", "signin"):
            agent = browser_name(request.headers.get("User-Agent", ""))
            session = await (asyncio.to_thread(sessions.sign_in, number, params.get("pin"), agent) if number
                             else asyncio.to_thread(sessions.login, params.get("token"), agent))
            if not session:
                return error(401, FAILED if number else None)
            response = web.json_response({"ok": True})
            response.set_cookie(cookie, session, max_age=SESSION_TTL, path="/", httponly=True,
                                secure=not demo, samesite="Strict")
            return response
        if name == "approve":
            until = await asyncio.to_thread(sessions.approve, number, params.get("pin"), token)
            return web.json_response({"ok": True, "approved_until": until}) if until else error(401, FAILED, reason="number")

        # What deletes, changes or shows a link that outlives the session. Anything new with these methods is protected, too.
        fresh = name.startswith("board") or method in ("PUT", "DELETE") and name != "sessions"
        page = request.headers.get(SESSION, None if action == FIRST else "")
        try:
            scope = await asyncio.to_thread(sessions.resolve, token, page=page, logout=name == "logout", fresh=fresh)
        except OtherSession:
            return error(409)
        except NeedsApproval:
            return error(403, "Ehhez új engedély kell. Kérj számot Mikrobitól!", reason="approval")
        if not scope:
            return error(401)
        if name in ("logout", "logout-all"):
            if name == "logout-all":
                await asyncio.to_thread(sessions.logout_all, scope)
            response = web.json_response({"ok": True})
            response.set_cookie(cookie, "", max_age=0, path="/", httponly=True, secure=not demo, samesite="Strict")
            return response

        if name == "sessions" and method == "DELETE":
            await asyncio.to_thread(sessions.end, scope, params["id"])
            return web.json_response({"ok": True})
        if name == "sessions":
            response = web.json_response(await asyncio.to_thread(sessions.listed, token))
        elif name.startswith("board"):
            response = await board(scope, scopes, board_base, name)
        else:
            response = await asyncio.to_thread(serve, scope, action, params)
        response.headers[SESSION] = sessions.public_id(token)
        # Discard in-flight reads if logout or reassignment happened during I/O.
        return response if await asyncio.to_thread(sessions.resolve, token) == scope else error(401)

    async def handle(request):
        action = request.method, request.path.removeprefix("/portal/api/")
        if action[1] in LIMITED and (wait := limiter.wait(_client_ip(request.headers, request.remote, sessions.trusted))):
            response = error(429)
            response.headers["Retry-After"] = str(math.ceil(wait))
            return response
        if SELECTORS.intersection(request.query):
            return error(400)
        # All this is in memory, so that a flood of wrong tries, invented cookies or links takes no worker, no lock of the file and no file.
        token, number = own_cookie(request, cookie), None
        if action[1] not in ("signin", "login") and not sessions.known(token):
            return error(401)
        params = dict(request.query) if request.method == "GET" else await read_body(request, base)
        if action[1] == "login" and not sessions.known(params.get("token"), "login"):
            return error(401)
        if len(pending) >= WORKERS:  # Before the number: the answer tells nothing about it, and no try is used up.
            return error(503)
        if action[1] == "approve" and request.headers.get(SESSION) != sessions.public_id(token):  # Before the number: it stays usable.
            return error(409)
        if action[1] in ("signin", "approve"):
            number = sessions.trusted and (sessions.check(params.get("number"), code=params.get("code")) if action[1] == "signin"
                                           else sessions.check(params.get("number"), token=token))
            if not number:
                return error(401, FAILED, **({"reason": "number"} if action[1] == "approve" else {}))
        # Keep counting a cancelled request until its worker actually finishes.
        task = asyncio.create_task(dispatch(request, action, params, number))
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

    async def signin(_):
        return web.json_response({"enabled": bool(sessions.trusted), "pin": sessions.pin_required})

    app.middlewares.append(protect)
    app.router.add_get("/portal/api/signin", signin, allow_head=False)
    for method, name in content.ACTIONS:
        app.router.add_route(method, "/portal/api/" + name, handle)
    app.router.add_delete("/portal/api/sessions", handle)
    for name in ("login", "signin", "approve", "logout", "logout-all", "board/create", "board/rotate"):
        app.router.add_post("/portal/api/" + name, handle)
    for name in ("sessions", "board", "board/qr"):
        app.router.add_get("/portal/api/" + name, handle, allow_head=False)
