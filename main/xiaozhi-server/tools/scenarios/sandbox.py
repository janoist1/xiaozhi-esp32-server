"""One temporary robot household and its server process. Nothing here touches the live server's data."""
import asyncio
import json
import os
import socket
import sys
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp
import yaml

from core import kids
from core.kids import library
from core.utils import humor

from . import HERE, ROOT
from .fakes import Bags, Home
from .robot import DEVICE

OWN = {"data", "tmp", ".venv", "__pycache__", "tests"}
FIRST_DAY = datetime(2027, 3, 9, 16, 30)  # An ordinary Tuesday afternoon. A fixed date keeps runs comparable.
HISTORY_LIMIT = 150  # humor.py and played.py accept no longer list


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def used_up(kind, wanted):
    """A "recently used" list that leaves only the wanted item, so a scenario can count on it."""
    items = library.active("riddle" if kind == "riddles" else kind)
    item = next(i for i in items if i["id"] == wanted)
    if kind == "riddles":
        band = next(b for b in kids.data()["bands"] if kids.fits(b, item))
        pool = [i for i in humor._catalog("riddles") if kids.fits(band, i)]
    else:
        pool = [i for i in items if i["band"] == item["band"]]
    ids = [i["id"] for i in pool if i["id"] != wanted]
    if len(ids) > HISTORY_LIMIT:
        raise ValueError(f"{wanted}: too many other {kind} in its age band to force it")
    return ids


class Sandbox:
    def __init__(self, folder, name, services, *, speed=10, seed=None):
        self.folder, self.name, self.services = Path(folder), name, services
        self.packet_ms = max(1, round(60 / speed))
        self.data = self.folder / "data"
        self.now = datetime.fromisoformat(str((seed or {}).get("now") or FIRST_DAY))  # "2027-01-01 10:00" for a special day
        self.portal = str(bool((seed or {}).get("portal"))).lower()
        self.chess = os.environ.get("CHESS_URL", "") if (seed or {}).get("chess") else ""
        self.bags = None
        if count := (seed or {}).get("bags"):  # so many LED bags in the family
            self.bags = services.bags[name] = Bags(count)
            self.bags.base = f"{services.base}/bags/{name}"
        self.process = self.log = None
        self.ws_port = self.http_port = self.admin_port = 0
        self._create(seed or {})

    def _create(self, seed):
        self.data.mkdir(parents=True)
        (self.folder / "tmp").mkdir()
        for entry in ROOT.iterdir():
            if entry.name not in OWN:
                (self.folder / entry.name).symlink_to(entry)
        home = f"{self.services.base}/home/{self.name}"
        setup = {"households": {"home": {"home_assistant": {"url": home, "devices": Home.CONFIG}}},
                 "devices": {DEVICE: {"household": "home", "name": "Robi"}}}
        (self.data / "households.yaml").write_text(yaml.safe_dump(setup, allow_unicode=True), encoding="utf-8")
        (self.data / "home_assistant.env").write_text("HA_TOKEN=pretend\n")
        (self.data / "homestop.env").write_text("HOMESTOP_TOKEN=pretend\n")
        if seed.get("family"):
            day = self.now.date().isoformat()
            members = [{"source": "introduced", "facts": [], "heard": [], "updated": day, "age_set": day, **m} for m in seed["family"]]
            self._json("family.json", {"households": {"home": {"members": members}}})
        if seed.get("memories"):
            notes = [{"id": str(n), "importance": 2, "open": False, "edited": False, **m, "date": str(m["date"])} for n, m in enumerate(seed["memories"])]
            self._json("memories.json", {"households": {"home": {"notes": notes, "digested_days": []}}})
        if seed.get("thread"):  # "on" or "watch": core/thread_settings.py
            (self.data / "admin").mkdir()
            self._json("admin/thread_note.json", {"mode": seed["thread"]})
        for kind, wanted in (seed.get("next") or {}).items():
            self._json("humor.json" if kind == "riddles" else "kids_played.json", {DEVICE: {kind: used_up(kind, wanted)}})

    def _json(self, name, content):
        (self.data / name).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")

    def read(self, name, default):
        with suppress(FileNotFoundError):
            return json.loads((self.data / name).read_text(encoding="utf-8"))
        return default

    async def start(self):
        self.ws_port, self.http_port, self.admin_port = free_ports(3)
        config = (HERE / "server_config.yaml").read_text(encoding="utf-8").format(
            ws_port=self.ws_port, http_port=self.http_port, name=self.name, packet_ms=self.packet_ms, portal=self.portal,
            gateway=self.services.base + "/v1", home=f"{self.services.base}/home/{self.name}")
        if self.chess:  # Only for the cases that ask for it: the others have the live robot's settings.
            config += f"chess: {json.dumps({'url': self.chess})}\n"
        if self.bags:
            config += f"bag_board: {json.dumps({'url': self.bags.base, 'token': Bags.TOKEN})}\n"
        (self.data / ".config.yaml").write_text(config, encoding="utf-8")
        # A clean environment: no key of the parent process can reach the server.
        env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TZ", "DYLD_FALLBACK_LIBRARY_PATH", "EARLY_START") if key in os.environ}
        env |= {"AI_ROBOT_ADMIN_PORT": str(self.admin_port), "PYTHONDONTWRITEBYTECODE": "1"}
        self.log = open(self.folder.parent / "server.log", "ab")
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, str(HERE / "isolated_server.py"), str(self.folder), str(self.now.timestamp()),
            cwd=self.folder, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        self.started = time.monotonic()
        async with aiohttp.ClientSession() as http:
            while True:
                if self.process.returncode is not None or time.monotonic() - self.started > 60:
                    raise RuntimeError(f"the server did not start, see {self.folder.parent}/server.log")
                with suppress(aiohttp.ClientError):
                    async with http.get(f"http://127.0.0.1:{self.admin_port}/api/boards") as admin, \
                            http.get(f"http://127.0.0.1:{self.ws_port}/") as robot:
                        if admin.status == robot.status == 200:
                            break
                await asyncio.sleep(0.1)

    async def stop(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 10)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.log:
            self.log.close()

    @property
    def robot_url(self):
        return f"ws://127.0.0.1:{self.ws_port}/xiaozhi/v1/"

    async def board_url(self):
        async with aiohttp.ClientSession() as http, http.get(f"http://127.0.0.1:{self.admin_port}/api/boards") as response:
            token = (await response.json())[0]["url"].rsplit("/", 1)[1]
        return f"http://127.0.0.1:{self.http_port}/board/{token}"

    def rows(self):
        day = (self.now + timedelta(seconds=time.monotonic() - self.started)).date()
        with suppress(FileNotFoundError):
            lines = (self.data / "history" / f"{day}.jsonl").read_text(encoding="utf-8").splitlines()
            return [json.loads(line) for line in lines]
        return []

    def family(self):
        return self.read("family.json", {}).get("households", {}).get("home", {}).get("members", [])

    def notes(self):
        return self.read("memories.json", {}).get("households", {}).get("home", {}).get("notes", [])

    async def next_day(self, timeout=120):
        """Restart at 9:00 the next morning and wait for the server's own summary of the day before."""
        day = self.now.date().isoformat()
        await self.stop()
        self.now = datetime.combine(self.now.date() + timedelta(days=1), datetime.min.time()).replace(hour=9)
        await self.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            home = self.read("memories.json", {}).get("households", {}).get("home", {})
            if day in home.get("digested_days", []):
                return
            await asyncio.sleep(0.2)
        raise RuntimeError("the summary of the previous day was not made")
