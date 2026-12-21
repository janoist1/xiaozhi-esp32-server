"""A separate, direct-only listener. No routes on ingress or the robot servers."""
import asyncio
import hmac
import ipaddress
import json
import re
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse

from core.admin.server import admin_port
from core.admin_mcp.security import Audit, Uploads, credential
from core.admin_mcp.settings import Refused, Settings
from core.admin_mcp.tools import Tools, summary
from core.ota.release import MAX_BUNDLE
from core.ota.store import Conflict
from core.ota.workers import OtaBusy

DEFAULTS = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
            "100.64.0.0/10", "fc00::/7", "fe80::/10")
PRIVATE = tuple(map(ipaddress.ip_network, DEFAULTS))
FORBIDDEN = ("cf-ray", "cf-connecting-ip", "cdn-loop", "x-forwarded-for", "origin")
READ_TIMEOUT = 30


def port_for(config):
    server = config.get("server") or {}
    port = config["admin_mcp"].get("port", 8098)
    reserved = {8000, 8003, 8099, admin_port(config), int(server.get("port", 8000)), int(server.get("http_port", 8003))}
    if type(port) is not int or not 1 <= port <= 65535 or port in reserved:
        raise ValueError("Invalid or reserved Admin MCP port")
    return port


def address(value):
    ip = ipaddress.ip_address(value)
    return getattr(ip, "ipv4_mapped", None) or ip


def host_names(names):
    label = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I | re.ASCII)
    if not isinstance(names, list):
        raise ValueError("allowed_hosts must be a list")
    for name in names:
        if (not isinstance(name, str) or len(name) > 253 or not re.search("[a-zA-Z]", name)
                or not all(label.fullmatch(part) for part in name.split("."))):
            raise ValueError("Expected an exact host name without a port")
    return frozenset(name.lower() for name in names)


def valid_host(headers, allowed_hosts):
    # The published port and address can differ from the add-on's socket after DNAT.
    hosts = headers.getlist("host")
    if len(hosts) != 1 or not re.fullmatch(r"(?:[a-z0-9.-]+|\[[0-9a-f:.]+\])(?::[0-9]+)?", hosts[0], re.I | re.ASCII):
        return False
    try:
        host = urlsplit("//" + hosts[0])
        if host.port == 0:
            return False
        if host.hostname == "localhost" or host.hostname in allowed_hosts:
            return True
        ip = address(host.hostname)
        return any(ip in net for net in PRIVATE)
    except ValueError:
        return False


async def read_bundle(request):
    if int(request.headers.get("content-length", "0")) > MAX_BUNDLE:
        raise OverflowError()
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BUNDLE:
            raise OverflowError()
        data.extend(chunk)
    return bytes(data)


def error(message, status):
    return JSONResponse({"error": message}, status, headers={"Cache-Control": "no-store"})


class Listener:
    def __init__(self, config, scopes, ota):
        options = config["admin_mcp"]
        port_for(config)
        nets = options.get("allowed_networks", DEFAULTS)
        if not isinstance(nets, (list, tuple)) or not all(isinstance(net, str) for net in nets):
            raise ValueError("Expected a list of CIDRs")
        self.networks = tuple(map(ipaddress.ip_network, nets))
        self.hosts = host_names(options.get("allowed_hosts", []))
        directory = Path((config.get("log") or {}).get("data_dir", "data")) / "admin-mcp"
        self.bearer = credential(directory)
        self.uploads = Uploads()
        self.audit = Audit(directory)
        self.settings = Settings(directory, config, ota)
        tools = Tools(self.settings, scopes, self.audit, self.uploads)
        # Our outer guard covers both routes, including the Host check behind add-on port mapping.
        self.app = tools.server.streamable_http_app(stateless_http=True, json_response=True,
                                                    host="0.0.0.0", max_request_body_size=32768)

    def allowed(self, request):
        if (not request.client or any(h in request.headers for h in FORBIDDEN)
                or not valid_host(request.headers, self.hosts)):
            return False
        try:
            ip = address(request.client.host)
        except ValueError:
            return False
        return any(ip in net for net in self.networks)

    async def upload(self, request, status):
        ota = self.settings.ota
        if not ota or self.uploads.lock.locked():
            raise OtaBusy()
        async with self.uploads.lock:
            await asyncio.to_thread(self.settings.check_file)
            blob = await asyncio.wait_for(read_bundle(request), READ_TIMEOUT)
            release = await ota.workers.run(ota.upload, blob)
            status.update(version=release["version"], sha256=release["sha256"])
            return JSONResponse({"release": summary(release)}, headers={"Cache-Control": "no-store"})

    async def handle(self, request):
        path = request.scope["path"]
        upload = path.startswith("/upload/")
        # Pop synchronously before any await, including failed checks and audit I/O.
        grant = upload and request.method == "POST" and self.uploads.consume(path[len("/upload/"):])
        if not self.allowed(request):
            rejection = error("Forbidden", 403)
        elif upload and request.method != "POST":
            rejection = error("POST required", 405)
        elif upload:
            rejection = None if grant else error("Invalid or expired upload grant", 401)
        elif path != "/mcp":
            rejection = error("Not found", 404)
        else:
            auth = request.headers.getlist("authorization")
            if len(auth) == 1 and hmac.compare_digest(self.bearer, auth[0].encode("latin-1")):
                return None
            rejection = error("Bearer required", 401)
        peer = request.client.host if request.client else "unknown"
        if rejection:
            if rejection.status_code == 401:
                await asyncio.sleep(0.15)
            await self.audit.reject(peer, rejection.status_code)
            return rejection
        size = request.headers.get("content-length", "")
        args = {"bytes": int(size)} if size.isascii() and size.isdigit() and len(size) <= 9 else {}
        async with self.audit.attempt(peer, "upload", args) as status:
            return await self.upload(request, status)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        request = Request(scope, receive)
        try:
            response = await self.handle(request)
        except Refused as exc:
            response = error(str(exc), 503)
        except Conflict:
            response = error("Release version conflict", 409)
        except asyncio.TimeoutError:
            response = error("Upload timed out", 408)
        except (ValueError, OSError):
            response = error("Invalid bundle, signature or signing key", 400)
        except OverflowError:
            response = error("Bundle too large", 413)
        except OtaBusy:
            response = error("Upload busy", 503)
        except Exception:
            response = error("Request failed", 500)
        if response is not None:
            return await response(scope, receive, send)

        async def respond(message):
            # The SDK can reject malformed requests before a tool handler runs.
            if message["type"] == "http.response.start":
                message["headers"].append((b"cache-control", b"no-store"))
                request.state.http_status = message["status"]
            elif message["type"] == "http.response.body" and not getattr(request.state, "dispatched", False):
                code = request.state.http_status
                body = message.get("body", b"")
                if code >= 400 or (not message.get("more_body") and body.startswith(b"{") and "error" in json.loads(body)):
                    try:
                        async with self.audit.attempt(request.client.host, "mcp", {}) as status:
                            status.update(outcome="rejected", error=f"HTTP{code}" if code >= 400 else "InvalidRPC")
                    except Refused:
                        pass  # The SDK already refused the request.
            await send(message)

        await self.app(scope, receive, respond)


async def serve(config, scopes, ota):
    class Embedded(uvicorn.Server):
        # app.py owns SIGINT and SIGTERM. Uvicorn normally exits the process on bind failure.
        capture_signals = staticmethod(nullcontext)

        async def main_loop(self):
            scopes.admin_settings = listener.settings
            try:
                await super().main_loop()
            finally:
                scopes.admin_settings = None

        async def run_listener(self):
            try:
                await self.serve()
            except SystemExit:
                raise RuntimeError("Admin MCP startup failed") from None

    listener = await asyncio.to_thread(Listener, config, scopes, ota)
    server = Embedded(uvicorn.Config(listener, host=None, port=port_for(config), proxy_headers=False,
                                    access_log=False, log_config=None, ws="none", lifespan="on",
                                    timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.run_listener())
    try:
        await asyncio.shield(task)
        if not server.started:
            raise RuntimeError("Admin MCP startup failed")
    finally:
        server.should_exit = True
        await task
