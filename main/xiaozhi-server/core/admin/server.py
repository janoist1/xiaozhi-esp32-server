"""Private listener only. Never register these handlers on the public OTA site."""
import asyncio
import logging
import os
import threading
from pathlib import Path

from aiohttp import web

from core.admin import audio, diagnostics, tts, voices
from core.admin.services import Services, household_name
from core.utils import turn_record
from core.board.links import board_url, links, qr_svg

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
BODY = web.RequestKey("body", dict)
TRUSTED = {"172.30.32.2", "127.0.0.1", "::1"}
TTS_PREVIEW_TIMEOUT = 20.0


def create_app(services):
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
                if request.content_type != "application/json":
                    raise web.HTTPUnsupportedMediaType()
                body = await request.json()
                if not isinstance(body, dict):
                    raise web.HTTPBadRequest()
                request[BODY] = body
            response = await handler(request)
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
    history = services.history
    preview_slot = asyncio.Semaphore(1)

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
            return web.json_response(await asyncio.to_thread(func, dict(request.query)))
        app.router.add_get("/api/" + path, handler)

    get("overview", lambda _: services.overview())
    get("days", lambda _: history.days())
    get("history", services.turns)
    get("memories", lambda _: services.memories.list())
    get("family", lambda _: services.families())
    get("voices", lambda _: voices.summary(services))
    get("log", diagnostics.log_tail)

    def settings(_):
        data = diagnostics.settings(services.config)
        if tts.enabled(services.config):
            data["tts_voice_enabled"] = True
        return data

    get("settings", settings)

    async def boards(request):
        devices = (await asyncio.to_thread(services.overview))["devices"]
        rotate = None
        if request.method == "POST":
            rotate = request[BODY].get("device")
            if rotate not in devices:
                raise web.HTTPNotFound()
        rows = []
        for device, info in devices.items():
            url = board_url(services.config, request, links.token(device, rotate == device))
            rows.append(dict(device=device, name=info.get("name"), url=url,
                             qr=await asyncio.to_thread(qr_svg, url)))
        return web.json_response(rows)

    app.router.add_get("/api/boards", boards)
    app.router.add_post("/api/boards/rotate", boards)

    async def sound(request):
        if not services.voice:
            raise web.HTTPNotFound()
        path = await asyncio.to_thread(services.voice.archive.audio_path, request.query["path"])
        if not await asyncio.to_thread(path.is_file):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": "audio/flac"})

    async def voice_change(request):
        body = request[BODY]
        action = request.match_info.get("action", "delete")
        await asyncio.to_thread(voices.change, services, action, household_name(body), body)
        return web.json_response({"ok": True})

    app.router.add_get("/api/voices/audio", sound)
    app.router.add_delete("/api/voices", voice_change)
    app.router.add_post("/api/voices/{action:feedback|cluster|assign|dismiss|rebuild}", voice_change)

    async def bag(request):
        return web.json_response(await diagnostics.jobs(services.config))

    async def delete_history(request):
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
        await asyncio.to_thread(services.member, request.method, request[BODY])
        return web.json_response({"ok": True})

    async def memory(request):
        action = request.match_info.get("action", request.method)
        await asyncio.to_thread(services.memory, action, request[BODY])
        return web.json_response({"ok": True})

    async def tuning(request):
        # Runs on the server loop: the robot's MCP replies arrive on the same loop.
        device = request.query.get("device", "") if request.method == "GET" else request[BODY].get("device", "")
        if not isinstance(device, str) or not device or len(device) > 64:
            raise web.HTTPBadRequest()
        try:
            if request.method == "GET":
                return web.json_response(await audio.read(device))
            return web.json_response(await audio.write(device, request[BODY]))
        except TimeoutError as exc:
            log.warning("Audio tuning call failed (%s)", type(exc).__name__)
            return web.json_response({"connected": True, "error": "A robot nem válaszolt."}, status=504)

    def story_view():
        from core.utils import story_mode

        config = services.config
        tts = (config.get("selected_module") or {}).get("TTS")
        base = int(((config.get("TTS") or {}).get(tts) or {}).get("rate") or 0)
        return {"enabled": (config.get("story_mode") or {}).get("enabled", True) is not False,
                "yaml": {k: (config.get("story_mode") or {}).get(k) for k in story_mode.DEFAULTS},
                "override": story_mode.overrides(), "effective": story_mode.effective(config),
                "base_rate": base, "limits": story_mode.LIMITS}

    async def story(request):
        from core.utils import story_mode

        if request.method == "PUT":
            body = {k: v for k, v in request[BODY].items() if k in story_mode.LIMITS}
            if not body:
                raise web.HTTPBadRequest()
            await asyncio.to_thread(story_mode.set_overrides, {**story_mode.overrides(), **body})
            log.info("Story settings changed: %s", body)
        elif request.method == "DELETE":
            await asyncio.to_thread(story_mode.set_overrides, {})
        return web.json_response(await asyncio.to_thread(story_view))

    async def tts_voice(request):
        if request.method != "GET":
            await asyncio.to_thread(tts.change, services, request.method, request[BODY])
            log.info("TTS voice settings changed")
        return web.json_response(await asyncio.to_thread(tts.view, services))

    async def tts_preview(request):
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
        finally:
            cancel.set()
        return web.Response(body=audio_bytes, content_type="audio/wav")

    for method in ("GET", "PUT", "DELETE"):
        app.router.add_route(method, "/api/tts", tts_voice)
    app.router.add_post("/api/tts/preview", tts_preview)
    for method in ("GET", "PUT", "DELETE"):
        app.router.add_route(method, "/api/story", story)
    app.router.add_get("/api/audio", tuning)
    app.router.add_put("/api/audio", tuning)
    app.router.add_get("/api/taska", bag)
    app.router.add_delete("/api/history", delete_history)
    for method in ("PUT", "DELETE"):
        app.router.add_route(method, "/api/family", member)
        app.router.add_route(method, "/api/memories", memory)
    app.router.add_post("/api/memories/{action:digest|reset|today}", memory)
    return app


def admin_port(config):
    port = int(os.getenv("AI_ROBOT_ADMIN_PORT") or (config.get("admin") or {}).get("port", 8099))
    public = config.get("server") or {}
    if port in {8000, 8003, int(public.get("port", 8000)), int(public.get("http_port", 8003))}:
        raise ValueError("Reserved port")
    return port


async def serve(config):
    from config.logger import SERVER_VERSION

    runner = services = None
    try:
        services = Services(config, SERVER_VERSION)
        turn_record.services = services
        services.start()
        port = admin_port(config)
        runner = web.AppRunner(create_app(services), access_log=None)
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
        turn_record.services = None
        if services:
            await asyncio.to_thread(services.close)
