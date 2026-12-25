"""Local stand-ins the isolated servers talk to: the model gateway, Home Assistant and the departures service."""
import asyncio
import hashlib
import importlib
import logging
import os
import subprocess
import sys
import time
import types
from collections import defaultdict
from pathlib import Path

from aiohttp import web

MODEL = "claude-sonnet-5-6"  # The robot's model. Results with another one say little about the robot.
# The Pi's own gateway code turns a request into the prompt, so the model sees exactly what it gets from the robot.
# It is in another, private repository; this is a copy of the add-on's folder.
GATEWAY = Path(os.environ.get("MIKROBI_GATEWAY_DIR") or Path.home() / ".config/mikrobi/ai_gateway")

# What the live gateway (0.2.5) ran on 2026-12-24. A difference is only a warning: the replies may differ from the robot's.
LIVE_SOURCE, LIVE_CLI = "b7b829426b36", "2.1.352"


class _Recorded(web.StreamResponse):
    """Keeps what the model sent in model_calls.json, so that a silent robot can be explained."""

    async def prepare(self, request):
        self.call = request.get("call", {})
        return await super().prepare(request)

    async def write(self, data):
        self.call["sent"] = self.call.get("sent", "") + bytes(data).decode("utf-8", "replace")
        await super().write(data)


class Gateway:
    """One endpoint for all scenarios. The API key names the scenario, so calls and prompts can be told apart."""

    def __init__(self, model=MODEL, parallel=4):
        self.model, self.slots = model, asyncio.Semaphore(parallel)
        self.calls = defaultdict(list)
        self.claude = None

    async def start(self, folder):
        if not (GATEWAY / "gateway").is_dir():
            raise SystemExit(f"The gateway's source is missing: {GATEWAY}\nCopy the add-on's folder there or set MIKROBI_GATEWAY_DIR.")
        sys.path.append(str(GATEWAY))
        provider = importlib.import_module("gateway.providers.claude")

        log = logging.getLogger("ai-gateway")  # Tokens and list price of every answer: gateway.log.
        log.addHandler(logging.FileHandler(folder / "gateway.log", encoding="utf-8"))
        log.setLevel(logging.INFO)
        provider.web = types.SimpleNamespace(**{**vars(web), "StreamResponse": _Recorded})

        class LoggedInClaude(provider.Claude):
            """This Mac's signed-in `claude` command instead of the add-on's token. No credential passes through here."""

            def _env(self):
                env = {key: os.environ[key] for key in ("HOME", "USER", "PATH") if key in os.environ}
                return {**env, "LANG": "C.UTF-8", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                        "DISABLE_PROMPT_CACHING": "1"}  # As on the live gateway: only its own breakpoints count.

        self.claude = LoggedInClaude({"claude_oauth_token": "signed-in", "claude_model": self.model, "claude_pool": 2}, str(folder),
                                     importlib.import_module("gateway.usage").Usage(str(folder)))
        await self.claude.start()

    def about(self):
        """The model, effort (not set on the live gateway either, so its default counts) and versions, for the report."""
        cli = subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split(" ")[0].strip()
        source = hashlib.sha256(b"".join(path.read_bytes() for path in sorted((GATEWAY / "gateway").rglob("*.py")))).hexdigest()[:12]
        lines = [f"Model: {self.model}, effort {self.claude.effort}. Claude CLI {cli} here, {LIVE_CLI} on the live gateway."]
        if source != LIVE_SOURCE:
            lines.append(f"WARNING: the gateway source in {GATEWAY} ({source}) is not the live one ({LIVE_SOURCE}).")
        return "\n".join(lines)

    async def stop(self):
        if self.claude:
            await self.claude.stop()

    async def chat(self, request):
        body = await request.json()
        name = request.headers.get("Authorization", "").removeprefix("Bearer ")
        call = dict(messages=body.get("messages"), tools=[t["function"]["name"] for t in body.get("tools") or []])
        self.calls[name].append(call)
        request["call"] = call
        waited = time.monotonic()
        async with self.slots:
            call["queued_s"] = round(time.monotonic() - waited, 2)
            started = time.monotonic()
            try:
                return await self.claude.chat(request, body, "", name)
            except Exception as exc:
                call["error"] = str(exc)
                raise
            finally:
                call["took_s"] = round(time.monotonic() - started, 2)


class Home:
    """A pretend home: two lights, a thermostat and a bus stop. It remembers what the robot switched."""
    CONFIG = [{"name": "nappali lámpa", "entity": "light.nappali", "area": "nappali", "aliases": ["nagy lámpa"]},
              {"name": "olvasólámpa", "entity": "light.olvaso", "area": "háló"},
              {"name": "fűtés", "entity": "climate.panel", "area": "nappali", "min": 15, "max": 26}]

    def __init__(self):
        self.states = {"light.nappali": "off", "light.olvaso": "off", "climate.panel": "heat"}
        self.calls = []

    async def state(self, request):
        entity = request.match_info["entity"]
        if entity not in self.states:
            raise web.HTTPNotFound()
        attributes = {"temperature": 21, "current_temperature": 20.5} if entity.startswith("climate") else {}
        return web.json_response({"entity_id": entity, "state": self.states[entity], "attributes": attributes})

    async def service(self, request):
        name, data = request.match_info["service"], await request.json()
        self.calls.append((f"{request.match_info['domain']}.{name}", data))
        if name in ("turn_on", "turn_off"):
            self.states[data["entity_id"]] = name.removeprefix("turn_")
        return web.json_response([])

    async def departures(self, _):
        now = int(time.time())
        rows = [{"route": "15", "headsign": "Boráros tér", "departureTime": now + m * 60, "live": True} for m in (4, 14)]
        return web.json_response({"serverTime": now, "stops": [{"name": "Példa utca", "departures": rows}]})


class Services:
    """The HTTP side of both: /v1 for the model, /home/<scenario> for the home."""

    def __init__(self, gateway):
        self.gateway, self.homes, self.runner, self.base = gateway, defaultdict(Home), None, ""

    async def start(self):
        app = web.Application(client_max_size=32 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", self.gateway.chat)

        def home(method):
            return lambda request: getattr(self.homes[request.match_info["name"]], method)(request)

        app.router.add_get("/home/{name}/api/states/{entity}", home("state"))
        app.router.add_post("/home/{name}/api/services/{domain}/{service}", home("service"))
        app.router.add_get("/home/{name}/api/v1/display/board", home("departures"))
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

    async def stop(self):
        await self.runner.cleanup()
