"""Persistent board bearers, scoped to one current robot assignment."""
import asyncio
import io
import json
import os
import re
import secrets
import tempfile
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from core.households import normalize
from core.utils.history_store import atomic_json
from . import UNSCOPED, assignment, hub, unique_object

CONFIG_HINT = "Állítsd be a board.public_base_url-t (https)."


def current_binding(scopes, device):
    if scopes is None:
        return UNSCOPED
    scope = scopes.resolve_robot(device)
    return assignment(scope) if scope else None


def durable_json(path, data):
    """On the disk when it returns, so that a file written after it is never the only one to survive a power cut."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        try:
            json.dump(data, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class Links:
    def __init__(self, path="data/admin/board.json"):
        self.path = Path(path)
        self._tokens = None
        self._generations = {}
        self._pending_revocations = set()
        self._fences = deque()
        self._broken = False
        self._lock = asyncio.Lock()

    @property
    def _generation_path(self):
        return self.path.with_suffix(".generations.json")

    @staticmethod
    def _read_map(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or any(not d or normalize(d) != d for d in data):
            raise ValueError("Invalid board link store")
        return data

    def _read(self):
        generations = self._generations
        rows = self._read_map(self.path)
        valid = {}
        for device, row in rows.items():
            if isinstance(row, str) and not generations:
                continue  # Unbound prototype links have no proof of ownership.
            if (not isinstance(row, dict) or not isinstance(row.get("token"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{32}", row["token"])
                    or not isinstance(row.get("binding"), list) or len(row["binding"]) != 3
                    or not all(isinstance(s, str) for s in row["binding"])
                    or type(row.get("generation")) is not int
                    or not 1 <= row["generation"] <= generations.get(device, 0)):
                raise ValueError("Invalid board link")
            if row["generation"] == generations[device]:
                valid[device] = row
        return valid

    async def _load(self):
        if self._tokens is None:
            try:
                generations = await asyncio.to_thread(self._read_map, self._generation_path)
                if any(type(n) is not int or n < 1 for n in generations.values()):
                    raise ValueError("Invalid board generations")
                self._generations = generations
                self._tokens = await asyncio.to_thread(self._read)
                self._broken = False
            except (OSError, ValueError, RecursionError):
                self._tokens = {}
                # Recovery must also invalidate any backup of the unreadable file.
                self._generations = {d: n + 1 for d, n in self._generations.items()}
                self._broken = True
                for device in tuple(hub.boards):
                    hub.retire(device, None)
        # All three entry points hold the lock here, even an idle reconcile
        # with no remaining rows. Never reload a revoked row from disk.
        if self._pending_revocations:
            try:
                await self._save(self._tokens)
            except OSError:
                pass  # Keep the affected devices fenced until a successful write.
        return self._tokens

    def _revoke(self, device):
        # No await between invalidating the bearer and clearing its viewers.
        old = self._tokens.pop(device, None)
        if old:
            self._pending_revocations.add(device)
        self._generations[device] = self._generations.get(device, 0) + 1
        board = hub.boards.get(device)
        if old and board and board.binding == tuple(old["binding"]):
            board.revoke()
            board.reset(board.owner)
            board.resumes.clear()

    def _persist(self, updated):
        # Commit the counters independently before replacing the bearer file.
        # A failed or rolled-back board.json then contains only stale generations.
        if self._broken:
            atomic_json(self.path, {})  # Never pair old rows with rebuilt counters.
        try:
            durable_json(self._generation_path, self._generations)
        except OSError:
            atomic_json(self.path, self._tokens)  # Still try to remove revoked rows.
            raise
        atomic_json(self.path, updated)

    async def _save(self, updated):
        # A cancelled request must not release the lock while its writer is running.
        writer = asyncio.create_task(asyncio.to_thread(self._persist, updated))
        try:
            await asyncio.shield(writer)
        finally:
            await writer
            self._tokens = updated
            self._pending_revocations.clear()
            self._broken = False

    def fence(self, resolve, *, loop=None):
        for device, board in hub.boards.copy().items():
            scope = resolve(device)
            if scope and board.binding == assignment(scope):
                continue
            if loop is None:
                hub.retire(device, None)
            else:
                # Invalidate immediately, but only touch asyncio objects on the loop.
                board.fence()
                loop.call_soon_threadsafe(self._retire, device, board)
        # Retain every snapshot, including removals followed by immediate returns.
        self._fences.append(resolve)

    @staticmethod
    def _retire(device, board):
        if hub.boards.get(device) is board:
            hub.retire(device, None)

    async def _apply_fences(self):
        # Only the holder of _lock can consume a fence. Keep it through cancellation.
        while self._fences:
            await self._reconcile(self._fences[0])
            self._fences.popleft()

    async def _binding(self, scopes, device):
        binding = await asyncio.to_thread(current_binding, scopes, device)
        # A reload may have raced (or been triggered by) the lookup. No bearer
        # can be returned until all observed changes have invalidated stale rows.
        await self._apply_fences()
        return binding

    def works(self, device, scope):
        """Whether this robot has a valid link. Reads only what is loaded (watch_assignments does that), and tells nobody the token."""
        device = normalize(device)
        row = (self._tokens or {}).get(device)
        return bool(row) and not self._broken and device not in self._pending_revocations and tuple(row["binding"]) == assignment(scope)

    async def token(self, device, rotate=False, *, scopes=None, scope=None, create=True):
        """create=False only looks: None when there is no valid link."""
        device = normalize(device)
        async with self._lock:
            rows = await self._load()
            binding = await self._binding(scopes, device)
            old = rows.get(device)
            changed = old and tuple(old["binding"]) != binding
            hub.retire(device, binding)
            if binding != assignment(scope) or (scope and scope.device_id != device):
                if changed:
                    self._revoke(device)
                    await self._save(rows)
                raise ValueError("Stale robot assignment")
            if device in self._pending_revocations or (self._broken and not rotate):
                return None
            if not create and (not old or changed):
                return None
            if rotate or not old or changed:
                self._revoke(device)
                row = dict(token=secrets.token_urlsafe(24), binding=list(binding),
                           generation=self._generations[device])
                await self._save({**rows, device: row})
                if await self._binding(scopes, device) != binding or device not in self._tokens:
                    self._revoke(device)
                    await self._save(self._tokens)
                    raise ValueError("Stale robot assignment")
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
            binding = await self._binding(scopes, found)
            if found not in rows:
                return None
            hub.retire(found, binding)
            if tuple(rows[found]["binding"]) != binding:
                self._revoke(found)
                await self._save(rows)
                return None
            return found, binding

    async def reconcile(self, resolve):
        """Remove retired assignments even when an open tab never reconnects."""
        async with self._lock:
            await self._load()
            await self._reconcile(resolve)
            await self._apply_fences()

    async def _reconcile(self, resolve):
        rows = self._tokens
        boards = hub.boards.copy()
        devices = rows.keys() | boards.keys()
        if not devices:
            return

        def bindings():
            return {d: assignment(scope) if (scope := resolve(d)) else None for d in devices}

        current = await asyncio.to_thread(bindings)
        for device, board in boards.items():
            if hub.boards.get(device) is board:
                hub.retire(device, current[device])
        stale = [d for d, row in rows.items() if tuple(row["binding"]) != current[d]]
        for device in stale:
            self._revoke(device)
        if stale:
            await self._save(rows)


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
