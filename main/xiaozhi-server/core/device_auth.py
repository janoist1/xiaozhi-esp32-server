"""Device proof verification shared by OTA, WebSocket and device HTTP endpoints."""

import asyncio
import hashlib
import heapq
import hmac
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network

from loguru import logger

from core import households
from core.device_keys import DeviceKeyStore, b64url, fingerprint, key_path
from core.households import normalize
from core.utils.log_redact import redact

CHALLENGE_TTL = 120
CHALLENGE_FUTURE = 5
PROOF_WINDOW = 300
NONCE_TTL = 600
FAILURE_WINDOW = 300
FAILURE_LIMIT = 10
_PROOF = re.compile(r"v1 ts=([0-9]+) nonce=([A-Za-z0-9_.-]{1,128}) sig=([A-Za-z0-9_-]{42}[AEIMQUYcgkosw048])")
_CHALLENGE = re.compile(r"([0-9]+)\.([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{22})")
_INVALID_ID_CHARACTERS = re.compile(r"[\r\n\ud800-\udfff]")
_mode_log_lock = threading.Lock()
_invalid_mode_logged = False


def canonical(scope, device_id, client_id, ts, nonce) -> bytes:
    return "\n".join(("xiaozhi-devauth-v1", scope, normalize(device_id), client_id, str(ts), nonce)).encode("utf-8")


def sign(key, scope, device_id, client_id, ts, nonce) -> str:
    return b64url(hmac.digest(key, canonical(scope, device_id, client_id, ts, nonce), hashlib.sha256))


def _challenge_mac(auth_key, device_id, client_id, ts, random, *, dummy=False):
    domain = b"devauth-dummy" if dummy else b"devauth-challenge"
    key = hmac.digest(auth_key.encode("utf-8"), domain, hashlib.sha256)
    message = f"chal|{device_id}|{client_id}|{ts}|{random}".encode("utf-8")
    return b64url(hmac.digest(key, message, hashlib.sha256)[:16])


def _new_challenge(auth_key, device_id, client_id, now, *, dummy=False):
    ts = str(int(now))
    random = b64url(secrets.token_bytes(16))
    mac = _challenge_mac(auth_key, device_id, client_id, ts, random, dummy=dummy)
    return f"{ts}.{random}.{mac}"


# Fail closed if the eligibility refresher has not published for this long.
SNAPSHOT_MAX_AGE = 30


def _auth_config(config):
    return config["server"].get("auth") or {}


def _allowlist_source(config):
    if "_households" in config:
        return id(config["_households"])
    auth = _auth_config(config)
    return auth.get("households_file"), auth.get("known_devices_file")


def _settings(config):
    settings = _auth_config(config).get("device_auth")
    return settings if isinstance(settings, dict) else {}


def mode(config):
    global _invalid_mode_logged
    auth = _auth_config(config)
    if "device_auth" not in auth:
        return "off"
    settings = auth["device_auth"]
    if isinstance(settings, dict):
        configured = settings.get("mode")
        if configured is False:
            return "off"
        if configured in ("off", "grace", "enforce"):
            return configured
    with _mode_log_lock:
        if not _invalid_mode_logged:
            logger.error("device auth: missing or invalid mode, enforcing device authentication")
            _invalid_mode_logged = True
    return "enforce"


def _require_store(config):
    return _settings(config).get("require_store", mode(config) == "enforce") is not False


def header_values(headers, name):
    if hasattr(headers, "getall"):  # aiohttp
        return headers.getall(name, ())
    if hasattr(headers, "get_all"):  # websockets
        return headers.get_all(name)
    return [value for key, value in headers.items() if key.lower() == name.lower()]


def single_header(headers, name):
    values = header_values(headers, name)
    return values[0] if len(values) == 1 else None


def _valid_pair(device, client):
    return bool(device and not _INVALID_ID_CHARACTERS.search(device)
                and client and client.strip() and not _INVALID_ID_CHARACTERS.search(client))


def valid_ids(headers):
    return _valid_pair(normalize(single_header(headers, "Device-Id")), single_header(headers, "Client-Id"))


def _unsupported(config):
    if config.get("read_config_from_api"):
        return "manager-api mode uses legacy Java OTA tokens"
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
        return "device key files require POSIX file permissions and O_NOFOLLOW"


def _trusted_proxies(config):
    settings = _auth_config(config).get("device_auth")
    demo = config.get("demo")
    peers = ("127.0.0.1", "::1")
    if isinstance(demo, dict):
        peers = demo.get("trusted_proxies", peers)
    if isinstance(settings, dict):
        peers = settings.get("trusted_proxies", peers)
    if isinstance(peers, (list, tuple)):
        try:
            return tuple(ip_network(peer.strip()) for peer in peers)
        except (ValueError, AttributeError):
            pass
    logger.error("device auth: invalid trusted_proxies, ignoring CF-Connecting-IP")
    return ()


def _client_ip(headers, peer, trusted_proxies):
    if isinstance(peer, tuple):
        peer = peer[0]
    try:
        address = ip_address(peer)
    except ValueError:
        return None
    address = getattr(address, "ipv4_mapped", None) or address
    if any(address in network for network in trusted_proxies):
        forwarded = single_header(headers, "CF-Connecting-IP")
        if forwarded and "%" not in forwarded:
            try:
                address = ip_address(forwarded)
                return str(getattr(address, "ipv4_mapped", None) or address)
            except ValueError:
                pass
    return str(address)


def _rate_keys(device_id, headers, peer, trusted_proxies):
    # Never a device-id-only key: the MAC is public, so anyone could lock the real robot out with bad proofs.
    address = _client_ip(headers, peer, trusted_proxies)
    if not address:
        return [("device", device_id)] if device_id else []
    keys = [("ip", address)]
    if device_id:
        keys.append(("device_ip", device_id, address))
    return keys


class _ReplayCache:
    def __init__(self, capacity):
        self._capacity = capacity
        self._expirations = []
        self._keys = set()
        self._expired_through = -1
        self._full_logged = False

    def consume(self, key, ts, now, expires):
        """Return an error code or remember the proof until its replay window ends."""
        while self._expirations and self._expirations[0][0] <= now:
            _, expired_ts, expired_key = heapq.heappop(self._expirations)
            self._keys.remove(expired_key)
            self._expired_through = max(self._expired_through, expired_ts)
        # A rollback can put an already discarded proof back in the wall-clock window.
        if ts <= self._expired_through:
            return "expired"
        if key in self._keys:
            return "replay"
        if len(self._keys) >= self._capacity:
            if not self._full_logged:
                logger.warning("device auth: replay_cache_full")
                self._full_logged = True
            return "rate_limited"
        self._full_logged = False
        self._keys.add(key)
        heapq.heappush(self._expirations, (expires, ts, key))
        return None


class _FailureLimiter:
    def __init__(self, capacity):
        self._capacity = capacity
        self._failures = OrderedDict()

    def retry_after(self, keys, now):
        cutoff = now - FAILURE_WINDOW
        while self._failures and next(iter(self._failures.values()))[-1] <= cutoff:
            self._failures.popitem(last=False)

        until = now
        for key in keys:
            times = self._failures.get(key)
            if times and len(times) == FAILURE_LIMIT:
                until = max(until, times[-1] + FAILURE_WINDOW)
        return math.ceil(until - now)

    def fail(self, keys, now):
        cutoff = now - FAILURE_WINDOW
        for key in keys:
            times = self._failures.setdefault(key, deque(maxlen=FAILURE_LIMIT))
            while times and times[0] <= cutoff:
                times.popleft()
            times.append(now)
            self._failures.move_to_end(key)
        while len(self._failures) > self._capacity:
            self._failures.popitem(last=False)
        return self.retry_after(keys, now)


@dataclass(frozen=True)
class Decision:
    # None delegates authentication to the existing legacy path.
    status: int | None = None
    payload: dict | None = field(default=None, repr=False)
    retry_after: int = 0
    key_fingerprint: str | None = field(default=None, repr=False)


class DeviceAuth:
    def __init__(self, capacity=16384):
        self._store = DeviceKeyStore()
        self._trusted_proxies = ()
        self._challenges = _ReplayCache(capacity)
        self._nonces = _ReplayCache(capacity)
        self._limiter = _FailureLimiter(capacity)
        self._lock = threading.Lock()
        self._standalone = (None, 0, frozenset())

    def refresh_allowlist(self, config, interval=2):
        """Handlers without a ScopeRegistry need only membership."""
        # The refresher normally republishes every interval / 2. The longer expiry only
        # fails closed when refreshing has stalled, so slow I/O never denies a robot.
        expires = time.monotonic() + max(interval, SNAPSHOT_MAX_AGE)
        try:
            data = households._data(config)
            devices = frozenset(data["devices"]) if data is not None else frozenset()
        except Exception as exc:
            logger.error(f"Cannot refresh robot allowlist ({type(exc).__name__})")
            devices = frozenset()
        self._standalone = _allowlist_source(config), expires, devices

    def known_cached(self, config, device_id):
        source, expires, devices = self._standalone
        return not households.enabled(config) or (
            source == _allowlist_source(config) and time.monotonic() < expires and normalize(device_id) in devices
        )

    async def start(self, config, interval=2, *, scopes=None):
        """Prime before either listener starts. Refresh independently of request workers."""
        active = mode(config) != "off"
        if active and (reason := _unsupported(config)):
            logger.error(f"device auth: {reason}, refusing robot access")
            active = False
        if active:
            self._trusted_proxies = _trusted_proxies(config)
            path = key_path(_auth_config(config))
            require_store = _require_store(config)
        elif scopes is None:
            return

        def refresh():
            if scopes is None:
                self.refresh_allowlist(config, interval)
            else:
                scopes.refresh_eligibility(interval)
            if active:
                self._store.refresh(path, logger, require_store=require_store)

        async def watch():
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="robot-auth")
            try:
                while True:
                    # Refresh early so ordinary I/O latency never opens an expiry gap.
                    await asyncio.sleep(interval / 2)
                    await asyncio.get_running_loop().run_in_executor(pool, refresh)
            finally:
                pool.shutdown(wait=False)

        await asyncio.to_thread(refresh)
        return asyncio.create_task(watch())

    def snapshot(self, config):
        if not _unsupported(config):
            return self._store.snapshot(key_path(_auth_config(config)), require_store=_require_store(config))

    def check(self, config, scope, headers, device_id, peer, *, from_headers=True, allowed=True):
        """Unknown IDs follow the same challenge and failure limits as known IDs."""
        active_mode = mode(config)
        if active_mode == "off":
            return Decision()

        device_id = normalize(device_id)
        log_scope = "http" if scope.startswith("http:") else scope
        log_id = redact(device_id)
        snapshot = self.snapshot(config)
        eligible = allowed and snapshot is not None and not device_id.startswith("demo:")
        record = snapshot.records.get(device_id) if eligible else None
        strict = not eligible or active_mode == "enforce" or (record is not None and record.require)
        proof = header_values(headers, "Device-Auth")
        capable = "1" in header_values(headers, "Device-Auth-Version")
        if scope == "ota":
            # Unkeyed robots can still boot in grace on their first, proof-less POST.
            # An explicit OTA proof must go through verification, even before key import.
            legacy = not proof and not (record and capable)
        else:
            legacy = not proof or record is None
        client_id = single_header(headers, "Client-Id")
        usable_ids = from_headers and single_header(headers, "Device-Id") and _valid_pair(device_id, client_id)
        if not usable_ids and (scope == "ota" or scope.startswith("http:")):
            # A request without usable IDs must not reveal or spend the IP failure budget.
            logger.debug(f"device auth: bad_format {log_scope} {log_id}")
            return Decision(401, {"success": False, "error": "device_auth_required"})
        with self._lock:
            now = time.time()
            auth_key = config["server"]["auth_key"] if scope == "ota" else None
            if not usable_ids:
                reason = "bad_format"
            elif not strict and legacy:
                logger.warning(f"device auth: legacy {log_scope} access for {log_id}")
                return Decision()
            elif not proof:
                reason = "missing"
            elif scope == "ota" and strict and not capable:
                reason = "bad_format"
            elif len(proof) != 1 or len(proof[0]) > 512 or not (fields := _PROOF.fullmatch(proof[0])):
                reason = "bad_format"
            else:
                reason = self._verify(record.key if record else None, scope, auth_key,
                                      device_id, client_id, fields.groups(), now)

            if reason is None:
                logger.info(f"device auth ok {scope} {log_id}")
                return Decision(200, key_fingerprint=fingerprint(record.key, full=True) if scope == "ws" else None)
            logger.debug(f"device auth: {reason} {log_scope} {log_id}")

            # A valid proof that cannot be stored is not an authentication failure.
            if reason == "rate_limited":
                return Decision(429, {"success": False, "error": "rate_limited"}, 1)

            # The initial OTA challenge is stateless and does not spend the failure budget.
            if scope != "ota" or reason != "missing":
                rate_keys = _rate_keys(device_id, headers, peer, self._trusted_proxies)
                retry = self._limiter.fail(rate_keys, time.monotonic())
                if retry:
                    return Decision(429, {"success": False, "error": "rate_limited"}, retry)

            payload = {"success": False, "error": "device_auth_required"}
            if scope == "ota" and usable_ids:
                payload["device_auth"] = {
                    "version": 1,
                    "challenge": _new_challenge(auth_key, device_id, client_id, now, dummy=record is None),
                    "expires_in": CHALLENGE_TTL,
                    "server_time": int(now * 1000),
                }
            return Decision(401, payload)

    def legacy_failure(self, config, scope, headers, device_id, peer):
        """Count a failed legacy check on the grace path."""
        if mode(config) != "grace":
            return 0
        device_id = normalize(device_id)
        keys = _rate_keys(device_id, headers, peer, self._trusted_proxies)
        with self._lock:
            clock = time.monotonic()
            retry = self._limiter.retry_after(keys, clock) or self._limiter.fail(keys, clock)
        reason = "rate_limited" if retry else "missing"
        logger.debug(f"device auth: {reason} {scope} {redact(device_id)}")
        return retry

    def _verify(self, key, scope, auth_key, device_id, client_id, fields, now):
        ts_text, nonce, signature = fields
        ts = int(ts_text)
        seconds = int(now)
        if scope == "ota":
            challenge = _CHALLENGE.fullmatch(nonce)
            if challenge is None or challenge[1] != ts_text:
                return "bad_challenge"
            expected = _challenge_mac(auth_key, device_id, client_id, ts_text, challenge[2], dummy=key is None)
            if not hmac.compare_digest(challenge[3], expected):
                return "bad_challenge"
            past, future = CHALLENGE_TTL, CHALLENGE_FUTURE
            cache, expiry = self._challenges, ts + CHALLENGE_TTL + 1
        else:
            past = future = PROOF_WINDOW
            cache = self._nonces
            # Keep future-dated proofs through the final accepted timestamp second.
            expiry = max(now + NONCE_TTL, ts + PROOF_WINDOW + 1)

        if seconds - ts > past:
            return "expired"
        if ts - seconds > future:
            return "future"
        expected = sign(key or bytes(32), scope, device_id, client_id, ts_text, nonce)
        matches = hmac.compare_digest(signature, expected)
        if key is None:
            return "no_key"
        if not matches:
            return "bad_sig"
        return cache.consume((device_id, nonce), ts, now, expiry)


device_auth = DeviceAuth()
