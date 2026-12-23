"""Fixed-clock robot paths with the public service absent, enabled and full."""

import json
import logging
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from core.ota import workers
from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")
auth = load_module("robot_auth", "a1_robot_auth")


class Base:
    def __init__(self, config):
        self.config, self.logger = config, Mock()

    def _add_cors_headers(self, response):
        pass


def _single_header(headers, name):
    values = [v for k, v in headers.items() if k.lower() == name.lower()]
    return values[0] if len(values) == 1 else None


class Compatibility(f.Case):
    def setUp(self):
        super().setUp()
        self.known = Mock()
        self.known.enabled.return_value = True
        self.known.is_known.return_value = True
        self.construct = Mock()
        self.construct.return_value.handle_connection = AsyncMock()
        self.observer = Mock(services=None)
        stubs = {name: Mock() for name in (
            "core.utils.llm_guard", "core.utils.modules_initialize", "core.utils.log_redact",
            "core.utils.vllm", "core.utils.auth", "config.logger", "config.config_loader",
            "plugins_func.register", "plugins_func.functions.departures_core",
            "plugins_func.functions.get_departures")}
        stubs.update({
            "core": NS(households=self.known), "core.auth": auth,
            "core.ota.workers": workers,
            "core.utils": NS(turn_record=self.observer, llm_select=Mock()),
            "core.utils.util": Mock(get_local_ip=lambda: "192.0.2.1",
                                    get_vision_url=lambda cfg: "https://example.invalid/mcp/vision/explain"),
            "core.api.base_handler": NS(BaseHandler=Base),
            "core.api.robot_privacy": Mock(),
            "core.connection": NS(ConnectionHandler=self.construct),
            "aiohttp": NS(web=f.web), "websockets": NS(ServerConnection=object),
            # Device auth off (its own tests: test_device_auth*.py): every check defers to the legacy path.
            "core.device_auth": NS(
                device_auth=Mock(check=Mock(return_value=NS(status=None, payload=None, retry_after=0)),
                                 legacy_failure=Mock(return_value=0)),
                mode=lambda config: "off", single_header=_single_header, valid_ids=Mock()),
        })
        with patch.dict(sys.modules, stubs), patch.object(logging.Logger, "addFilter"):
            self.ota = load_module("ota_handler", "a1_ota")
            self.ws = load_module("websocket_server", "a1_ws")
            self.vision = load_module("vision_handler", "a1_vision")
            self.departures = load_module("departures_line_handler", "a1_departures")
        self.config = {"server": {"auth_key": "test-key", "auth": {"enabled": True},
                                  "websocket": "wss://example.invalid/xiaozhi/v1/"}}
        self.handler = self.ota.OTAHandler(self.config)
        self.handler._refresh_bin_cache_if_needed = AsyncMock()
        self.handler._bin_cache["files_by_model"] = {"default": [("2", "test.bin")]}
        self.server = self.ws.WebSocketServer.__new__(self.ws.WebSocketServer)
        self.server.config = self.config
        self.server.auth_enable = True
        self.server.allowed_devices = set()
        self.server.auth = auth.AuthManager("test-key")
        self.server._vad = self.server._asr = self.server._llm = None
        self.server._memory = self.server._intent = None
        self.headers = {"device-id": "Fake-ROBOT", "client-id": "Client-A"}

    async def test_robot_activation_and_session_unchanged(self):
        req = NS(headers={**self.headers, "device-version": "1"}, text=AsyncMock(return_value="{}"), method="POST")
        for state in ("off", "enabled", "full"):
            self.server.demo = None if state == "off" else self.service
            if state == "full":
                for i in range(3):
                    await self.service.mint(bytes([i]))
            with patch.object(self.ota, "time", self.clock_module()), patch.object(auth, "time", self.clock_module()):
                result = await self.handler.handle_post(req)
                body = json.loads(result.text)
                token = body["websocket"].pop("token")
                self.assertEqual(body, {"server_time": {"timestamp": self.clock() * 1000, "timezone_offset": 480},
                                        "firmware": {"version": "2", "url": "https://example.invalid/xiaozhi/ota/download/test.bin"},
                                        "websocket": {"url": "wss://example.invalid/xiaozhi/v1/"}})
                self.assertTrue(self.server.auth.verify_token(token, "Client-A", "Fake-ROBOT"))
                self.assertFalse(self.server.auth.verify_token(token, "Client-A", "fake:robot"))
                ws = NS(request=NS(headers={**self.headers, "authorization": "Bearer " + token},
                                   path="/xiaozhi/v1/"), close=AsyncMock())
                await self.server._handle_connection(ws)
                self.construct.return_value.handle_connection.assert_awaited_with(ws)
                self.observer.disconnected.assert_called_with(self.construct.return_value, ws)
        self.assertEqual(self.construct.call_count, 3)
        self.assertEqual(len(self.service.pending), 3)
        self.service.providers.assert_not_called()

    def clock_module(self):
        return NS(time=self.clock)

    async def test_ticket_shape_is_reserved_only_as_a_credential(self):
        self.server.demo = None
        shape = "d1_" + "a" * 43
        for client in ("d1_legacy", shape, shape + "x"):
            headers = {**self.headers, "client-id": client}
            req = NS(headers=headers, text=AsyncMock(return_value="{}"), method="POST")
            token = json.loads((await self.handler.handle_post(req)).text)["websocket"]["token"]
            req.headers["authorization"] = "Bearer " + token
            await self.server._handle_auth(NS(request=req))
        for value in (shape[:-1], shape + "x", shape + ".signed", "d1_" + "." * 43, "D1_" + "b" * 43):
            self.assertFalse(f.common.reserved_identity(NS(headers={"Authorization": "Bearer " + value})))
        for key in ("Authorization", "Proxy-Authorization"):
            self.assertTrue(f.common.reserved_identity(NS(headers={key: "Bearer " + shape})))
        self.assertTrue(f.common.reserved_query("/?authorization=" + shape))
        self.assertFalse(f.common.reserved_query("/?client-id=" + shape))

    async def test_exemptions_and_mixed_identity_rejected_before_bypasses(self):
        self.known.enabled.return_value = False
        self.server.allowed_devices = self.handler.allowed_devices = {"Fake-ROBOT"}
        self.config["server"]["vision_test_client"] = True
        vision = self.vision.VisionHandler(self.config)
        board = self.departures.DeparturesLineHandler(self.config)
        board.auth = Mock()
        self.handler.auth = Mock()
        ticket = (await self.service.mint(b"fixture"))["websocket"]["token"]
        for enabled in (False, True):
            self.server.auth_enable = self.handler.auth_enable = enabled
            normal = NS(headers=self.headers, text=AsyncMock(return_value="{}"), method="POST")
            await self.server._handle_auth(NS(request=normal))
            self.assertEqual(json.loads((await self.handler.handle_post(normal)).text)["websocket"]["token"], "")
            for field, marker in (("device-id", " DEMO-robot "), ("device-id", "demo:robot"),
                                  ("client-id", "demo-client-test"), ("client-id", "DEMO:CLIENT:test"),
                                  ("authorization", "Bearer " + ticket), ("authorization", ticket)):
                for via_query in (False, True):
                    headers = {**self.headers, "Client-Id": "web_test_client"}
                    query = {}
                    (query if via_query else headers)[field] = marker
                    req = NS(headers=headers, query=query, text=AsyncMock(), method="POST")
                    self.assertEqual((await self.handler.handle_post(req)).status, 403)
                    req.text.assert_not_called()
                    with self.assertRaises(auth.AuthenticationError):
                        await self.server._handle_auth(NS(request=req))
                    self.assertEqual(vision._verify_auth_token(req), (False, None))
                    self.assertEqual((await board.handle_get(req)).status, 401)
        self.handler.auth.generate_token.assert_not_called()
        board.auth.verify_token.assert_not_called()
        vision.auth.generate_token.assert_not_called()
        self.assertTrue(vision._verify_auth_token(NS(headers={"Client-Id": "web_test_client"}))[0])

    async def test_demo_cannot_fall_through(self):
        self.server.demo = self.service
        for path in (f.common.WS_PATH, "/xiaozhi/v1/?demo=0", "/?%64emo=1&device-id=robot"):
            ws = await self.socket()
            ws.request.path = path
            ws.push("bad")
            await self.server._handle_connection(ws)
            self.assertIn(ws.closed[0], (4400, 4403))
        self.construct.assert_not_called()
        self.known.is_known.assert_not_called()
        self.observer.disconnected.assert_not_called()

    async def test_reserved_query_never_hidden_by_header(self):
        ws = NS(request=NS(headers=self.headers, path="/xiaozhi/v1/?client-id=demo%3Aclient%3Ax"),
                close=AsyncMock())
        await self.server._handle_connection(ws)
        ws.close.assert_awaited_once_with(4401, "unauthorized")
        self.construct.assert_not_called()
