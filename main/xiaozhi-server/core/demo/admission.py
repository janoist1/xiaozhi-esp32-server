"""One process, one bounded registry shared by HTTP and WebSocket admission."""

import asyncio
import hashlib
import logging
import math
import secrets
import time
import uuid
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from ipaddress import ip_address
from urllib.parse import urlsplit

from core.demo import TICKET, WS_PATH, headers_of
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
    source: bytes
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


def _serialized(operation):
    """One ledger operation in flight. Finish the state transition even on cancellation."""
    @wraps(operation)
    async def run(self, *args, **kwargs):
        async def write():
            async with self.writer:
                return await operation(self, *args, **kwargs)

        job = asyncio.create_task(write())
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            await asyncio.gather(job, return_exceptions=True)
            raise
    return run


class DemoAdmission:
    def __init__(self, settings, budget=None, *, clock=time.monotonic, wall=time.time,
                 verify=_siteverify, providers=None):
        self.settings = settings
        self.budget = budget
        self.clock, self.wall = clock, wall
        self.verify, self.providers = verify, providers
        self.writer = asyncio.Lock()
        self.pending = {}
        self.active = set()
        self.sockets = set()
        self.unverified = 0
        self.unverified_by_ip = Counter()
        self.reserved_hellos = set()
        self.minting = 0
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
            component = "demo.daily budget"
            try:
                budget = DailyBudget(settings)
                component = "Azure Speech and Opus providers"
                from core.demo.providers import ProviderPool, SpeechUnavailable

                try:
                    providers = ProviderPool(settings)
                except SpeechUnavailable:
                    logging.getLogger(__name__).error(
                        "Web demo unavailable: Azure Speech SDK could not load. Check azure-cognitiveservices-speech.")
                    return service
                component = "demo admission sweeper"
                loop = asyncio.get_running_loop()
                service.sweeper = loop.create_task(service._sweep_loop())
            except Exception as exc:
                logging.getLogger(__name__).error("Web demo unavailable: could not start %s (%s).",
                                                  component, type(exc).__name__)
            else:
                service.budget = budget
                service.providers = providers
        return service

    def check_enabled(self):
        if self.closed or not self.settings.enabled:
            raise Denied(404, "disabled")
        if not self.settings.available or self.budget is None or self.budget.failed:
            raise Denied(503, "unavailable", 60)

    def source_key(self, peer, headers):
        try:
            address = _ip(peer)
        except (ValueError, TypeError):
            raise Denied(400, "invalid_request") from None
        if any(address in net for net in self.settings.trusted_proxies):
            values = [v for k, v in headers_of(headers) if k.lower() == "cf-connecting-ip"]
            if len(values) == 1:
                try:
                    address = _ip(values[0])
                except (ValueError, TypeError):
                    pass
        return hashlib.blake2s(address.packed, key=self.salt).digest()

    def check_rate(self, peer, headers):
        key = self.source_key(peer, headers)
        s = self.settings
        now = self.clock()
        if key not in self.rates and len(self.rates) >= 4096:
            raise Denied(429, "rate_limited", s.mint_window_s)
        attempts = self.rates.setdefault(key, deque())
        while attempts and attempts[0] <= now - s.mint_window_s:
            attempts.popleft()
        if len(attempts) >= s.mint_per_ip:
            raise Denied(429, "rate_limited", attempts[0] + s.mint_window_s - now)
        attempts.append(now)
        return key

    def begin_hello(self, ws):
        s = self.settings
        peer = getattr(ws, "remote_address", None)
        if self.closed or not peer:
            raise Denied(4429, "overload")
        try:
            source = self.source_key(peer[0], ws.request.headers)
        except Denied:
            raise Denied(4429, "overload") from None
        if self.unverified_by_ip[source] >= s.max_pending_hellos_per_ip:
            raise Denied(4429, "overload")
        if self.unverified >= s.max_pending_hellos:
            # Leave room to read a first frame while tickets are outstanding.
            # The ticket is available only after the WebSocket upgrade.
            now = self.clock()
            outstanding = sum(lease.expires > now for lease in self.pending.values())
            if self.unverified >= s.max_pending_hellos + outstanding:
                raise Denied(4429, "overload")
        self.unverified += 1
        self.unverified_by_ip[source] += 1
        return source

    def end_hello(self, source):
        self.unverified_by_ip[source] -= 1
        if not self.unverified_by_ip[source]:
            del self.unverified_by_ip[source]
        self.unverified -= 1

    @contextmanager
    def reserve_hello(self, token):
        digest = self._pending_ticket(token).ticket_digest
        if digest in self.reserved_hellos:
            raise Denied(4429, "overload")
        self.reserved_hellos.add(digest)
        try:
            yield
        finally:
            self.reserved_hellos.remove(digest)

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

    @_serialized
    async def mint(self, source):
        s = self.settings
        await self._expire()
        self.check_enabled()
        if len(self.pending) + len(self.active) >= s.max_sessions:
            raise Denied(503, "full", 15)
        for lease in self.pending.values():
            if lease.source == source:
                raise Denied(429, "rate_limited", lease.expires - self.clock())
        while True:
            device = "demo-" + secrets.token_hex(16)
            client = "demo-client-" + secrets.token_hex(16)
            token = "d1_" + secrets.token_urlsafe(32)
            digest = _digest(token)
            if not any(lease.device == device or lease.client == client or lease.ticket_digest == digest
                       for lease in (*self.pending.values(), *self.active)):
                break
        try:
            turn, goodbye = await asyncio.to_thread(
                self.budget.reserve, self.budget.turn, Units(tts_chars=len(GOODBYE)))
        except BudgetError as exc:
            raise Denied(503, exc.reason, exc.retry) from None
        expires = datetime.fromtimestamp(self.wall() + s.ticket_s, timezone.utc)
        self.pending[digest] = Lease(device, client, self.clock() + s.ticket_s, source, digest, turn, goodbye)
        self.counts["mint"] += 1
        return {
            "status": "ok", "device_id": device, "client_id": client,
            "websocket": {"url": "wss://" + urlsplit(s.origin).netloc + WS_PATH, "token": token},
            "expires_at": expires.isoformat().replace("+00:00", "Z"), "expires_in": s.ticket_s,
            "limits": {k: getattr(s, k) for k in
                       ("session_s", "idle_s", "listen_idle_s", "utterance_s", "max_turns", "auto_vad")},
        }

    def _pending_ticket(self, token):
        if not isinstance(token, str) or not TICKET.fullmatch(token):
            raise Denied(4401, "unauthorized")
        lease = self.pending.get(_digest(token))
        if self.closed or lease is None or self.clock() >= lease.expires:
            raise Denied(4401, "unauthorized")
        return lease

    def claim(self, device, client, token):
        # Registry mutations are confined to the event loop. Claim never
        # waits for disk and moves the lease between sets without yielding.
        lease = self._pending_ticket(token)
        if lease.device != device or lease.client != client:
            raise Denied(4401, "unauthorized")
        del self.pending[lease.ticket_digest]
        lease.source = b""
        lease.started = self.clock()
        lease.session_id = str(uuid.uuid4())
        self.active.add(lease)
        self.counts["started"] += 1
        return lease

    @_serialized
    async def begin_turn(self, lease):
        if lease not in self.active or self.budget.failed:
            raise BudgetError()
        if lease.turn and lease.turn.day != self.budget.today():
            await asyncio.to_thread(self.budget.settle, lease.turn)
            lease.turn = None
        if lease.turn is None:
            lease.turn, = await asyncio.to_thread(self.budget.reserve, self.budget.turn)
        return lease.turn

    @_serialized
    async def report_tokens(self, hold, tokens):
        if hold not in self.budget.held:
            return
        extra = tokens - hold.limit.llm_tokens
        if extra > 0:
            await asyncio.to_thread(self.budget.debit_overrun, hold.day, extra)
            hold.limit = hold.limit._replace(llm_tokens=tokens)
        # TTS may have updated the same tuple while the debit was in flight.
        hold.used = hold.used._replace(llm_tokens=tokens)

    @_serialized
    async def end_turn(self, lease):
        await asyncio.to_thread(self.budget.settle, lease.turn)
        lease.turn = None

    def _refund(self, lease):
        for hold in (lease.turn, lease.goodbye):
            try:
                self.budget.settle(hold)
            except BudgetError:
                pass  # The debit stands and all new spending is disabled.

    @_serialized
    async def release(self, lease, outcome="disconnect"):
        if lease in self.active:
            await asyncio.to_thread(self._refund, lease)
            self.active.remove(lease)
            self.counts["ended", outcome] += 1

    async def _expire(self):
        for digest, lease in list(self.pending.items()):
            if self.pending.get(digest) is lease and (self.closed or lease.expires <= self.clock()):
                del self.pending[digest]
                await asyncio.to_thread(self._refund, lease)

    @_serialized
    async def sweep(self):
        await self._expire()
        now = self.clock()
        for key, times in list(self.rates.items()):
            while times and times[0] <= now - self.settings.mint_window_s:
                times.popleft()
            if not times:
                del self.rates[key]

    async def _sweep_loop(self):
        while True:
            await asyncio.sleep(1)
            await self.sweep()

    async def shutdown(self):
        self.closed = True
        tasks = list(self.sockets)
        if self.sweeper:
            tasks.append(self.sweeper)
        for task in tasks:
            task.cancel()
        try:
            if self.providers:
                await self.providers.close()
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.sweep()
            for lease in list(self.active):
                await self.release(lease)
