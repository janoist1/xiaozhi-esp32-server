"""Private listener only. Never register these handlers on the public OTA site."""
import asyncio
import logging
import os
import threading
from pathlib import Path

from aiohttp import web

from core import households, turn_settings, turn_stats
from core.device_scope import private_logs
from core.admin import audio, diagnostics, kids, model, thread, tts, turn_end, usage, voices
from core.admin.services import DrawingGone, Services, household_name
from core.providers.tts.engines import EngineError
from core.utils import llm_select, turn_record
from core.board.kept import Unreadable
from core.board.links import CONFIG_HINT, links, public_base, qr_svg

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
BODY = web.RequestKey("body", dict)
SERVICE = web.RequestKey("service", Services)
TRUSTED = {"172.30.32.2", "127.0.0.1", "::1"}
TTS_PREVIEW_TIMEOUT = 20.0


async def selected_service(request, legacy, scopes):
    # The language model, the end of a turn and the usage belong to the server, whichever robot is selected on the page.
    if not request.path.startswith("/api/") or request.path in ("/api/model", "/api/turn-end", "/api/usage", "/api/thread"):
        return legacy
    query = request.query
    if any(len(query.getall(k, [])) > 1 for k in ("scope", "device", "device_id", "household", "session_id")):
        raise web.HTTPBadRequest()
    key = query.get("scope", "legacy")
    listing = request.path == "/api/scopes" and "scope" not in query
    if listing and any(name in query for name in ("household", "device", "device_id", "session_id")):
        raise web.HTTPBadRequest()
    configured = scopes is not None and households.enabled(scopes.config)
    scope = (await asyncio.to_thread(scopes.scopes)).get(key) if configured and not listing else None
    if scope is None and key != "legacy":
        raise web.HTTPNotFound()
    target = scopes.owner if scopes else None
    if scope:
        target = scope.device_id
    elif not scopes and getattr(legacy, "scope", None):
        target = legacy.scope.device_id
    # The history UI uses empty optional filters for all rows in the selected store.
    filters = {k: v for k, v in query.items() if v or request.path != "/api/history"}
    for fields in (filters, request.get(BODY, {})):
        if fields.get("scope", key) != key:
            raise web.HTTPBadRequest()
        if scope and not scope.legacy and fields.get("household", scope.household) != scope.household:
            raise web.HTTPBadRequest()
        for name in ("device", "device_id"):
            if name not in fields:
                continue
            value = fields[name]
            device = households.normalize(value) if isinstance(value, str) else None
            if not configured and target is None:
                target = device  # Shared legacy mode still requires consistent selectors.
            if not device or device != target:
                raise web.HTTPBadRequest()
    if scope:
        if not scope.legacy and request.path in ("/api/tts", "/api/tts/preview"):
            raise web.HTTPNotFound()
        return await asyncio.to_thread(scopes.services_for, scope)
    # A missing allowlist can still expose local history after target validation.
    if configured and not listing and legacy is None:
        return await asyncio.to_thread(scopes.services_for, None)
    return legacy


def create_app(services, scopes=None, *, ota=None):
    allow_any = os.getenv("AI_ROBOT_ADMIN_ALLOW_ANY") == "1"
    if allow_any:
        log.warning("Robi admin allows ANY remote address. Local development only!")

    @web.middleware
    async def protect(request, handler):
        # Trust only the socket peer. Forwarded headers can be supplied by clients.
        if not allow_any and request.remote not in TRUSTED:
            raise web.HTTPForbidden()
        try:
            if request.method in {"POST", "PUT", "DELETE"}:
                if request.headers.get("X-Robi-Admin") != "1":
                    raise web.HTTPForbidden()
                if ota is not None and request.method == "POST" and request.path == "/api/ota/releases":
                    if request.content_type != "multipart/form-data":
                        raise web.HTTPUnsupportedMediaType()
                else:
                    if request.content_type != "application/json":
                        raise web.HTTPUnsupportedMediaType()
                    body = await request.json()
                    if not isinstance(body, dict):
                        raise web.HTTPBadRequest()
                    request[BODY] = body
            svc = await selected_service(request, services, scopes)
            request[SERVICE] = svc
            scope = getattr(svc, "scope", None)
            token = private_logs.set(bool(scope and not scope.legacy))
            try:
                response = await handler(request)
            finally:
                private_logs.reset(token)
        except turn_record.AmbiguousTarget:
            response = web.json_response({"error": "Válassz aktív kapcsolatot."}, status=409)
        except web.HTTPException:
            raise
        except (ValueError, KeyError, TypeError, OverflowError):
            response = web.json_response({"error": "Érvénytelen vagy hiányzó adat."}, status=400)
        except Exception as exc:
            log.warning("Admin operation failed (%s)", type(exc).__name__)
            response = web.json_response({"error": "A művelet nem sikerült."}, status=500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; media-src 'self' blob:; img-src 'self' blob:; base-uri 'none'; object-src 'none'"
        )
        return response

    app = web.Application(middlewares=[protect])
    preview_slot = asyncio.Semaphore(1)
    model_slot = asyncio.Semaphore(1)
    portal = getattr(scopes, "portal", None)
    if portal:
        from core.portal import origin

        async def portal_link(request):
            scope = request[SERVICE].scope
            token = await asyncio.to_thread(portal.issue, scope)
            url = f"{origin(scopes.config)}/portal/login#{token}"
            return web.json_response(dict(url=url, qr=await asyncio.to_thread(qr_svg, url)))

        async def portal_status(request):
            return web.json_response(await asyncio.to_thread(portal.status, request[SERVICE].scope))

        def portal_change(func):
            async def handler(request):
                await asyncio.to_thread(func, request[SERVICE].scope, request[BODY])
                return web.json_response({"ok": True})
            return handler

        app.router.add_get("/api/portal/status", portal_status, allow_head=False)
        app.router.add_post("/api/portal/link", portal_link)
        for name, func in (("logout-all", lambda scope, _: portal.logout_all(scope)), ("code", lambda scope, _: portal.new_code(scope)),
                           ("unblock", lambda scope, _: portal.unblock(scope)), ("pin", lambda scope, body: portal.set_pin(scope, body["pin"]))):
            app.router.add_post("/api/portal/" + name, portal_change(func))

    if ota is not None:
        from core.admin.ota import register as register_ota

        register_ota(app, ota, BODY)

    async def asset(request):
        # HA strips X-Ingress-Path before routing. Relative links retain the browser's
        # prefix without embedding the ingress credential in the page or trusting it.
        response = web.FileResponse(STATIC / (request.path[1:] or "index.html"))
        if request.headers.get("X-Ingress-Path"):
            response.headers["Vary"] = "X-Ingress-Path"
        return response

    for path in ("/", "/index.html", "/style.css", "/app.js"):
        app.router.add_get(path, asset)

    def get(path, func):
        async def handler(request):
            return web.json_response(await asyncio.to_thread(func, request[SERVICE], dict(request.query)))
        app.router.add_get("/api/" + path, handler)

    def list_scopes(_, query):
        return [dict(key=s.key, device=s.device_id, household=s.household, profile=s.profile,
                     sessions=list(turn_record.live_sessions(s.device_id, s)))
                for s in scopes.scopes().values()] if scopes else []

    get("scopes", list_scopes)

    def overview(services, _):
        result = services.overview()
        if portal and services.scope:
            result["portal_enabled"] = True
        if ota is not None:
            result["ota_enabled"] = True
        return result

    get("overview", overview)
    get("days", lambda s, _: s.history.days())
    get("history", lambda s, q: s.turns(q))
    get("prompts", lambda s, q: s.prompts(q))
    get("memories", lambda s, _: s.memory_pages())
    get("family", lambda s, _: s.families())
    get("drawings", lambda s, _: s.kept_drawings())
    get("voices", lambda s, _: voices.summary(s))
    get("kids", lambda s, _: kids.summary(s))
    get("kids/items", kids.items)
    get("kids/sessions", kids.sessions)
    get("log", lambda s, q: [] if s.scope and not s.scope.legacy else diagnostics.log_tail(q))

    def settings(services, _):
        data = diagnostics.settings(services.config)
        if tts.enabled(services.config):
            data["tts_voice_enabled"] = True
        return data

    get("settings", settings)

    async def boards(request):
        selected = request[SERVICE]
        scope = getattr(selected, "scope", None)
        config = scopes.config if scopes else services.config
        base = public_base(config)
        devices = (await asyncio.to_thread(selected.overview))["devices"]
        # The legacy status file can still contain removed or previously shared devices.
        if scopes and households.enabled(config):
            devices = {k: v for k, v in devices.items()
                       if scope and k == scope.device_id and scope.current()}
        rotate = None
        if request.method == "POST":
            rotate = request[BODY].get("device")
            if rotate not in devices:
                raise web.HTTPNotFound()
        rows = []
        for device, info in devices.items():
            if not base:
                rows.append(dict(device=device, name=info.get("name"), url=None, qr=None, hint=CONFIG_HINT))
                continue
            token = await links.token(device, rotate == device, scopes=scopes, scope=scope)
            if token is None:
                rows.append(dict(device=device, name=info.get("name"), url=None, qr=None, rotate=True,
                                 hint="Board links could not be read. Create new links."))
                continue
            url = f"{base}/board/{token}"
            rows.append(dict(device=device, name=info.get("name"), url=url,
                             qr=await asyncio.to_thread(qr_svg, url)))
        return web.json_response(rows)

    app.router.add_get("/api/boards", boards)
    app.router.add_post("/api/boards/rotate", boards)

    async def sound(request):
        services = request[SERVICE]
        if not services.voice:
            raise web.HTTPNotFound()
        path = await asyncio.to_thread(services.voice.archive.audio_path, request.query["path"])
        if not await asyncio.to_thread(path.is_file):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": "audio/flac"})

    async def voice_change(request):
        body = request[BODY]
        action = request.match_info.get("action", "delete")
        await asyncio.to_thread(voices.change, request[SERVICE], action, household_name(body), body)
        return web.json_response({"ok": True})

    app.router.add_get("/api/voices/audio", sound)
    app.router.add_delete("/api/voices", voice_change)
    app.router.add_post("/api/voices/{action:feedback|cluster|assign|dismiss|rebuild}", voice_change)

    async def bag(request):
        svc = request[SERVICE]
        if svc.scope and not svc.scope.legacy:
            return web.json_response({"configured": False, "jobs": []})
        return web.json_response(await diagnostics.jobs(svc.config))

    async def delete_history(request):
        history = request[SERVICE].history
        body = request[BODY]
        if "id" in body:
            await asyncio.to_thread(history.delete_turn, body["date"], body["id"])
        elif "date" in body:
            await asyncio.to_thread(history.delete_day, body["date"])
        elif body.get("confirm") == "TÖRLÉS":
            await asyncio.to_thread(history.delete_all)
        else:
            raise web.HTTPBadRequest()
        return web.json_response({"ok": True})

    async def member(request):
        await asyncio.to_thread(request[SERVICE].member, request.method, request[BODY])
        return web.json_response({"ok": True})

    async def drawings(request):
        try:
            await asyncio.to_thread(request[SERVICE].forget_drawings, request[BODY])
        except Unreadable:
            return web.json_response({"error": "A rajzok most nem olvashatók, ezért nem törölhetők."}, status=503)
        except DrawingGone:
            return web.json_response({"error": "Ez a rajz már nincs meg."}, status=404)
        return web.json_response({"ok": True})

    async def memory(request):
        action = request.match_info.get("action", request.method)
        result = await asyncio.to_thread(request[SERVICE].memory, action, request[BODY])
        return web.json_response({"ok": True, "result": result} if result else {"ok": True})

    async def tuning(request):
        # Runs on the server loop: the robot's MCP replies arrive on the same loop.
        device = request.query.get("device", "") if request.method == "GET" else request[BODY].get("device", "")
        if not isinstance(device, str) or not device or len(device) > 64:
            raise web.HTTPBadRequest()
        scope = request[SERVICE].scope
        sid = request.query.get("session_id", request.get(BODY, {}).get("session_id"))
        if request.get(BODY, {}).get("session_id", sid) != sid:
            raise web.HTTPBadRequest()
        try:
            if request.method == "GET":
                return web.json_response(await audio.read(device, scope, sid))
            return web.json_response(await audio.write(device, request[BODY], scope, sid))
        except TimeoutError as exc:
            log.warning("Audio tuning call failed (%s)", type(exc).__name__)
            return web.json_response({"connected": True, "error": "A robot nem válaszolt."}, status=504)

    def story_view(services):
        from core.utils import story_mode

        config = services.config
        tts = (config.get("selected_module") or {}).get("TTS")
        base = int(((config.get("TTS") or {}).get(tts) or {}).get("rate") or 0)
        return {"enabled": (config.get("story_mode") or {}).get("enabled", True) is not False,
                "yaml": {k: (config.get("story_mode") or {}).get(k) for k in story_mode.DEFAULTS},
                "override": story_mode.overrides(services.scope), "effective": story_mode.effective(config, services.scope),
                "base_rate": base, "limits": story_mode.LIMITS}

    async def story(request):
        from core.utils import story_mode

        services = request[SERVICE]
        if request.method == "PUT":
            body = {k: v for k, v in request[BODY].items() if k in story_mode.LIMITS}
            if not body:
                raise web.HTTPBadRequest()
            await asyncio.to_thread(story_mode.set_overrides, body, services.scope, merge=True)
            log.info("Story settings changed: %s", body)
        elif request.method == "DELETE":
            await asyncio.to_thread(story_mode.set_overrides, {}, services.scope)
        return web.json_response(await asyncio.to_thread(story_view, services))

    async def tts_voice(request):
        services = request[SERVICE]
        if request.method != "GET":
            await asyncio.to_thread(tts.change, services, request.method, request[BODY])
            log.info("TTS voice settings changed")
        return web.json_response(await asyncio.to_thread(tts.view, services))

    async def tts_preview(request):
        services = request[SERVICE]
        if preview_slot.locked():
            return web.json_response({"error": "Egy hangminta már készül."}, status=429)
        await preview_slot.acquire()
        cancel = threading.Event()
        job = asyncio.create_task(asyncio.to_thread(tts.preview, services, request[BODY], cancelled=cancel.is_set))

        def release(task):
            preview_slot.release()
            if not task.cancelled():
                task.exception()

        # A timed-out request leaves its worker running until synthesis returns.
        job.add_done_callback(release)
        try:
            audio_bytes = await asyncio.wait_for(asyncio.shield(job), timeout=TTS_PREVIEW_TIMEOUT)
        except asyncio.TimeoutError:
            return web.json_response({"error": "A hangminta készítése túllépte az időkorlátot."}, status=504)
        except EngineError as exc:
            log.warning("TTS preview failed (%s)", exc)
            return web.json_response({"error": "Ez a hang most nem szólalt meg. Próbáld újra, vagy válassz másikat."}, status=502)
        finally:
            cancel.set()
        return web.Response(body=audio_bytes, content_type="audio/wav")

    async def language_model(request):
        config = scopes.config if scopes else services.config
        current = await asyncio.to_thread(model.view, config)
        if request.method == "GET":
            return web.json_response(current)
        wanted = request[BODY]["model"]
        if not current["available"] or wanted not in llm_select.MODELS:
            raise ValueError("Unknown model")
        if model_slot.locked():
            return web.json_response({"error": "Egy ellenőrzés már folyik."}, status=429)
        await model_slot.acquire()
        job = asyncio.create_task(asyncio.to_thread(model.answers, config, wanted))
        # A timed-out request leaves its worker running until the client gives up.
        job.add_done_callback(lambda _: model_slot.release())
        try:
            ok = await asyncio.wait_for(asyncio.shield(job), timeout=model.CHECK_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("Model check timed out for %s", wanted)
            ok = False
        if not ok:
            return web.json_response({"error": f"A {model.label(wanted)} most nem válaszolt, "
                                               f"ezért marad a {current['label']}."}, status=502)
        await asyncio.to_thread(llm_select.store, wanted)
        log.info("Language model changed to %s", wanted)
        return web.json_response(await asyncio.to_thread(model.view, config))

    async def turn_end_settings(request):
        config = scopes.config if scopes else services.config
        if request.method != "GET":
            if not (await asyncio.to_thread(turn_end.view, config))["available"]:
                raise ValueError("Not used")
            if request.method == "DELETE":
                await asyncio.to_thread(turn_settings.reset)
            elif wrong := turn_end.problem(request[BODY]):
                return web.json_response({"error": wrong}, status=400)
            else:
                await asyncio.to_thread(turn_end.store, request[BODY])
            log.info("Turn end settings changed: %s", turn_settings.chosen())
        return web.json_response(await asyncio.to_thread(turn_end.view, config))

    async def turn_end_numbers(request):
        house = turn_end.household(request[SERVICE])
        if request.method == "DELETE":
            await asyncio.to_thread(turn_stats.reset, house)
        return web.json_response(await asyncio.to_thread(turn_end.stats, house))

    async def usage_numbers(request):
        return web.json_response(await asyncio.to_thread(usage.view, scopes.config if scopes else services.config, scopes, request.query.get("by", "day")))

    async def thread_switch(request):
        if request.method == "PUT":
            await asyncio.to_thread(thread.store, request[BODY])
            log.info("Thread note: %s", request[BODY]["mode"])
        return web.json_response(await asyncio.to_thread(thread.view))

    get("thread-days", lambda service, _: thread.days(service, scopes.config if scopes else services.config))
    for method in ("GET", "PUT"):
        app.router.add_route(method, "/api/thread", thread_switch)
    app.router.add_get("/api/usage", usage_numbers)
    for method in ("GET", "PUT", "DELETE"):
        app.router.add_route(method, "/api/turn-end", turn_end_settings)
    for method in ("GET", "DELETE"):
        app.router.add_route(method, "/api/turn-stats", turn_end_numbers)
    for method in ("GET", "PUT"):
        app.router.add_route(method, "/api/model", language_model)
    for method in ("GET", "PUT", "DELETE"):
        app.router.add_route(method, "/api/tts", tts_voice)
    app.router.add_post("/api/tts/preview", tts_preview)
    for method in ("GET", "PUT", "DELETE"):
        app.router.add_route(method, "/api/story", story)
    app.router.add_get("/api/audio", tuning)
    app.router.add_put("/api/audio", tuning)
    app.router.add_get("/api/taska", bag)
    app.router.add_delete("/api/history", delete_history)
    app.router.add_delete("/api/drawings", drawings)
    for method in ("PUT", "DELETE"):
        app.router.add_route(method, "/api/family", member)
        app.router.add_route(method, "/api/memories", memory)
    app.router.add_put("/api/memories/{action:state}", memory)
    app.router.add_post("/api/memories/{action:digest|reset|today|fade}", memory)
    return app


def admin_port(config):
    port = int(os.getenv("AI_ROBOT_ADMIN_PORT") or (config.get("admin") or {}).get("port", 8099))
    public = config.get("server") or {}
    if port in {8000, 8003, int(public.get("port", 8000)), int(public.get("http_port", 8003))}:
        raise ValueError("Reserved port")
    return port


async def serve(config, scopes=None, *, ota=None):
    from config.logger import SERVER_VERSION

    runner = services = None
    try:
        if scopes:
            if households.enabled(config):
                for scope in (await asyncio.to_thread(scopes.scopes)).values():
                    try:
                        svc = await asyncio.to_thread(scopes.services_for, scope)
                    except Exception:
                        if scope.legacy:
                            raise
                        log.warning("An isolated robot store is unavailable")
                        continue
                    if scope.legacy:
                        services = svc
            if services is None:
                services = await asyncio.to_thread(scopes.services_for, None)
        else:
            services = Services(config, SERVER_VERSION)
            services.start()
        port = admin_port(config)
        runner = web.AppRunner(create_app(services, scopes, ota=ota), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
        log.info("Robi admin listening on port %d", port)
        await asyncio.Future()
    except Exception as exc:
        log.warning("Admin listener unavailable (%s)", type(exc).__name__)
        # Keep history and digests running independently of a listener failure.
        await asyncio.Future()
    finally:
        if runner:
            await runner.cleanup()
        if scopes:
            await asyncio.to_thread(scopes.close)
        elif services:
            await asyncio.to_thread(services.close)
