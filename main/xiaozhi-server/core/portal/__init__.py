"""One-time links, family codes, spoken numbers and sessions, shared by the private and public listeners and the robot's voice.

Two locks. `lock` serialises the file and is held by workers only. `guard` protects what is in memory and is never held during I/O or
scrypt, so the event loop may take it: a wrong try needs nothing else."""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from ipaddress import ip_network
from urllib.parse import urlsplit

from core.board import assignment, unique_object
from core.board.links import public_base
from core.households import normalize
from core.utils.history_store import atomic_json

LOGIN_TTL = 600
SESSION_TTL = 86400
IDLE_TTL = 7200
TOUCH = 60             # The last use is written at most this often.
MAX_SESSIONS = 5
APPROVAL_TTL = 600
NUMBER_TTL = 180
NUMBERS_PER_HOUR = 10
PIN_TRIES = 3
MISSES = 5             # wrong numbers with the right family code, or from a session of the robot; then the live number is over
GUESSING = 50          # wrong tries with an existing code in an hour
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
NOTICES = ("signin", "approval")
_FIELDS = {"login": {"kind", "device", "binding", "issued"},
           "session": {"kind", "device", "binding", "issued", "id", "name", "used", "approved"}}


def options(config):
    found = config.get("portal")
    return found if isinstance(found, dict) else {}


def origin(config):
    portal = options(config)
    if portal.get("enabled") is not True:
        return None
    base = public_base({"board": portal} if portal.get("public_base_url") else config)
    if base and not urlsplit(base).path:
        return base
    return None


def trusted_proxies(config):
    """Without it all visitors would share one source, so the sign-in stays off."""
    peers = options(config).get("trusted_proxies")
    try:
        return tuple(ip_network(peer.strip()) for peer in peers) if isinstance(peers, (list, tuple)) else ()
    except (ValueError, AttributeError):
        return ()


def digest(token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def matches(device, binding, scope):
    return (scope is not None and scope._setup is not None and scope.device_id == device
            and assignment(scope) == tuple(binding))


def _scrypt(pin, salt):
    return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def _require(*conditions):
    if not all(conditions):
        raise ValueError()


def _check_owner(row):
    _require(isinstance(row["binding"], list), len(row["binding"]) == 3,
             all(isinstance(s, str) and s for s in row["binding"]))


def _check_device(device):
    _require(isinstance(device, str), device, normalize(device) == device)


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value)


class NeedsApproval(Exception):
    pass


class OtherSession(Exception):
    """The page was opened with another session: somebody signed in again in this browser, perhaps to another family."""


@dataclass(eq=False)
class Number:
    """The live number of one robot. A sign-out, a new code or another household drops the object, and whoever still holds it is refused."""
    device: str
    binding: tuple
    digits: str
    ends: float
    tries: int = 0
    misses: int = 0

    @property
    def left(self):
        return self.ends - time.monotonic()

    def __repr__(self):
        return "Number(…)"  # It must not get into a log by accident.


class Sessions:
    def __init__(self, scopes):
        self.scopes = scopes
        self.path = scopes.data / "admin/portal.json"
        self.trusted = trusted_proxies(scopes.config)
        self.pin_required = bool(options(scopes.config).get("parent_pin"))
        self.lock = threading.Lock()
        self.guard = threading.Lock()
        self.changes = deque()
        self.robots, self.rows, self.loaded = {}, {}, False  # as last read or written
        self.numbers = {}
        self.made = {}    # device -> when it got new numbers
        self.wrong = {}   # device -> wrong tries with its code
        self.closed = {}  # device -> a sign-out that is not in the file yet: no session of it is valid

    # --- The file ------------------------------------------------------------------------------------------------------

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except FileNotFoundError:
            data = {}
        _require(isinstance(data, dict))
        if all(_hex(key, 64) for key in data):  # The format of the long sessions, or nothing: nobody is signed in.
            return dict(version=2, pin=False, robots={}, rows={})
        _require(set(data) == {"version", "pin", "robots", "rows"}, data["version"] == 2, type(data["pin"]) is bool,
                 isinstance(data["robots"], dict), isinstance(data["rows"], dict))
        for device, robot in data["robots"].items():
            _check_device(device)
            _require(isinstance(robot, dict), set(robot) == {"binding", "code", "pin", "notices"})
            _check_owner(robot)
            pin = robot["pin"]
            _require(isinstance(robot["code"], str), re.fullmatch(rf"[{ALPHABET}]{{8}}", robot["code"]),
                     isinstance(robot["notices"], list), all(n in NOTICES for n in robot["notices"]),
                     pin is None or isinstance(pin, dict) and set(pin) == {"salt", "hash"}
                     and _hex(pin["salt"], 32) and _hex(pin["hash"], 128))
        for key, row in data["rows"].items():
            _require(_hex(key, 64), isinstance(row, dict), row.get("kind") in _FIELDS)
            _require(set(row) == _FIELDS[row["kind"]])
            _check_device(row["device"])
            _check_owner(row)
            _require(all(type(row[k]) is int and row[k] >= 0 for k in ("issued", "used", "approved") if k in row),
                     all(isinstance(row[k], str) and 0 < len(row[k]) <= 64 for k in ("id", "name") if k in row))
        return data

    @contextmanager
    def _transaction(self):
        # The lock lives in the worker, so cancellation cannot race an atomic replace.
        with self.lock:
            try:
                original = self._read()
            except Exception:
                with self.guard:
                    self.robots, self.rows, self.loaded = {}, {}, False
                raise
            data = deepcopy(original)
            now = int(time.time())
            with self.guard:
                closed, numbers = dict(self.closed), dict(self.numbers)
            devices = {r["device"] for r in data["rows"].values()} | set(data["robots"]) | set(numbers)
            current = {d: self.scopes.resolve_robot(d) for d in devices}
            # Keep even a brief removal followed by a return to the same assignment.
            pending = len(self.changes)
            snapshots = [{d: resolve(d) for d in devices} for resolve in (self.changes[i] for i in range(pending))]

            def holds(device, binding):
                return all(matches(device, binding, seen[device]) for seen in (*snapshots, current))

            data["robots"] = {d: r for d, r in data["robots"].items() if holds(d, r["binding"])}
            # Sessions that did not need the PIN end when it is turned on.
            keep = data["pin"] or not self.pin_required
            data["pin"] = self.pin_required
            data["rows"] = {k: r for k, r in data["rows"].items()
                            if keep and r["device"] not in closed and holds(r["device"], r["binding"])
                            and 0 <= now - r["issued"] < (LOGIN_TTL if r["kind"] == "login" else SESSION_TTL)
                            and now - r.get("used", now) < IDLE_TTL}
            with self.guard:
                for device, number in numbers.items():
                    if not holds(device, number.binding) and self.numbers.get(device) is number:
                        del self.numbers[device]
            yield data, current
            if data != original:
                atomic_json(self.path, data)
            with self.guard:
                self.robots, self.rows, self.loaded = data["robots"], data["rows"], True
                for device, mark in closed.items():
                    if self.closed.get(device) is mark:
                        del self.closed[device]
            for _ in range(pending):
                self.changes.popleft()

    def reconcile(self):
        with self._transaction():
            pass

    @staticmethod
    def _valid(scope):
        if not scope or not scope._setup or not scope.current():
            raise ValueError()
        return scope.device_id

    @staticmethod
    def _robot(data, scope):
        """What the file keeps of this robot. The first look at it makes the family code."""
        if scope.device_id not in data["robots"]:
            data["robots"][scope.device_id] = dict(binding=list(assignment(scope)), code=Sessions._new_code(data), pin=None, notices=[])
        return data["robots"][scope.device_id]

    @staticmethod
    def _new_code(data):
        used = {r["code"] for r in data["robots"].values()}
        while (code := "".join(secrets.choice(ALPHABET) for _ in range(8))) in used:
            pass
        return code

    # --- Links and sessions --------------------------------------------------------------------------------------------

    def issue(self, scope):
        with self._transaction() as (data, _):
            self._valid(scope)
            token = secrets.token_urlsafe(32)
            data["rows"][digest(token)] = dict(kind="login", device=scope.device_id,
                                               binding=list(assignment(scope)), issued=int(time.time()))
            return token

    @staticmethod
    def _open(rows, scope, name):
        active = [k for k, r in rows.items() if r["kind"] == "session" and r["device"] == scope.device_id]
        # JSON preserves insertion order for sessions issued in the same second.
        for old in active[:max(0, len(active) + 1 - MAX_SESSIONS)]:
            del rows[old]
        session, now = secrets.token_urlsafe(32), int(time.time())
        rows[digest(session)] = dict(kind="session", device=scope.device_id, binding=list(assignment(scope)), issued=now,
                                     id=secrets.token_urlsafe(8), name=name, used=now, approved=now)
        return session

    def login(self, token, name="Böngésző"):
        with self._transaction() as (data, current):
            key = digest(token)
            row = data["rows"].get(key)
            if not row or row["kind"] != "login":
                return None
            del data["rows"][key]
            return self._open(data["rows"], current[row["device"]], name)

    def resolve(self, token, *, page=None, logout=False, fresh=False):
        key = digest(token)
        if not key:
            return None
        with self._transaction() as (data, current):
            row = data["rows"].get(key)
            if not row or row["kind"] != "session":
                return None
            if page is not None and page != row["id"]:
                raise OtherSession()
            now = int(time.time())
            if fresh and not approved_until(row, now):
                raise NeedsApproval()
            if logout:
                del data["rows"][key]
            elif now - row["used"] >= TOUCH:
                row["used"] = now
            return current[row["device"]]

    def listed(self, token):
        """The sessions of this robot, as the page shows them."""
        with self._transaction() as (data, _):
            own = data["rows"][digest(token)]
            rows = [dict(id=r["id"], name=r["name"], started=r["issued"], last_used=r["used"], current=r is own)
                    for r in data["rows"].values() if r["kind"] == "session" and r["device"] == own["device"]]
            return dict(sessions=rows, approved_until=approved_until(own, int(time.time())))

    def end(self, scope, public_id):
        with self._transaction() as (data, _):
            keys = [k for k, r in data["rows"].items() if r["device"] == scope.device_id and "id" in r and r["id"] == public_id]
            if not keys:
                raise KeyError()
            del data["rows"][keys[0]]

    def _close(self, device):
        """In memory first. The sessions are refused from now on, also while the file cannot be written; the reconciler tries again."""
        with self.guard:
            self.numbers.pop(device, None)
            self.closed[device] = object()

    def logout_all(self, scope):
        self._close(self._valid(scope))
        self.reconcile()

    # --- The owner's side ----------------------------------------------------------------------------------------------

    def status(self, scope):
        with self._transaction() as (data, _):
            device = self._valid(scope)
            robot = self._robot(data, scope)
            count = sum(r["kind"] == "session" and r["device"] == device for r in data["rows"].values())
        now = time.monotonic()
        with self.guard:
            wait, wrong = self._wait(device), self.wrong.get(device, ())
            guessing = len(wrong) >= GUESSING and wrong[0] > now - 3600
        return dict(code=robot["code"][:4] + "-" + robot["code"][4:], sessions=count, pin_required=self.pin_required,
                    pin_set=bool(robot["pin"]), numbers_blocked_until=int(time.time() + wait) if wait else None,
                    guessing=guessing, signin_ready=bool(self.trusted))

    def new_code(self, scope):
        """The live number ends, the sessions stay."""
        with self._transaction() as (data, _):
            device = self._valid(scope)
            self._robot(data, scope)["code"] = self._new_code(data)
        with self.guard:
            self.numbers.pop(device, None)
            self.wrong.pop(device, None)

    def unblock(self, scope):
        with self.guard:
            self.made.pop(self._valid(scope), None)

    def set_pin(self, scope, pin):
        _require(pin is None or isinstance(pin, str) and re.fullmatch(r"[0-9]{6,12}", pin))
        salt = secrets.token_hex(16)
        record = pin and dict(salt=salt, hash=_scrypt(pin, salt))
        self._close(self._valid(scope))
        with self._transaction() as (data, _):
            self._robot(data, scope)["pin"] = record

    # --- The number ----------------------------------------------------------------------------------------------------

    def ready(self, scope):
        """Whether a number can lead to a sign-in: the owner has opened the admin's page, which makes the code. In memory only."""
        robot = self.robots.get(scope.device_id)
        return bool(self.trusted and robot and robot["code"] and (robot.get("pin") or not self.pin_required))

    def _live(self, device):
        number = self.numbers.get(device)
        return number if number and number.left > 0 else None

    def live(self, device):
        with self.guard:
            return self._live(device)

    def _wait(self, device):
        """Seconds until this robot may have a new number."""
        made, now = self.made.setdefault(device, deque()), time.monotonic()
        while made and made[0] <= now - 3600:
            made.popleft()
        return made[0] + 3600 - now if len(made) >= NUMBERS_PER_HOUR else 0

    def number(self, scope):
        """(the live Number, 0) or (None, seconds to wait for a new one). Only for a connection that proved the robot's key."""
        device, binding = scope.device_id, assignment(scope)
        with self.guard:
            number = self._live(device)
            if number and number.binding == binding:
                return number, 0
            if wait := self._wait(device):
                return None, wait
            self.made[device].append(time.monotonic())
            digits = "".join(str(10 + secrets.randbelow(90)) for _ in range(2))
            number = self.numbers[device] = Number(device, binding, digits, time.monotonic() + NUMBER_TTL)
            return number, 0

    def known(self, token, kind="session"):
        """In memory, so that invented cookies and links take no worker and no file. True while the file is not readable: then that decides."""
        return bool(digest(token)) and (not self.loaded or self.rows.get(digest(token), {}).get("kind") == kind)

    def public_id(self, token):
        return self.rows.get(digest(token), {}).get("id", "")

    def check(self, digits, *, code=None, token=None):
        """The Number these belong to, None for every failure. In memory only: this is all that a wrong try costs."""
        digits = re.sub(r"[\s,.-]", "", digits) if isinstance(digits, str) else ""
        digits = digits if re.fullmatch(r"[0-9]{4}", digits) else "-" * 4
        code = re.sub(r"[\s-]", "", code).upper() if isinstance(code, str) else ""
        with self.guard:
            if token:
                device = self.rows.get(digest(token), {}).get("device")
            else:
                device = next((d for d, r in self.robots.items() if r["code"] == code), None)
            number, robot = self._live(device), self.robots.get(device)
            same = hmac.compare_digest(number.digits if number else "0" * 4, digits)
            if not (number and robot and same and tuple(robot["binding"]) == number.binding):
                if device and code:
                    self.wrong.setdefault(device, deque(maxlen=GUESSING)).append(time.monotonic())
                if number and robot and not same and digits[0] != "-":  # Four digits are few: only this keeps them from being guessed.
                    number.misses += 1
                    if number.misses >= MISSES:
                        del self.numbers[device]
                return None
            if self.pin_required:
                if not robot["pin"] or number.tries >= PIN_TRIES:
                    return None
                number.tries += 1  # Counted before anything slow runs, so that parallel tries get no more.
            return number

    def _pin_right(self, number, pin):
        if not self.pin_required:
            return True
        record = (self.robots.get(number.device) or {}).get("pin")
        right = bool(record) and isinstance(pin, str) and len(pin) <= 12 and hmac.compare_digest(_scrypt(pin, record["salt"]), record["hash"])
        with self.guard:
            if not right and number.tries >= PIN_TRIES and self.numbers.get(number.device) is number:
                del self.numbers[number.device]
        return right

    def _use(self, number, scope):
        """The number is used up here, once, unless a sign-out, a new code, another household or wrong PINs came first."""
        with self.guard:
            if self._live(number.device) is not number or not matches(number.device, number.binding, scope):
                return False
            del self.numbers[number.device]
            return True

    def _notify(self, data, scope, notice):
        notices = self._robot(data, scope)["notices"]
        if notice not in notices:
            notices.append(notice)

    def sign_in(self, number, pin, name):
        if not self._pin_right(number, pin):
            return None
        with self._transaction() as (data, current):
            scope = current.get(number.device)
            if not self._use(number, scope):
                return None
            self._notify(data, scope, "signin")
            return self._open(data["rows"], scope, name)

    def approve(self, number, pin, token):
        if not self._pin_right(number, pin):
            return None
        with self._transaction() as (data, current):
            row, scope = data["rows"].get(digest(token)), current.get(number.device)
            if not row or row["kind"] != "session" or row["device"] != number.device or not self._use(number, scope):
                return None
            row["approved"] = row["used"] = int(time.time())
            self._notify(data, scope, "approval")
            return approved_until(row, row["approved"])

    # --- What the robot still has to say -------------------------------------------------------------------------------

    def notices(self, device):
        return tuple((self.robots.get(device) or {}).get("notices", ()))

    def told(self, scope, notices):
        with self._transaction() as (data, _):
            if robot := data["robots"].get(scope.device_id):
                robot["notices"] = [n for n in robot["notices"] if n not in notices]


def approved_until(row, now):
    return row["approved"] + APPROVAL_TTL if 0 <= now - row["approved"] < APPROVAL_TTL else None
