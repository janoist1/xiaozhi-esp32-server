# ai-robot patch (mounted over core/api/ota_handler.py): OTA hands out a WebSocket config + token only to
# devices on the allowlist (server.auth.households_file or known_devices_file, see core/households.py), and with auth enabled
# every device gets a token (upstream `allowed_devices` would let listed devices in without one).
import asyncio
import json
import time
import base64
import hashlib
import hmac
import os
import re
import glob
from contextvars import Context, copy_context
from dataclasses import dataclass
from functools import partial
from time import monotonic
from typing import Dict, List, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit
from weakref import WeakValueDictionary
from aiohttp import web

from core.api.robot_privacy import allow_public_logs
from core.auth import AuthManager
from core.demo import reserved_identity
from core.device_auth import device_auth, mode, valid_ids
from core.device_keys import b64url
from core.ota.workers import OtaBusy, OtaWorkers
from core.utils import turn_record  # ai-robot: local turn observation
from core import households as known_devices
from core.utils.log_redact import redact
from core.utils.util import get_local_ip, get_vision_url
from core.api.base_handler import BaseHandler

TAG = __name__
DOWNLOAD_PATH = "/xiaozhi/ota/download/"
DOWNLOAD_TTL = 15 * 60
VERIFIED_ELIGIBILITY_BUDGET = 5.0
VERIFIED_BOOT_BUDGET = 6.5
# The store refuses to start a commit this long before the response cutoff. Only
# a commit already under way can still finish after the robot has been answered.
STORE_COMMIT_MARGIN = 0.1
MAX_VERIFIED_PENDING = 32


@dataclass
class _EligibilityJob:
    deadline: float
    task: asyncio.Task = None
    read_at: float = 0.0  # monotonic() just before the read that decided


async def _wait_until(job, deadline):
    """Keep the worker running, but never accept a result after the cutoff."""
    loop = asyncio.get_running_loop()
    remaining = deadline - loop.time()
    if remaining > 0:
        # Unlike wait_for before Python 3.12, wait never swallows a cancellation
        # that races with the job's completion. It also leaves the job running.
        await asyncio.wait({job}, timeout=remaining)
        # A busy loop can deliver the completion before an overdue timer callback.
        if job.done() and loop.time() < deadline:
            return job.result()
    raise asyncio.TimeoutError


async def _read_until(coro, deadline):
    """Read on the listener loop until the cutoff, then stop reading."""
    task = asyncio.ensure_future(coro)
    try:
        return await _wait_until(task, deadline)
    finally:
        if not task.done():
            task.cancel()
        elif not task.cancelled():
            task.exception()  # The cutoff may have hidden this failure.


def _monotonic_cutoff(until):
    """Convert a loop deadline for worker threads, never to a later moment."""
    now = monotonic()  # Sampled first: a pause between the two clocks only shortens it.
    return now + until - asyncio.get_running_loop().time()


def _start_before(cutoff, func, *args, **kwargs):
    """Refuse queued work whose caller has already been answered."""
    if monotonic() >= cutoff:
        raise asyncio.TimeoutError
    return func(*args, **kwargs)


_MAC = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{2}(?:[:._-]?[0-9a-f]{2}){5}(?![0-9a-f])")
_LONG_VALUE = re.compile(r"[\w+/=.~%:-]{20,}")


def _short_error(exc, *device_ids):
    """A bounded, one-line message without device ids, credentials, URLs or paths."""
    text = " ".join(str(exc).split())
    for value in filter(None, device_ids):
        text = re.sub(re.escape(value), "<device>", text, flags=re.IGNORECASE)
    text = _MAC.sub("<device>", redact(text))
    return _LONG_VALUE.sub("<value>", text)[:120]


class _VerifiedBusy(Exception):
    """Verified-pool cap. Deliberately not OtaBusy, so it can never become a 503."""


_FIRMWARE_NAME = re.compile(r"^[A-Za-z0-9.\-_]+\.bin$")


def _safe_basename(filename: str) -> str:
    # Prevent directory traversal
    return os.path.basename(filename)


def _legacy_version(version):
    """Match r35b's dotted ASCII decimals parsed into signed 32-bit ints."""
    if not isinstance(version, str) or not version.isascii():
        return None
    parts = []
    for part in version.split("."):
        digits = part.removeprefix("-")
        if not digits.isdigit():
            return None
        digits = digits.lstrip("0") or "0"
        if len(digits) > 10:
            return None
        value = -int(digits) if part.startswith("-") else int(digits)
        if not -2147483648 <= value <= 2147483647:
            return None
        parts.append(value)
    return tuple(parts)


@dataclass
class _DeviceObservations:
    """Listener-loop state shared by overlapping verified boots of one device."""
    device: str
    issued: int = 0
    latest: int = 0
    writing: bool = False
    pending: tuple | None = None


class OTAHandler(BaseHandler):
    def __init__(self, config: dict, scopes=None, *, ota=None):
        self.ota = ota
        self.signed_ota_enabled = ota is not None or (config.get("ota") or {}).get("enabled") is True
        self.scopes = scopes
        # Only a consumed, verified proof can enqueue work on the boot pool.
        self._legacy = OtaWorkers()
        self._verified = OtaWorkers()
        # Store and firmware work can block on a lock or disk. It must never hold
        # the workers that decide whether the next robot may boot.
        self._eligibility_workers = OtaWorkers()
        self._eligibility_jobs = {}
        # Blocked status writes must not occupy the workers needed for boot.
        self._status_workers = OtaWorkers()
        self._observation_futures = set()
        # Requests and completion callbacks keep their state alive until idle.
        self._observations = WeakValueDictionary()
        super().__init__(config)
        auth_config = config["server"].get("auth", {})
        self.auth_enable = auth_config.get("enabled", False)
        # 设备白名单
        self.allowed_devices = set(auth_config.get("allowed_devices", []))
        secret_key = config["server"]["auth_key"]
        expire_seconds = auth_config.get("expire_seconds")
        self.auth = AuthManager(secret_key=secret_key, expire_seconds=expire_seconds)

        # firmware storage
        self.bin_dir = os.path.join(os.getcwd(), "data", "bin")
        # cache structure: { 'updated_at': timestamp, 'ttl': seconds, 'files_by_model': { model: [(version, filename), ...] } }
        self._bin_cache: Dict = {
            "updated_at": 0,
            "ttl": config.get("firmware_cache_ttl", 30),
            "files_by_model": {},
        }
        self._bin_scan_generation = 0

    def _scan_firmware(self):
        files_by_model: Dict[str, List[Tuple[str, str]]] = {}
        try:
            if not os.path.isdir(self.bin_dir):
                os.makedirs(self.bin_dir, exist_ok=True)

            for path in glob.glob(os.path.join(self.bin_dir, "*.bin")):
                fname = os.path.basename(path)
                model, _, version = fname.removesuffix(".bin").rpartition("_")
                if model and _legacy_version(version) is not None:
                    files_by_model.setdefault(model, []).append((version, fname))

            for items in files_by_model.values():
                items.sort(key=lambda it: _legacy_version(it[0]), reverse=True)

            return files_by_model
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"刷新固件缓存失败: {e}")
            # keep previous cache if any

    async def _refresh_bin_cache_if_needed(self, run):
        # Only the listener publishes scans. A cancelled or timed-out request
        # cannot populate the cache after its worker eventually returns.
        now = int(time.time())
        ttl = int(self._bin_cache["ttl"])
        if now - self._bin_cache["updated_at"] < ttl and self._bin_cache["files_by_model"]:
            return
        self._bin_scan_generation += 1
        generation = self._bin_scan_generation
        files = await run(self._scan_firmware)
        if files is not None and generation == self._bin_scan_generation:
            self._bin_cache.update(files_by_model=files, updated_at=now)
            self.logger.bind(tag=TAG).info(f"Firmware cache refreshed: {len(files)} models")

    def generate_password_signature(self, content: str, secret_key: str) -> str:
        """生成MQTT密码签名

        Args:
            content: 签名内容 (clientId + '|' + username)
            secret_key: 密钥

        Returns:
            str: Base64编码的HMAC-SHA256签名
        """
        try:
            hmac_obj = hmac.new(
                secret_key.encode("utf-8"), content.encode("utf-8"), hashlib.sha256
            )
            signature = hmac_obj.digest()
            return base64.b64encode(signature).decode("utf-8")
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"生成MQTT密码签名失败: {type(e).__name__}")
            return ""

    def _get_websocket_url(self, local_ip: str, port: int) -> str:
        """获取websocket地址

        Args:
            local_ip: 本地IP地址
            port: 端口号

        Returns:
            str: websocket地址
        """
        server_config = self.config["server"]
        websocket_config = server_config.get("websocket", "")

        if "你的" not in websocket_config:
            return websocket_config
        else:
            return f"ws://{local_ip}:{port}/xiaozhi/v1/"

    def _download_signature(self, filename, exp):
        auth_key = self.config["server"]["auth_key"].encode("utf-8")
        key = hmac.digest(auth_key, b"devauth-download", hashlib.sha256)
        # Ota::Upgrade uses a fresh HTTP client without the robot identity headers.
        return b64url(hmac.digest(key, f"{filename}|{exp}".encode("utf-8"), hashlib.sha256))

    def _signed_download_url(self, filename, local_ip, http_port):
        vision = urlsplit(get_vision_url(self.config))
        if vision.scheme not in ("http", "https") or not vision.netloc:
            vision = urlsplit(f"http://{local_ip}:{http_port}")
        vision_path = "/mcp/vision/explain"
        prefix = vision.path.removesuffix(vision_path) if vision.path.endswith(vision_path) else ""
        exp = int(time.time()) + DOWNLOAD_TTL
        query = urlencode({"exp": exp, "sig": self._download_signature(filename, exp)})
        return urlunsplit((vision.scheme, vision.netloc, f"{prefix}{DOWNLOAD_PATH}{filename}", query, ""))

    def _valid_download(self, request, filename):
        expirations = request.query.getall("exp", ())
        signatures = request.query.getall("sig", ())
        if len(expirations) != 1 or len(signatures) != 1:
            return False
        exp, signature = expirations[0], signatures[0]
        return (re.fullmatch(r"[0-9]{1,12}", exp) is not None
                and re.fullmatch(r"[A-Za-z0-9_-]{43}", signature) is not None
                and time.time() < int(exp)
                and hmac.compare_digest(signature, self._download_signature(filename, exp)))

    @staticmethod
    def _observe(scope, device_id, version, model, remote):
        from core.device_scope import services_for
        services = services_for(scope) if scope else turn_record.services
        if services:
            services.devices.ota(device_id, version, model, remote)

    def _submit_observation(self, state, workers, func, *args):
        def log_failure(error):
            # redact() masks credentials but leaves ordinary MACs intact.
            label = hashlib.sha256(state.device.encode()).hexdigest()[:10]
            self.logger.bind(tag=TAG).error(
                f"OTA observation failed for device #{label}: {type(error).__name__}"
            )

        try:
            future = workers.submit(func, *args, essential=True)
        except Exception as exc:
            log_failure(exc)
            return None
        self._observation_futures.add(future)

        def finished(job):
            self._observation_futures.discard(job)
            if not job.cancelled() and (error := job.exception()) is not None:
                log_failure(error)

        future.add_done_callback(finished)
        return future

    def _queue_status(self, state, sequence, args):
        # A slower body or firmware lookup can finish after a later boot.
        if sequence <= state.latest:
            return
        state.latest = sequence
        if state.writing:
            # Keep only the newest waiting update, with its own log privacy.
            state.pending = (copy_context(), args)
            return
        self._start_status(state, args)

    def _start_status(self, state, args):
        def finished(_):
            state.writing = False
            if state.pending is not None:
                context, newest = state.pending
                state.pending = None
                context.run(self._start_status, state, newest)

        future = self._submit_observation(state, self._status_workers, self._observe, *args)
        if future is not None:
            state.writing = True
            future.add_done_callback(finished)

    async def handle_post(self, request):
        """处理 OTA POST 请求

        This handler will:
        - read device id/client id (as before)
        - attempt to determine device model and current firmware version (prefer headers, fallback to body)
        - include an armed bootstrap offer after a verified OTA proof when signed OTA is enabled
        - otherwise use data/bin firmware selection when signed OTA is disabled
        """
        boot_deadline = asyncio.get_running_loop().time() + VERIFIED_BOOT_BUDGET
        active = mode(self.config) != "off"
        if active and not valid_ids(request.headers):
            response = web.json_response({"success": False, "error": "device_auth_required"}, status=401,
                                         headers={"Cache-Control": "no-store"})
            self._add_cors_headers(response)
            return response
        if reserved_identity(request):
            response = web.json_response({"success": False, "message": "unknown device"}, status=403)
            self._add_cors_headers(response)
            return response
        scope = None
        token = None
        try:
            if self.scopes and not active:
                from core.device_scope import private_logs
                device = request.headers.get("device-id", "")
                scope, private = await self._legacy.run(self.scopes.resolve_ota, device)
                token = private_logs.set(private or private_logs.get())
            response = await self._robot_post(request, scope, active, boot_deadline)
        except OtaBusy:
            response = web.json_response({"success": False, "error": "busy"}, status=503,
                                         headers={"Retry-After": "1", "Cache-Control": "no-store"})
        finally:
            if token is not None:
                private_logs.reset(token)
        self._add_cors_headers(response)
        return response

    async def _run_verified(self, func, *args, until, **kwargs):
        # Check and submit on the listener loop without yielding between them.
        if self._verified._pending >= MAX_VERIFIED_PENDING:
            raise _VerifiedBusy()
        if asyncio.get_running_loop().time() >= until:
            raise asyncio.TimeoutError
        job = self._verified.submit(_start_before, _monotonic_cutoff(until), func, *args,
                                    essential=True, **kwargs)
        return await _wait_until(job, until)

    def _eligibility(self, device_id):
        if not self.scopes:
            return known_devices.is_known(self.config, device_id), None, True
        scope, private = self.scopes.resolve_ota(device_id)
        return bool(scope and scope.current()), scope, private

    def _read_verified_eligibility(self, device):
        data = known_devices._data(self.config)
        if data is not None and "_households" not in self.config:
            # households turns a failed read into an empty list. Decide only from
            # a snapshot that is still the loaded one. If the read failed, or another
            # reader has replaced the snapshot since, its origin is unknown: read again.
            with known_devices._lock:
                cache = known_devices._cache
                loaded = cache["data"] is data and cache["mtime"] is not None
            if not loaded:
                raise OSError("allowlist unavailable")
        if not self.scopes:
            return data is None or device in data["devices"], None, True
        scope, private = self.scopes.resolve_ota_snapshot(device, data)
        if scope is not None and not scope.current():
            # Revoked, reassigned or unreadable since the snapshot. The next read decides.
            raise OSError("allowlist changed during lookup")
        # With no allowlist the fallback legacy scope identifies no public owner.
        return scope is not None, scope, private or data is None

    def _boot_warning(self, message):
        # Fixed text in a clean context: visible even while the request is log-private.
        Context().run(self.logger.bind(tag=TAG).warning, message)

    def _eligibility_failure(self, reason):
        self._boot_warning(f"Verified OTA eligibility {reason}")
        return False, None, True

    def _offer_timeout(self):
        self._boot_warning("Verified OTA firmware lookup timed out, offer omitted")

    async def _lookup_eligibility(self, device, job):
        def read():
            job.read_at = monotonic()
            return self._read_verified_eligibility(device)

        loop = asyncio.get_running_loop()
        deadline = job.deadline
        delay = 0.1
        try:
            while loop.time() < deadline:
                try:
                    # At most one job per device: _eligibility_jobs bounds this pool.
                    return await asyncio.shield(self._eligibility_workers.submit(
                        _start_before, _monotonic_cutoff(deadline), read, essential=True))
                except Exception:
                    if loop.time() + delay >= deadline:
                        break
                    await asyncio.sleep(delay)
                    delay = min(0.5, delay * 2)
            return self._eligibility_failure("read failed after retries")
        finally:
            del self._eligibility_jobs[device]

    async def _verified_eligibility(self, device, boot_deadline):
        # Admission and removal run on the listener loop. A timed-out or disconnected
        # waiter must leave the slot occupied until the shared worker actually finishes.
        loop = asyncio.get_running_loop()
        asked = monotonic()
        while loop.time() < boot_deadline:
            job = self._eligibility_jobs.get(device)
            if job is None:
                if len(self._eligibility_jobs) >= MAX_VERIFIED_PENDING:
                    return self._eligibility_failure("limit reached")
                job = _EligibilityJob(loop.time() + VERIFIED_ELIGIBILITY_BUDGET)
                job.task = asyncio.create_task(self._lookup_eligibility(device, job))
                self._eligibility_jobs[device] = job
            try:
                result = await _wait_until(job.task, min(job.deadline, boot_deadline))
            except asyncio.TimeoutError:
                break
            # A joined lookup may have read the list before this boot arrived. Its
            # approval could predate a revocation, so ask again. The next lookup
            # starts after our arrival, which ends the loop.
            if not result[0] or job.read_at >= asked:
                return result
        return self._eligibility_failure("timed out")

    @staticmethod
    def _refusal(decision):
        response = web.json_response(decision.payload, status=decision.status)
        response.headers["Cache-Control"] = "no-store"
        if decision.retry_after:
            response.headers["Retry-After"] = str(decision.retry_after)
        return response

    async def _robot_post(self, request, scope, active, boot_deadline):
        try:
            device_id = request.headers.get("device-id", "")
            client_id = request.headers.get("client-id", "")
            verified = False
            if active:
                # A successful check consumes the challenge. Never verify it again in a worker.
                decision = device_auth.check(self.config, "ota", request.headers, device_id,
                                             getattr(request, "remote", None))
                if decision.status not in (None, 200):
                    return self._refusal(decision)
                verified = decision.status == 200

            run = partial(self._run_verified, until=boot_deadline) if verified else self._legacy.run
            # Reserve v1 report ordering before a slow body can be overtaken by
            # another report.
            observation = None
            if verified:
                device = known_devices.normalize(device_id)
                state = self._observations.setdefault(device, _DeviceObservations(device))
                state.issued += 1
                sequence = state.issued
                if self.ota is not None:
                    # A trivial in-memory counter: allocate the v1 report order inline,
                    # right after the proof, so it can never be missing or reordered.
                    try:
                        observation = self.ota.next_observation()
                    except Exception as exc:
                        # legacy_post then allocates its own order; still record the boot.
                        self._boot_warning(f"OTA observation order unavailable: {type(exc).__name__}")
                try:
                    data = await _read_until(request.text(), boot_deadline)
                except asyncio.TimeoutError:
                    self._eligibility_failure("timed out reading body")
                    return self._refusal(device_auth.ota_challenge(self.config, device_id, client_id))
            else:
                data = await request.text()
            if active:
                if verified:
                    allowed, scope, private = await self._verified_eligibility(device, boot_deadline)
                else:
                    allowed, scope, private = await run(self._eligibility, device_id)
                if not allowed:
                    return self._refusal(device_auth.ota_challenge(self.config, device_id, client_id))
                if verified and not private:
                    allow_public_logs(request)
                    self.logger.bind(tag=TAG).info(f"device auth ok ota {redact(device)}")

            self.logger.bind(tag=TAG).debug(f"OTA请求方法: {request.method}")
            if not device_id or not client_id:
                raise ValueError("OTA请求设备ID或ClientID为空")
            log_device_id = redact(device_id)
            self.logger.bind(tag=TAG).info(f"OTA请求设备ID: {log_device_id}")
            self.logger.bind(tag=TAG).info(f"OTA请求ClientID: {redact(client_id)}")

            if not active:
                # Preserve the legacy recheck after reading the body.
                if self.scopes:
                    allowed = scope and await run(scope.current)
                else:
                    allowed = await run(known_devices.is_known, self.config, device_id)
                if not allowed:
                    self.logger.bind(tag=TAG).warning(f"OTA: unknown device {log_device_id}, refused")
                    return web.json_response({"success": False, "message": "unknown device"}, status=403)

            data_json = {}
            try:
                data_json = json.loads(data) if data else {}
            except Exception:
                data_json = {}

            server_config = self.config["server"]
            # Distinguish ports:
            # - websocket_port is used to construct websocket URL (server["port"])
            # - http_port is used to construct OTA download URLs (server["http_port"])
            websocket_port = int(server_config.get("port", 8000))
            http_port = int(server_config.get("http_port", 8003))
            local_ip = get_local_ip()

            # Determine device model (prefer headers)
            device_model = ""
            # header candidates
            for h in ("device-model", "device_model", "model"):
                if h in request.headers:
                    device_model = request.headers.get(h, "").strip()
                    break
            # body fallback
            if not device_model:
                try:
                    if "board" in data_json and isinstance(data_json["board"], dict):
                        device_model = data_json["board"].get("type", "")
                    elif "model" in data_json:
                        device_model = data_json.get("model", "")
                except Exception:
                    device_model = ""
            if not device_model:
                device_model = "default"

            # Determine device current version (prefer headers)
            version_header = ""
            for h in (
                "device-version",
                "device_version",
                "firmware-version",
                "app-version",
                "application-version",
            ):
                if h in request.headers:
                    version_header = request.headers.get(h, "")
                    break
            device_version = version_header.strip()
            if not device_version:
                try:
                    device_version = data_json.get("application", {}).get("version", "")
                except Exception:
                    device_version = ""
            reported_version = device_version
            if not device_version:
                device_version = "0.0.0"

            return_json = {
                "server_time": {
                    "timestamp": int(round(time.time() * 1000)),
                    "timezone_offset": server_config.get("timezone_offset", 8) * 60,
                },
                "firmware": {
                    "version": device_version,
                    "url": "",
                },
            }

            # existing mqtt/websocket logic (unchanged)
            mqtt_gateway_endpoint = server_config.get("mqtt_gateway") if not scope or scope.legacy else None

            if mqtt_gateway_endpoint:  # 如果配置了非空字符串
                # 尝试从请求数据中获取设备型号（已解析 above）
                try:
                    group_id = f"GID_{device_model}".replace(":", "_").replace(" ", "_")
                except Exception as e:
                    self.logger.bind(tag=TAG).error(f"获取设备型号失败: {e}")
                    group_id = "GID_default"

                mac_address_safe = device_id.replace(":", "_")
                mqtt_client_id = f"{group_id}@@@{mac_address_safe}@@@{mac_address_safe}"

                # 构建用户数据
                user_data = {"ip": "unknown"}
                try:
                    user_data_json = json.dumps(user_data)
                    username = base64.b64encode(user_data_json.encode("utf-8")).decode(
                        "utf-8"
                    )
                except Exception as e:
                    self.logger.bind(tag=TAG).error(f"生成用户名失败: {e}")
                    username = ""

                # 生成密码
                password = ""
                signature_key = server_config.get("mqtt_signature_key", "")
                if signature_key:
                    password = self.generate_password_signature(
                        mqtt_client_id + "|" + username, signature_key
                    )
                    if not password:
                        password = ""  # 签名失败则留空，由设备决定是否允许无密码
                else:
                    self.logger.bind(tag=TAG).warning("缺少MQTT签名密钥，密码留空")

                # 构建MQTT配置（直接使用 mqtt_gateway 字符串）
                return_json["mqtt"] = {
                    "endpoint": mqtt_gateway_endpoint,
                    "client_id": mqtt_client_id,
                    "username": username,
                    "password": password,
                    "publish_topic": "device-server",
                    "subscribe_topic": f"devices/p2p/{mac_address_safe}",
                }
                self.logger.bind(tag=TAG).info(f"为设备 {log_device_id} 下发MQTT网关配置")

            else:  # 未配置 mqtt_gateway，下发 WebSocket
                # 如果开启了认证，则进行认证校验
                token = ""
                if self.auth_enable:
                    if self.allowed_devices and not known_devices.enabled(self.config):
                        if device_id not in self.allowed_devices:
                            token = self.auth.generate_token(client_id, device_id)
                    else:
                        token = self.auth.generate_token(client_id, device_id)
                # NOTE: use websocket_port here
                return_json["websocket"] = {
                    "url": self._get_websocket_url(local_ip, websocket_port),
                    "token": token,
                }
                self.logger.bind(tag=TAG).info(
                    f"未配置MQTT网关，为设备 {log_device_id} 下发WebSocket配置"
                )

            # Every verified boot records its ordered version report in the v1 store,
            # which also selects an armed bootstrap offer.
            if self.ota is not None and verified:
                partition = data_json.get("ota") if isinstance(data_json, dict) else None
                slot = partition.get("label") if isinstance(partition, dict) else None
                try:
                    bootstrap = await run(
                        self.ota.legacy_post, device, device_model, reported_version, slot,
                        observation=observation, deadline=_monotonic_cutoff(boot_deadline) - STORE_COMMIT_MARGIN,
                    )
                    if bootstrap:
                        return_json["firmware"] = bootstrap
                except (asyncio.TimeoutError, TimeoutError):  # OtaDeadline; distinct types before Python 3.11.
                    self._offer_timeout()
                except _VerifiedBusy:
                    self._boot_warning("OTA legacy offer skipped (verified pool full)")
                except Exception as exc:
                    self._boot_warning("OTA bootstrap lookup failed: "
                                       f"{type(exc).__name__}: {_short_error(exc, device_id, device)}")
            elif not self.signed_ota_enabled and (not active or verified):
                await self._legacy_firmware(
                    return_json, device_model, version_header or reported_version, log_device_id, active,
                    run, local_ip, http_port,
                )

            # Queue optional status recording last, behind all work needed for
            # this response. Never retain the body or request in a worker.
            if scope or turn_record.services:
                args = (scope, device_id, device_version, device_model, request.remote)
                if verified:
                    self._queue_status(state, sequence, args)
                else:
                    await run(self._observe, *args)

            response = web.Response(
                text=json.dumps(return_json, separators=(",", ":")),
                content_type="application/json",
            )
            if self.ota is not None and return_json["firmware"].get("force") == 1:
                response.headers["Cache-Control"] = "no-store"
            elif active and return_json["firmware"].get("url"):
                response.headers["Cache-Control"] = "private, no-store"
        except (OtaBusy, web.HTTPRequestEntityTooLarge):
            raise
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"OTA POST处理异常: {type(e).__name__}")
            return_json = {"success": False, "message": "request error."}
            response = web.Response(
                text=json.dumps(return_json, separators=(",", ":")),
                content_type="application/json",
            )
        return response

    async def _legacy_firmware(self, return_json, device_model, device_version, log_device_id, active,
                               run, local_ip, http_port):
        try:
            current = _legacy_version(device_version)
            if current is None:
                self.logger.bind(tag=TAG).info(f"No usable legacy firmware version reported by {log_device_id}")
                return
            await self._refresh_bin_cache_if_needed(run)
            files_by_model = self._bin_cache.get("files_by_model", {})
            candidates = files_by_model.get(device_model, [])

            self.logger.bind(tag=TAG).info(
                f"查找型号 {redact(device_model)} 的固件，找到 {len(candidates)} 个候选"
            )

            chosen_url = ""
            chosen_version = device_version

            # Tuple order matches r35b: an equal prefix wins only with more segments.
            for ver, fname in candidates:
                newer = _legacy_version(ver)
                if newer is None or newer <= current:
                    continue
                if active:
                    if not _FIRMWARE_NAME.fullmatch(fname):
                        continue
                    chosen_url = self._signed_download_url(fname, local_ip, http_port)
                else:
                    chosen_url = get_vision_url(self.config).replace(
                        "/mcp/vision/explain", f"{DOWNLOAD_PATH}{fname}"
                    )
                chosen_version = ver
                break

            if chosen_url:
                return_json["firmware"]["version"] = chosen_version
                return_json["firmware"]["url"] = chosen_url
                self.logger.bind(tag=TAG).info(
                    f"为设备 {log_device_id} 下发固件 {redact(chosen_version)}"
                )
            else:
                self.logger.bind(tag=TAG).info(
                    f"No newer compatible legacy firmware for {log_device_id}"
                )

        except asyncio.TimeoutError:
            self._offer_timeout()
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"检查固件版本时出错: {type(e).__name__}")

    async def handle_get(self, request):
        """处理 OTA GET 请求"""
        try:
            server_config = self.config["server"]
            local_ip = get_local_ip()
            # use websocket port for websocket URL
            websocket_port = int(server_config.get("port", 8000))
            websocket_url = self._get_websocket_url(local_ip, websocket_port)
            message = f"OTA接口运行正常，向设备发送的websocket地址是：{websocket_url}"
            response = web.Response(text=message, content_type="text/plain")
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"OTA GET请求异常: {e}")
            response = web.Response(text="OTA接口异常", content_type="text/plain")
        finally:
            self._add_cors_headers(response)
            return response

    async def handle_download(self, request):
        """
        下载固件接口
        URL: /xiaozhi/ota/download/{filename}
        - 只允许下载 data/bin 目录下的 .bin 文件
        - filename 必须是 basename 且匹配安全的模式
        """
        if self.signed_ota_enabled:
            return web.Response(status=404)
        active = mode(self.config) != "off"
        try:
            fname = request.match_info.get("filename", "")
            if active:
                if not _FIRMWARE_NAME.fullmatch(fname) or not self._valid_download(request, fname):
                    raise web.HTTPNotFound()
            else:
                if not fname:
                    raise web.HTTPBadRequest(text="filename required")
                fname = _safe_basename(fname)
                if not _FIRMWARE_NAME.match(fname):
                    raise web.HTTPBadRequest(text="invalid filename")

            file_real = await asyncio.to_thread(self._resolve_download, fname, active=active)
            resp = web.FileResponse(path=file_real)
        except web.HTTPError as e:
            resp = e
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"固件下载异常: {e}")
            resp = web.Response(text="download error", status=500)
        if active:
            resp.headers["Cache-Control"] = "private, no-store"
        self._add_cors_headers(resp)
        return resp

    def _resolve_download(self, fname, *, active):
        file_real = os.path.realpath(os.path.join(self.bin_dir, fname))
        bin_dir_real = os.path.realpath(self.bin_dir)
        if not file_real.startswith(bin_dir_real + os.sep) and file_real != bin_dir_real:
            if active:
                raise web.HTTPNotFound()
            raise web.HTTPForbidden(text="forbidden")

        if not os.path.isfile(file_real):
            if active:
                raise web.HTTPNotFound()
            raise web.HTTPNotFound(text="file not found")

        return file_real
