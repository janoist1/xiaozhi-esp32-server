"""Pairing a tablet with the robot's board by a QR code on the robot: the codes and the paired browsers. Off by default.

What is said about it is in voice.py.

Everything in memory belongs to the event loop and changes without an await in between; workers only read the scopes and touch the files."""
import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from core import households
from core.portal import ALPHABET, _check_device, _check_owner, _hex, _require, digest, matches, trusted_proxies
from core.utils.history_store import atomic_json
from . import assignment, hub, unique_object
from .links import durable_json, public_base

FEATURE = "mikrobi_board_qr"  # firmware that can show the code
CODE_TTL = 180
CODE_GAP = 20
CODES_PER_HOUR = 10
MOST = 5              # paired browsers of one robot
IDLE_DAYS = 30        # When there are five, one unused for this long gives way.
KEPT_DAYS = 90
_CODE = re.compile(rf"[{ALPHABET}]{{10}}")
_FIELDS = {"device", "binding", "generation", "id", "name", "paired", "used", "told"}
log = logging.getLogger(__name__)


def options(config):
    board = config.get("board")
    found = board.get("pairing") if isinstance(board, dict) else None
    return found if isinstance(found, dict) else {}


def create(scopes):
    """The store, or None: then there are no routes and no files."""
    config, pairing = scopes.config, options(scopes.config)
    if pairing.get("enabled") is not True or not households.enabled(config):
        return None
    base = public_base({"board": pairing} if pairing.get("public_base_url") else config)
    # Without the proxies all homes would share one limit.
    trusted = trusted_proxies({"portal": pairing})
    return Pairings(scopes, base, trusted) if base and not urlsplit(base).path and trusted else None


class Full(Exception):
    pass


@dataclass(eq=False)
class Code:
    device: str
    binding: tuple
    conn: object
    ends: float
    void: bool = False  # The connection closed or the household changed, perhaps while the browser is being stored.

    def __repr__(self):
        return "Code(…)"


def _unused(row):
    return (date.today() - date.fromisoformat(row["used"])).days


class Pairings:
    def __init__(self, scopes, base, trusted):
        self.scopes, self.base, self.trusted = scopes, base, trusted
        self.path = scopes.data / "admin/board_pairings.json"
        self.changes = deque()    # Every other household list since the last look, appended by any thread.
        self.codes = {}           # hash -> Code
        self.joining = set()      # used codes whose browser is not stored yet
        self.made = {}            # device -> when it got new codes
        self.rows = None          # hash of the key -> row. None: not read yet.
        self.generations = {}
        self.dirty = False
        self._looking, self._writing = asyncio.Lock(), asyncio.Lock()

    # --- The files -----------------------------------------------------------------------------------------------------

    @property
    def _generation_path(self):
        return self.path.with_suffix(".generations.json")

    @staticmethod
    def _parse(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except FileNotFoundError:
            return {}
        _require(isinstance(data, dict))
        return data

    def _read(self):
        generations, rows = self._parse(self._generation_path), self._parse(self.path)
        for device, generation in generations.items():
            _check_device(device)
            _require(type(generation) is int, generation > 0)
        for key, row in rows.items():
            _require(_hex(key, 64), isinstance(row, dict), set(row) == _FIELDS)
            _check_device(row["device"])
            _check_owner(row)
            _require(type(row["generation"]) is int, type(row["told"]) is bool,
                     all(isinstance(row[k], str) and 0 < len(row[k]) <= 64 for k in ("id", "name", "paired", "used")),
                     all(date.fromisoformat(row[k]).isoformat() == row[k] for k in ("paired", "used")))
        # A row of an older file has another generation, or the counter is lost: nobody comes back.
        return {k: r for k, r in rows.items() if r["generation"] == generations.get(r["device"])}, generations

    async def _load(self):
        if self.rows is not None:
            return
        try:
            self.rows, self.generations = await asyncio.to_thread(self._read)
        except Exception as exc:
            self.rows, self.generations = {}, {}
            log.warning("Paired boards unreadable, nobody is paired (%s)", type(exc).__name__)

    def _persist(self, rows, generations):
        failed = None
        try:
            durable_json(self._generation_path, generations)  # First: from here on every older file of the browsers is worthless.
        except Exception as exc:
            failed = exc
        try:
            atomic_json(self.path, rows)
        except Exception:
            if failed:  # Both old files still agree and would bring a removed browser back. So a restart before the retry unpairs everybody.
                self.path.unlink(missing_ok=True)
            raise
        if failed:
            raise failed

    async def _save(self):
        async with self._writing:
            if not self.dirty:
                return
            self.dirty = False
            try:
                await asyncio.to_thread(self._persist, deepcopy(self.rows), dict(self.generations))
            except BaseException:
                self.dirty = True  # The watcher tries again.
                raise

    async def save(self):
        # A cancelled request must not release the lock while its writer is running.
        task = asyncio.create_task(self._save())
        task.add_done_callback(lambda task: task.cancelled() or task.exception())  # Else asyncio logs the text of an error nobody waits for.
        await asyncio.shield(task)

    # --- Changes in memory, without an await ---------------------------------------------------------------------------

    def _renew(self, device):
        # The clock only makes sure that a lost counter does not start again with an old number.
        self.generations[device] = max(self.generations.get(device, 0) + 1, int(time.time()))
        for row in self.rows.values():
            if row["device"] == device:
                row["generation"] = self.generations[device]

    def _drop(self, keys):
        for key in keys:
            row = self.rows.pop(key)
            if board := hub.boards.get(row["device"]):
                board.unpair(row["id"])
            self._renew(row["device"])
            self.dirty = True

    def _used(self, row):
        today = date.today().isoformat()
        if row["used"] != today:
            row["used"], self.dirty = today, True

    def _void(self, wanted):
        for key, code in tuple(self.codes.items()):
            if wanted(code):
                code.void = True
                del self.codes[key]
        for code in self.joining:
            code.void = code.void or wanted(code)

    def _devices(self):
        return {r["device"] for r in self.rows.values()} | {c.device for c in (*self.codes.values(), *self.joining)}

    async def reconcile(self):
        """Forget what no longer belongs to its household, also after a change that was taken back at once."""
        async with self._looking:
            await self._load()

            def look(devices):
                current = {d: self.scopes.resolve_robot(d) for d in devices}  # This can itself notice a change.
                pending = len(self.changes)
                return pending, [current, *({d: resolve(d) for d in devices} for resolve in (self.changes[i] for i in range(pending)))]

            while True:
                devices = self._devices()
                pending, seen = await asyncio.to_thread(look, devices) if devices or self.changes else (0, [])
                if self._devices() <= devices:  # Otherwise a new code would miss these changes.
                    break
            for _ in range(pending):
                self.changes.popleft()

            def holds(device, binding):
                return all(matches(device, binding, scopes[device]) for scopes in seen)

            self._void(lambda code: not holds(code.device, code.binding))
            watching = {viewer.pairing for board in hub.boards.values() for viewer in board.viewers}
            for row in self.rows.values():
                if row["id"] in watching:
                    self._used(row)
            self._drop([k for k, r in self.rows.items() if not holds(r["device"], r["binding"]) or _unused(r) >= KEPT_DAYS])

    async def watch(self):
        while True:
            try:
                await self.reconcile()
                await self.save()
            except Exception as exc:
                log.warning("Paired boards not checked (%s)", type(exc).__name__)
            await asyncio.sleep(1)

    # --- The code ------------------------------------------------------------------------------------------------------

    def _may_make(self, device):
        made, now = self.made.setdefault(device, deque()), time.monotonic()
        while made and made[0] <= now - 3600:
            made.popleft()
        if len(made) >= CODES_PER_HOUR or made and made[-1] > now - CODE_GAP:
            return False
        made.append(now)
        return True

    async def issue(self, conn):
        """(the text of a new code, None) or (None, why not)."""
        if refused := unable(conn):
            return None, refused
        scope = conn.scope
        if not self._may_make(scope.device_id):
            return None, "wait"
        self._void(lambda code: code.device == scope.device_id and code in self.codes.values())
        text = "".join(secrets.choice(ALPHABET) for _ in range(10))
        # Kept before the look at the household, so that a closing connection or a change meanwhile ends it.
        code = Code(scope.device_id, assignment(scope), conn, time.monotonic() + CODE_TTL)
        self.codes[hashlib.sha256(text.encode()).hexdigest()] = code
        current = await asyncio.to_thread(scope.current)
        if not current:
            self._void(lambda other: other is code)
        return (None, "unavailable") if code.void else (text, None)

    def cancel(self, conn):
        self._void(lambda code: code.conn is conn)

    def showing(self, conn):
        return any(code.conn is conn and code.ends > time.monotonic() for code in self.codes.values())

    def take(self, text):
        """The Code, used up here and only once, or None. In memory only: this is all that a wrong try costs."""
        if not isinstance(text, str) or not _CODE.fullmatch(text):
            return None
        code = self.codes.pop(hashlib.sha256(text.encode()).hexdigest(), None)
        if not code or code.ends <= time.monotonic():
            return None
        self.joining.add(code)
        return code

    # --- The browsers --------------------------------------------------------------------------------------------------

    async def pair(self, code, name, old=None):
        """The key for a browser that came with this used code, or None. old: the key it already had."""
        try:
            await self.reconcile()
            if code.void:
                return None
            old = digest(old)
            others = {k: r for k, r in self.rows.items() if r["device"] == code.device and k != old}
            if len(others) >= MOST:
                idle = min(others, key=lambda k: others[k]["used"])
                if _unused(others[idle]) < IDLE_DAYS:
                    raise Full()
                self._drop([idle])
            if code.device not in self.generations:
                self._renew(code.device)
            token, today = secrets.token_urlsafe(32), date.today().isoformat()
            key = digest(token)
            self.rows[key] = dict(device=code.device, binding=list(code.binding), generation=self.generations[code.device],
                                  id=secrets.token_urlsafe(8), name=name, paired=today, used=today,
                                  told=False)  # In the same write, so that nobody can join without the robot ever saying so.
            self.dirty = True
            try:
                await self.save()
                await self.reconcile()  # The household may have changed during the write.
            except BaseException:
                self.rows.pop(key, None)
                self.dirty = True
                raise
            if code.void and key in self.rows:
                self._drop([key])
            if key not in self.rows:  # Also when somebody removed all browsers meanwhile.
                await self.save()
                return None
            if old in self.rows:  # The same browser again: its earlier key is gone from it and must not fill a place.
                self._drop([old])  # The watcher writes it.
            return token
        finally:
            self.joining.discard(code)

    def known(self, token):
        """The hash of this key if it may be one of ours, or None. In memory only."""
        key = digest(token)
        return key if key and (self.rows is None or key in self.rows) else None

    async def resolve(self, token):
        """The row of this browser, or None. An invented key takes no worker."""
        if not (key := self.known(token)):
            return None
        await self.reconcile()
        row = self.rows.get(key)
        if row:
            self._used(row)
        return row

    async def listed(self, device):
        await self.reconcile()
        return [{k: r[k] for k in ("id", "name", "paired", "used")} for r in self.rows.values() if r["device"] == device]

    def notices(self, scope):
        """The ids of this robot's browsers that it has not announced yet."""
        if any(code.device == scope.device_id for code in self.joining):  # This one may still fail.
            return ()
        binding = list(assignment(scope))
        return tuple(r["id"] for r in (self.rows or {}).values() if not r["told"] and r["device"] == scope.device_id and r["binding"] == binding)

    async def told(self, ids):
        for row in self.rows.values():
            if row["id"] in ids:
                row["told"] = self.dirty = True
        await self.save()

    async def remove(self, device, public_id=None):
        """One browser, or all of this robot. Whether there was any. They are out before the write, and stay out when it fails."""
        if self.rows is None:
            async with self._looking:
                await self._load()
        keys = [k for k, r in self.rows.items() if r["device"] == device and public_id in (None, r["id"])]
        if public_id is not None and not keys:
            raise KeyError()
        found = bool(keys) or any(code.device == device for code in self.joining)
        if public_id is None:
            self._void(lambda code: code.device == device)
        self._drop(keys)
        await self.save()
        return found


# --- The robot ---------------------------------------------------------------------------------------------------------

def store(conn):
    return getattr(getattr(getattr(conn, "scope", None), "_registry", None), "pairings", None)


def unable(conn):
    """Why this robot can show no code at all, or None: off, unverified, unsupported."""
    if not store(conn):
        return "off"
    # The device id is no secret, so only the robot's own key counts. The demo has neither a key nor a household.
    if getattr(conn, "device_key_verified", False) is not True or conn.scope._setup is None:
        return "unverified"
    return None if (getattr(conn, "features", None) or {}).get(FEATURE) is True else "unsupported"


async def _send(conn, **message):
    """The only place where the text of a code leaves the server: past the model, the dialogue, the records and the logs."""
    await asyncio.wait_for(conn.websocket.send(json.dumps(dict(type="board_qr", **message))), 1)


async def show(conn):
    """Show a new code on this robot. None, or why not: off, unverified, unsupported, wait, unavailable."""
    pairings = store(conn)
    if not pairings:
        return "off"
    text, refused = await pairings.issue(conn)
    if refused:
        return refused
    try:
        await _send(conn, state="show", text=f"{pairings.base}/tabla#{text}", ttl=CODE_TTL)
    except Exception:  # Not logged: an error could quote the message.
        pairings.cancel(conn)
        return "unavailable"
    return None


async def hide(conn):
    try:
        await _send(conn, state="hide")
    except Exception as exc:
        log.warning("The robot still shows a used code (%s)", type(exc).__name__)


async def remove_all(conn):
    """Every browser of this robot, and a code that it shows. Whether there was a browser."""
    pairings, device = store(conn), conn.scope.device_id
    showing = [code.conn for code in pairings.codes.values() if code.device == device]
    try:
        return await pairings.remove(device)
    finally:
        for robot in showing:
            await hide(robot)


def closed(conn):
    """The robot could no longer announce who joins, so its code ends with the connection."""
    if pairings := store(conn):
        pairings.cancel(conn)
