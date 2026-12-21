"""Public OTA HTTP routes. The legacy bootstrap GET uses its short-lived bearer URL."""

import asyncio
import json

from aiohttp import web

from core import households
from core.demo import reserved_identity
from core.device_auth import device_auth, single_header
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.release import SHA256, unique_object
from core.ota.store import validate_report

NO_STORE = {"Cache-Control": "no-store"}
MAX_REPORT = 4096


class OtaHttp:
    def __init__(self, config, store):
        self.config = config
        self.store = store

    def register(self, app):
        app.router.add_get(PREFIX + "/check", self.check, allow_head=False)
        app.router.add_get(PREFIX + r"/images/{sha}.bin", self.image, allow_head=False)
        app.router.add_post(PREFIX + "/report", self.report)
        app.router.add_get(BOOTSTRAP_PREFIX + r"{token}.bin", self.bootstrap, allow_head=False)

    def _device(self, request):
        device = single_header(request.headers, "Device-Id")
        if not device or reserved_identity(request):
            raise web.HTTPUnauthorized(headers=NO_STORE)
        if not self.store.known(device):
            raise web.HTTPForbidden(headers=NO_STORE)
        decision = device_auth.check(self.config, "http:" + request.path, request.headers, device, request.remote)
        if decision.status != 200:
            headers = dict(NO_STORE)
            if decision.retry_after:
                headers["Retry-After"] = str(decision.retry_after)
            error = {429: web.HTTPTooManyRequests, 403: web.HTTPForbidden}.get(decision.status, web.HTTPUnauthorized)
            raise error(headers=headers)
        return households.normalize(device)

    async def check(self, request):
        device = self._device(request)
        assignment = await asyncio.to_thread(self.store.assignment, device)
        return web.json_response({"schema": 1, "assignment": assignment}, headers=NO_STORE)

    @staticmethod
    def _no_range(request):
        if "Range" in request.headers:
            raise web.HTTPRequestRangeNotSatisfiable(headers=NO_STORE)

    @staticmethod
    async def _read_image(image):
        if not image:
            raise web.HTTPNotFound(headers=NO_STORE)
        path, size = image
        try:
            contents = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            raise web.HTTPNotFound(headers=NO_STORE) from None
        if len(contents) != size:
            raise web.HTTPNotFound(headers=NO_STORE)
        return contents

    async def image(self, request):
        device = self._device(request)
        self._no_range(request)
        sha = request.match_info["sha"]
        if not SHA256.fullmatch(sha):
            raise web.HTTPNotFound(headers=NO_STORE)
        image = await asyncio.to_thread(self.store.image_for, device, sha)
        return web.Response(body=await self._read_image(image), content_type="application/octet-stream", headers=NO_STORE)

    async def report(self, request):
        device = self._device(request)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(headers=NO_STORE)
        try:
            body = await request.clone(client_max_size=MAX_REPORT).read()
            event = validate_report(json.loads(body, object_pairs_hook=unique_object))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise web.HTTPBadRequest(headers=NO_STORE) from None
        await asyncio.to_thread(self.store.report, device, event)
        return web.json_response({"ok": True}, headers=NO_STORE)

    async def bootstrap(self, request):
        self._no_range(request)
        # Reserve synchronously so cancellation cannot strand an in-flight reservation.
        reservation = self.store.reserve_bootstrap(request.match_info["token"])
        if not reservation:
            raise web.HTTPNotFound(headers=NO_STORE)
        digest, image = reservation
        success = False
        try:
            body = await self._read_image(image)
            response = web.StreamResponse(headers={**NO_STORE, "Referrer-Policy": "no-referrer",
                                                   "Content-Type": "application/octet-stream"})
            response.content_length = len(body)
            try:
                await asyncio.wait_for(self._send_bootstrap(request, response, body), timeout=60)
                success = True
            except (ConnectionError, asyncio.TimeoutError):
                if request.transport is not None:
                    request.transport.close()
            return response
        finally:
            self.store.finish_bootstrap(digest, success)

    @staticmethod
    async def _send_bootstrap(request, response, body):
        await response.prepare(request)
        for start in range(0, len(body), 64 * 1024):
            await response.write(body[start:start + 64 * 1024])
        await response.write_eof()
