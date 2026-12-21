"""Authenticated, plain-text departures for the robot's eyes display."""

from aiohttp import web

from core import households
from core.auth import AuthManager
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
    def _response(status, line="", stale=False):
        headers = {"Cache-Control": "private, no-store"}
        if status != 200:
            return web.Response(status=status, headers=headers)
        headers["X-Departures-Stale"] = "1" if stale else "0"
        return web.Response(text=line, content_type="text/plain", headers=headers)

    async def handle_get(self, request):
        from core.demo import reserved_identity

        if reserved_identity(request):
            return self._response(401)
        device_id = request.headers.get("Device-Id", "")
        client_id = request.headers.get("Client-Id", "")
        authorization = request.headers.get("Authorization", "")
        if (not device_id or not client_id or not authorization.startswith("Bearer ")
                or not self.auth.verify_token(authorization[7:], client_id=client_id, username=device_id)):
            return self._response(401)
        # Reuse the OTA device allowlist and require it for household data.
        if not households.enabled(self.config) or not households.is_known(self.config, device_id):
            return self._response(403)

        config = self.config
        if self.scopes:
            from core.device_scope import project_config
            scope = self.scopes.resolve_robot(device_id)
            if not scope or not scope.policy.allows("http", "departures"):
                return self._response(403)
            config = project_config(config, scope)
        filters = {}
        for key, value in request.query.items():
            if key not in ("stop", "route") or key in filters or not value or not value.isprintable():
                return self._response(400)
            filters[key] = value
        if len(" ".join(f"{key}={value}" for key, value in filters.items()).encode()) > 48:
            return self._response(400)

        from core.device_scope import private_logs
        token = private_logs.set(bool(config.get("_scope_root")))
        try:
            if self.scopes and not scope.current():
                return self._response(403)
            result = await get_scheduled_departures(config, device_id, **filters)
        finally:
            private_logs.reset(token)
        if result is None:
            return self._response(503)
        stale, rows = result
        line = departure_info_line(rows)
        return self._response(200, line, stale) if line else self._response(204)
