"""Authenticated, plain-text departures for the robot's eyes display."""

import asyncio

from aiohttp import web

from core import households
from core.api.robot_privacy import allow_public_logs
from core.auth import AuthManager
from core.device_auth import device_auth, mode, valid_ids
from plugins_func.functions.departures_core import departure_info_line
from plugins_func.functions.get_departures import get_scheduled_departures


class DeparturesLineHandler:
    def __init__(self, config: dict, scopes=None):
        self.scopes = scopes
        self.config = config
        server = config["server"]
        self.auth = AuthManager(
            secret_key=server["auth_key"],
            expire_seconds=server.get("auth", {}).get("expire_seconds"),
        )

    @staticmethod
    def _response(status, line="", stale=False, retry_after=0):
        headers = {"Cache-Control": "private, no-store"}
        if retry_after:
            headers["Retry-After"] = str(retry_after)
        if status != 200:
            return web.Response(status=status, headers=headers)
        headers["X-Departures-Stale"] = "1" if stale else "0"
        return web.Response(text=line, content_type="text/plain", headers=headers)

    async def handle_get(self, request):
        from core.demo import reserved_identity

        device_id = request.headers.get("Device-Id", "")
        client_id = request.headers.get("Client-Id", "")
        active = mode(self.config) != "off"
        if not device_id or not client_id or (active and not valid_ids(request.headers)):
            return self._response(401)
        if reserved_identity(request):
            return self._response(401)
        decision = device_auth.check(
            self.config, "http:/xiaozhi/departures/line", request.headers, device_id,
            request.remote if active else None,
        )
        if decision.status not in (None, 200):
            return self._response(decision.status, retry_after=decision.retry_after)
        if decision.status is None:
            authorization = request.headers.get("Authorization", "")
            if (not client_id or not authorization.startswith("Bearer ")
                    or not self.auth.verify_token(authorization[7:], client_id=client_id, username=device_id)):
                retry = device_auth.legacy_failure(
                    self.config, "http", request.headers, device_id, request.remote if active else None
                )
                return self._response(429 if retry else 401, retry_after=retry)

        # Both signed requests and grace/off bearer requests must authenticate
        # before doing any household I/O. Departures always requires an allowlist.
        denied = 401 if active else 403
        if not households.enabled(self.config):
            return self._response(denied)
        config = self.config
        scope = None
        if self.scopes:
            from core.device_scope import project_config
            scope, private = await asyncio.to_thread(self.scopes.resolve_ota, device_id)
            if not scope:
                return self._response(denied)
            if decision.status == 200 and not private:
                allow_public_logs(request)
            if not scope.policy.allows("http", "departures"):
                return self._response(403)
            config = await asyncio.to_thread(project_config, config, scope)
        elif not await asyncio.to_thread(households.is_known, config, device_id):
            return self._response(denied)
        filters = {}
        for key, value in request.query.items():
            if key not in ("stop", "route") or key in filters or not value or not value.isprintable():
                return self._response(400)
            filters[key] = value
        if len(" ".join(f"{key}={value}" for key, value in filters.items()).encode()) > 48:
            return self._response(400)

        from core.device_scope import private_logs
        token = private_logs.set(private_logs.get() or bool(config.get("_scope_root")))
        try:
            if self.scopes and not await asyncio.to_thread(scope.current):
                return self._response(denied)
            result = await get_scheduled_departures(config, device_id, scope=scope, **filters)
        finally:
            private_logs.reset(token)
        if result is None:
            return self._response(503)
        stale, rows = result
        line = departure_info_line(rows)
        return self._response(200, line, stale) if line else self._response(204)
