"""Public OTA HTTP routes. The legacy bootstrap GET uses its short-lived bearer URL."""

import asyncio
import json
import logging
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from aiohttp import web

from core import households
from core.demo import reserved_identity
from core.device_auth import _client_ip, _trusted_proxies, device_auth, single_header
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.release import SHA256, VerifiedImage, unique_object
from core.ota.store import BOOTSTRAP_TOKEN, validate_report

NO_STORE = {"Cache-Control": "no-store"}
MAX_REPORT = 4096
MAX_TRANSFERS = 2
BOOTSTRAP_IP_LIMIT = 10
BOOTSTRAP_IP_WINDOW = 60
MAX_TRACKED_SOURCES = 4096
log = logging.getLogger(__name__)


class OtaHttp:
    def __init__(self, config, store):
        self.config = config
        self.store = store
        self._transfers = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._active_sources = set()
        self._source_windows = OrderedDict()
        self._trusted_proxies = _trusted_proxies(config)
        self._workers = ThreadPoolExecutor(max_workers=MAX_TRANSFERS, thread_name_prefix="ota-transfer")

    def register(self, app):
        if (self.config.get("ota") or {}).get("enabled") is not True:
            return
        app.on_cleanup.append(self._close)
        app.router.add_get(PREFIX + "/check", self.check, allow_head=False)
        app.router.add_get(PREFIX + r"/images/{sha}.bin", self.image, allow_head=False)
        app.router.add_post(PREFIX + "/report", self.report)
        app.router.add_get(BOOTSTRAP_PREFIX + r"{token}.bin", self.bootstrap, allow_head=False)

    async def _close(self, app):
        # A cancelled request can still own an in-flight reservation and its worker.
        await self._idle.wait()
        await asyncio.to_thread(self._workers.shutdown)

    async def _device(self, request):
        device = single_header(request.headers, "Device-Id")
        if not device or reserved_identity(request):
            raise web.HTTPUnauthorized(headers=NO_STORE)
        allowed = await asyncio.to_thread(self.store.known, device)
        decision = await asyncio.to_thread(
            device_auth.check, self.config, "http:" + request.path, request.headers, device, request.remote,
            allowed=allowed,
        )
        if decision.status != 200:
            headers = dict(NO_STORE)
            if decision.retry_after:
                headers["Retry-After"] = str(decision.retry_after)
            error = web.HTTPTooManyRequests if decision.status == 429 else web.HTTPUnauthorized
            raise error(headers=headers)
        return households.normalize(device)

    async def check(self, request):
        device = await self._device(request)
        assignment = await asyncio.to_thread(self.store.assignment, device)
        return web.json_response({"schema": 1, "assignment": assignment}, headers=NO_STORE)

    @staticmethod
    def _no_range(request):
        if "Range" in request.headers:
            raise web.HTTPRequestRangeNotSatisfiable(headers=NO_STORE)

    async def image(self, request):
        device = await self._device(request)
        self._no_range(request)
        sha = request.match_info["sha"]
        if not SHA256.fullmatch(sha):
            raise web.HTTPNotFound(headers=NO_STORE)
        return await self._download(request, device=device, sha=sha)

    async def report(self, request):
        device = await self._device(request)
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
        token = request.match_info["token"]
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            raise web.HTTPNotFound(headers=NO_STORE)
        self._no_range(request)
        source = _client_ip(request.headers, request.remote, self._trusted_proxies) or "unknown"
        self._limit_bootstrap(source)
        return await self._download(request, token=token, source=source)

    def _limit_bootstrap(self, source):
        now = time.monotonic()
        while self._source_windows:
            _, oldest = next(iter(self._source_windows.items()))
            if oldest[0] > now:
                break
            self._source_windows.popitem(last=False)
        if source not in self._source_windows:
            if len(self._source_windows) >= MAX_TRACKED_SOURCES:
                raise self._busy(BOOTSTRAP_IP_WINDOW)
            self._source_windows[source] = [now + BOOTSTRAP_IP_WINDOW, 0]
        window = self._source_windows[source]
        if window[1] >= BOOTSTRAP_IP_LIMIT:
            raise self._busy(max(1, int(window[0] - now + 1)))
        window[1] += 1

    @staticmethod
    def _busy(seconds=1):
        return web.HTTPTooManyRequests(headers={**NO_STORE, "Retry-After": str(seconds)})

    def _prepare_image(self, device, sha, token):
        digest = None
        if token is not None:
            reservation = self.store.reserve_bootstrap(token)
            if not reservation:
                return None
            digest, image = reservation
        else:
            image = self.store.image_for(device, sha)
        if not image:
            return None
        try:
            return VerifiedImage(*image), digest
        except (OSError, ValueError):
            if digest is not None:
                self.store.finish_bootstrap(digest, False)
            return None

    def _dispose(self, opened, success):
        image, digest = opened
        try:
            image.close()
        finally:
            if digest is not None:
                self.store.finish_bootstrap(digest, success)

    def _release_admission(self, source):
        self._transfers -= 1
        if source is not None:
            self._active_sources.remove(source)
        if self._transfers == 0:
            self._idle.set()

    def _finish_transfer(self, loop, opened, success, source):
        if opened is None:
            self._release_admission(source)
            return None
        job = loop.run_in_executor(self._workers, self._dispose, opened, success)

        def release(finished):
            self._release_admission(source)
            if not finished.cancelled() and finished.exception() is not None:
                log.error("OTA transfer cleanup failed (%s)", type(finished.exception()).__name__)

        job.add_done_callback(release)
        return job

    async def _download(self, request, *, device=None, sha=None, token=None, source=None):
        if self._transfers >= MAX_TRANSFERS or source in self._active_sources:
            raise self._busy()
        self._transfers += 1
        self._idle.clear()
        if source is not None:
            self._active_sources.add(source)
        loop = asyncio.get_running_loop()
        opened = None
        success = delegated_cleanup = False
        try:
            job = loop.run_in_executor(self._workers, self._prepare_image, device, sha, token)
            try:
                opened = await asyncio.shield(job)
            except asyncio.CancelledError:
                # The worker may finish hashing and acquire a reservation after a disconnect.
                delegated_cleanup = True

                def abandon(finished):
                    result = None if finished.cancelled() or finished.exception() is not None else finished.result()
                    self._finish_transfer(loop, result, False, source)

                job.add_done_callback(abandon)
                raise
            if opened is None:
                raise web.HTTPNotFound(headers=NO_STORE)
            image, _ = opened
            headers = {**NO_STORE, "Content-Type": "application/octet-stream"}
            if token is not None:
                headers["Referrer-Policy"] = "no-referrer"
            response = web.StreamResponse(headers=headers)
            response.content_length = image.size
            try:
                await asyncio.wait_for(self._send_image(request, response, image), timeout=60)
                success = True
            except (OSError, ValueError, asyncio.TimeoutError):
                if request.transport is not None:
                    request.transport.close()
            return response
        finally:
            if not delegated_cleanup:
                cleanup = self._finish_transfer(loop, opened, success, source)
                if cleanup is not None:
                    await asyncio.shield(cleanup)

    async def _send_image(self, request, response, image):
        await response.prepare(request)
        loop = asyncio.get_running_loop()
        while image.remaining:
            chunk = await loop.run_in_executor(self._workers, image.read_chunk)
            await response.write(chunk)
        await response.write_eof()
