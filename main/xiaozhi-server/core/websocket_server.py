# ai-robot patch (mounted over core/websocket_server.py): only allowlisted devices may connect
# (server.auth.households_file or known_devices_file, see core/households.py); with the allowlist on, `allowed_devices`
# no longer skips the token check.
import asyncio
import logging
from urllib.parse import parse_qsl

import websockets
from core.demo import demo_selector, reserved_identity
from core.demo.session import check_upgrade, serve_demo
from config.logger import setup_logging


class SuppressInvalidHandshakeFilter(logging.Filter):
    """过滤掉无效握手错误日志（如HTTPS访问WS端口）"""

    def filter(self, record):
        msg = record.getMessage()
        suppress_keywords = [
            "opening handshake failed",
            "did not receive a valid HTTP request",
            "connection closed while reading HTTP request",
            "line without CRLF",
        ]
        return not any(keyword in msg for keyword in suppress_keywords)


def _setup_websockets_logger():
    """配置 websockets 相关的所有 logger，过滤无效握手错误"""
    filter_instance = SuppressInvalidHandshakeFilter()
    for logger_name in ["websockets", "websockets.server", "websockets.client"]:
        logger = logging.getLogger(logger_name)
        logger.addFilter(filter_instance)


_setup_websockets_logger()


from core.utils import llm_select, turn_record  # ai-robot: local turn observation
from core.connection import ConnectionHandler
from config.config_loader import get_config_from_api_async
from core.auth import AuthManager, AuthenticationError
from core.device_auth import device_auth, mode, single_header
from core import households as known_devices
from core.utils.llm_guard import harden_llm_client, selected_llm_config
from core.utils.log_redact import redact
from core.utils.modules_initialize import initialize_modules
from core.utils.util import check_vad_update, check_asr_update

TAG = __name__


class WebSocketServer:
    def __init__(self, config: dict, scopes=None, *, demo=None, ota=None):
        self.scopes = scopes
        self.demo = demo
        self.ota = ota
        self.config = config
        self.logger = setup_logging(config)
        self.config_lock = asyncio.Lock()
        modules = initialize_modules(
            self.logger,
            self.config,
            "VAD" in self.config["selected_module"],
            "ASR" in self.config["selected_module"],
            "LLM" in self.config["selected_module"],
            False,
            "Memory" in self.config["selected_module"],
            "Intent" in self.config["selected_module"],
        )
        # Transfer these startup instances to one legacy socket only.
        self._startup_providers = modules.get("memory"), modules.get("intent")
        self._vad = modules["vad"] if "vad" in modules else None
        self._asr = modules["asr"] if "asr" in modules else None
        self._llm = modules["llm"] if "llm" in modules else None
        if self._llm is not None:
            harden_llm_client(self._llm, selected_llm_config(config))

        auth_config = self.config["server"].get("auth", {})
        self.auth_enable = auth_config.get("enabled", False)
        # 设备白名单
        self.allowed_devices = set(auth_config.get("allowed_devices", []))
        secret_key = self.config["server"]["auth_key"]
        expire_seconds = auth_config.get("expire_seconds", None)
        self.auth = AuthManager(secret_key=secret_key, expire_seconds=expire_seconds)

    async def start(self):
        server_config = self.config["server"]
        host = server_config.get("ip", "0.0.0.0")
        port = int(server_config.get("port", 8000))

        async with websockets.serve(
            self._handle_connection,
            host,
            port,
            process_request=self._http_response,
            ping_interval=None,
        ):
            await asyncio.Future()

    async def _handle_connection(self, websocket: websockets.ServerConnection):
        if demo_selector(getattr(websocket.request, "path", "")):
            return await serve_demo(websocket, self.demo)
        if reserved_identity(websocket.request):
            return await websocket.close(4401, "unauthorized")

        if mode(self.config) == "off" and dict(websocket.request.headers).get("device-id") is None:
            # 尝试从 URL 的查询参数中获取 device-id
            from urllib.parse import parse_qs, urlparse

            # 从 WebSocket 请求中获取路径
            request_path = websocket.request.path
            if not request_path:
                self.logger.bind(tag=TAG).error("无法获取请求路径")
                await websocket.close()
                return
            parsed_url = urlparse(request_path)
            query_params = parse_qs(parsed_url.query)
            if "device-id" not in query_params:
                await websocket.send("端口正常，如需测试连接，请启动digital-human测试")
                await websocket.close()
                return
            else:
                websocket.request.headers["device-id"] = query_params["device-id"][0]
            if "client-id" in query_params:
                websocket.request.headers["client-id"] = query_params["client-id"][0]
            if "authorization" in query_params:
                websocket.request.headers["authorization"] = query_params[
                    "authorization"
                ][0]

        """处理新连接，每次创建独立的ConnectionHandler"""
        # 先认证，后建立连接
        try:
            await self._handle_auth(websocket)
            scope = None
            if getattr(self, "scopes", None):
                scope = await asyncio.to_thread(self.scopes.resolve_robot, dict(websocket.request.headers)["device-id"])
                if not scope:
                    raise AuthenticationError("Unknown device")
        except AuthenticationError:
            await websocket.send("认证失败")
            await websocket.close()
            return
        # 创建ConnectionHandler时传入当前server实例
        from core.device_scope import private_logs, project_config
        private = bool(scope and not scope.legacy)
        if private:
            websocket.private_robot = True  # Transport callbacks outlive this task's context.
        token = private_logs.set(private)
        try:
            config = await asyncio.to_thread(project_config, self.config, scope) if scope else self.config
            await self._serve_robot(websocket, scope, config)
        except Exception:
            if not scope or scope.legacy:
                raise
            # Keep failures in scoped setup out of the transport's shared log.
            await websocket.close()
        finally:
            private_logs.reset(token)

    async def _current_llm(self):
        """The provider for a new conversation: the startup one, unless the owner has chosen another model since."""
        if self._llm is None:
            return None
        name = self.config["selected_module"].get("LLM")
        options = llm_select.effective(self.config, name)
        if not options.get(llm_select.KEEP_WARM) or options["model_name"] == self._llm.model_name:
            return self._llm
        return await asyncio.to_thread(llm_select.shared, name, options)

    async def _serve_robot(self, websocket, scope, config):
        legacy = not scope or scope.legacy
        memory = intent = None
        if legacy:
            memory, intent = getattr(self, "_startup_providers", (None, None))
            self._startup_providers = None, None
        handler = ConnectionHandler(
            config,
            self._vad,
            self._asr if legacy else None,
            await self._current_llm() if legacy else None,
            memory,
            intent,
            self if legacy else None,
            scope=scope,
        )
        handler.device_key_verified = getattr(websocket, "device_key_fingerprint", None) is not None
        if getattr(self, "ota", None) is not None:
            handler.ota_store = self.ota
            handler.ota_verified = handler.device_key_verified
        try:
            await handler.handle_connection(websocket)
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"处理连接时出错: {e}")
        finally:
            # 强制关闭连接（如果还没有关闭的话）
            try:
                # 安全地检查WebSocket状态并关闭
                if hasattr(websocket, "closed") and not websocket.closed:
                    await websocket.close()
                elif hasattr(websocket, "state") and websocket.state.name != "CLOSED":
                    await websocket.close()
                else:
                    # 如果没有closed属性，直接尝试关闭
                    await websocket.close()
            except Exception as close_error:
                self.logger.bind(tag=TAG).error(
                    f"服务器端强制关闭连接时出错: {close_error}"
                )

            turn_record.disconnected(handler, websocket)  # ai-robot: close side and any unfinished turn

    async def _http_response(self, websocket, request_headers):
        if demo_selector(request_headers.path):
            return check_upgrade(websocket, request_headers, self.demo)
        # 检查是否为 WebSocket 升级请求
        if request_headers.headers.get("connection", "").lower() == "upgrade":
            if mode(self.config) != "off" and not self._robot_target_allowed(request_headers.path):
                return websocket.respond(403, "Robot WebSocket target refused\n")
            return None
        else:
            # 如果是普通 HTTP 请求，返回 "server is running"
            return websocket.respond(200, "Server is running\n")

    def _robot_target_allowed(self, target):
        auth = self.config["server"].get("auth") or {}
        settings = auth.get("device_auth")
        if not isinstance(settings, dict):
            settings = {}
        paths = settings.get("ws_paths", ["/xiaozhi/v1/"])
        if not isinstance(paths, list):
            return False
        path, _, query = target.partition("?")
        path = path.removesuffix("/")
        if not any(isinstance(item, str) and item.startswith("/")
                   and path == item.removesuffix("/") for item in paths):
            return False
        # Match the raw suffix used by ConnectionHandler as well as parsed query selectors.
        return not target.endswith("?from=mqtt_gateway") and ("from", "mqtt_gateway") not in parse_qsl(query)

    async def update_config(self) -> bool:
        """更新服务器配置并重新初始化组件

        Returns:
            bool: 更新是否成功
        """
        try:
            async with self.config_lock:
                # 重新获取配置（使用异步版本）
                new_config = await get_config_from_api_async(self.config)
                if new_config is None:
                    self.logger.bind(tag=TAG).error("获取新配置失败")
                    return False
                self.logger.bind(tag=TAG).info(f"获取新配置成功")
                # 检查 VAD 和 ASR 类型是否需要更新
                update_vad = check_vad_update(self.config, new_config)
                update_asr = check_asr_update(self.config, new_config)
                self.logger.bind(tag=TAG).info(
                    f"检查VAD和ASR类型是否需要更新: {update_vad} {update_asr}"
                )
                # 更新配置
                self.config = new_config
                if self.scopes:
                    self.scopes.config = new_config
                # 重新初始化组件
                modules = initialize_modules(
                    self.logger,
                    new_config,
                    update_vad,
                    update_asr,
                    "LLM" in new_config["selected_module"],
                    False,
                    "Memory" in new_config["selected_module"],
                    "Intent" in new_config["selected_module"],
                )
                self._startup_providers = modules.get("memory"), modules.get("intent")

                # 更新组件实例
                if "vad" in modules:
                    self._vad = modules["vad"]
                if "asr" in modules:
                    self._asr = modules["asr"]
                if "llm" in modules:
                    harden_llm_client(modules["llm"], selected_llm_config(new_config))
                    self._llm = modules["llm"]
                self.logger.bind(tag=TAG).info(f"更新配置任务执行完毕")
                return True
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"更新服务器配置失败: {str(e)}")
            return False

    async def _handle_auth(self, websocket: websockets.ServerConnection, *, from_headers=True):
        if reserved_identity(websocket.request):
            raise AuthenticationError("Reserved identity")
        # 先认证，后建立连接
        if mode(self.config) == "off":
            # Preserve the original conversion (including duplicate-header errors).
            if known_devices.enabled(self.config):
                device_id = dict(websocket.request.headers).get("device-id")
                if not await asyncio.to_thread(known_devices.is_known, self.config, device_id):
                    self.logger.bind(tag=TAG).warning(f"WS: unknown device {redact(device_id)}, refused")
                    raise AuthenticationError("Unknown device")
            if self.auth_enable:
                headers = dict(websocket.request.headers)
                self._verify_legacy_token(headers.get("device-id"), headers.get("client-id"),
                                          headers.get("authorization", ""))
            return

        headers = websocket.request.headers
        device_id = single_header(headers, "Device-Id")
        allowed = not known_devices.enabled(self.config) or await asyncio.to_thread(
            known_devices.is_known, self.config, device_id
        )
        peer = getattr(websocket, "remote_address", None)
        decision = device_auth.check(self.config, "ws", headers, device_id, peer,
                                     from_headers=from_headers, allowed=allowed)
        # Keep proof headers out of the connection handler and its diagnostics.
        for name in ("Device-Auth", "Device-Auth-Version"):
            if name in headers:
                del headers[name]
        if decision.status == 200:
            websocket.device_key_fingerprint = decision.key_fingerprint
            return
        if decision.status is not None:
            raise AuthenticationError("Device authentication failed")
        if self.auth_enable:
            try:
                self._verify_legacy_token(device_id, single_header(headers, "Client-Id"),
                                          single_header(headers, "Authorization") or "")
            except AuthenticationError:
                device_auth.legacy_failure(self.config, "ws", headers, device_id, peer)
                raise

    def _verify_legacy_token(self, device_id, client_id, token):
        if self.allowed_devices and device_id in self.allowed_devices and not known_devices.enabled(self.config):
            return
        if not token.startswith("Bearer "):
            raise AuthenticationError("Missing or invalid Authorization header")
        if not self.auth.verify_token(token[7:], client_id=client_id, username=device_id):
            raise AuthenticationError("Invalid token")
