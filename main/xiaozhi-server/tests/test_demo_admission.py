"""Public HTTP and upgrade policy, rolling limits and one-use tickets."""

import asyncio
import io
import os
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import ROOT, load_module

f = load_module("demo_fakes", "a1_fakes")
Denied = f.admission.Denied


def request(body=b"{}", **headers):
    stream = io.BytesIO(body)
    return NS(headers={"Origin": "https://mikrobi.istvan.io", **headers}, remote="192.0.2.1",
              content_length=None, content=NS(read=AsyncMock(side_effect=stream.read)),
              query_string="", content_type="application/json")


class Admission(f.Case):
    def test_projection(self):
        make = f.config.DemoSettings.from_config
        cfg = f.profile()
        self.assertTrue(make(cfg).available)
        self.assertEqual((self.settings.mint_per_ip, self.settings.mint_window_s), (20, 600))
        self.assertEqual(self.settings.llm, "chat")
        self.assertEqual(self.settings.voice, "hu-HU-NoemiNeural")
        tts = dict(cfg["TTS"][cfg["selected_module"]["TTS"]], voice="en-US-AndrewMultilingualNeural",
                   private_voice="hu-HU-TamasNeural", rate=8, pitch=22, robot_fx={"gain": 1.5})
        voiced = make(dict(cfg, TTS={cfg["selected_module"]["TTS"]: tts}))
        self.assertEqual((voiced.voice, voiced.rate, voiced.pitch, voiced.robot_fx),
                         ("en-US-AndrewMultilingualNeural", 8, 22, (("gain", 1.5),)))
        self.assertEqual(make(dict(cfg, demo={"enabled": True, "model_name": "fast"})).model_name, "fast")
        cfg["LLM"]["public"] = dict(cfg["LLM"]["chat"], model_name="public-only")
        cfg["demo"] = {"enabled": True, "llm": "public"}
        self.assertEqual(make(cfg).model_name, "public-only")
        for options in ({"llm": "absent"}, {"ticket_s": 0}, {"listen_idle_s": 0}, {"max_turns": True},
                        {"max_pending_hellos_per_ip": 0},
                        {"daily": {"stt_seconds": -1}}, {"origin": "http://example.invalid"},
                        {"trusted_proxies": ["invalid"]}, {"enabled": False}):
            self.assertFalse(make(f.profile(**options)).available)
        for auth in ({"enabled": True}, {"known_devices_file": "unused", "enabled": False}):
            self.assertFalse(make(dict(cfg, server={"auth": auth})).available)
        cfg["server"]["vision_test_client"] = True
        self.assertFalse(make(cfg).available)
        del cfg["server"]["vision_test_client"]
        cfg["ASR"]["asr"] = {"type": "azure"}
        with patch.dict(os.environ, {"AZURE_SPEECH_KEY": "test", "AZURE_SPEECH_REGION": "testregion"}):
            self.assertEqual(make(cfg).asr_region, "testregion")
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(make(cfg).available)

    def test_multi_tts_projects_first_azure_engine_in_chain(self):
        cfg = f.profile()
        azure = {"type": "azure", "api_key": "engine-fixture", "region": "engine-region",
                 "voice": "hu-HU-TamasNeural", "private_voice": "hu-HU-NoemiNeural",
                 "rate": 8, "pitch": -5, "robot_fx": {"gain": 1.5}}
        engines = {"other": dict(azure, voice="en-US-AndrewMultilingualNeural"),
                   "local": {"type": "piper"}, "cloud": azure}
        expected = f.config.DemoSettings.from_config({**cfg, "TTS": {"tts": azure}})
        self.assertTrue(expected.available)
        for chain in ({"default": "cloud", "fallback": ["other"]},
                      {"default": "local", "fallback": ["missing", "cloud", "other"]},
                      {"default": "local", "fallback": "cloud"}):
            with self.subTest(chain=chain):
                cfg["TTS"]["tts"] = {"type": "multi", "engines": engines, **chain}
                self.assertEqual(f.config.DemoSettings.from_config(cfg), expected)

        implicit_azure = dict(azure)
        del implicit_azure["type"]
        cfg["TTS"]["tts"] = {"type": "multi", "engines": {"azure": implicit_azure, "other": engines["other"]}}
        self.assertEqual(f.config.DemoSettings.from_config(cfg), expected)

        implicit_azure["region"] = "Invalid region with fixture text"
        with self.assertLogs("core.demo.config", "WARNING") as logs:
            self.assertFalse(f.config.DemoSettings.from_config(cfg).available)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("type: multi", logs.output[0])
        self.assertNotIn(implicit_azure["region"], logs.output[0])
        self.assertNotIn(azure["api_key"], logs.output[0])

    async def test_multi_tts_without_azure_in_chain_logs_once_and_returns_503(self):
        cfg = f.profile()
        cfg["TTS"]["tts"] = {"type": "multi", "default": "local", "engines": {
            "local": {"type": "piper"}, "unused": {"type": "azure", "api_key": "fixture-key"},
        }}
        with self.assertLogs("core.demo", "WARNING") as logs:
            service = f.admission.DemoAdmission.start(cfg)
            self.assertFalse(service.settings.available or service.sweeper)
            handler = f.handler.DemoHandler(service)
            for _ in range(2):
                response = await handler.handle_post(request())
                self.assertEqual((response.status, response.data["reason"]), (503, "unavailable"))
            await service.shutdown()
        self.assertEqual(len(logs.records), 1)
        for text in ("selected_module.TTS", "type: multi", "no Azure engine", "demo.azure", "demo.voice"):
            self.assertIn(text, logs.output[0])
        self.assertNotIn("fixture-key", logs.output[0])

    def test_multi_tts_dedicated_speech_and_voice_take_precedence(self):
        cfg = f.profile(azure={"api_key_env": "TEST_SPEECH", "region_env": "TEST_REGION"},
                        voice="hu-HU-NoemiNeural")
        cfg["ASR"]["asr"] = {"type": "other"}
        engines = {"cloud": {"type": "azure", "api_key": "<missing>", "region": "INVALID",
                             "voice": "invalid", "rate": 8, "pitch": -5, "robot_fx": {"gain": 1.5}},
                   "local": {"type": "piper", "voice": "local-voice"}}
        cfg["TTS"]["tts"] = tts = {"type": "multi", "default": "cloud", "engines": engines}
        with patch.dict(os.environ, {"TEST_SPEECH": "override-fixture", "TEST_REGION": "override-region"}):
            settings = f.config.DemoSettings.from_config(cfg)
            self.assertTrue(settings.available)
            self.assertEqual((settings.asr_key, settings.tts_key), ("override-fixture", "override-fixture"))
            self.assertEqual((settings.asr_region, settings.tts_region), ("override-region", "override-region"))
            self.assertEqual((settings.voice, settings.rate, settings.pitch, settings.robot_fx),
                             ("hu-HU-NoemiNeural", 8, -5, (("gain", 1.5),)))

            del engines["cloud"]
            tts["default"] = "local"
            settings = f.config.DemoSettings.from_config(cfg)
            self.assertTrue(settings.available)
            self.assertEqual((settings.voice, settings.rate, settings.pitch, settings.robot_fx),
                             ("hu-HU-NoemiNeural", 0, 0, ()))
            del cfg["demo"]["voice"]
            with self.assertLogs("core.demo.config", "WARNING"):
                self.assertFalse(f.config.DemoSettings.from_config(cfg).available)

    async def test_explicit_opt_in_only(self):
        missing = f.profile()
        del missing["demo"]
        ws = await self.socket()
        for config in (missing, {**missing, "demo": {}}, f.profile(enabled=False),
                       f.profile(enabled=1), f.profile(enabled="true")):
            with patch.object(f.providers, "ProviderPool") as pool, patch.object(f.admission, "DailyBudget") as db:
                service = f.admission.DemoAdmission.start(config)
                self.assertFalse(service.settings.enabled or service.sweeper)
                handler = f.handler.DemoHandler(service)
                app = NS(middlewares=[], router=Mock())
                handler.register(app)
                app.router.add_post.assert_not_called()
                self.assertFalse(app.middlewares)
                self.assertEqual((await handler.handle_post(request())).status, 404)
                self.assertEqual(f.session.check_upgrade(ws, ws.request, service), 403)
                self.assertFalse(service.rates)
                await service.shutdown()
                pool.assert_not_called()
                db.assert_not_called()

    async def test_reserved_hellos_use_live_ticket_digests_without_consuming(self):
        first, second = [await self.service.mint(source) for source in (b"one", b"two")]
        first_token, second_token = (mint["websocket"]["token"] for mint in (first, second))
        reserve = self.service.reserve_hello
        with reserve(first_token), reserve(second_token):
            self.assertEqual(self.service.reserved_hellos, set(self.service.pending))
            self.assertEqual(len(self.service.reserved_hellos), 2)
            with self.assertRaises(Denied) as duplicate, reserve(first_token):
                self.fail("A ticket reserved twice")
            self.assertEqual(duplicate.exception.status, 4429)
        self.assertFalse(self.service.reserved_hellos)
        for token in ("bad-format", "d1_" + "Z" * 43, first_token):
            if token == first_token:
                self.clock.advance(self.settings.ticket_s)
            with self.assertRaises(Denied) as invalid, reserve(token):
                self.fail("An invalid ticket reserved a handshake")
            self.assertEqual(invalid.exception.status, 4401)
            self.assertFalse(self.service.reserved_hellos)
        self.assertEqual(len(self.service.pending), 2)

    async def test_speech_sdk_missing_is_visible_once(self):
        self.assertIn("azure-cognitiveservices-speech==1.53.2",
                      (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines())
        with (patch.dict(sys.modules, {"azure.cognitiveservices.speech": None}),
              self.assertLogs("core.demo.admission", "ERROR") as logs):
            service = f.admission.DemoAdmission.start(f.profile())
            handler = f.handler.DemoHandler(service)
            for _ in range(2):
                response = await handler.handle_post(request())
                self.assertEqual((response.status, response.data["reason"]), (503, "unavailable"))
            await service.shutdown()
        self.assertFalse(service.sweeper)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("Azure Speech SDK", logs.output[0])
        self.assertNotIn("fake", logs.output[0])

    async def test_other_start_failures_log_stage_without_exception_details(self):
        for module, attribute, stage in ((f.admission, "DailyBudget", "demo.daily"),
                                         (f.providers, "ProviderPool", "Azure Speech and Opus")):
            with self.subTest(stage=stage):
                failure = RuntimeError("credential-shaped fixture")
                with (patch.object(module, attribute, side_effect=failure),
                      self.assertLogs("core.demo", "WARNING") as logs):
                    service = f.admission.DemoAdmission.start(f.profile())
                    handler = f.handler.DemoHandler(service)
                    response = await handler.handle_post(request())
                    self.assertEqual((response.status, response.data["reason"]), (503, "unavailable"))
                    await service.shutdown()
                self.assertFalse(service.budget or service.providers or service.sweeper)
                self.assertEqual(len(logs.records), 1)
                self.assertIn(stage, logs.output[0])
                self.assertIsNone(logs.records[0].exc_info)
                self.assertNotIn(str(failure), logs.output[0])

    def test_dedicated_profiles_and_missing_override_fail_closed(self):
        cfg = f.profile(azure={"api_key_env": "TEST_SPEECH", "region": "testregion"},
                        llm={"base_url_env": "TEST_URL", "api_key_env": "TEST_KEY", "model_name": "dedicated"})
        make = f.config.DemoSettings.from_config
        with patch.dict(os.environ, {"TEST_SPEECH": "speech-canary", "TEST_URL": "https://example.invalid/v1",
                                    "TEST_KEY": "llm-canary"}, clear=True):
            settings = make(cfg)
            self.assertTrue(settings.available)
            self.assertEqual((settings.asr_key, settings.tts_key), ("speech-canary", "speech-canary"))
            self.assertEqual((settings.asr_region, settings.tts_region), ("testregion", "testregion"))
            self.assertEqual((settings.model_name, settings.base_url, settings.api_key),
                             ("dedicated", "https://example.invalid/v1", "llm-canary"))
            self.assertNotIn("canary", repr(settings))
            del os.environ["TEST_KEY"]
            self.assertFalse(make(cfg).available)
            cfg["demo"]["llm"] = "chat"
            del os.environ["TEST_SPEECH"]
            self.assertFalse(make(cfg).available)
        config = f.profile(azure={"api_key": "test-only", "region_env": "TEST_REGION"})
        with patch.dict(os.environ, {"TEST_REGION": "testregion"}):
            self.assertEqual(make(config).asr_key, "test-only")
        config["demo"]["azure"]["api_key_env"] = "TEST_SPEECH"
        self.assertFalse(make(config).available)

    async def test_pending_limit_uses_peer_until_claim_or_expiry(self):
        handler = f.handler.DemoHandler(self.service)
        first = await handler.handle_post(request(**{"CF-Connecting-IP": "192.0.2.3"}))
        self.assertEqual(first.status, 201)
        changed = await handler.handle_post(request(**{"CF-Connecting-IP": "192.0.2.4"}))
        self.assertEqual((changed.status, changed.headers["Retry-After"]), (429, "10"))
        self.assertEqual(len(self.service.pending), 1)
        ticket = first.data
        lease = self.service.claim(ticket["device_id"], ticket["client_id"], ticket["websocket"]["token"])
        self.assertEqual((await handler.handle_post(request())).status, 201)
        await self.service.release(lease)
        self.clock.advance(10)
        self.assertEqual((await handler.handle_post(request())).status, 201)
        self.assertEqual(len(self.ledger.held), 2)
        await self.service.shutdown()
        self.assertFalse(self.ledger.held)

    async def test_mint_read_deadline_concurrency_and_size(self):
        self.setup_service(max_mints=1)
        handler = f.handler.DemoHandler(self.service)
        slow = request()
        reading = asyncio.Event()
        async def stall(_):
            reading.set()
            await asyncio.Future()
        slow.content.read = stall
        loop = asyncio.get_running_loop()
        with patch.object(loop, "time", self.clock), patch.object(loop, "slow_callback_duration", float("inf")):
            task = asyncio.create_task(handler.handle_post(slow))
            await reading.wait()
            blocked = request()
            full = await handler.handle_post(blocked)
            self.assertEqual((full.status, full.headers["Retry-After"]), (503, "1"))
            full.force_close.assert_called_once()
            blocked.content.read.assert_not_called()
            self.clock.advance(3.1)
            timeout = await task
        self.assertEqual((timeout.status, timeout.headers["Cache-Control"]), (408, "no-store"))
        timeout.force_close.assert_called_once()
        self.assertEqual(self.service.minting, 0)
        big = request()
        big.content_length = 4097
        self.assertEqual((await handler.handle_post(big)).status, 413)
        big.content.read.assert_not_called()
        self.assertEqual((await handler.handle_post(request(b"{}" + b" " * 4094))).status, 201)

    async def test_mint_contract_and_full(self):
        handler = f.handler.DemoHandler(self.service)
        for i in range(3):
            req = request()
            req.remote = f"192.0.2.{i+1}"
            result = await handler.handle_post(req)
            self.assertEqual(result.status, 201)
            data = result.data
            self.assertEqual(data["expires_in"], 10)
            self.assertEqual(data["expires_at"], "2026-01-01T00:00:10Z")
            self.assertRegex(data["device_id"], r"^demo-[a-f0-9]{32}$")
            self.assertRegex(data["client_id"], r"^demo-client-[a-f0-9]{32}$")
            self.assertEqual(data["websocket"]["url"], "wss://mikrobi.istvan.io/xiaozhi/v1/?demo=1")
            token = data["websocket"]["token"]
            self.assertTrue(token.startswith("d1_") and len(token) == 46)
            self.assertNotIn(token, repr(self.service.pending))
            self.assertEqual(data["limits"], dict(session_s=240, idle_s=45, listen_idle_s=10,
                                                  utterance_s=15, max_turns=12, auto_vad=True))
            self.assertEqual(result.headers, {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        full = await handler.handle_post(request())
        self.assertEqual(full.status, 503)
        self.assertEqual(full.data, {"status": "busy", "reason": "full", "retry_after_s": 15})
        self.assertEqual(full.headers["Retry-After"], "15")
        self.clock.advance(30)
        self.assertEqual((await handler.handle_post(request())).status, 201)
        self.assertEqual(len(self.service.pending), 1)
        await self.service.shutdown()
        self.assertFalse(self.ledger.held)

    async def test_http_rejections(self):
        self.setup_service(mint_per_ip=30)
        handler = f.handler.DemoHandler(self.service)
        query, wrong = request(), request()
        query.query_string = "test=1"
        wrong.content_type = "text/plain"
        for req, status in [(query, 400), (wrong, 415), (request(b"["), 400), (request(b"[]"), 400),
                            (request(b'{"x":1,"x":1}'), 400), (request(b'{"extra":1}'), 400),
                            (request(b" " * 4097), 413), (request(Origin="https://other.invalid"), 403),
                            (request(**{"Sec-Fetch-Site": "cross-site"}), 403),
                            (request(**{"Device-Id": "robot"}), 400),
                            (request(**{"Content-Encoding": "gzip"}), 415)]:
            result = await handler.handle_post(req)
            self.assertEqual(result.status, status)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
        app = NS(middlewares=[], router=Mock())
        handler.register(app)
        app.router.add_post.assert_called_once_with(f.common.MINT_PATH, handler.handle_post)
        result = await app.middlewares[0](NS(path=f.common.MINT_PATH, method="OPTIONS"), None)
        self.assertEqual(result.status, 405)
        self.assertFalse(self.path.exists())
        self.setup_service(enabled=False)
        self.assertEqual((await f.handler.DemoHandler(self.service).handle_post(request())).status, 404)

    async def test_challenge_fails_closed_and_rate_counts_challenges(self):
        with patch.dict(os.environ, {"DEMO_TURNSTILE_SECRET": "fake"}):
            self.setup_service(mint_per_ip=6, turnstile={"enabled": True, "site_key": "public"})
        service = self.service
        handler = f.handler.DemoHandler(service)
        service.verify = AsyncMock()
        async def submit():
            return await handler.handle_post(request(b'{"turnstile_token":"widget"}'))
        first = await handler.handle_post(request())
        self.assertEqual(first.data["site_key"], "public")
        valid = dict(success=True, hostname="mikrobi.istvan.io", action="mikrobi_demo")
        for change in (dict(success=False), dict(action="wrong"), dict(hostname="wrong")):
            service.verify.return_value = dict(valid, **change)
            self.assertEqual((await submit()).data["reason"], "challenge_failed")
        service.verify.side_effect = TimeoutError()
        self.assertEqual((await submit()).data["reason"], "unavailable")
        self.assertFalse(service.pending)
        service.verify.side_effect = None
        service.verify.return_value = valid
        self.assertEqual((await submit()).status, 201)
        self.clock.advance(1.25)
        limited = await submit()
        self.assertEqual(limited.status, 429)
        self.assertEqual(limited.headers["Retry-After"], "599")
        self.clock.advance(599)
        self.assertEqual((await submit()).status, 201)

    async def test_trust_and_canonical_addresses(self):
        self.setup_service(mint_per_ip=1, trusted_proxies=["192.0.2.0/24"])
        check = self.service.check_rate
        check("192.0.2.1", {"CF-Connecting-IP": "2001:db8::1"})
        with self.assertRaises(Denied):
            check("192.0.2.2", {"CF-Connecting-IP": "2001:db8:0::1"})
        check("192.0.2.2", {"CF-Connecting-IP": "invalid"})
        with self.assertRaises(Denied):
            check("192.0.2.2", {"CF-Connecting-IP": "192.0.2.3,192.0.2.4"})
        check("198.51.100.1", {"CF-Connecting-IP": "192.0.2.1"})
        with self.assertRaises(Denied):
            check("198.51.100.1", {"X-Forwarded-For": "192.0.2.4"})
        self.assertTrue(all(isinstance(key, bytes) for key in self.service.rates))
        self.clock.advance(600)
        await self.service.sweep()
        self.assertFalse(self.service.rates)

    async def test_concurrent_mint_claim_and_expiry(self):
        results = await asyncio.gather(*(self.service.mint(bytes([i])) for i in range(50)),
                                       return_exceptions=True)
        issued = [item for item in results if isinstance(item, dict)]
        self.assertEqual(len(issued), 3)
        self.assertEqual(sum(isinstance(item, Denied) for item in results), 47)
        m = issued[0]
        args = (m["device_id"], m["client_id"], m["websocket"]["token"])
        with self.assertRaises(Denied):
            self.service.claim("mismatch", *args[1:])

        async def claim():
            return self.service.claim(*args)

        results = await asyncio.gather(*(claim() for _ in range(12)), return_exceptions=True)
        winners = [item for item in results if isinstance(item, f.admission.Lease)]
        self.assertEqual(len(winners), 1)
        self.clock.advance(31)
        await self.service.sweep()
        self.assertEqual(len(self.ledger.held), 2)
        await self.service.release(winners[0])
        self.assertFalse(self.ledger.held)

    async def test_upgrade_exact_path_and_origin(self):
        ws = await self.socket()
        check = f.session.check_upgrade
        req = ws.request
        fail = ws.protocol.fail
        self.assertIsNone(check(ws, req, self.service))
        self.assertEqual(ws.protocol.max_size, 4096)
        ws.protocol.fail(1009, "oversize")
        fail.assert_called_once_with(4400, "protocol")
        for path in ("/?demo=1", req.path + "&demo=1", req.path + "&from=mqtt_gateway"):
            self.assertEqual(check(ws, NS(path=path, headers=req.headers), self.service), 403)
        for headers in ({"origin": ""}, {"authorization": "robot"}, {"Device-id": "fake"},
                        {"Origin": self.settings.origin}):
            self.assertEqual(check(ws, NS(path=req.path, headers={**req.headers, **headers}),
                                   self.service), 403)
        self.setup_service(enabled=False)
        self.assertEqual(check(ws, req, self.service), 403)
