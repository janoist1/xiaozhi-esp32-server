"""Legacy wire, provider, prompt and store contracts without a live server."""
import asyncio
import hashlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import yaml

from tests.ai_robot_paths import load_module, patch_path
from tests.test_device_scope import A, B, Fixture, households, project_config


def stubs(*names):
    return {name: Mock() for name in names}


class RobotCompatibility(Fixture):
    def _transport(self):
        imports = stubs("config.logger", "config.config_loader", "core.utils.llm_guard",
                        "core.utils.modules_initialize", "core.connection", "websockets")
        imports["core.utils.util"] = NS(get_local_ip=lambda: "127.0.0.1", get_vision_url=Mock(),
                                        check_vad_update=Mock(), check_asr_update=Mock())
        with patch.dict(sys.modules, imports):
            ota = load_module("ota_handler", "a2_ota")
            ws = load_module("websocket_server", "a2_ws")
        ws.initialize_modules = Mock(return_value={})
        return ota, ws

    def test_wire_identity_and_fixed_clock_ota(self):
        ota, ws = self._transport()
        wire = A.upper().replace(":", "-")
        headers = {"device-id": wire, "client-id": "test-client"}
        request = NS(headers=headers, method="POST", remote="127.0.0.1", text=AsyncMock(return_value="{}"))
        handler = ota.OTAHandler(self.config, self.registry)
        with patch("time.time", return_value=1800000000):
            response = asyncio.run(handler.handle_post(request))
            token = handler.auth.generate_token("test-client", wire)
            expected = {"server_time": {"timestamp": 1800000000000, "timezone_offset": 480},
                        "firmware": {"version": "0.0.0", "url": ""},
                        "websocket": {"url": "wss://example.invalid/", "token": token}}
            self.assertTrue(response.body == json.dumps(expected, separators=(",", ":")).encode())
            self.add_devices()
            self.assertTrue(asyncio.run(handler.handle_post(request)).body == response.body)
            socket = NS(request=NS(headers={**headers, "authorization": "Bearer " + token}))
            server = ws.WebSocketServer(self.config, self.registry)
            asyncio.run(server._handle_auth(socket))
            socket.request.headers["device-id"] = A
            with self.assertRaises(ws.AuthenticationError):
                asyncio.run(server._handle_auth(socket))
            request.headers["device-id"] = B
            self.assertEqual(asyncio.run(handler.handle_post(request)).status, 200)
            self.assertEqual(set(self.registry.services_for(self.owner).devices.view()), {A})
            socket.request.headers["device-id"] = B
            socket.request.headers["authorization"] = "Bearer " + handler.auth.generate_token("test-client", B)
            server._serve_robot = AsyncMock()
            asyncio.run(server._handle_connection(socket))
            _, bound, projected = server._serve_robot.await_args.args
            self.assertEqual(bound.device_id, B)
            self.assertEqual(projected["_scope_root"], str(bound.root))
            self.assertNotIn(A, projected["_households"]["devices"])

    def test_demo_dispatch_and_reserved_ota_precede_robot_lookup(self):
        ota, ws = self._transport()
        demo, scopes = Mock(), Mock()
        server = ws.WebSocketServer(self.config, scopes=scopes, demo=demo)
        request = NS(path="/xiaozhi/v1/?demo=1", headers={"device-id": A}, text=AsyncMock())
        socket = NS(request=request, close=AsyncMock())
        with patch.object(ws, "serve_demo", AsyncMock()) as serve, patch.object(
                server, "_handle_auth", AsyncMock()) as auth:
            asyncio.run(server._handle_connection(socket))
            serve.assert_awaited_once_with(socket, demo)
            auth.assert_not_called()
        request.path = "/xiaozhi/v1/"
        request.headers["client-id"] = "demo-reserved"
        with patch.object(ws.known_devices, "is_known", side_effect=AssertionError("robot lookup")):
            with self.assertRaises(ws.AuthenticationError):
                asyncio.run(server._handle_auth(socket))
            response = asyncio.run(ota.OTAHandler(self.config, scopes).handle_post(request))
        self.assertEqual(response.status, 403)
        request.text.assert_not_called()
        self.assertFalse(scopes.mock_calls)

    def test_http_listener_registers_both_routes_and_hides_private_access_logs(self):
        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request
        from core.demo import MINT_PATH, private_logs

        class RobotAPI:
            def __init__(self, config, scopes):
                self.scopes = scopes

            async def handle_post(self, request):
                return web.Response(text=str(private_logs.get()))

            handle_get = handle_options = handle_download = handle_post

        self.add_devices()
        imports = {"config.logger": NS(setup_logging=Mock),
                   "core.api.ota_handler": NS(OTAHandler=RobotAPI),
                   "core.api.vision_handler": NS(VisionHandler=RobotAPI),
                   "core.api.departures_line_handler": NS(DeparturesLineHandler=RobotAPI)}
        with patch.dict(sys.modules, imports):
            http = load_module("http_server", "a2_http")
        demo = Mock()
        server = http.SimpleHttpServer(self.config, scopes=self.registry, demo=demo)
        self.assertIs(server.ota_handler.scopes, self.registry)
        self.assertIs(server.vision_handler.scopes, self.registry)

        async def check():
            with patch.object(web, "AppRunner") as runner, patch.object(web, "TCPSite") as site:
                runner.return_value.setup = AsyncMock()
                site.return_value.start = AsyncMock(side_effect=asyncio.CancelledError)
                with self.assertRaises(asyncio.CancelledError):
                    await server.start()
            app = runner.call_args.args[0]
            app.freeze()
            paths = {route.resource.canonical for route in app.router.routes()}
            self.assertTrue({MINT_PATH, "/xiaozhi/ota/", "/mcp/vision/explain", "/xiaozhi/departures/line"} <= paths)
            access = runner.call_args.kwargs["access_log_class"](Mock(), "%r")
            with patch.object(web.AccessLogger, "log") as shared:
                for device, private in ((A, False), (B, True)):
                    req = make_mocked_request("POST", "/xiaozhi/ota/", headers={"device-id": device}, app=app)
                    result = await app._handle(req)
                    self.assertEqual(result.text, str(private))
                    self.assertFalse(private_logs.get())
                    access.log(req, result, 0)
                shared.assert_called_once()
                self.assertEqual(shared.call_args.args[0].headers["device-id"], A)
        asyncio.run(check())

    def _local_memory(self):
        with patch.dict(sys.modules, {
            "config.logger": NS(setup_logging=Mock),
            "config.config_loader": NS(get_project_dir=lambda: str(Path.cwd()) + "/"),
            "config.manage_api_client": Mock(), "core.utils.util": Mock(),
        }):
            return load_module("memory_local", "core.providers.memory.mem_local_short.a2_local")

    def test_projections_store_paths_and_late_saves(self):
        self.config.update(voiceprint={"speakers": ["old-speaker"]}, context_providers=["old-context"],
                           summaryMemory="old-memory", mcp_endpoint="old-endpoint",
                           wake_short_replies=["old-wake"], admin={"taska_env": "old-account"})
        original = project_config(self.config, self.owner)
        self.assertEqual(original["prompt"], "original")
        self.assertEqual(original["voiceprint"], self.config["voiceprint"])
        self.assertEqual(households.private_config(original, A), {})
        self.assertEqual(Path(households._usage_path(original)), Path.cwd() / "data/usage.json")
        legacy = self.registry.services_for(self.owner)
        self.assertEqual(legacy.devices.path, Path("data/admin/devices.json"))
        self.assertEqual(legacy.history.root, Path("data/custom-history"))
        self.assertEqual(legacy.memories.path, Path("data/memories.json"))
        self.assertEqual(legacy.family.path, "data/custom-family.json")
        b, c = self.add_devices()
        self.config["voiceprint_local"] = {"enabled": True}
        Path("data/voiceprint").mkdir()
        scoped = project_config(self.config, b)
        self.assertEqual(scoped["prompt"], patch_path("isolated_prompt").read_text().strip())
        self.assertNotIn("old-", json.dumps(scoped))
        self.assertNotIn("auth_key", scoped["server"])
        self.assertEqual(project_config(self.config, c)["selected_module"]["LLM"], "other")
        other = self.registry.services_for(b)
        self.assertIsNone(other.voice)
        self.assertIsNone(other.history.voice_archive)
        self.assertEqual(other.history.root, b.path("history"))
        self.assertEqual(other.memories.path, b.path("memories.json"))
        self.assertEqual(other.devices.path, b.path("admin/devices.json"))
        self.assertEqual(Path(other.family.path), b.path("family.json"))
        memory = self._local_memory()
        old = memory.MemoryProvider(original["Memory"]["short"], None)
        new = memory.MemoryProvider(scoped["Memory"]["short"], None)
        self.assertEqual(Path(old.memory_path), Path.cwd() / "data/.memory.yaml")
        self.assertEqual(Path(new.memory_path), b.path(".memory.yaml"))
        old.init_memory(A, None)
        new.init_memory(B, None)
        old.short_memory, new.short_memory = "first", "second"
        self.data["devices"][B]["household"] = "away"
        self.save()
        old.save_memory_to_file()
        new.save_memory_to_file()
        self.assertEqual(yaml.safe_load(Path(old.memory_path).read_text()), {A: "first"})
        self.assertEqual(yaml.safe_load(Path(new.memory_path).read_text()), {B: "second"})
        self.assertFalse(self.registry.resolve_robot(B).path(".memory.yaml").exists())

    def _connection(self):
        imports = stubs("config.logger", "config.config_loader", "config.manage_api_client",
                        "plugins_func.loadplugins", "plugins_func.register", "websockets", "opuslib_next",
                        "numpy", "core.thinking_filler", "core.utils.llm_guard", "core.utils.util",
                        "core.utils.modules_initialize", "core.utils.dialogue", "core.utils.prompt_manager",
                        "core.utils.voiceprint_provider", "core.handle.reportHandle", "core.handle.textHandle",
                        "core.handle.sendAudioHandle", "core.providers.tts.default",
                        "core.providers.tools.unified_tool_handler")
        with patch.dict(sys.modules, imports):
            module = load_module("connection", "a2_connection")
        module.Dialogue = Mock
        return module

    def test_socket_services_and_each_message_check_run_off_loop(self):
        _, ws = self._transport()
        module = self._connection()
        ws.ConnectionHandler = module.ConnectionHandler
        ws.turn_record = Mock()
        server = ws.WebSocketServer(self.config, self.registry)
        scope, _ = self.add_devices()
        services = Mock()
        module.handleTextMessage = AsyncMock()
        workers = []
        assignments = iter((scope, None))

        def lookup(bound):
            workers.append(threading.get_ident())
            return services

        def resolve(device):
            workers.append(threading.get_ident())
            return next(assignments)

        async def check():
            await server._serve_robot(NS(close=AsyncMock()), scope, project_config(self.config, scope))
            conn, _ = accept.await_args.args
            self.addCleanup(conn.executor.shutdown)
            self.assertIs(conn.services, services)
            conn.websocket = NS(close=AsyncMock())
            conn.bind_completed_event.set()
            await conn._route_message("first")
            module.handleTextMessage.assert_awaited_once_with(conn, "first")
            await conn._route_message(b"revoked")
            conn.websocket.close.assert_awaited_once()

        with (patch.object(module.ConnectionHandler, "handle_connection", autospec=True) as accept,
              patch.object(self.registry, "services_for", lookup),
              patch.object(self.registry, "resolve_robot", resolve)):
            asyncio.run(check())
        self.assertEqual(len(workers), 3)  # Service binding and both messages.
        self.assertNotIn(threading.get_ident(), workers)

    def test_session_providers_and_detached_save(self):
        module = self._connection()
        module.initialize_modules = lambda *a: dict(llm=Mock(), intent=Mock(), memory=Mock())
        b, _ = self.add_devices()

        async def open_socket():
            conn = module.ConnectionHandler(project_config(self.config, b), None, None, None, None, None, scope=b)
            self.addCleanup(conn.executor.shutdown)
            conn.loop = asyncio.get_running_loop()
            conn.headers = {"device-id": B}
            conn.device_id = B
            conn._initialize_components = Mock()
            await conn._background_initialize()
            return conn

        async def check():
            first, second = await asyncio.gather(open_socket(), open_socket())
            self.assertIsNot(first.llm._llm, second.llm._llm)
            self.assertIsNot(first.intent, second.intent)
            self.assertIsNot(first.memory, second.memory)
            self.assertIsNot(first.dialogue, second.dialogue)
            self.assertIsNone(first.prompt_manager)
            self.assertEqual(first.prompt, first.config["prompt"])
            saved = []
            done = threading.Event()

            async def save(messages, session):
                saved.append((messages, session))
                done.set()

            first.memory.save_memory = save
            first.dialogue.dialogue = ["snapshot"]
            first.close = AsyncMock()
            session = first.session_id
            await first._save_and_close(None)
            first.memory, first.session_id = second.memory, second.session_id
            first.dialogue.dialogue.append("late")
            self.assertTrue(await asyncio.to_thread(done.wait, 2))
            self.assertEqual(saved, [(["snapshot"], session)])
        asyncio.run(check())

    def test_local_tools_only_and_no_discovery_or_denied_display(self):
        names = ("handle_exit_intent", "story_tempo", "get_lunar", "family_memory")
        functions = {n: NS(description={"function": {"name": n, "description": "original",
                                                      "parameters": {"properties": {}}}},
                           type=None, func=Mock()) for n in names}
        forbidden = Mock(side_effect=AssertionError("external discovery"))
        display = AsyncMock()
        pkg = "core.providers.tools."
        imports = {"config.logger": NS(setup_logging=Mock),
                   "plugins_func.register": NS(Action=Mock(), ActionResponse=NS, all_function_registry=functions,
                                               module_func_map={}),
                   "plugins_func.loadplugins": NS(auto_import_modules=forbidden),
                   "core.handle.sendAudioHandle": NS(send_display_message=display)}
        for path, symbol in (("device_mcp", "DeviceMCPExecutor"), ("device_iot", "DeviceIoTExecutor"),
                             ("server_mcp", "ServerMCPExecutor"), ("mcp_endpoint", "MCPEndpointExecutor")):
            imports[pkg + path] = NS(**{symbol: forbidden})
        with patch.dict(sys.modules, imports):
            plugin = load_module("plugin_executor", pkg + "server_plugins.a2_plugin")
            manager = load_module("tool_manager", pkg + "a2_manager")
            with patch.dict(sys.modules, {pkg + "server_plugins": plugin, pkg + "unified_tool_manager": manager}):
                handler = load_module("tool_handler", pkg + "a2_handler")
        self.config["plugins"]["story_tempo"] = {"description": "legacy schema"}
        old = plugin.ServerPluginExecutor(NS(scope=self.owner, config=project_config(self.config, self.owner)))
        self.assertEqual(set(old.get_tools()), set(names))
        self.assertEqual(functions["story_tempo"].description["function"]["description"], "original")
        b, _ = self.add_devices()
        conn = NS(scope=b, config=project_config(self.config, b))
        functions["tts_voice"] = NS(func=Mock(), description={"function": {"name": "tts_voice"}})
        conn.tts = NS(supports_tts_voice=True)
        conn.config["TTS"]["voice"]["type"] = "multi"
        executor = plugin.ServerPluginExecutor(conn)
        self.assertFalse(executor.has_tool("tts_voice"))
        self.assertNotIn("tts_voice", executor.get_tools())
        asyncio.run(executor.execute(conn, "tts_voice", {"action": "default"}))
        functions["tts_voice"].func.assert_not_called()
        tools = handler.UnifiedToolHandler(conn)
        asyncio.run(tools._initialize())
        forbidden.assert_not_called()
        schemas = tools.get_functions()
        self.assertEqual({s["function"]["name"] for s in schemas}, set(names[:2]))
        self.assertNotIn("legacy schema", str(schemas))
        self.assertFalse(b.policy.allows("device_mcp", "story_tempo"))
        for call in ({"name": "family_memory"}, {"name": "story.tempo"},
                     {"function_calls": [{"name": "story_tempo"}, {"name": "get_lunar"}]},
                     {"function_calls": [{"function_calls": [{"name": "story_tempo"}]}]}):
            asyncio.run(tools.handle_llm_function_call(conn, call))
        display.assert_not_awaited()
        for item in functions.values():
            item.func.assert_not_called()
        self.data["devices"].pop(B)
        self.save()
        self.assertEqual(tools.get_functions(), [])
        asyncio.run(tools.tool_manager.execute_tool("story_tempo", {}))
        functions["story_tempo"].func.assert_not_called()

    def test_bad_history_settings_do_not_block_ota_or_socket(self):
        ota, ws = self._transport()
        connection = self._connection()
        self.config["history"]["max_days"] = None
        headers = {"device-id": A, "client-id": "test-client"}
        request = NS(headers=headers, method="POST", remote="127.0.0.1", text=AsyncMock(return_value="{}"))
        handler = ota.OTAHandler(self.config, self.registry)
        standalone = ota.OTAHandler(self.config)
        with patch("time.time", return_value=1800000000), self.assertLogs("core.device_scope", "WARNING"):
            expected = asyncio.run(standalone.handle_post(request))
            response = asyncio.run(handler.handle_post(request))
            self.assertTrue(response.body == expected.body)
            self.assertIn("websocket", json.loads(response.body))
            headers["authorization"] = "Bearer " + handler.auth.generate_token("test-client", A)
            socket = NS(request=NS(headers=headers), closed=True)
            server = ws.WebSocketServer(self.config, self.registry)
            accepted = []

            async def accept(conn, socket):
                accepted.append(conn)
                self.addCleanup(conn.executor.shutdown)

            with patch.object(ws, "ConnectionHandler", connection.ConnectionHandler), patch.object(
                    connection.ConnectionHandler, "handle_connection", accept):
                asyncio.run(server._handle_connection(socket))
            self.assertEqual(len(accepted), 1)
            self.assertIsNone(accepted[0].services)
            self.assertTrue(accepted[0].scope.legacy)

    def test_legacy_phrase_learning_across_reconnects(self):
        from tests.test_azure_stream_turns import load_stream
        stream = load_stream()
        with patch.dict(sys.modules, {"config.logger": None}):
            learning = load_module("phrase_learning", "a2_reconnect_learning")
        stream.phrase_learning = learning
        learning.configure(path=str(Path.cwd() / "data/phrases.json"))
        b, _ = self.add_devices()

        def turn(scope, text, now):
            conn = NS(device_id=scope.device_id, scope=scope, _phrase_turns={}, dialogue=NS(dialogue=[]))
            with patch.object(learning.time, "time", return_value=now):
                stream._record_phrase_learning(conn, text, text)

        for scope in (self.owner, b):
            turn(scope, "Mesélj a kamionról!", 100)
            turn(scope, "Nem kamion, hanem Kamilla!", 220)
        self.assertIn("Kamilla", learning.learned_phrases(A, scope=self.owner, now=220))
        self.assertEqual(learning.learned_phrases(B, scope=b, now=220), [])
        learning.reset_for_tests()
        learning.configure(path=str(Path.cwd() / "data/expired.json"))
        turn(self.owner, "Mesélj a kamionról!", 100)
        turn(self.owner, "Nem kamion, hanem Kamilla!", 221)
        self.assertEqual(learning.learned_phrases(A, now=221), [])

    def test_intent_cache_legacy_device_key_and_isolated_session_key(self):
        imports = stubs("config.logger", "core.utils.util", "plugins_func.functions.hass_init",
                        "plugins_func.functions.play_music")
        imports["core.providers.intent.base"] = NS(IntentProviderBase=object)
        with patch.dict(sys.modules, imports):
            module = load_module("intent_llm", "core.providers.intent.intent_llm.a2_intent")
        provider = module.IntentProvider.__new__(module.IntentProvider)
        provider.llm, provider.CacheType, provider.cache_manager = Mock(), Mock(), Mock()
        provider.cache_manager.get.return_value = "hit"
        b, _ = self.add_devices()
        for scope, session, expected in ((self.owner, "one", A), (self.owner, "two", A), (b, "three", "three")):
            conn = NS(scope=scope, device_id=scope.device_id, session_id=session, func_handler=Mock())
            self.assertEqual(asyncio.run(provider.detect_intent(conn, [], "hello")), "hit")
            key = hashlib.md5((expected + "hello").encode()).hexdigest()
            provider.cache_manager.get.assert_called_with(provider.CacheType.INTENT, key)

    def test_legacy_refusal_logs_and_private_ota(self):
        from core.device_scope import private_logs
        ota, ws = self._transport()
        handler = ota.OTAHandler(self.config, self.registry)
        handler.logger = Mock()
        calls = handler.logger.bind.return_value
        contexts = []
        calls.info.side_effect = lambda *a: contexts.append(private_logs.get())
        calls.warning.side_effect = lambda *a: contexts.append(private_logs.get())
        headers = {"device-id": B, "client-id": "test-client"}
        request = NS(headers=headers, method="POST", remote="127.0.0.1", text=AsyncMock(return_value="{}"))
        self.assertEqual(asyncio.run(handler.handle_post(request)).status, 403)
        calls.warning.assert_called_with(f"OTA: unknown device {B}, refused")
        self.assertFalse(any(contexts))
        server = ws.WebSocketServer(self.config, self.registry)
        server.logger = Mock()
        with self.assertRaises(ws.AuthenticationError):
            asyncio.run(server._handle_auth(NS(request=NS(headers=headers))))
        server.logger.bind.return_value.warning.assert_called_with(f"WS: unknown device {B}, refused")
        self.add_devices()
        for device, private in ((B, True), (A, False)):
            headers["device-id"] = device
            contexts.clear()
            self.assertEqual(asyncio.run(handler.handle_post(request)).status, 200)
            self.assertEqual(set(contexts), {private})
            self.assertFalse(private_logs.get())
        self.data["devices"][B]["modules"] = {"LLM": "undefined"}
        self.save()
        headers["device-id"] = B.upper().replace(":", "-")
        contexts.clear()
        self.assertEqual(asyncio.run(handler.handle_post(request)).status, 403)
        self.assertEqual(set(contexts), {True})
        self.assertFalse(private_logs.get())

    def test_only_legacy_memory_is_loaded_eagerly_as_on_base(self):
        _, ws = self._transport()
        providers = Mock()
        memory = self._local_memory()
        with patch.dict(sys.modules, {"config.logger": NS(setup_logging=Mock), "core.utils": providers}):
            ws.initialize_modules = load_module("modules_initialize", "a2_providers").initialize_modules
        providers.memory.create_instance.side_effect = lambda kind, *args: memory.MemoryProvider(*args)
        b, _ = self.add_devices()
        b.root.mkdir(parents=True)
        b.path(".memory.yaml").write_text("[invalid")
        ws.WebSocketServer(self.config, self.registry)
        providers.memory.create_instance.assert_called_once_with(
            "mem_local_short", self.config["Memory"]["short"], None)
        providers.intent.create_instance.assert_called_once()
        Path("data/.memory.yaml").write_text("[invalid")
        with self.assertRaises(yaml.YAMLError):
            ws.WebSocketServer(self.config, self.registry)

    def test_startup_announces_providers_and_hands_them_to_one_legacy_socket(self):
        _, ws = self._transport()
        providers = Mock()
        with patch.dict(sys.modules, {"config.logger": NS(setup_logging=Mock), "core.utils": providers}):
            modules = load_module("modules_initialize", "a2_startup")
        ws.initialize_modules = modules.initialize_modules
        server = ws.WebSocketServer(self.config, self.registry)
        logs = server.logger.bind.return_value.info.call_args_list
        self.assertTrue(any("short" in str(call) for call in logs))
        self.assertTrue(any("function_call" in str(call) for call in logs))
        b, _ = self.add_devices()
        socket = NS(closed=True)
        handler = Mock(return_value=NS(handle_connection=AsyncMock()))
        with patch.object(ws, "ConnectionHandler", handler), patch.object(ws, "turn_record", Mock()):
            for scope in (b, self.owner, self.owner):
                asyncio.run(server._serve_robot(socket, scope, project_config(self.config, scope)))
        first, second, third = [call.args[4:6] for call in handler.call_args_list]
        self.assertEqual(first, (None, None))
        self.assertEqual(second, (providers.memory.create_instance.return_value,
                                  providers.intent.create_instance.return_value))
        self.assertEqual(third, (None, None))
