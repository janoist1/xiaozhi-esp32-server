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

from core.utils.stop_phrases import fold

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


class Bags:
    """The cloud of the LED bags and the robot's own bag tools, which report to it: what the robot puts on a bag is there for the next question."""
    TOKEN = "pretend"
    GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    PACKS = {"csalad": "Család", "kicsi": "Kicsiknek", "lany": "Lányos", "karacsony": "Karácsony", "utazos": "Utazós", "mokas": "Mókás", "kerek": "Kerek"}
    GALLERY = {"family_pan": ("Palacsinta", "csalad"), "bear": ("Maci", "kicsi"), "unicorn": ("Unikornis", "lany"), "butterfly": ("Pillangó", "lany"),
               "santa": ("Mikulás", "karacsony"), "snowman": ("Hóember", "karacsony"), "tree": ("Karácsonyfa", "karacsony"), "gift": ("Ajándék", "karacsony"),
               "bell": ("Csengő", "karacsony"), "star": ("Csillag", "karacsony"), "sleigh": ("Szánkó", "karacsony"), "hotair": ("Hőlégballon", "utazos"),
               "jumpcat": ("Ugró cica", "mokas"), "smile": ("Mosoly", "kerek")}
    OWN = {"a1b2c3": "Integető robot"}

    def __init__(self, count=1):
        both = [dict(ble_name="NR_00000001", nick="Lili", w=64, h=64, round=False), dict(ble_name="NR_00000002", nick="Bence", w=44, h=44, round=True)]
        self.bags = {bag["ble_name"]: dict(bag, power=True, factory_deleted=False, playlist=None, slots=[]) for bag in both[:count]}
        self.listed, self.calls, self.asked, self.base = [], [], [], ""
        for bag in self.bags.values():
            self._put(bag, 62, "bear")
            self._put(bag, 63, "snowman")
            self._play(bag, 63)

    def _title(self, key):
        return self.OWN.get(key) or self.GALLERY[key][0]

    def _put(self, bag, slot, key):
        bag["slots"].append(dict(slot=slot, gallery_id=None if key in self.OWN else key, library_id=key if key in self.OWN else None, label=self._title(key)))

    @staticmethod
    def _play(bag, *slots):
        bag["playlist"] = dict(mode=0, slots=list(slots))

    def _items(self, asked):
        words, found = fold(asked.get("q", "")).split(), []
        for key in (*self.OWN, *self.GALLERY):
            own, packs = key in self.OWN, [] if key in self.OWN else [self.GALLERY[key][1]]
            title, topics = fold(self._title(key)).split(), [fold(self.PACKS[pack])[:7] for pack in packs]
            if (asked.get("source") == "gen" and not own or asked.get("pack") and asked["pack"] not in packs
                    or asked.get("ids") and key not in asked["ids"].split(",")
                    or not all(any(w[:5] == t[:5] for t in title) or any(w.startswith(t) for t in topics) for w in words)):
                continue
            found.append(dict(id=key, title=self._title(key), source="gen" if own else "gallery", packs=packs, size=asked["size"], tags=[], url=f"{self.base}/gif/{key}.gif",
                              match=2 if len(words) == len(title) and all(w[:5] == t[:5] for w, t in zip(words, title)) else 0))
        return sorted(found, key=lambda item: -item["match"])

    async def answer(self, request):
        path = request.match_info["path"]
        if path.startswith("gif/"):
            return web.Response(body=self.GIF, content_type="image/gif")
        self.asked.append(request.path_qs)
        if request.headers.get("Authorization") != f"Bearer {self.TOKEN}":
            raise web.HTTPUnauthorized()
        if path == "v1/bags":
            return web.json_response([{key: value for key, value in bag.items() if key not in ("slots", "playlist")} for bag in self.bags.values()])
        if path == "v1/catalog":
            asked = request.query
            found, offset = self._items(asked), int(asked.get("offset", 0))
            return web.json_response(dict(total=len(found), offset=offset, packs=[dict(id=key, title=title) for key, title in self.PACKS.items()],
                                          items=found[offset:offset + int(asked.get("limit", 20))]))
        if (bag := self.bags.get(path.removeprefix("v1/bags/"))) is None:
            raise web.HTTPNotFound()
        return web.json_response(bag)

    def robot(self, tool, wanted):
        """The robot's answer to one of its bag tools, or None for the usual one."""
        self.calls.append((tool, wanted))
        bag = next((b for b in self.bags.values() if b["nick"] == wanted.get("bag")), next(iter(self.bags.values())))
        whose, anim = f"{bag['nick']} táskájá", str(wanted.get("anim", ""))
        if tool == "self.bag.list_anims":
            self.listed = [item["id"] for item in self._items({"q": wanted.get("query", ""), "pack": wanted.get("pack", ""), "size": "64x64"})[:8]]
            return "; ".join(f"{self._title(key)} (id: {key})" for key in self.listed) or "Nincs ilyen."
        if tool == "self.bag.contents":
            return f"{whose}n: " + ", ".join(s["label"] for s in bag["slots"])
        if tool == "self.bag.show_anim":
            key = anim if anim in self.listed else next((i["id"] for i in self._items({"q": anim, "size": "64x64"})), None)
            if key is None:
                return f"Nincs ilyen animáció: {anim}."
            slot = next((s["slot"] for s in bag["slots"] if key in (s["gallery_id"], s["library_id"])), None)
            if slot is None:
                slot = max([61, *(s["slot"] for s in bag["slots"])]) + 1
                self._put(bag, slot, key)
            self._play(bag, slot)
            return f"Kész: {whose}n most ez megy: {self._title(key)}."
        if tool == "self.bag.remove_anim":
            gone = next((s for s in bag["slots"] if anim == str(s["slot"]) or fold(anim) == fold(s["label"])), None)
            if gone is None:
                return f"Nincs ilyen {whose}n."
            bag["slots"].remove(gone)
            self._play(bag, *(s for s in bag["playlist"]["slots"] if s != gone["slot"]))
            return f"Levettem {whose}ról: {gone['label']}. A galériában megmaradt."
        if tool == "self.bag.play":
            slots = [s["slot"] for s in bag["slots"] if wanted["anims"] == "all" or str(s["slot"]) in wanted["anims"].split(",")]
            self._play(bag, *slots)
            return f"{whose}n most ez megy: " + ", ".join(s["label"] for s in bag["slots"] if s["slot"] in slots)
        return None


class Services:
    """The HTTP side of all: /v1 for the model, /home/<scenario> for the home, /bags/<scenario> for the cloud of the LED bags."""

    def __init__(self, gateway):
        self.gateway, self.homes, self.runner, self.base = gateway, defaultdict(Home), None, ""
        self.bags = {}  # scenario -> Bags

    async def start(self):
        app = web.Application(client_max_size=32 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", self.gateway.chat)

        def home(method):
            return lambda request: getattr(self.homes[request.match_info["name"]], method)(request)

        app.router.add_get("/home/{name}/api/states/{entity}", home("state"))
        app.router.add_post("/home/{name}/api/services/{domain}/{service}", home("service"))
        app.router.add_get("/home/{name}/api/v1/display/board", home("departures"))
        app.router.add_get("/bags/{name}/{path:.*}", lambda request: self.bags[request.match_info["name"]].answer(request))
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

    async def stop(self):
        await self.runner.cleanup()
