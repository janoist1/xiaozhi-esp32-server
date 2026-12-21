"""Offline physical admissions, worker ownership and ingress tests."""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import yaml

from tests.ai_robot_paths import load_module

scope_module = load_module("device_scope", "a2_scope")
households = scope_module.households
ScopeRegistry = scope_module.ScopeRegistry
project_config = scope_module.project_config
A, B, C = ("02:00:00:00:00:" + suffix for suffix in ("0a", "0b", "0c"))


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        Path("data").mkdir()
        self.path = Path("households.yaml")
        self.config = {
            "server": {"auth": {"enabled": True, "households_file": str(self.path)},
                       "auth_key": "test", "websocket": "wss://example.invalid/"},
            "selected_module": {"LLM": "base", "TTS": "voice", "ASR": "speech",
                                "Intent": "function_call", "Memory": "short"},
            "LLM": {"base": {"type": "openai"}, "other": {"type": "openai"}},
            "ASR": {"speech": {"type": "azure_stream", "phrases": ["old-hint"]}},
            "TTS": {"voice": {"type": "azure", "correct_words": ["old-hint"]}},
            "Memory": {"short": {"type": "mem_local_short", "llm": None}},
            "Intent": {"function_call": {"type": "function_call", "functions": ["family_memory"]}},
            "prompt": "original", "exit_commands": [], "xiaozhi": {"audio_params": {"sample_rate": 24000}},
            "plugins": {"family_memory": {"file": "data/custom-family.json"}},
            "history": {"dir": "data/custom-history"}, "memories": {"enabled": False},
        }
        self.data = {"profiles": {"own": {}, "other": {"LLM": "other"}},
                     "households": {"home": {"profile": "own", "limits": {"llm_calls_per_day": 1}},
                                    "away": {"profile": "other"}},
                     "devices": {A: {"household": "home"}}}
        self.save()
        self.registry = ScopeRegistry(self.config)
        self.addCleanup(self.registry.close)
        self.owner = self.registry.resolve_robot(A)

    def save(self):
        path = self.path.with_suffix(".next")
        path.write_text(yaml.safe_dump(self.data), encoding="utf-8")
        path.replace(self.path)

    def add_devices(self):
        self.data["devices"].update({B: {"household": "home"}, C: {"household": "away"}})
        self.save()
        return self.registry.resolve_robot(B), self.registry.resolve_robot(C)

    def socket(self, scope, session):
        from core.utils import turn_record
        conn = SimpleNamespace(device_id=scope.device_id, scope=scope, session_id=session,
                               config=project_config(self.config, scope), sentence_id="one",
                               services=self.registry.services_for(scope), websocket=SimpleNamespace())
        turn_record.connected(conn)
        self.addCleanup(turn_record.disconnected, conn, conn.websocket)
        return conn


class DeviceScopes(Fixture):
    def test_owner_restart_removal_and_two_profiles(self):
        self.assertTrue(self.owner.legacy)
        self.assertEqual(self.registry.resolve_robot(" " + A.upper().replace(":", "-") + " "), self.owner)
        b, c = self.add_devices()
        self.assertFalse(b.legacy)
        with self.assertRaises(TypeError):
            b._setup["devices"][B]["grants"] = ["home_control"]
        projected = project_config(self.config, b)
        projected["_households"]["devices"][B]["grants"].append("home_control")
        self.assertFalse(b.policy.grants)
        self.assertEqual(self.owner.household, b.household)
        self.assertNotEqual(b.household, c.household)
        self.assertEqual(len({s.root for s in (self.owner, b, c)}), 3)
        digest = hashlib.sha256(json.dumps([B, "home", "own"], separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(b.root, Path("data/devices", digest).resolve())
        self.assertEqual(b.scratch, Path("tmp/devices", digest).resolve())
        marker = Path("data/admin/legacy-owner.json")
        before = marker.read_bytes()
        self.assertEqual(ScopeRegistry(self.config).resolve_robot(B), b)
        del self.data["devices"][A]
        self.data["households"]["home"]["profile"] = "other"
        self.save()
        fresh = ScopeRegistry(self.config)
        self.assertIsNone(fresh.resolve_robot(A))
        self.assertFalse(b.current())
        self.assertNotEqual(fresh.resolve_robot(B).key, b.key)
        self.assertFalse(fresh.resolve_robot(B).legacy)
        self.assertEqual(marker.read_bytes(), before)

    def test_ambiguous_bootstrap_corrupt_pin_and_conflicting_normalization(self):
        self.add_devices()
        with self.assertLogs(scope_module.log, "ERROR"):
            unpinned = ScopeRegistry(self.config, data_root="empty")
        self.assertIsNone(unpinned.resolve_robot(B))
        self.assertFalse(Path("empty/admin/legacy-owner.json").exists())
        marker = Path("data/admin/legacy-owner.json")
        marker.write_text("{", encoding="utf-8")
        with self.assertLogs(scope_module.log, "ERROR"), patch.object(scope_module.time, "time_ns", return_value=1234):
            self.assertIsNone(ScopeRegistry(self.config).resolve_robot(B))
        self.assertFalse(marker.exists())
        self.data["devices"] = {A: {}}
        self.save()
        with self.assertLogs(scope_module.log, "ERROR"):
            broken = ScopeRegistry(self.config)
        self.assertTrue(broken.resolve_robot(A).legacy)
        self.add_devices()
        self.assertIsNone(broken.resolve_robot(B))
        self.assertEqual(marker.with_name(marker.name + ".corrupt-1234").read_text(), "{")
        self.assertFalse(marker.exists())
        self.data["devices"][A.upper().replace(":", "-")] = {"household": "away"}
        self.save()
        self.assertIsNone(broken.resolve_robot(A))

    def test_text_allowlist_and_invalid_new_assignments(self):
        path = Path("known.txt")
        path.write_text(A + " # robot\n")
        registry = ScopeRegistry({"server": {"auth": {"known_devices_file": str(path)}}}, "plain")
        robot = registry.resolve_robot(A)
        self.assertEqual((robot.household, robot.profile, robot.legacy), ("default", "default", True))
        path.write_text(B + "\n")
        self.assertFalse(registry.resolve_robot(B).legacy)
        self.assertIsNone(registry.resolve_robot(A))
        self.add_devices()
        self.data["devices"][B]["modules"] = {"LLM": "absent"}
        self.data["households"]["away"]["profile"] = "absent"
        self.save()
        self.assertIsNone(self.registry.resolve_robot(B))
        self.assertIsNone(self.registry.resolve_robot(C))

    def test_symlinks_escape_and_poisoned_wake_paths(self):
        b, _ = self.add_devices()
        with self.assertRaises(ValueError):
            b.path("../usage.json")
        with self.assertRaises(ValueError):
            b.path(str(Path.cwd()))
        b.root.mkdir(parents=True)
        (b.root / "history").symlink_to(self.owner.root)
        with self.assertRaises(ValueError):
            project_config(self.config, b)
        (b.root / "history").unlink()
        b.scratch.parent.mkdir(parents=True)
        b.scratch.symlink_to(self.owner.root)
        self.assertIsNone(self.registry.resolve_robot(B))
        with patch.dict(sys.modules, {"portalocker": Mock()}):
            wake = load_module("wake_store", "a2_wake").WakeupWordsConfig(b)
        self.assertEqual(Path(wake.config_file), b.path(".wakeup_words.yaml"))
        self.assertTrue(Path(wake.generate_file_path("test")).is_relative_to(b.root))
        wake._load_config = Mock(return_value={hashlib.md5(b"test").hexdigest(): {"file_path": "data/private"}})
        with self.assertRaises(ValueError):
            wake.get_wakeup_response("test")

    def test_simultaneous_sockets_late_finish_purge_and_story(self):
        from core.utils import story_mode, turn_record
        b, c = self.add_devices()
        first, second, away = self.socket(b, "first"), self.socket(b, "second"), self.socket(c, "other")
        self.assertIs(first.services, second.services)
        self.assertIsNot(first.services, away.services)
        with self.assertRaises(turn_record.AmbiguousTarget):
            turn_record.live_connection(B, b)
        self.assertIs(turn_record.live_connection(B, b, "first"), first)
        self.assertIsNone(turn_record.live_connection(B, c))
        story_mode.set_overrides({"rate": -12}, b)
        self.assertEqual(story_mode.overrides(b), {"rate": -12})
        self.assertEqual(story_mode.overrides(c), {})
        first.services.family.remember("home", "First")
        self.assertEqual(away.services.family.members("home"), [])
        with patch.object(turn_record, "local_ts", return_value="2026-12-20T12:00:00+01:00"):
            for conn in (first, second, away):
                turn_record.begin(conn, "one", conn.session_id)
                turn_record.spoken(conn, "one", conn.session_id)
        self.data["devices"][B]["household"] = "away"
        self.save()
        new = self.socket(self.registry.resolve_robot(B), "replacement")
        for conn in (second, first, away):
            turn_record.finish(conn)
        day = "2026-12-20"
        self.assertEqual([r["assistant"] for r in first.services.history.read(day)], ["second", "first"])
        self.assertEqual(new.services.history.read(day), [])
        first.services.history.delete_all()
        self.assertFalse(first.services.history.days())
        self.assertEqual(away.services.history.read(day)[0]["user"], "other")

    def test_atomic_usage_and_independent_phrases(self):
        b, c = self.add_devices()
        config = project_config(self.config, b)
        with patch.object(households, "_bucket_keys", return_value=("2026-12-20", "2026-12")):
            with ThreadPoolExecutor(8) as pool:
                won = list(pool.map(lambda _: households.reserve(config, B, "llm", 1), range(32)))
            self.assertEqual(sum(won), 1)
            self.assertEqual(households.usage(config, B)["day"]["llm_calls"], 1)
            self.assertEqual(households.usage(project_config(self.config, c), C)["day"], {})
            self.assertFalse(Path("data/usage.json").exists())
        with patch.dict(sys.modules, {"config.logger": None}):
            phrases = load_module("phrase_learning", "a2_phrases")
        phrases.add_phrase("Example", device_id=B, scope=b)
        self.assertEqual(phrases.learned_phrases(B, scope=b), ["Example"])
        self.assertEqual(phrases.learned_phrases(C, scope=c), [])
        first, second = {}, {}
        phrases.record_turn(B, "first", now=10, scope=b, turns=first)
        phrases.record_turn(B, "second", now=11, scope=b, turns=second)
        self.assertNotEqual(first[B], second[B])
        self.assertFalse(Path("data/learned_phrases.json").exists())

    def test_store_rejects_late_symlinks(self):
        b, _ = self.add_devices()
        svc = self.registry.services_for(b)
        b.root.mkdir(exist_ok=True, parents=True)
        for filename, read in (("family.json", svc.family.households), ("memories.json", svc.memories.list)):
            b.path(filename).symlink_to(self.owner.path(filename))
            with self.assertRaises(ValueError):
                read()
        b.path("usage.json").symlink_to(self.owner.path("usage.json"))
        self.assertFalse(households.reserve(svc.config, B, "llm", 1))
        self.assertFalse(self.owner.path("usage.json").exists())

    def test_grants_need_selectors_and_never_use_fallback_tokens(self):
        b, _ = self.add_devices()
        service = self.registry.services_for(b)
        home = self.data["households"]["home"]
        home["home_assistant"] = {"url": "http://example.invalid",
                                  "devices": [{"name": "desk", "entity": "light.desk"}]}
        self.data["devices"][B]["grants"] = ["family_memory", "home_control", "get_departures"]
        self.save()
        self.assertEqual(self.registry.resolve_robot(B).policy.grants, {"family_memory"})
        home["home_assistant"]["token_env"] = "CUSTOM_HA"
        home["homestop_token_env"] = "CUSTOM_STOP"
        self.save()
        scoped = self.registry.resolve_robot(B)
        self.assertTrue(scoped.policy.allows("http", "departures"))
        self.assertTrue(scoped.policy.allows("server_plugin", "home_control"))
        self.assertFalse(b.current())
        self.assertIs(service, self.registry.services_for(scoped))
        self.assertEqual(service.scope.policy, scoped.policy)
        config = project_config(self.config, scoped)
        register = SimpleNamespace(register_function=lambda *a: lambda fn: fn,
                                   Action=Mock(), ActionResponse=Mock(), ToolType=Mock())
        with patch.dict(sys.modules, {"config.logger": SimpleNamespace(setup_logging=Mock),
                                      "plugins_func.register": register, "httpx": Mock()}):
            ha = load_module("home_control", "plugins_func.functions.a2_home")
            stops = load_module("get_departures", "plugins_func.functions.a2_stops")
        ha._tokens = Mock()
        stops._tokens = Mock()
        ha._request, stops._fetch = AsyncMock(), AsyncMock()
        ha._tokens.read.return_value = {"HA_TOKEN": "unused", "HA_TOKEN_HOME": "unused"}
        stops._tokens.read.return_value = {"HOMESTOP_TOKEN": "unused", "HOMESTOP_TOKEN_HOME": "unused"}
        asyncio.run(ha.run(config, B, "other", "turn_on", scope=scoped))
        ha._tokens.read.assert_not_called()
        asyncio.run(ha.run(config, B, "desk", "turn_on", scope=scoped))
        self.assertEqual(asyncio.run(stops._load_board(config, B)), stops.core.NO_TOKEN)
        ha._tokens.read.assert_called_once_with(str(b.path("home_assistant.env")))
        stops._tokens.read.assert_called_once_with(str(b.path("homestop.env")))
        del self.data["devices"][B]["grants"]
        self.save()
        asyncio.run(ha.run(config, B, "desk", "turn_on", scope=scoped))
        ha._tokens.read.assert_called_once()
        unbound = self.registry.resolve_robot(B)
        self.assertFalse(unbound.policy.allows("http", "departures"))
        fresh = project_config(self.config, unbound)
        self.assertIsNone(ha.household_setup(fresh, B))
        self.assertEqual(asyncio.run(stops._load_board(fresh, B)), stops.core.NO_TOKEN)
        stops._tokens.read.assert_called_once()
        ha._request.assert_not_awaited()
        stops._fetch.assert_not_awaited()

    def test_stream_meter_precedes_provider_and_excludes_legacy_hints(self):
        from tests.test_azure_stream_turns import load_stream
        stream = load_stream()
        self.data["households"]["home"]["limits"]["asr_minutes_per_day"] = 0
        b, _ = self.add_devices()
        config = project_config(self.config, b)
        provider = stream.ASRProvider(config["ASR"]["speech"], True)
        households.meter_asr(provider, config, B, Mock())
        conn = SimpleNamespace(asr_audio=[], scope=b, device_id=B, session_id="session")
        conn.reset_audio_states = conn.asr_audio.clear
        provider._start = Mock()
        self.assertFalse(provider.names or provider.config_phrases or provider.corrections)
        self.assertFalse(provider._phrases_for_turn(conn))
        asyncio.run(provider.receive_audio(conn, bytes(1920), True))
        provider._start.assert_not_called()
        self.assertFalse(conn.asr_audio)
        self.assertFalse(b.path("usage.json").exists())

    def test_parallel_log_filters(self):
        imports = {"config.config_loader": Mock(), "config.settings": Mock(),
                   "core.utils.cache.manager": Mock(), "loguru": Mock()}
        with patch.dict(sys.modules, imports), patch("logging.getLogger", return_value=Mock(handlers=[])):
            logger = load_module("logger", "a2_logger")

        async def run(private):
            token = logger.private_logs.set(private)
            try:
                await asyncio.sleep(0)
                record = {"message": "synthetic", "extra": {}, "name": "worker"}
                return await asyncio.to_thread(logger.formatter, record)
            finally:
                logger.private_logs.reset(token)

        async def check():
            self.assertEqual(await asyncio.gather(run(True), run(False)), [False, "synthetic"])
            self.assertFalse(logger.private_logs.get())
        asyncio.run(check())

    def test_no_stream_memory_spend_and_changed_profile(self):
        b, _ = self.add_devices()
        backend = Mock()
        config = project_config(self.config, b)
        proxy = households.MeteredLLM(backend, config, B, Mock(), "limit", b)
        with patch.object(households, "_bucket_keys", return_value=("2026-12-20", "2026-12")) as clock:
            proxy.response_no_stream("system", "question")
            self.assertEqual(clock.call_count, 1)
            self.assertEqual(list(proxy.response("again")), ["limit"])
            backend.response.assert_not_called()
            self.data["devices"][B]["modules"] = {"LLM": "other"}
            self.save()
            fresh = self.registry.resolve_robot(B)
            self.assertEqual(fresh.key, b.key)
            self.assertTrue(b.current())  # A module override is not a change of identity.
            self.assertEqual(project_config(self.config, fresh)["selected_module"]["LLM"], "other")
            with self.assertRaises(ValueError):
                proxy.response_no_stream("system", "another")
            backend.response_no_stream.assert_called_once()

    def _admin_requests(self, legacy, registry):
        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request
        server = load_module("admin_server", "a2_ingress")
        app = server.create_app(legacy, registry)
        app.freeze()

        async def request(path, body=None, guard=True, remote="127.0.0.1"):
            headers = {"Content-Type": "application/json"}
            if guard:
                headers["X-Robi-Admin"] = "1"
            payload = Mock(readany=AsyncMock(side_effect=[json.dumps(body).encode(), b""]))
            req = make_mocked_request("PUT" if body else "GET", "/api/" + path,
                                      app=app, headers=headers, payload=payload).clone(remote=remote)
            try:
                return await app._handle(req)
            except web.HTTPException as exc:
                return exc

        return request

    def test_admin_ingress(self):
        b, _ = self.add_devices()
        self.socket(self.owner, "one")
        self.socket(self.owner, "two")
        request = self._admin_requests(self.registry.services_for(self.owner), self.registry)

        async def check():
            self.assertEqual((await request("scopes", remote="192.0.2.1")).status, 403)
            self.assertEqual(len(json.loads((await request("scopes")).text)), 3)
            self.assertEqual((await request("story?scope=unknown")).status, 404)
            self.assertEqual((await request("audio?device=" + A)).status, 409)
            self.assertEqual((await request("audio?device=" + A + "&session_id=one")).status, 200)
            self.assertEqual((await request("audio?device=" + B)).status, 400)
            query = "?scope=" + b.key
            self.assertEqual((await request("story" + query, {"rate": 1}, False)).status, 403)
            self.assertEqual((await request("story" + query, {"rate": 1, "household": "away"})).status, 400)
            self.assertEqual((await request("story" + query, {"rate": 1})).status, 200)
            self.assertFalse(Path("data/admin/story.json").exists())
            self.assertTrue(b.path("admin/story.json").exists())
            self.assertEqual(json.loads((await request("log" + query)).text), [])
            self.assertEqual((await request("voices/audio" + query + "&path=../x")).status, 404)
            settings = (await request("settings" + query)).text
            self.assertNotIn("away", settings)
            self.assertNotIn("old-hint", settings)
        asyncio.run(check())

    def test_owner_follows_device_across_list_household_and_profile_changes(self):
        path = Path("known.txt")
        path.write_text(A.upper().replace(":", "-") + "\n")
        config = {**self.config, "server": {"auth": {"known_devices_file": str(path)}}}
        plain = ScopeRegistry(config, "plain")
        self.assertTrue(plain.resolve_robot(A).legacy)
        marker = Path("plain/admin/legacy-owner.json")
        # Existing A2 markers remain valid without rewriting their initial labels.
        old = json.dumps(dict(device_id=A, household="default", profile="default"))
        marker.write_text(old)
        registry = ScopeRegistry(self.config, "plain")
        first = registry.resolve_robot(A)
        self.assertTrue(first.legacy)
        self.data["households"]["home"]["profile"] = "other"
        self.save()
        moved = registry.resolve_robot(A)
        self.assertFalse(first.current())
        self.assertTrue(moved.legacy)
        self.assertEqual(moved.profile, "other")
        self.data["devices"][A]["household"] = "away"
        self.save()
        owner = registry.resolve_robot(A)
        self.assertTrue(owner.legacy)
        self.assertEqual(owner.root, plain.data)
        self.assertEqual(owner.household, "away")
        self.assertTrue(owner.policy.allows("device_mcp", "camera"))
        projected = project_config(self.config, owner)
        self.assertEqual(projected["prompt"], "original")
        self.assertEqual(projected["Intent"], self.config["Intent"])
        self.assertEqual(households.private_config(projected, A)["selected_module"]["LLM"], "other")
        self.assertEqual(marker.read_text(), old)

    def test_quarantine_with_previous_devices_survives_restart_until_offline_repin(self):
        b, _ = self.add_devices()
        b.root.mkdir(parents=True)
        self.data["devices"] = {B: {"household": "home"}}
        self.save()
        marker = Path("data/admin/legacy-owner.json")
        marker.write_text("{")
        with self.assertLogs(scope_module.log, "ERROR") as errors:
            blocked = ScopeRegistry(self.config)
            self.assertIsNone(blocked.resolve_robot(B))
            self.assertIsNone(ScopeRegistry(self.config).resolve_robot(B))
        self.assertIn("offline", " ".join(errors.output))
        self.assertFalse(marker.exists())
        self.assertEqual(next(marker.parent.glob("legacy-owner.json.corrupt-*")).read_text(), "{")
        self.data["devices"][A] = {"household": "home"}
        self.save()
        self.assertFalse(blocked.scopes())
        scope_module._pin(marker, A)
        recovered = ScopeRegistry(self.config)
        self.assertTrue(recovered.resolve_robot(A).legacy)
        self.assertFalse(recovered.resolve_robot(B).legacy)

    def test_unreadable_marker_and_failed_first_write(self):
        marker = Path("data/admin/legacy-owner.json")
        with self.assertLogs(scope_module.log, "ERROR"), patch.object(
                scope_module, "_read_owner", side_effect=PermissionError()):
            registry = ScopeRegistry(self.config)
        self.assertTrue(registry.resolve_robot(A).legacy)
        self.assertFalse(registry.pinned)
        self.assertFalse(marker.exists())
        self.assertTrue(any(marker.parent.glob("legacy-owner.json.corrupt-*")))
        with self.assertLogs(scope_module.log, "ERROR"), patch.object(
                scope_module, "_pin", side_effect=PermissionError()):
            read_only = ScopeRegistry(self.config, "read-only")
        self.assertTrue(read_only.resolve_robot(A).legacy)
        self.add_devices()
        self.assertIsNone(registry.resolve_robot(B))
        self.assertIsNone(read_only.resolve_robot(B))

    def test_hot_load_pin_and_admin_access_before_and_after(self):
        self.path.unlink()
        marker = Path("data/admin/legacy-owner.json")
        marker.unlink()
        registry = ScopeRegistry(self.config)
        self.addCleanup(registry.close)
        self.assertIsNone(registry.resolve_robot(A))
        legacy = registry.services_for(None)
        request = self._admin_requests(legacy, registry)

        async def check():
            for route in ("history", "settings", "log", "overview?scope=legacy"):
                self.assertEqual((await request(route)).status, 200)
            self.assertFalse(marker.exists())
            self.save()
            # Even an unrelated first caller cannot nominate itself.
            self.assertIsNone(registry.resolve_robot(B))
            self.assertEqual(json.loads(marker.read_text())["device_id"], A)
            owner = registry.resolve_robot(A)
            self.assertTrue(owner.legacy)
            self.assertIs(registry.services_for(owner), legacy)
            self.assertEqual(legacy.devices.config["_households"]["devices"][A]["household"], "home")
            self.assertEqual((await request("settings")).status, 200)
            self.assertEqual(json.loads((await request("scopes")).text)[0]["device"], A)
            self.path.unlink()
            self.assertIsNone(registry.resolve_robot(A))
            self.assertEqual((await request("history")).status, 200)
        asyncio.run(check())

    def test_legacy_admin_historical_household_and_new_scope_guard(self):
        b, _ = self.add_devices()
        legacy = self.registry.services_for(self.owner)
        legacy.family.remember("default", "Robin")
        legacy.history.append(dict(ts="2020-05-01", device_id=A, household="default", user="earlier"))
        legacy.history.pending.join()
        request = self._admin_requests(legacy, self.registry)

        async def check():
            query = "history?from=2020-05-01&household=default"
            self.assertEqual(json.loads((await request(query)).text)[0]["user"], "earlier")
            body = {"household": "default", "name": "Robin", "original": "Robin", "relation": "friend"}
            self.assertEqual((await request("family", body)).status, 200)
            data = json.loads((await request("family?scope=legacy")).text)
            self.assertEqual(data["default"][0]["relation"], "friend")
            self.assertEqual((await request("family?scope=" + b.key, body)).status, 400)
            self.assertEqual((await request(query + "&scope=" + b.key)).status, 400)
        asyncio.run(check())

    def test_name_edit_keeps_live_grants_and_revocation_invalidates(self):
        from core.agent_policy import allowed
        b, _ = self.add_devices()
        first, second = self.socket(self.owner, "first"), self.socket(b, "second")
        self.data["devices"][A]["name"] = "Renamed"
        self.data["devices"][B]["name"] = "Guest"
        self.save()
        for conn in (first, second):
            self.assertTrue(conn.scope.current())
            self.assertTrue(allowed(conn, "server_plugin", "story_tempo"))
        self.data["devices"][B]["grants"] = ["family_memory"]
        self.save()
        self.assertFalse(b.current())
        self.assertFalse(allowed(second, "server_plugin", "story_tempo"))
        self.assertTrue(first.scope.current())

    def test_digest_family_requires_current_grant(self):
        self.add_devices()
        self.data["devices"][B]["grants"] = ["family_memory"]
        self.save()
        b = self.registry.resolve_robot(B)
        digest = self.registry.services_for(b).memories
        digest.enabled = True
        digest.family.remember("home", "Robin")
        history = Mock()
        history.read.return_value = [
            dict(household="home", user="hello", assistant="hi"),
            dict(household="home", user="family", assistant="Robin", tools=[{"name": "family_memory"}]),
        ]
        backend = Mock()
        backend.response_no_stream.return_value = "[]"
        with patch.object(digest, "history", history), patch.object(digest, "_provider", return_value=backend):
            digest.digest("home", "2020-05-01")
            self.assertIn("Robin", backend.response_no_stream.call_args.args[1].split("Beszélgetések")[0])
            del self.data["devices"][B]["grants"]
            self.save()
            with patch.object(digest.family, "members", side_effect=AssertionError("family read")):
                digest.digest("home", "2020-05-02")
            prompt = backend.response_no_stream.call_args.args[1]
            self.assertNotIn("Robin", prompt)
            self.assertNotIn("Családi adatlap", prompt)
            self.assertIn("hello", prompt)
            history.read.return_value = history.read.return_value[1:]
            digest.digest("home", "2020-05-03")
            self.assertEqual(backend.response_no_stream.call_count, 2)
            self.assertIn("2020-05-03", digest.list()["home"]["digested_days"])

    def test_conflicting_owner_fields_cannot_assign_a_replacement(self):
        marker = Path("data/admin/legacy-owner.json")
        marker.write_text('{"device_id":"' + A + '","device_id":"' + B + '"}')
        Path("data/devices/existing").mkdir(parents=True)
        self.data["devices"] = {B: {"household": "home"}}
        self.save()
        with self.assertLogs(scope_module.log, "ERROR"):
            registry = ScopeRegistry(self.config)
        self.assertIsNone(registry.resolve_robot(B))
        self.assertFalse(marker.exists())

    def test_legacy_history_keeps_the_household_at_turn_start(self):
        from core.utils import turn_record
        old = self.socket(self.owner, "old")
        with patch.object(turn_record, "local_ts", return_value="2020-05-01T10:00:00+02:00"):
            turn_record.begin(old, "one", "before")
        self.data["devices"][A]["household"] = "away"
        self.save()
        fresh = self.socket(self.registry.resolve_robot(A), "new")
        self.assertIs(old.services, fresh.services)
        self.assertFalse(old.scope.current())
        turn_record.finish(old)
        self.assertEqual(fresh.services.history.read("2020-05-01")[0]["household"], "home")
