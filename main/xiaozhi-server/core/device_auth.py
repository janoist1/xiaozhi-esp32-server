"""Device proof verification shared by OTA, WebSocket and device HTTP endpoints."""

import hashlib
import heapq
import hmac
import math
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from ipaddress import ip_address

from loguru import logger

from core.device_keys import DeviceKeyStore, b64url, key_path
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


def _challenge_mac(auth_key, device_id, client_id, ts, random):
    key = hmac.digest(auth_key.encode("utf-8"), b"devauth-challenge", hashlib.sha256)
    message = f"chal|{device_id}|{client_id}|{ts}|{random}".encode("utf-8")
    return b64url(hmac.digest(key, message, hashlib.sha256)[:16])


def _new_challenge(auth_key, device_id, client_id, now):
    ts = str(int(now))
    random = b64url(secrets.token_bytes(16))
    return f"{ts}.{random}.{_challenge_mac(auth_key, device_id, client_id, ts, random)}"


def _auth_config(config):
    return config["server"].get("auth") or {}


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


def header_values(headers, name):
    if hasattr(headers, "getall"):  # aiohttp
        return headers.getall(name, ())
    if hasattr(headers, "get_all"):  # websockets
        return headers.get_all(name)
    return [value for key, value in headers.items() if key.lower() == name.lower()]


def single_header(headers, name):
    values = header_values(headers, name)
    return values[0] if len(values) == 1 else None


def _client_ip(headers, peer):
    if isinstance(peer, tuple):
        peer = peer[0]
    try:
        address = ip_address(peer)
    except ValueError:
        return None
    if address.is_loopback:
        forwarded = single_header(headers, "CF-Connecting-IP")
        if forwarded:
            try:
                return str(ip_address(forwarded))
            except ValueError:
                pass
    return str(address)


def _rate_keys(device_id, headers, peer):
    # Never a device-id-only key: the MAC is public, so anyone could lock the real robot out with bad proofs.
    address = _client_ip(headers, peer)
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
            return "rate_limited"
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


class DeviceAuth:
    def __init__(self, capacity=16384):
        self._store = DeviceKeyStore()
        self._challenges = _ReplayCache(capacity)
        self._nonces = _ReplayCache(capacity)
        self._limiter = _FailureLimiter(capacity)
        self._lock = threading.Lock()

    def check(self, config, scope, headers, device_id, peer, *, from_headers=True):
        """Check device proof after the endpoint's allowlist check."""
        active_mode = mode(config)
        if active_mode == "off":
            return Decision()

        device_id = normalize(device_id)
        log_scope = "http" if scope.startswith("http:") else scope
        log_id = redact(device_id)
        if device_id.startswith("demo:"):
            logger.debug(f"device auth: no_key {log_scope} {log_id}")
            return Decision(403, {"success": False, "error": "device_auth_required"})

        record = self._store.lookup(key_path(_auth_config(config)), device_id, logger)
        strict = active_mode == "enforce" or (record is not None and record.require)
        proof = header_values(headers, "Device-Auth")
        capable = "1" in header_values(headers, "Device-Auth-Version")
        rate_keys = _rate_keys(device_id, headers, peer)

        with self._lock:
            clock = time.monotonic()
            retry = self._limiter.retry_after(rate_keys, clock)
            if retry:
                logger.debug(f"device auth: rate_limited {log_scope} {log_id}")
                return Decision(429, {"success": False, "error": "rate_limited"}, retry)

            # Grace: an unkeyed device stays on the legacy path even if it already sends proofs, so a robot can be
            # provisioned before (or without) the server import without locking it out.
            if (not proof or record is None) and not strict and not (scope == "ota" and record and capable):
                logger.warning(f"device auth: legacy {log_scope} access for {log_id}")
                return Decision()

            now = time.time()
            client_id = single_header(headers, "Client-Id")
            auth_key = config["server"]["auth_key"] if scope == "ota" else None
            if record is None:
                reason = "no_key"
            elif (not from_headers or not single_header(headers, "Device-Id")
                  or not client_id or not device_id or _INVALID_ID_CHARACTERS.search(client_id)):
                reason = "bad_format"
            elif not proof:
                reason = "missing"
            elif scope == "ota" and strict and not capable:
                reason = "bad_format"
            elif len(proof) != 1 or len(proof[0]) > 512 or not (fields := _PROOF.fullmatch(proof[0])):
                reason = "bad_format"
            else:
                reason = self._verify(record.key, scope, auth_key, device_id, client_id, fields.groups(), now)

            if reason is None:
                logger.info(f"device auth ok {scope} {log_id}")
                return Decision(200)
            logger.debug(f"device auth: {reason} {log_scope} {log_id}")

            if scope != "ota" or reason != "missing":
                retry = self._limiter.fail(rate_keys, clock)
            if retry or reason == "rate_limited":
                return Decision(429, {"success": False, "error": "rate_limited"}, retry or 1)

            payload = {"success": False, "error": "device_auth_required"}
            if scope == "ota" and record is None:
                return Decision(403, payload)
            if scope == "ota" and client_id and not _INVALID_ID_CHARACTERS.search(client_id):
                payload["device_auth"] = {
                    "version": 1,
                    "challenge": _new_challenge(auth_key, device_id, client_id, now),
                    "expires_in": CHALLENGE_TTL,
                    "server_time": int(now * 1000),
                }
            return Decision(401, payload)

    def legacy_failure(self, config, scope, headers, device_id, peer):
        """Count a failed legacy check on the grace path."""
        if mode(config) != "grace":
            return 0
        device_id = normalize(device_id)
        keys = _rate_keys(device_id, headers, peer)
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
            expected = _challenge_mac(auth_key, device_id, client_id, ts_text, challenge[2])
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
        expected = sign(key, scope, device_id, client_id, ts_text, nonce)
        if not hmac.compare_digest(signature, expected):
            return "bad_sig"
        return cache.consume((device_id, nonce), ts, now, expiry)


device_auth = DeviceAuth()
