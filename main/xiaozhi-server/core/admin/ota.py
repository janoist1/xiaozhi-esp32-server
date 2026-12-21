"""OTA administration on the private ingress application."""

import asyncio
import json

from aiohttp import MultipartReader, StreamReader, web
from websockets.exceptions import ConnectionClosed

from core import households
from core.ota.release import BOARD, MAX_BUNDLE, SHA256
from core.ota.store import Conflict
from core.ota.workers import OtaBusy
from core.utils import turn_record

UPLOAD_PATH = "/api/ota/releases"
MAX_UPLOAD = MAX_BUNDLE + 4096


def release_sha(value):
    if value is not None and (not isinstance(value, str) or not SHA256.fullmatch(value)):
        raise ValueError("Invalid release ID")
    return value


async def read_bundle(request):
    if request.content_length is not None and request.content_length > MAX_UPLOAD:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=request.content_length)
    data = await request.clone(client_max_size=MAX_UPLOAD).read()
    payload = StreamReader(request.protocol, limit=MAX_UPLOAD)
    payload.feed_data(data)
    payload.feed_eof()
    try:
        reader = MultipartReader(request.headers, payload)
        part = await reader.next()
        if (part is None or isinstance(part, MultipartReader) or part.name != "bundle"
                or not part.filename or not part.filename.lower().endswith(".tar")
                or part.headers.get("Content-Encoding") or part.headers.get("Content-Transfer-Encoding")):
            raise ValueError("Expected one tar bundle")
        blob = await part.read()
        if await reader.next() is not None:
            raise ValueError("Expected one multipart field")
    except (ValueError, AssertionError, LookupError) as exc:
        raise ValueError("Invalid multipart bundle") from exc
    if len(blob) > MAX_BUNDLE:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_BUNDLE, actual_size=len(blob))
    return blob


def _live_ota_connections(store, device_id):
    scope = store.scopes.resolve_robot(device_id) if store.scopes else None
    return [conn for conn in turn_record.live_sessions(device_id, scope).values()
            if getattr(conn, "ota_store", None) is store and getattr(conn, "ota_verified", False) is True]


async def _run(store, work, *args):
    try:
        return await store.workers.run(work, *args)
    except OtaBusy:
        raise web.HTTPServiceUnavailable(headers={"Retry-After": "1"}) from None


async def _notify_poll(store, device):
    connections = await _run(store, _live_ota_connections, store, device)
    if not connections:
        return False

    async def notify(conn):
        try:
            await asyncio.wait_for(conn.websocket.send(json.dumps({"type": "ota", "op": "check"})), timeout=1)
        except (ConnectionClosed, OSError, asyncio.TimeoutError):
            return False
        return True

    return any(await asyncio.gather(*(notify(conn) for conn in connections)))


def register(app, store, body_key):
    upload_slot = asyncio.Lock()

    async def view(request):
        result = await _run(store, store.view)
        return web.json_response(result)

    async def upload(request):
        async with upload_slot:
            blob = await read_bundle(request)
            try:
                release = await _run(store, store.upload, blob)
            except Conflict:
                return web.json_response({"error": "Ehhez a verzióhoz már tartozik egy másik csomag."}, status=409)
            except ValueError:
                return web.json_response({"error": "A csomag, az aláírás vagy az aláírókulcs érvénytelen."}, status=400)
        return web.json_response({"release": release})

    async def reverify(request):
        sha = release_sha(request.match_info["sha"])
        try:
            await _run(store, store.reverify, sha)
        except (ValueError, OSError):
            return web.json_response({"error": "A kiadás vagy az aláírókulcs ellenőrzése sikertelen."}, status=400)
        return web.json_response({"ok": True})

    async def revoke(request):
        sha = release_sha(request.match_info["sha"])
        try:
            await _run(store, store.revoke, sha)
        except ValueError:
            raise web.HTTPNotFound() from None
        return web.json_response({"ok": True})

    async def reenable_key(request):
        try:
            await _run(store, store.reenable_key, request.match_info["key_id"])
        except (ValueError, OSError):
            return web.json_response({"error": "Az aláírókulcs újbóli engedélyezése sikertelen."}, status=400)
        return web.json_response({"ok": True})

    async def channel(request):
        body = request[body_key]
        board, name, sha = body["board"], body["channel"], release_sha(body["sha"])
        if request.method == "POST":
            preview = await _run(store, store.channel_preview, board, name, sha)
            return web.json_response(preview)
        try:
            await _run(store, store.set_channel, board, name, sha, body["confirmation"])
        except Conflict:
            return web.json_response({"error": "A hozzárendelés megváltozott. Ellenőrizd újra az érintett robotokat."},
                                     status=409)
        return web.json_response({"ok": True})

    async def device(request):
        body = request[body_key]
        device_id = households.normalize(request.match_info["device_id"])
        if not await _run(store, store.known, device_id):
            raise web.HTTPNotFound()
        action = request.match_info["action"]
        if action == "policy":
            await _run(
                store, store.policy, device_id, body["enabled"], body["channel"], release_sha(body["pin"]),
                body.get("board", BOARD), body.get("allow_downgrade", False),
            )
        elif action == "offer-now":
            await _run(store, store.offer_now, device_id)
            return web.json_response({"ok": True, "notified": await _notify_poll(store, device_id)})
        elif action == "bootstrap":
            await _run(store, store.bootstrap, device_id, release_sha(body["sha"]))
        else:
            raise web.HTTPNotFound()
        return web.json_response({"ok": True})

    app.router.add_get("/api/ota", view)
    if store is not None:
        app.router.add_post(UPLOAD_PATH, upload)
        app.router.add_put("/api/ota/releases/{sha}/reverify", reverify)
        app.router.add_put("/api/ota/releases/{sha}/revoke", revoke)
        app.router.add_put("/api/ota/keys/{key_id}/reenable", reenable_key)
        app.router.add_post("/api/ota/channel", channel)
        app.router.add_put("/api/ota/channel", channel)
        app.router.add_put("/api/ota/devices/{device_id}/{action}", device)
