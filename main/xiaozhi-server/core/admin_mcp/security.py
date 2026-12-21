"""Private transport credentials, upload grants and bounded write-ahead audit."""
import asyncio
import json
import logging
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from core.admin_mcp.settings import FLAGS, ROBOT, Refused
from core.utils.log_redact import SENSITIVE, safe_text

log = logging.getLogger(__name__)
AUDIT_BYTES = 1024 * 1024
REJECTED_BYTES = 64 * 1024
TTL = 300


def credential(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("Unsafe credential directory")
    directory.chmod(0o700)
    path = directory / "token"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory) as tmp:
            tmp.write(secrets.token_urlsafe(32).encode("ascii"))
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("Invalid token permissions")
        token = f.read(45)
        if not re.fullmatch(rb"[A-Za-z0-9_-]{43}\n?", token):
            raise ValueError("Invalid token")
    log.info("Admin MCP credential path %s", path)
    return b"Bearer " + token.rstrip()


class Uploads:
    def __init__(self):
        self.pending = {}
        self.lock = asyncio.Lock()

    def begin(self):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v > now}
        if len(self.pending) >= 4:
            raise Refused("Too many pending uploads")
        token = secrets.token_urlsafe(32)
        self.pending[token] = now + TTL
        path = "/upload/" + token
        return dict(path=path, expires_in=TTL,
                    curl=f'curl --fail-with-body --data-binary @release.tar "$ADMIN_MCP_URL{path}"')

    def consume(self, token):
        return self.pending.pop(token, 0) > time.monotonic()


def safe_arguments(args):
    # Unknown fields, malformed objects and free text cannot smuggle nested secrets.
    result = {}
    for key in (*ROBOT, "device", "group", "version", "volume", "micpga", "miclevel",
                "post_gain_playback_db", "bytes"):
        if key not in args:
            continue
        value = args[key]
        if key == "features" and isinstance(value, dict):
            result[key] = {k: v for k, v in value.items() if k in FLAGS and type(v) is bool}
        elif isinstance(value, str) and key != "name" and not SENSITIVE.search(value):
            result[key] = safe_text(value)[:80]
        elif value is None or type(value) in (bool, int) and abs(value) <= 10**9:
            result[key] = value
        else:
            result[key] = "***"
    if len(result) != len(args):
        result["other"] = "***"
    return result


class Audit:
    def __init__(self, directory):
        self.path = directory / "audit.jsonl"
        self.rejected = directory / "rejected.jsonl"
        self.recent = deque()
        self.suppressed = 0
        self.lock = threading.Lock()

    def _write(self, path, entry, limit, sync):
        with self.lock:
            entry["time"] = datetime.now(timezone.utc).isoformat()
            line = (json.dumps(entry, allow_nan=False) + "\n").encode()
            if path.exists() and path.stat().st_size + len(line) > limit:
                path.replace(path.with_suffix(".jsonl.1"))
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(path, flags, 0o600), "ab") as out:
                if stat.S_IMODE(os.fstat(out.fileno()).st_mode) != 0o600:
                    os.fchmod(out.fileno(), 0o600)
                out.write(line)
                if sync:
                    out.flush()
                    os.fsync(out.fileno())

    async def reject(self, peer, code):
        # Reserve a slot on the listener loop before submitting any disk work.
        now = time.monotonic()
        while self.recent and self.recent[0] <= now - 60:
            self.recent.popleft()
        if len(self.recent) >= 60:
            self.suppressed += 1
            return
        self.recent.append(now)
        entry = dict(peer=peer, status=code, suppressed=self.suppressed)
        self.suppressed = 0
        try:
            await asyncio.to_thread(self._write, self.rejected, entry, REJECTED_BYTES, False)
        except OSError:
            self.suppressed += entry["suppressed"] + 1

    def _append(self, event, outcome, error, **details):
        entry = dict(event, outcome=outcome, error_class=error, **details)
        self._write(self.path, entry, AUDIT_BYTES, True)

    @asynccontextmanager
    async def attempt(self, peer, tool, args):
        event = dict(id=secrets.token_hex(8), peer=peer, tool=tool, arguments=safe_arguments(args))
        try:
            await asyncio.to_thread(self._append, event, "intent", None)
        except OSError:
            log.error("Admin MCP audit unavailable. Write refused.")
            raise Refused("Audit unavailable. Write refused.") from None
        status = {"outcome": "success", "error": None}
        try:
            yield status
        except BaseException as exc:
            status.update(outcome="failed", error=type(exc).__name__)
            raise
        finally:
            try:
                await asyncio.to_thread(self._append, event, **status)
            except OSError:
                log.error("Admin MCP audit outcome unavailable for %s", event["id"])
