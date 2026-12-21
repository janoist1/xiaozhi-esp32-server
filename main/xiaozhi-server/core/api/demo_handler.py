"""Public ticket endpoint. No shared handler defaults, cookies or CORS."""

import asyncio

from aiohttp import web

from core.demo import IDENTITY, MINT_PATH, headers_of, parse_object, private_logs, reserved_query
from core.demo.admission import Denied


def _response(status, body):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    if "retry_after_s" in body:
        headers["Retry-After"] = str(body["retry_after_s"])
    if status == 405:
        headers["Allow"] = "POST"
    response = web.json_response(body, status=status, headers=headers)
    if status in (408, 413, 503):
        response.force_close()
    return response


def _error(exc, service):
    body = {"status": "busy" if exc.retry else "error", "reason": exc.reason}
    if exc.retry:
        body["retry_after_s"] = exc.retry
    if exc.reason == "challenge_required":
        body["site_key"] = service.settings.turnstile.site_key
    service.counts["denied", exc.reason] += 1
    return _response(exc.status, body)


class DemoHandler:
    def __init__(self, service):
        self.service = service

    def register(self, app):
        if not self.service.settings.enabled:
            return

        @web.middleware
        async def method(request, handler):
            if request.method != "POST" and request.path == MINT_PATH:
                return _error(Denied(405, "method"), self.service)
            return await handler(request)

        app.middlewares.append(method)
        app.router.add_post(MINT_PATH, self.handle_post)

    async def handle_post(self, request):
        marker = private_logs.set(True)
        try:
            service = self.service
            service.check_enabled()
            if service.minting >= service.settings.max_mints:
                raise Denied(503, "full", 1)
            service.minting += 1
            try:
                source = service.check_rate(request.remote, request.headers)
                try:
                    body = await asyncio.wait_for(self._body(request), service.settings.body_timeout_s)
                except asyncio.TimeoutError:
                    raise Denied(408, "timeout") from None
                await service.challenge(body)
                return _response(201, await service.mint(source))
            finally:
                service.minting -= 1
        except Denied as exc:
            return _error(exc, self.service)
        except Exception:
            return _error(Denied(503, "unavailable", 60), self.service)
        finally:
            private_logs.reset(marker)

    async def _body(self, request):
        headers = {}
        for name, value in headers_of(request.headers):
            key = name.lower().replace("_", "-")
            if key in IDENTITY or key in headers:
                raise Denied(400, "invalid_request")
            headers[key] = value
        if (headers.get("origin") != self.service.settings.origin
                or headers.get("sec-fetch-site", "").lower() == "cross-site"):
            raise Denied(403, "origin")
        if request.query_string:
            raise Denied(400, "invalid_request")
        if request.content_type != "application/json" or "content-encoding" in headers:
            raise Denied(415, "media_type")
        if (request.content_length or 0) > 4096:
            raise Denied(413, "too_large")
        data = bytearray()
        try:
            while chunk := await request.content.read(4097 - len(data)):
                data.extend(chunk)
                if len(data) > 4096:
                    raise Denied(413, "too_large")
            return parse_object(data.decode("utf-8"))
        except (ValueError, RecursionError):
            raise Denied(400, "invalid_request") from None


class AccessLogger(web.AccessLogger):
    def log(self, request, response, time):
        if not request.path.startswith("/board/") and request.path != MINT_PATH and not reserved_query(request.raw_path):
            super().log(request, response, time)
