"""One process, one bounded registry shared by HTTP and WebSocket admission."""

import asyncio
import hashlib
import math
import re
import secrets
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from ipaddress import ip_address
from threading import RLock
from urllib.parse import urlsplit

from core.demo import WS_PATH, headers_of
from core.demo.budget import BudgetError, DailyBudget, Reservation, Units
from core.demo.config import DemoSettings, GOODBYE


class Denied(Exception):
    def __init__(self, status, reason, retry=None):
        self.status, self.reason = status, reason
        self.retry = max(1, math.ceil(retry)) if retry is not None else None


@dataclass(eq=False, repr=False)
class Lease:
    device: str
    client: str
    expires: float
    ticket_digest: bytes
    turn: Reservation
    goodbye: Reservation
    session_id: str = ""
    started: float = 0


def _ip(value):
    if "%" in value:
        raise ValueError
    address = ip_address(value.strip())
    return getattr(address, "ipv4_mapped", None) or address


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


async def _siteverify(secret, token):
    from core.demo.providers import post_json
    return await post_json("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                           data={"secret": secret, "response": token}, timeout=3)


class DemoAdmission:
    def __init__(self, settings, budget=None, *, clock=time.monotonic, wall=time.time,
                 verify=_siteverify, providers=None):
        self.settings = settings
        self.budget = budget
        self.clock, self.wall = clock, wall
        self.verify, self.providers = verify, providers
        self.lock = RLock()
        self.pending = {}
        self.active = set()
        self.sockets = set()
        self.unverified = 0
        self.verifying = 0
        self.rates = {}
        self.salt = secrets.token_bytes(32)
        self.counts = Counter()
        self.closed = False
        self.sweeper = None

    @classmethod
    def start(cls, config):
        settings = DemoSettings.from_config(config)
        service = cls(settings)
        if settings.available:
            try:
                from core.demo.providers import ProviderPool
                service.budget = DailyBudget(settings)
                service.providers = ProviderPool(settings)
                service.sweeper = asyncio.create_task(service._sweep_loop())
            except Exception:
                service.budget = None
        return service

    def check_enabled(self):
        if self.closed or not self.settings.enabled:
            raise Denied(404, "disabled")
        if not self.settings.available or self.budget is None or self.budget.failed:
            raise Denied(503, "unavailable", 60)

    def check_rate(self, peer, headers):
        try:
            address = _ip(peer)
        except (ValueError, TypeError):
            raise Denied(400, "invalid_request") from None
        s = self.settings
        if not s.trusted_proxy_cidrs or any(address in net for net in s.trusted_proxy_cidrs):
            values = [v for k, v in headers_of(headers) if k.lower() == "cf-connecting-ip"]
            if len(values) == 1:
                try:
                    address = _ip(values[0])
                except ValueError:
                    pass
        key = hashlib.blake2s(address.packed, key=self.salt).digest()
        with self.lock:
            self.sweep()
            if key not in self.rates and len(self.rates) >= 4096:
                raise Denied(429, "rate_limited", s.mint_window_s)
            attempts = self.rates.setdefault(key, deque())
            if len(attempts) >= s.mint_per_ip:
                raise Denied(429, "rate_limited", attempts[0] + s.mint_window_s - self.clock())
            attempts.append(self.clock())

    async def challenge(self, body):
        s = self.settings
        if not s.turnstile.enabled:
            if body:
                raise Denied(400, "invalid_request")
            return
        if not body:
            raise Denied(403, "challenge_required")
        token = body.get("turnstile_token")
        if len(body) != 1 or not isinstance(token, str) or not 1 <= len(token) <= 2048:
            raise Denied(400, "invalid_request")
        if self.verifying >= 6:
            raise Denied(503, "full", 15)
        self.verifying += 1
        try:
            result = await asyncio.wait_for(self.verify(s.challenge_secret, token), 3)
            valid = (result.get("success") is True
                     and result.get("hostname") == urlsplit(s.origin).hostname
                     and result.get("action") == "mikrobi_demo")
        except Exception:
            raise Denied(503, "unavailable", 60) from None
        finally:
            self.verifying -= 1
        if not valid:
            raise Denied(403, "challenge_failed")

    def mint(self):
        s = self.settings
        with self.lock:
            self.sweep()
            self.check_enabled()
            if len(self.pending) + len(self.active) >= s.max_sessions:
                raise Denied(503, "full", 15)
            while True:
                device = "demo-" + secrets.token_hex(16)
                client = "demo-client-" + secrets.token_hex(16)
                token = "d1_" + secrets.token_urlsafe(32)
                digest = _digest(token)
                if not any(lease.device == device or lease.client == client or lease.ticket_digest == digest
                           for lease in (*self.pending.values(), *self.active)):
                    break
            expires = datetime.fromtimestamp(self.wall() + s.ticket_s, timezone.utc)
            try:
                turn, goodbye = self.budget.reserve(self.budget.turn, Units(tts_chars=len(GOODBYE)))
            except BudgetError as exc:
                raise Denied(503, exc.reason, exc.retry) from None
            self.pending[digest] = Lease(device, client, self.clock() + s.ticket_s, digest, turn, goodbye)
            self.counts["mint"] += 1
            return {
                "status": "ok", "device_id": device, "client_id": client,
                "websocket": {"url": "wss://" + urlsplit(s.origin).netloc + WS_PATH, "token": token},
                "expires_at": expires.isoformat().replace("+00:00", "Z"), "expires_in": s.ticket_s,
                "limits": {k: getattr(s, k) for k in
                           ("session_s", "idle_s", "listen_idle_s", "utterance_s", "max_turns", "auto_vad")},
            }

    def claim(self, device, client, token):
        if not isinstance(token, str) or not re.fullmatch(r"d1_[A-Za-z0-9_-]{43}", token):
            raise Denied(4401, "unauthorized")
        digest = _digest(token)
        with self.lock:
            self.sweep()
            lease = self.pending.get(digest)
            if (self.closed or lease is None or lease.device != device or lease.client != client
                    or self.clock() >= lease.expires):
                raise Denied(4401, "unauthorized")
            del self.pending[digest]
            lease.started = self.clock()
            lease.session_id = str(uuid.uuid4())
            self.active.add(lease)
            self.counts["started"] += 1
            return lease

    def begin_turn(self, lease):
        with self.lock:
            if lease not in self.active or self.budget.failed:
                raise BudgetError()
            if lease.turn and lease.turn.day != self.budget.today():
                self.budget.settle(lease.turn)
                lease.turn = None
            if lease.turn is None:
                lease.turn, = self.budget.reserve(self.budget.turn)
            return lease.turn

    def end_turn(self, lease):
        with self.lock:
            self.budget.settle(lease.turn)
            lease.turn = None

    def release(self, lease, outcome="disconnect"):
        with self.lock:
            if lease in self.active:
                self.active.remove(lease)
                self.counts["ended", outcome] += 1
            for hold in (lease.turn, lease.goodbye):
                try:
                    self.budget.settle(hold)
                except BudgetError:
                    pass  # The debit stands and all new spending is disabled.

    def sweep(self):
        with self.lock:
            now = self.clock()
            for digest, lease in list(self.pending.items()):
                if self.closed or lease.expires <= now:
                    del self.pending[digest]
                    self.release(lease)
            for key, times in list(self.rates.items()):
                while times and times[0] <= now - self.settings.mint_window_s:
                    times.popleft()
                if not times:
                    del self.rates[key]

    async def _sweep_loop(self):
        while True:
            await asyncio.sleep(1)
            self.sweep()

    async def shutdown(self):
        self.closed = True
        tasks = list(self.sockets)
        if self.sweeper:
            tasks.append(self.sweeper)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.sweep()
        for lease in list(self.active):
            self.release(lease)
        if self.providers:
            self.providers.close()
