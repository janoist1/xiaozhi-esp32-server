"""Persistent board bearers, scoped to one current robot assignment."""
import asyncio
import io
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from core.households import normalize
from core.utils.history_store import atomic_json
from . import UNSCOPED, assignment, hub

CONFIG_HINT = "Állítsd be a board.public_base_url-t (https)."


def current_binding(scopes, device):
    if scopes is None:
        return UNSCOPED
    scope = scopes.resolve_robot(device)
    return assignment(scope) if scope else None


class Links:
    def __init__(self, path="data/admin/board.json"):
        self.path = Path(path)
        self._tokens = None
        self._lock = asyncio.Lock()

    def _read(self):
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(rows, dict):
            raise ValueError("Invalid board token file")
        # Old string-only entries have no proof of ownership. Never adopt them.
        return {device: row for device, row in rows.items()
                if isinstance(row, dict) and isinstance(row.get("token"), str)
                and isinstance(row.get("binding"), list) and len(row["binding"]) == 3}

    async def _load(self):
        if self._tokens is None:
            self._tokens = await asyncio.to_thread(self._read)
        return self._tokens

    async def _save(self, updated):
        # A cancelled request must not release the lock while its writer is running.
        writer = asyncio.create_task(asyncio.to_thread(atomic_json, self.path, updated))
        try:
            await asyncio.shield(writer)
        finally:
            await writer
            previous, self._tokens = self._tokens, updated
            for device, old in previous.items():
                new = updated.get(device)
                board = hub.boards.get(device)
                if old == new or not board or board.binding != tuple(old["binding"]):
                    continue
                if new and new["binding"] == old["binding"]:
                    board.revoke()
                else:
                    hub.retire(device, None)

    async def token(self, device, rotate=False, *, scopes=None, scope=None):
        device = normalize(device)
        async with self._lock:
            rows = await self._load()
            binding = current_binding(scopes, device)
            if binding != assignment(scope) or (scope and scope.device_id != device):
                raise ValueError("Stale robot assignment")
            old = rows.get(device)
            if rotate or not old or tuple(old["binding"]) != binding:
                row = dict(token=secrets.token_urlsafe(24), binding=list(binding))
                await self._save({**rows, device: row})
                if current_binding(scopes, device) != binding:
                    await self._save({k: v for k, v in self._tokens.items() if k != device})
                    raise ValueError("Stale robot assignment")
            hub.retire(device, binding)
            return self._tokens[device]["token"]

    async def resolve(self, token, scopes=None):
        async with self._lock:
            rows = await self._load()
            found = None
            candidate = token.encode()
            for device, row in rows.items():
                if secrets.compare_digest(candidate, row["token"].encode()):
                    found = device
            if found is None:
                return None
            binding = current_binding(scopes, found)
            if tuple(rows[found]["binding"]) != binding:
                board = hub.boards.get(found)
                try:
                    await self._save({k: v for k, v in rows.items() if k != found})
                finally:
                    # Fail closed even if the invalidation cannot be persisted.
                    if board and hub.boards.get(found) is board:
                        hub.retire(found, binding)
                return None
            hub.retire(found, binding)
            return found, binding

    async def reconcile(self, resolve):
        """Remove retired assignments even when an open tab never reconnects."""
        async with self._lock:
            rows = await self._load()
            boards = hub.boards.copy()
            devices = rows.keys() | boards.keys()
            if not devices:
                return

            def bindings():
                return {d: assignment(scope) if (scope := resolve(d)) else None for d in devices}

            current = await asyncio.to_thread(bindings)
            updated = {d: row for d, row in rows.items() if tuple(row["binding"]) == current[d]}
            try:
                if updated != rows:
                    await self._save(updated)
            finally:
                # A robot may have authenticated with a new binding during the file work.
                for device, board in boards.items():
                    if hub.boards.get(device) is board:
                        hub.retire(device, current[device])


links = Links()


def public_base(config):
    options = config.get("board")
    base = options.get("public_base_url") if isinstance(options, dict) else None
    if not isinstance(base, str) or not base.isprintable() or any(c.isspace() or c in "?#\\" for c in base):
        return None
    try:
        parts = urlsplit(base)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.port == 0):
            return None
    except ValueError:
        return None
    return base.rstrip("/")


def qr_svg(url):
    try:
        import segno
    except ImportError:
        return None
    output = io.BytesIO()
    segno.make_qr(url).save(output, kind="svg", scale=5, light="white", xmldecl=False)
    return output.getvalue().decode()
