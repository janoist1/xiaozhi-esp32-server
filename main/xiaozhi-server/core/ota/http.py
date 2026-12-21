"""Public OTA HTTP routes. The legacy bootstrap GET uses its short-lived bearer URL."""

import asyncio
import json
import logging
import time
from collections import Counter, OrderedDict
from contextlib import contextmanager
from functools import wraps

from aiohttp import web

from core import households
from core.demo import reserved_identity
from core.device_auth import _client_ip, _trusted_proxies, device_auth, header_values, single_header
from core.log_privacy import private_logs
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.release import SHA256, VerifiedImage, unique_object
from core.ota.store import BOOTSTRAP_TOKEN, validate_report
from core.ota.workers import OtaBusy

NO_STORE = {"Cache-Control": "no-store"}
MAX_REPORT = 4096
MAX_TRANSFERS = 2
MAX_REQUESTS = 8
MAX_REQUESTS_PER_IP = 3
MAX_REQUESTS_PER_DEVICE = 2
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
        self._requests = 0
        self._requests_by_ip = Counter()
        self._requests_by_device = Counter()
        self._active_sends = {}
        self._monitor = None

    def register(self, app):
        if (self.config.get("ota") or {}).get("enabled") is not True:
            return
        app.on_startup.append(self._start)
        app.on_cleanup.append(self._close)
        app.router.add_get(PREFIX + "/check", self._admitted(self.check), allow_head=False)
        app.router.add_get(PREFIX + r"/images/{sha}.bin", self._admitted(self.image), allow_head=False)
        app.router.add_post(PREFIX + "/report", self._admitted(self.report))
        app.router.add_get(BOOTSTRAP_PREFIX + r"{token}.bin", self._admitted(self.bootstrap, bootstrap=True),
                           allow_head=False)

    async def _start(self, app):
        await self.store.workers.run(self.store.scan_revocations)
        self._monitor = asyncio.create_task(self._watch_keys())

    async def _close(self, app):
        if self._monitor is not None:
            self._monitor.cancel()
            await asyncio.gather(self._monitor, return_exceptions=True)
        # A cancelled request can still own an in-flight reservation and its worker.
        await self._idle.wait()

    async def _watch_keys(self):
        loop = asyncio.get_running_loop()
        while True:
            tick = loop.create_future()
            timer = loop.call_later(0.25 if self._active_sends else 1, tick.set_result, None)
            try:
                await tick
            finally:
                timer.cancel()
            try:
                revoked = await self.store.workers.run(self.store.scan_revocations)
            except OtaBusy:
                # The sender also checks trust before reading each chunk.
                continue
            except Exception as exc:
                log.error("OTA trust scan failed (%s)", type(exc).__name__)
                continue
            for sender, (sha, transport) in tuple(self._active_sends.items()):
                if sha in revoked and not sender.done():
                    if transport is not None:
                        transport.abort()
                    sender.cancel()

    def _source(self, request):
        return _client_ip(request.headers, request.remote, self._trusted_proxies) or "unknown"

    @contextmanager
    def _admission(self, source, device):
        if (self._requests >= MAX_REQUESTS or self._requests_by_ip[source] >= MAX_REQUESTS_PER_IP
                or device and self._requests_by_device[device] >= MAX_REQUESTS_PER_DEVICE):
            raise self._busy()
        self._requests += 1
        self._requests_by_ip[source] += 1
        if device:
            self._requests_by_device[device] += 1
        try:
            yield
        finally:
            self._requests -= 1
            self._requests_by_ip[source] -= 1
            if not self._requests_by_ip[source]:
                del self._requests_by_ip[source]
            if device:
                self._requests_by_device[device] -= 1
                if not self._requests_by_device[device]:
                    del self._requests_by_device[device]

    def _admitted(self, handler, *, bootstrap=False):
        @wraps(handler)
        async def route(request):
            device = None
            if not bootstrap:
                raw = single_header(request.headers, "Device-Id")
                if not raw or reserved_identity(request):
                    raise web.HTTPUnauthorized(headers=NO_STORE)
                device = households.normalize(raw)
            source = self._source(request)
            try:
                with self._admission(source, device):
                    return await handler(request, source if bootstrap else device)
            except OtaBusy:
                raise self._busy() from None
        return route

    def _auth_decision(self, scope, headers, device, remote):
        scopes = self.store.scopes
        private = private_logs.set(bool(scopes and scopes.private_device(device)))
        try:
            allowed = self.store.known(device)
            return device_auth.check(self.config, scope, headers, device, remote, allowed=allowed)
        finally:
            private_logs.reset(private)

    async def _device(self, request, device):
        decision = await self.store.workers.run(
            self._auth_decision, "http:" + request.path, request.headers, device, request.remote
        )
        if decision.status != 200:
            headers = dict(NO_STORE)
            if decision.retry_after:
                headers["Retry-After"] = str(decision.retry_after)
            error = web.HTTPTooManyRequests if decision.status == 429 else web.HTTPUnauthorized
            raise error(headers=headers)

    async def check(self, request, device):
        reported = header_values(request.headers, "Device-Version")
        observation = self.store.next_observation() if reported else None
        await self._device(request, device)
        assignment = await self.store.workers.run(
            self.store.assignment, device, observed_version=reported[0] if len(reported) == 1 else None,
            observation=observation,
        )
        return web.json_response({"schema": 1, "assignment": assignment}, headers=NO_STORE)

    @staticmethod
    def _no_range(request):
        if "Range" in request.headers:
            raise web.HTTPRequestRangeNotSatisfiable(headers=NO_STORE)

    async def image(self, request, device):
        await self._device(request, device)
        self._no_range(request)
        sha = request.match_info["sha"]
        if not SHA256.fullmatch(sha):
            raise web.HTTPNotFound(headers=NO_STORE)
        return await self._download(request, device=device, sha=sha)

    async def report(self, request, device):
        await self._device(request, device)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(headers=NO_STORE)
        payload = None
        try:
            body = await asyncio.wait_for(request.clone(client_max_size=MAX_REPORT).read(), timeout=5)
            payload = json.loads(body, object_pairs_hook=unique_object)
            event = validate_report(payload)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, asyncio.TimeoutError):
            reported = payload.get("running") if isinstance(payload, dict) else None
            await self.store.workers.run(self.store.invalidate_bootstrap, device, reported)
            raise web.HTTPBadRequest(headers=NO_STORE) from None
        await self.store.workers.run(self.store.report, device, event)
        return web.json_response({"ok": True}, headers=NO_STORE)

    async def bootstrap(self, request, source):
        token = request.match_info["token"]
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            raise web.HTTPNotFound(headers=NO_STORE)
        self._no_range(request)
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

    def _finish_transfer(self, opened, success, source):
        if opened is None:
            self._release_admission(source)
            return None
        job = self.store.workers.submit(self._dispose, opened, success, essential=True)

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
        opened = None
        success = delegated_cleanup = False
        try:
            job = self.store.workers.submit(self._prepare_image, device, sha, token)
            try:
                opened = await asyncio.shield(job)
            except asyncio.CancelledError:
                # The worker may finish hashing and acquire a reservation after a disconnect.
                delegated_cleanup = True

                def abandon(finished):
                    result = None if finished.cancelled() or finished.exception() is not None else finished.result()
                    self._finish_transfer(result, False, source)

                job.add_done_callback(abandon)
                raise
            if opened is None:
                raise web.HTTPNotFound(headers=NO_STORE)
            image, _ = opened
            if not await self.store.workers.run(self.store.release_trusted, image.sha256):
                raise web.HTTPNotFound(headers=NO_STORE)
            headers = {**NO_STORE, "Content-Type": "application/octet-stream"}
            if token is not None:
                headers["Referrer-Policy"] = "no-referrer"
            response = web.StreamResponse(headers=headers)
            response.content_length = image.size
            sender = asyncio.create_task(self._send_image(request, response, image))
            self._active_sends[sender] = (image.sha256, request.transport)
            try:
                await asyncio.wait_for(sender, timeout=60)
                success = True
            except (OSError, ValueError, OtaBusy, asyncio.TimeoutError):
                if request.transport is not None:
                    request.transport.abort()
            finally:
                del self._active_sends[sender]
            return response
        finally:
            if not delegated_cleanup:
                cleanup = self._finish_transfer(opened, success, source)
                if cleanup is not None:
                    await asyncio.shield(cleanup)

    async def _send_image(self, request, response, image):
        await response.prepare(request)
        while image.remaining:
            chunk = await self.store.workers.run(self._read_trusted_chunk, image)
            await response.write(chunk)
        if not await self.store.workers.run(self.store.release_trusted, image.sha256):
            raise ValueError("OTA release revoked during transfer")
        await response.write_eof()

    def _read_trusted_chunk(self, image):
        if not self.store.release_trusted(image.sha256):
            raise ValueError("OTA release revoked during transfer")
        return image.read_chunk()
