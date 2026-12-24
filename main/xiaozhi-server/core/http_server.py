import asyncio
from aiohttp import web
from config.logger import setup_logging
from core.api.departures_line_handler import DeparturesLineHandler  # ai-robot
from core.board import routes as board_routes
from core.api.demo_handler import AccessLogger as DemoAccessLogger, DemoHandler
from core.api.ota_handler import OTAHandler
from core.api.robot_privacy import PRIVATE_ROBOT
from core.api.vision_handler import VisionHandler
from core.demo import MINT_PATH, reserved_identity
from core.device_auth import mode
from core.log_privacy import private_logs
from core.ota import PREFIX as OTA_PREFIX, create_ota

TAG = __name__
PORTAL_ROUTES = web.AppKey("portal_routes", bool)
PAIRING_ROUTES = web.AppKey("pairing_routes", bool)
OTA_ROUTES = web.AppKey("ota_routes", bool)
SIGNED_FIRMWARE = web.AppKey("signed_firmware", bool)


class AccessLogger(DemoAccessLogger):
    def log(self, request, response, time):
        if request.get(PRIVATE_ROBOT):
            return
        if request.app.get(OTA_ROUTES, False) and request.path.startswith(OTA_PREFIX + "/"):
            return
        if request.app.get(SIGNED_FIRMWARE) and request.path.startswith("/xiaozhi/ota/download/"):
            return  # The query string contains the download credential.
        super().log(request, response, time)


class SimpleHttpServer:
    def __init__(self, config: dict, scopes=None, *, demo=None, ota=None):
        self.scopes = scopes
        self.demo = demo
        self.config = config
        self.logger = setup_logging()
        self.ota = None
        self._owns_ota = ota is None
        if (config.get("ota") or {}).get("enabled") is True:
            self.ota = ota if ota is not None else create_ota(config, scopes)
        if self.ota is not None:
            self.ota_handler = OTAHandler(config, scopes, ota=self.ota)
        else:
            self.ota_handler = OTAHandler(config, scopes)
        self.vision_handler = VisionHandler(config, scopes)

    def _get_websocket_url(self, local_ip: str, port: int) -> str:
        """获取websocket地址

        Args:
            local_ip: 本地IP地址
            port: 端口号

        Returns:
            str: websocket地址
        """
        server_config = self.config["server"]
        websocket_config = server_config.get("websocket")

        if websocket_config and "你" not in websocket_config:
            return websocket_config
        else:
            return f"ws://{local_ip}:{port}/xiaozhi/v1/"

    @web.middleware
    async def _robot_privacy(self, request, handler):
        if (request.app.get(PORTAL_ROUTES) and (request.path == "/portal" or request.path.startswith("/portal/"))
                or request.app.get(PAIRING_ROUTES) and (request.path == "/tabla" or request.path.startswith("/tabla/"))):
            request[PRIVATE_ROBOT] = True
            return await handler(request)
        if request.path == MINT_PATH or self.ota is not None and request.path.startswith(OTA_PREFIX + "/"):
            return await handler(request)
        boot_or_board = ((request.method == "POST" and request.path == "/xiaozhi/ota/")
                         or request.path == "/xiaozhi/departures/line")
        # These handlers resolve privacy with eligibility after authentication.
        # In particular, never queue a boot behind the default executor.
        if not (boot_or_board and mode(self.config) != "off"):
            if not self.scopes:
                return await handler(request)
            if not reserved_identity(request):
                device = request.headers.get("device-id") or request.query.get("device-id")
                if not device:
                    return await handler(request)
                scope, private = await asyncio.to_thread(self.scopes.resolve_ota, device)
                if scope and not private:
                    return await handler(request)
        request[PRIVATE_ROBOT] = True  # The access logger runs after middleware returns.
        token = private_logs.set(True)
        try:
            return await handler(request)
        finally:
            private_logs.reset(token)

    async def start(self):
        try:
            server_config = self.config["server"]
            read_config_from_api = self.config.get("read_config_from_api", False)
            host = server_config.get("ip", "0.0.0.0")
            port = int(server_config.get("http_port", 8003))

            if port:
                app = web.Application(middlewares=[self._robot_privacy])
                app[SIGNED_FIRMWARE] = mode(self.config) != "off"
                board_routes.register(app, self.scopes)
                if self.config.get("portal") and getattr(self.scopes, "portal", None):
                    from core.portal import routes as portal_routes
                    app[PORTAL_ROUTES] = portal_routes.register(app, self.config, self.scopes)
                if getattr(self.scopes, "pairings", None):
                    from core.board import tabla
                    app[PAIRING_ROUTES] = tabla.register(app, self.scopes)
                if self.demo is not None:
                    DemoHandler(self.demo).register(app)

                if self.ota is not None:
                    from core.ota.http import OtaHttp

                    app[OTA_ROUTES] = True
                    OtaHttp(self.config, self.ota).register(app)

                if read_config_from_api:
                    from core.api.shared_mcp_handler import SharedMcpHandler

                    app.router.add_get('/internal/shared-mcp/catalog', SharedMcpHandler(self.config).get,
                                       allow_head=False)
                else:
                    # 如果没有开启智控台，只是单模块运行，就需要再添加简单OTA接口，用于下发websocket接口
                    app.add_routes(
                        [
                            web.get("/xiaozhi/ota/", self.ota_handler.handle_get),
                            web.post("/xiaozhi/ota/", self.ota_handler.handle_post),
                            web.options(
                                "/xiaozhi/ota/", self.ota_handler.handle_options
                            ),
                            # 下载接口，仅提供 data/bin/*.bin 下载
                            web.get(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_download,
                            ),
                            web.options(
                                "/xiaozhi/ota/download/{filename}",
                                self.ota_handler.handle_options,
                            ),
                        ]
                    )
                # 添加路由
                app.add_routes(
                    [
                        web.get("/mcp/vision/explain", self.vision_handler.handle_get),
                        web.post(
                            "/mcp/vision/explain", self.vision_handler.handle_post
                        ),
                        web.options(
                            "/mcp/vision/explain", self.vision_handler.handle_options
                        ),
                    ]
                )

                # ai-robot: authenticated eyes-display departures.
                app.router.add_get(
                    "/xiaozhi/departures/line",
                    DeparturesLineHandler(self.config, self.scopes).handle_get,
                    allow_head=False,
                )

                # 运行服务
                runner = web.AppRunner(app, access_log_class=AccessLogger)
                await runner.setup()
                site = web.TCPSite(runner, host, port)
                try:
                    await site.start()

                    # 保持服务运行
                    while True:
                        await asyncio.sleep(3600)  # 每隔 1 小时检查一次
                finally:
                    if self.ota is not None or getattr(self.scopes, "pairings", None):
                        await runner.cleanup()
                        if self.ota is not None and self._owns_ota:
                            self.ota.workers.close()
        except Exception as e:
            self.logger.bind(tag=TAG).error(f"HTTP服务器启动失败: {e}")
            import traceback

            self.logger.bind(tag=TAG).error(f"错误堆栈: {traceback.format_exc()}")
            raise
