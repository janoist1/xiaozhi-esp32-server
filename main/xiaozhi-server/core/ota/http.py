"""Public OTA HTTP routes. The legacy bootstrap GET uses its short-lived bearer URL."""

import asyncio
import json
import logging
import time
from collections import OrderedDict

from aiohttp import web

from core import households
from core.demo import reserved_identity
from core.device_auth import _client_ip, _trusted_proxies, device_auth, header_values, single_header
from core.log_privacy import private_logs
from core.ota import BOOTSTRAP_PREFIX, PREFIX
from core.ota.release import SHA256, VerifiedImage, unique_object
from core.ota.store import BOOTSTRAP_TOKEN, validate_report
from core.ota.workers import OtaBusy, OtaWorkers

NO_STORE = {"Cache-Control": "no-store"}
MAX_REPORT = 4096
MAX_REPORTS = 8
MAX_TRANSFERS = 2
BOOTSTRAP_IP_LIMIT = 10
UNVERIFIED_IP_LIMIT = 10
SOURCE_WINDOW = 60
MAX_TRACKED_SOURCES = 4096
log = logging.getLogger(__name__)


class OtaHttp:
    def __init__(self, config, store):
        self.config = config
        self.store = store
        self._transfers = 0
        self._reports = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._active_sources = set()
        self._bootstrap_lookups = set()
        self._bootstrap_workers = None
        self._bootstrap_windows = OrderedDict()
        self._unverified_windows = OrderedDict()
        self._trusted_proxies = _trusted_proxies(config)
        self._active_sends = {}
        self._monitor = None

    def register(self, app):
        if (self.config.get("ota") or {}).get("enabled") is not True:
            return
        self._bootstrap_workers = OtaWorkers(max_workers=1, max_pending=1, thread_name_prefix="ota-bootstrap")
        app.on_startup.append(self._start)
        app.on_cleanup.append(self._close)
        app.router.add_get(PREFIX + "/check", self.check, allow_head=False)
        app.router.add_get(PREFIX + r"/images/{sha}.bin", self.image, allow_head=False)
        app.router.add_post(PREFIX + "/report", self.report)
        app.router.add_get(BOOTSTRAP_PREFIX + r"{token}.bin", self.bootstrap, allow_head=False)

    async def _start(self, app):
        await self.store.workers.run(self.store.scan_revocations)
        self._monitor = asyncio.create_task(self._watch_keys())

    async def _close(self, app):
        if self._monitor is not None:
            self._monitor.cancel()
            await asyncio.gather(self._monitor, return_exceptions=True)
        # A cancelled request can still own an in-flight reservation and its worker.
        await self._idle.wait()
        if self._bootstrap_workers is not None:
            self._bootstrap_workers.close()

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
                active = tuple(self._active_sends.items())
                invalid = await self.store.workers.run(self._invalid_senders, active)
            except OtaBusy:
                # The sender also checks trust before reading each chunk.
                continue
            except Exception as exc:
                log.error("OTA trust scan failed (%s)", type(exc).__name__)
                continue
            for sender, transport in invalid:
                if not sender.done():
                    if transport is not None:
                        transport.abort()
                    sender.cancel()

    def _invalid_senders(self, active):
        revoked = self.store.scan_revocations()
        return [(sender, transport) for sender, (grant, transport) in active
                if grant.sha in revoked or not self.store.transfer_allowed(grant)]

    def _source(self, request):
        return _client_ip(request.headers, request.remote, self._trusted_proxies) or "unknown"

    def _device(self, request):
        raw = single_header(request.headers, "Device-Id")
        client = single_header(request.headers, "Client-Id")
        device = households.normalize(raw)
        if not device or not client or not client.strip() or reserved_identity(request):
            raise web.HTTPUnauthorized(headers=NO_STORE)
        if not single_header(request.headers, "Device-Auth"):
            self._limit_source(self._unverified_windows, self._source(request), UNVERIFIED_IP_LIMIT)
            raise web.HTTPUnauthorized(headers=NO_STORE)

        # Verify against the in-memory key snapshot. Only verified proofs reach the worker
        # for the live allowlist and store. Keep the inline path free of logging I/O.
        private = private_logs.set(True)
        try:
            decision = device_auth.check(self.config, "http:" + request.path, request.headers,
                                         device, request.remote)
        finally:
            private_logs.reset(private)
        if decision.status == 200:
            return device
        if decision.status == 429:
            headers = dict(NO_STORE)
            if decision.retry_after:
                headers["Retry-After"] = str(decision.retry_after)
            raise web.HTTPTooManyRequests(headers=headers)
        self._limit_source(self._unverified_windows, self._source(request), UNVERIFIED_IP_LIMIT)
        raise web.HTTPUnauthorized(headers=NO_STORE)

    def _work_for(self, device, work, *args, **kwargs):
        if not self.store.known(device):
            raise web.HTTPUnauthorized(headers=NO_STORE)
        return work(*args, **kwargs)

    @staticmethod
    def _unavailable():
        return web.HTTPServiceUnavailable(headers={**NO_STORE, "Retry-After": "1"})

    async def _run(self, work, *args, **kwargs):
        try:
            return await self.store.workers.run(work, *args, **kwargs)
        except OtaBusy:
            raise self._unavailable() from None

    async def check(self, request):
        reported = header_values(request.headers, "Device-Version")
        observation = self.store.next_observation() if reported else None
        device = self._device(request)
        assignment = await self._run(
            self._work_for, device, self.store.assignment, device,
            observed_version=reported[0] if len(reported) == 1 else None,
            observation=observation, require_fresh=True,
        )
        return web.json_response({"schema": 1, "assignment": assignment}, headers=NO_STORE)

    @staticmethod
    def _no_range(request):
        if "Range" in request.headers:
            raise web.HTTPRequestRangeNotSatisfiable(headers=NO_STORE)

    async def image(self, request):
        sha = request.match_info["sha"]
        if not SHA256.fullmatch(sha):
            raise web.HTTPNotFound(headers=NO_STORE)
        self._no_range(request)
        device = self._device(request)
        return await self._download(request, device=device, sha=sha)

    async def report(self, request):
        device = self._device(request)
        if self._reports >= MAX_REPORTS:
            raise self._unavailable()
        self._reports += 1
        try:
            with self.store.workers.reserve() as run:
                return await self._report(request, device, run)
        except OtaBusy:
            raise self._unavailable() from None
        finally:
            self._reports -= 1

    async def _report(self, request, device, run):
        # Carry out invalidation before returning a rejection. A missing or unreadable
        # running version cannot preserve an arm.
        if request.content_type != "application/json":
            await run(self._work_for, device, self.store.invalidate_bootstrap, device)
            raise web.HTTPUnsupportedMediaType(headers=NO_STORE)
        payload = None
        try:
            if request.content_length is not None and request.content_length > MAX_REPORT:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_REPORT, actual_size=request.content_length)
            body = await asyncio.wait_for(request.clone(client_max_size=MAX_REPORT).read(), timeout=5)
            payload = json.loads(body, object_pairs_hook=unique_object)
            event = validate_report(payload)
        except web.HTTPRequestEntityTooLarge as exc:
            await run(self._work_for, device, self.store.invalidate_bootstrap, device)
            exc.headers.update(NO_STORE)
            raise
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, asyncio.TimeoutError):
            reported = payload.get("running") if isinstance(payload, dict) else None
            await run(self._work_for, device, self.store.invalidate_bootstrap, device, reported)
            raise web.HTTPBadRequest(headers=NO_STORE) from None
        await run(self._work_for, device, self.store.report, device, event)
        return web.json_response({"ok": True}, headers=NO_STORE)

    async def bootstrap(self, request):
        token = request.match_info["token"]
        if not BOOTSTRAP_TOKEN.fullmatch(token):
            raise web.HTTPNotFound(headers=NO_STORE)
        self._no_range(request)
        source = self._source(request)
        self._limit_source(self._bootstrap_windows, source, BOOTSTRAP_IP_LIMIT)
        if not self.store.bootstrap_candidate(token):
            raise web.HTTPNotFound(headers=NO_STORE)
        if source in self._bootstrap_lookups or source in self._active_sources:
            raise self._busy()
        self._bootstrap_lookups.add(source)
        try:
            if not await self._bootstrap_workers.run(self.store.bootstrap_valid, token):
                raise web.HTTPNotFound(headers=NO_STORE)
        except OtaBusy:
            raise self._unavailable() from None
        finally:
            self._bootstrap_lookups.remove(source)
        return await self._download(request, token=token, source=source)

    def _limit_source(self, windows, source, limit):
        now = time.monotonic()
        while windows:
            _, oldest = next(iter(windows.items()))
            if oldest[0] > now:
                break
            windows.popitem(last=False)
        if source not in windows:
            if len(windows) >= MAX_TRACKED_SOURCES:
                raise self._busy(SOURCE_WINDOW)
            windows[source] = [now + SOURCE_WINDOW, 0]
        window = windows[source]
        if window[1] >= limit:
            raise self._busy(max(1, int(window[0] - now + 1)))
        window[1] += 1

    @staticmethod
    def _busy(seconds=1):
        return web.HTTPTooManyRequests(headers={**NO_STORE, "Retry-After": str(seconds)})

    def _prepare_image(self, device, sha, token):
        if token is not None:
            reservation = self.store.reserve_bootstrap(token)
        else:
            reservation = self._work_for(device, self.store.image_for, device, sha)
        if not reservation:
            return None
        grant, image = reservation
        try:
            return VerifiedImage(*image), grant
        except (OSError, ValueError):
            if grant.digest is not None:
                self.store.finish_bootstrap(grant.digest, False)
            return None

    def _dispose(self, opened, success):
        image, grant = opened
        try:
            image.close()
        finally:
            if grant.digest is not None and self.store.finish_bootstrap(grant.digest, success) is False:
                log.error("OTA bootstrap download accounting pending")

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
        _, grant = opened
        workers = self._bootstrap_workers if grant.digest is not None else self.store.workers
        job = workers.submit(self._dispose, opened, success, essential=True)

        def release(finished):
            self._release_admission(source)
            if not finished.cancelled() and finished.exception() is not None:
                log.error("OTA transfer cleanup failed (%s)", type(finished.exception()).__name__)

        job.add_done_callback(release)
        return job

    async def _download(self, request, *, device=None, sha=None, token=None, source=None):
        if source is not None and source in self._active_sources:
            raise self._busy()
        if self._transfers >= MAX_TRANSFERS:
            raise self._unavailable()
        self._transfers += 1
        self._idle.clear()
        if source is not None:
            self._active_sources.add(source)
        opened = None
        success = delegated_cleanup = False
        workers = self._bootstrap_workers if token is not None else self.store.workers
        try:
            try:
                job = workers.submit(self._prepare_image, device, sha, token)
            except OtaBusy:
                raise self._unavailable() from None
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
            image, grant = opened
            if not await self._run(self.store.transfer_allowed, grant):
                raise web.HTTPNotFound(headers=NO_STORE)
            headers = {**NO_STORE, "Content-Type": "application/octet-stream"}
            if token is not None:
                headers["Referrer-Policy"] = "no-referrer"
            response = web.StreamResponse(headers=headers)
            response.content_length = image.size
            sender = asyncio.create_task(self._send_image(request, response, image, grant))
            self._active_sends[sender] = (grant, request.transport)
            try:
                await asyncio.wait_for(sender, timeout=60)
            except (OSError, ValueError, asyncio.TimeoutError):
                if request.transport is not None:
                    request.transport.abort()
            finally:
                success = sender.done() and not sender.cancelled() and sender.exception() is None
                del self._active_sends[sender]
            return response
        finally:
            if not delegated_cleanup:
                cleanup = self._finish_transfer(opened, success, source)
                if cleanup is not None:
                    await asyncio.shield(cleanup)

    async def _send_image(self, request, response, image, grant):
        await response.prepare(request)
        while image.remaining:
            # At most two transfers can submit one continuation apiece, even at capacity.
            chunk = await self.store.workers.run(self._read_trusted_chunk, image, grant, essential=True)
            await response.write(chunk)
        if not await self.store.workers.run(self.store.transfer_allowed, grant, essential=True):
            raise ValueError("OTA transfer authorization revoked")
        await response.write_eof()

    def _read_trusted_chunk(self, image, grant):
        if not self.store.transfer_allowed(grant):
            raise ValueError("OTA transfer authorization revoked")
        return image.read_chunk()
