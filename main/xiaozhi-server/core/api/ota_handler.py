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
import threading
from typing import Dict, List, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit
from aiohttp import web

from core.auth import AuthManager
from core.demo import reserved_identity
from core.device_auth import device_auth, has_ota_proof_shape, mode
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
_FIRMWARE_NAME = re.compile(r"^[A-Za-z0-9.\-_]+\.bin$")


def _safe_basename(filename: str) -> str:
    # Prevent directory traversal
    return os.path.basename(filename)


def _parse_version(ver: str) -> Tuple[int, ...]:
    # conservative parser: split by non-digit, keep numeric parts
    parts = re.findall(r"\d+", ver)
    return tuple(int(p) for p in parts) if parts else (0,)


def _legacy_version(version):
    """Match r35b's dotted ASCII decimals parsed into signed 32-bit ints."""
    if not isinstance(version, str) or not version.isascii():
        return None
    parts = []
    for part in version.split("."):
        if not part.isdigit():
            return None
        digits = part.lstrip("0") or "0"
        if len(digits) > 10 or (value := int(digits)) > 2147483647:
            return None
        parts.append(value)
    return tuple(parts)


def _is_higher_version(a: str, b: str) -> bool:
    """Return True if version string a > b (semver-like numeric compare)."""
    ta = _parse_version(a)
    tb = _parse_version(b)
    # compare tuple lexicographically, but allow different lengths
    maxlen = max(len(ta), len(tb))
    for i in range(maxlen):
        ai = ta[i] if i < len(ta) else 0
        bi = tb[i] if i < len(tb) else 0
        if ai > bi:
            return True
        if ai < bi:
            return False
    return False


class OTAHandler(BaseHandler):
    def __init__(self, config: dict, scopes=None, *, ota=None):
        self.ota = ota
        self.signed_ota_enabled = ota is not None or (config.get("ota") or {}).get("enabled") is True
        self.scopes = scopes
        # Independent bounded pools keep proof-less and malformed traffic off both
        # the default executor and the workers reserved for well-formed OTA retries.
        self._preauth = OtaWorkers()
        self._proof_preauth = OtaWorkers()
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
        self._bin_cache_lock = threading.Lock()
        self._bin_scan_generation = 0

    def _refresh_bin_cache_if_needed(self):
        with self._bin_cache_lock:
            now = int(time.time())
            ttl = int(self._bin_cache["ttl"])
            if now - self._bin_cache["updated_at"] < ttl and self._bin_cache["files_by_model"]:
                return
            self._bin_scan_generation += 1
            generation = self._bin_scan_generation

        files_by_model: Dict[str, List[Tuple[str, str]]] = {}
        try:
            if not os.path.isdir(self.bin_dir):
                os.makedirs(self.bin_dir, exist_ok=True)

            # match files like model_1.2.3.bin (allow dots, dashes, underscores in model and version)
            pattern = os.path.join(self.bin_dir, "*.bin")
            for path in glob.glob(pattern):
                fname = os.path.basename(path)
                # filename format: {model}_{version}.bin
                m = re.match(r"^(.+?)_([0-9][A-Za-z0-9\.\-_]*)\.bin$", fname)
                if not m:
                    # skip files not conforming to naming rule
                    continue
                model = m.group(1)
                version = m.group(2)
                files_by_model.setdefault(model, []).append((version, fname))

            # sort versions for each model descending
            for model, items in files_by_model.items():
                items.sort(key=lambda it: _parse_version(it[0]), reverse=True)

            with self._bin_cache_lock:
                if generation != self._bin_scan_generation:
                    return
                self._bin_cache.update(files_by_model=files_by_model, updated_at=now)
            self.logger.bind(tag=TAG).info(
                f"Firmware cache refreshed: {len(files_by_model)} models"
            )
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"刷新固件缓存失败: {e}")
            # keep previous cache if any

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

    def _resolve_ota(self, device_id, active):
        from core.device_scope import private_logs

        scope, private = self.scopes.resolve_ota(device_id)
        # Use one admission for both known and unknown IDs. A second queue check
        # only for known IDs could reveal membership via a 503 under load.
        if active and scope:
            token = private_logs.set(private)
            try:
                if not scope.current():
                    scope = None
            finally:
                private_logs.reset(token)
        return scope, private

    async def handle_post(self, request):
        """处理 OTA POST 请求

        This handler will:
        - read device id/client id (as before)
        - attempt to determine device model and current firmware version (prefer headers, fallback to body)
        - include an armed bootstrap offer after a verified OTA proof when signed OTA is enabled
        - otherwise use data/bin firmware selection when signed OTA is disabled
        """
        if reserved_identity(request):
            response = web.json_response({"success": False, "message": "unknown device"}, status=403)
            self._add_cors_headers(response)
            return response
        observation = self.ota.next_observation() if self.ota is not None else None
        active = mode(self.config) != "off"
        workers = self._proof_preauth if active and has_ota_proof_shape(request.headers) else self._preauth
        scope = None
        token = None
        try:
            if self.scopes:
                from core.device_scope import private_logs
                scope, private = await workers.run(self._resolve_ota, request.headers.get("device-id", ""), active)
                token = private_logs.set(private)
            response = await self._robot_post(request, scope, workers, active, observation=observation)
        except OtaBusy:
            response = web.json_response({"success": False, "error": "busy"}, status=503,
                                         headers={"Retry-After": "1", "Cache-Control": "no-store"})
        finally:
            if token is not None:
                private_logs.reset(token)
        self._add_cors_headers(response)
        return response

    async def _robot_post(self, request, scope, workers, active, *, observation=None):
        try:
            if not active:
                data = await request.text()
            self.logger.bind(tag=TAG).debug(f"OTA请求方法: {request.method}")

            device_id = request.headers.get("device-id", "")
            log_device_id = redact(device_id)
            if device_id:
                self.logger.bind(tag=TAG).info(f"OTA请求设备ID: {log_device_id}")
            elif not active:
                raise Exception("OTA请求设备ID为空")

            client_id = request.headers.get("client-id", "")
            if client_id:
                self.logger.bind(tag=TAG).info(f"OTA请求ClientID: {redact(client_id)}")
            elif not active:
                raise Exception("OTA请求ClientID为空")

            if self.scopes:
                # Off mode retains the original recheck after reading the body.
                allowed = bool(scope and (active or await workers.run(scope.current)))
            else:
                allowed = await workers.run(known_devices.is_known, self.config, device_id)
            if not active and not allowed:
                self.logger.bind(tag=TAG).warning(f"OTA: unknown device {log_device_id}, refused")
                return web.json_response({"success": False, "message": "unknown device"}, status=403)

            decision = device_auth.check(self.config, "ota", request.headers, device_id,
                                         getattr(request, "remote", None), allowed=allowed)
            if decision.status not in (None, 200):
                response = web.json_response(decision.payload, status=decision.status)
                response.headers["Cache-Control"] = "no-store"
                if decision.retry_after:
                    response.headers["Retry-After"] = str(decision.retry_after)
                return response

            if active:
                data = await request.text()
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

            # ai-robot: only keep the allowlisted model/version, never the OTA body.
            from core.device_scope import services_for
            services = await asyncio.to_thread(services_for, scope) if scope else turn_record.services
            if services:
                await asyncio.to_thread(services.devices.ota, device_id, device_version, device_model, request.remote)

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

            if self.ota is not None and decision.status == 200:
                partition = data_json.get("ota") if isinstance(data_json, dict) else None
                slot = partition.get("label") if isinstance(partition, dict) else None
                try:
                    bootstrap = await self.ota.workers.run_queued(
                        self.ota.legacy_post, known_devices.normalize(device_id), device_model, reported_version, slot,
                        observation=observation,
                    )
                    if bootstrap:
                        return_json["firmware"] = bootstrap
                except Exception as exc:
                    self.logger.bind(tag=TAG).error(f"OTA bootstrap lookup failed: {type(exc).__name__}")
            elif not self.signed_ota_enabled:
                # Only proof-authenticated OTA requests can receive updates in active modes.
                offer_firmware = not active or decision.status == 200
                await self._legacy_firmware(
                    return_json, device_model, version_header or reported_version, log_device_id, active,
                    offer_firmware, local_ip, http_port,
                )

            response = web.Response(
                text=json.dumps(return_json, separators=(",", ":")),
                content_type="application/json",
            )
            if self.ota is not None and return_json["firmware"].get("force") == 1:
                response.headers["Cache-Control"] = "no-store"
            elif active and return_json["firmware"].get("url"):
                response.headers["Cache-Control"] = "private, no-store"
        except OtaBusy:
            raise
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"OTA POST处理异常: {e}")
            return_json = {"success": False, "message": "request error."}
            response = web.Response(
                text=json.dumps(return_json, separators=(",", ":")),
                content_type="application/json",
            )
        return response

    async def _legacy_firmware(self, return_json, device_model, device_version, log_device_id, active,
                               offer_firmware, local_ip, http_port):
        try:
            current = _legacy_version(device_version)
            if current is None:
                self.logger.bind(tag=TAG).info(f"No usable legacy firmware version reported by {log_device_id}")
                return
            if offer_firmware:
                await asyncio.to_thread(self._refresh_bin_cache_if_needed)
            files_by_model = self._bin_cache.get("files_by_model", {})
            candidates = files_by_model.get(device_model, []) if offer_firmware else []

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
            elif offer_firmware:
                self.logger.bind(tag=TAG).info(
                    f"No newer compatible legacy firmware for {log_device_id}"
                )

        except Exception as e:
            self.logger.bind(tag=TAG).error(f"检查固件版本时出错: {e}")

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
