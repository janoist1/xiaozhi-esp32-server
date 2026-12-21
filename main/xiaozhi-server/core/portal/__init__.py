"""One-time links and sessions shared by the private and public listeners."""
import hashlib
import json
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from urllib.parse import urlsplit

from core.board import assignment, unique_object
from core.board.links import public_base
from core.households import normalize
from core.utils.history_store import atomic_json

LOGIN_TTL = 600
SESSION_TTL = 30 * 86400
MAX_SESSIONS = 10


def origin(config):
    options = config.get("portal")
    if not isinstance(options, dict) or options.get("enabled") is not True:
        return None
    base = public_base({"board": options} if options.get("public_base_url") else config)
    if base and not urlsplit(base).path:
        return base
    return None


def digest(token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def matches(row, scope):
    return (scope is not None and scope._setup is not None and scope.device_id == row["device"]
            and assignment(scope) == tuple(row["binding"]))


class Sessions:
    def __init__(self, scopes):
        self.scopes = scopes
        self.path = scopes.data / "admin/portal.json"
        self.lock = threading.Lock()
        self.changes = deque()

    def _read(self):
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except FileNotFoundError:
            return {}
        if not isinstance(rows, dict):
            raise ValueError()
        for key, row in rows.items():
            if (not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(row, dict)
                    or set(row) != {"kind", "device", "binding", "issued"}
                    or row["kind"] not in ("login", "session")
                    or not isinstance(row["device"], str) or not row["device"]
                    or normalize(row["device"]) != row["device"]
                    or not isinstance(row["binding"], list) or len(row["binding"]) != 3
                    or not all(isinstance(s, str) and s for s in row["binding"])
                    or type(row["issued"]) is not int or row["issued"] < 0):
                raise ValueError()
        return rows

    @contextmanager
    def _transaction(self):
        # The lock lives in the worker, so cancellation cannot race an atomic replace.
        with self.lock:
            original = self._read()
            now = int(time.time())
            rows = {k: r for k, r in original.items() if 0 <= now - r["issued"] <
                    (LOGIN_TTL if r["kind"] == "login" else SESSION_TTL)}
            devices = {r["device"] for r in rows.values()}
            current = {d: self.scopes.resolve_robot(d) for d in devices}
            # Keep even a brief removal followed by a return to the same assignment.
            pending = len(self.changes)
            for i in range(pending):
                resolve = self.changes[i]
                rows = {k: r for k, r in rows.items() if matches(r, resolve(r["device"]))}
            rows = {k: r for k, r in rows.items() if matches(r, current[r["device"]])}
            yield rows, current
            if rows != original:
                atomic_json(self.path, rows)
            for _ in range(pending):
                self.changes.popleft()

    def reconcile(self):
        with self._transaction():
            pass

    def issue(self, scope):
        with self._transaction() as (rows, _):
            if not scope or not scope._setup or not scope.current():
                raise ValueError()
            token = secrets.token_urlsafe(32)
            rows[digest(token)] = dict(kind="login", device=scope.device_id,
                                       binding=list(assignment(scope)), issued=int(time.time()))
            return token

    def login(self, token):
        with self._transaction() as (rows, current):
            key = digest(token)
            row = rows.get(key)
            if not row or row["kind"] != "login":
                return None
            del rows[key]
            scope = current[row["device"]]
            active = [k for k, r in rows.items() if r["kind"] == "session" and matches(r, scope)]
            # JSON preserves insertion order for sessions issued in the same second.
            for old in active[:max(0, len(active) + 1 - MAX_SESSIONS)]:
                del rows[old]
            session = secrets.token_urlsafe(32)
            rows[digest(session)] = dict(row, kind="session", issued=int(time.time()))
            return session

    def resolve(self, token, *, logout=False):
        key = digest(token)
        if not key:
            return None
        with self._transaction() as (rows, current):
            row = rows.get(key)
            if not row or row["kind"] != "session":
                return None
            if logout:
                del rows[key]
            return current[row["device"]]

    def logout_all(self, scope):
        with self._transaction() as (rows, _):
            if not scope or not scope._setup or not scope.current():
                raise ValueError()
            for key, row in list(rows.items()):
                if matches(row, scope):
                    del rows[key]
