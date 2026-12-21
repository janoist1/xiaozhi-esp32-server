"""Legacy wire, provider, prompt and store contracts without a live server."""
import asyncio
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
    def test_wire_identity_and_fixed_clock_ota(self):
        imports = stubs("config.logger", "config.config_loader", "core.utils.llm_guard",
                        "core.utils.modules_initialize", "core.connection", "websockets")
        imports["core.utils.util"] = NS(get_local_ip=lambda: "127.0.0.1", get_vision_url=Mock(),
                                        check_vad_update=Mock(), check_asr_update=Mock())
        with patch.dict(sys.modules, imports):
            ota = load_module("ota_handler", "a2_ota")
            ws = load_module("websocket_server", "a2_ws")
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
            ws.initialize_modules = Mock(return_value={})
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
        with patch.dict(sys.modules, {
            "config.logger": NS(setup_logging=Mock),
            "config.config_loader": NS(get_project_dir=lambda: str(Path.cwd()) + "/"),
            "config.manage_api_client": Mock(), "core.utils.util": Mock(),
        }):
            memory = load_module("memory_local", "core.providers.memory.mem_local_short.a2_local")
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

    def test_session_providers_and_detached_save(self):
        imports = stubs("config.logger", "config.config_loader", "config.manage_api_client",
                        "plugins_func.loadplugins", "plugins_func.register", "websockets", "opuslib_next",
                        "core.thinking_filler", "core.utils.llm_guard", "core.utils.util",
                        "core.utils.modules_initialize", "core.utils.dialogue", "core.utils.prompt_manager",
                        "core.utils.voiceprint_provider", "core.handle.reportHandle", "core.handle.textHandle",
                        "core.handle.sendAudioHandle", "core.providers.tts.default",
                        "core.providers.tools.unified_tool_handler")
        with patch.dict(sys.modules, imports):
            module = load_module("connection", "a2_connection")
        module.Dialogue = Mock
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
