"""The public page of the paired browsers: /tabla. It is the same for everybody and asks for its state itself."""
import asyncio
import logging
import math
from collections import Counter
from pathlib import Path

from aiohttp import web

from core.device_auth import _client_ip
from core.log_privacy import private_logs
from core.portal import matches
from core.portal.limits import Limiter
from core.portal.routes import browser_name, error, own_cookie, read_json
from .pairing import KEPT_DAYS, Full, hide
from .routes import DEADLINE, headers, live

STATIC = Path(__file__).parent / "static"
COOKIE = "__Host-mikrobi_board"
ASKING = "X-Mikrobi-Board"
BODY_LIMIT = 256
BODY_WAIT = 5  # seconds
WORKERS = 16
LOOKUPS = 4  # at once for one browser
GONE = "Ez a kód már nem él. Kérj újat Mikrobitól!"
FULL = "Ehhez a Mikrobihoz már öt tábla csatlakozik. Mondd Mikrobinak: Válaszd le a táblákat! Utána kérj új kódot!"
log = logging.getLogger(__name__)


def register(app, scopes):
    pairings = getattr(scopes, "pairings", None)
    if not pairings:
        return False
    limiter = Limiter()
    pending, lookups, looking = set(), set(), Counter()
    watcher = None

    async def watch(app):
        nonlocal watcher
        await pairings.reconcile()
        watcher = asyncio.create_task(pairings.watch())
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, *pending, *lookups, return_exceptions=True)

    async def stop(app):
        """A removal whose write has failed must not end with an orderly stop. Open boards can delay the cleanup for too long, so this comes before it."""
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        try:
            await pairings.save()
        except Exception as exc:
            log.warning("Paired boards not written at the end (%s)", type(exc).__name__)

    app.cleanup_ctx.append(watch)
    app.on_shutdown.append(stop)

    page, script = (STATIC / "tabla.html").read_bytes(), (STATIC / "tabla.js").read_bytes()

    async def html(_):
        return web.Response(body=page, content_type="text/html", charset="utf-8")

    async def javascript(_):
        return web.Response(body=script, content_type="text/javascript", charset="utf-8")

    def remember(response, token):
        response.set_cookie(COOKIE, token, max_age=KEPT_DAYS * 86400, path="/", httponly=True, secure=True, samesite="Strict")
        return response

    async def look_up(token, work):
        """The result of work(), or None for an invented key, which takes neither a worker nor a place."""
        if not (key := pairings.known(token)):
            return None
        if looking[key] >= LOOKUPS:
            raise web.HTTPServiceUnavailable()
        looking[key] += 1

        def done(task):
            lookups.discard(task)
            looking[key] -= 1
            if not looking[key]:
                del looking[key]
            finished(task)

        # Counted until the work itself ends: a cancelled request does not stop its worker.
        task = asyncio.create_task(work())
        lookups.add(task)
        task.add_done_callback(done)
        return await asyncio.wait_for(asyncio.shield(task), DEADLINE)

    async def state(request):
        # A browser sends no Origin with its own GET. Another page cannot add this header without our consent.
        if request.headers.getall(ASKING, []) != ["1"] or request.headers.getall("Origin", [pairings.base]) != [pairings.base]:
            raise web.HTTPForbidden()
        token = own_cookie(request, COOKIE)

        async def robot():
            row = await pairings.resolve(token)
            scope = row and await asyncio.to_thread(scopes.resolve_robot, row["device"])
            return scope if row and matches(row["device"], row["binding"], scope) else None

        if not (scope := await look_up(token, robot)):
            return web.json_response({"paired": False})
        name = scope._setup["devices"][scope.device_id].get("name")
        # Again with every visit: the browser forgets it 90 days after the last one, like the server.
        return remember(web.json_response({"paired": True, "robot": name if isinstance(name, str) and name else "Mikrobi"}), token)

    async def pair(request):
        if request.headers.getall("Content-Type", []) != ["application/json"]:
            raise web.HTTPUnsupportedMediaType()
        body = await read_json(request, pairings.base, BODY_LIMIT, BODY_WAIT)
        address = _client_ip(request.headers, request.remote, pairings.trusted)
        if wait := limiter.wait(address, count=False):
            response = error(429)
            response.headers["Retry-After"] = str(math.ceil(wait))
            return response
        if len(pending) >= WORKERS:  # Only right codes get in here, so strangers cannot fill it. This one stays usable.
            return error(503)
        code = pairings.take(body.get("code"))
        if not code:
            limiter.wait(address)
            return error(401, GONE)

        async def join():
            name = browser_name(request.headers.get("User-Agent", ""))
            token, _ = await asyncio.gather(pairings.pair(code, name, own_cookie(request, COOKIE)), hide(code.conn))
            return token

        # Keep counting a cancelled request until its worker actually finishes.
        task = asyncio.create_task(join())
        pending.add(task)
        task.add_done_callback(finished)
        try:
            token = await asyncio.shield(task)
        except Full:
            return error(409, FULL)
        return remember(web.json_response({"ok": True}), token) if token else error(401, GONE)

    def finished(task):
        pending.discard(task)
        if not task.cancelled():
            task.exception()

    async def socket(request):
        if request.headers.getall("Origin", []) != [pairings.base]:
            raise web.HTTPForbidden()
        token = own_cookie(request, COOKIE)

        async def check():
            try:
                row = await pairings.resolve(token)
            except Exception:  # After the upgrade there is no other answer than closing.
                row = None
            return row and (row["device"], tuple(row["binding"]))

        row = await look_up(token, lambda: pairings.resolve(token))
        if not row:
            return error(401, "Ez a tábla nincs csatlakoztatva.")
        return await live(request, row["device"], tuple(row["binding"]), check=check, pairing=row["id"])

    @web.middleware
    async def protect(request, handler):
        if request.path != "/tabla" and not request.path.startswith("/tabla/"):
            return await handler(request)
        marker = private_logs.set(True)
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = error(exc.status)
        except (ValueError, RecursionError):
            response = error(400)
        except Exception:
            response = error(503)
        finally:
            private_logs.reset(marker)
        response.headers.update(headers(request))
        return response

    app.middlewares.append(protect)
    app.router.add_get("/tabla", html)
    app.router.add_get("/tabla/static/tabla.js", javascript)
    app.router.add_get("/tabla/api/state", state, allow_head=False)
    app.router.add_post("/tabla/pair", pair)
    app.router.add_get("/tabla/live", socket, allow_head=False)
    return True
