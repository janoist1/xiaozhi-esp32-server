"""Public HTTP and upgrade policy, rolling limits and one-use tickets."""

import io
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module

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
        del cfg["demo"]
        self.assertTrue(make(cfg).available)
        self.assertEqual((self.settings.mint_per_ip, self.settings.mint_window_s), (20, 600))
        self.assertEqual(self.settings.llm, "chat")
        self.assertEqual(self.settings.voice, "hu-HU-NoemiNeural")
        tts = dict(cfg["TTS"][cfg["selected_module"]["TTS"]], voice="en-US-AndrewMultilingualNeural",
                   private_voice="hu-HU-TamasNeural", rate=8, pitch=22, robot_fx={"gain": 1.5})
        voiced = make(dict(cfg, TTS={cfg["selected_module"]["TTS"]: tts}))
        self.assertEqual((voiced.voice, voiced.rate, voiced.pitch, voiced.robot_fx),
                         ("en-US-AndrewMultilingualNeural", 8, 22, (("gain", 1.5),)))
        self.assertEqual(make(dict(cfg, demo={"model_name": "fast"})).model_name, "fast")
        cfg["LLM"]["public"] = dict(cfg["LLM"]["chat"], model_name="public-only")
        cfg["demo"] = {"llm": "public"}
        self.assertEqual(make(cfg).model_name, "public-only")
        for options in ({"llm": "absent"}, {"ticket_s": 0}, {"listen_idle_s": 0}, {"max_turns": True},
                        {"daily": {"stt_seconds": -1}}, {"origin": "http://example.invalid"},
                        {"trusted_proxy_cidrs": ["invalid"]}, {"enabled": False}):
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

    async def test_mint_contract_and_full(self):
        handler = f.handler.DemoHandler(self.service)
        for _ in range(3):
            result = await handler.handle_post(request())
            self.assertEqual(result.status, 201)
            data = result.data
            self.assertEqual(data["expires_in"], 30)
            self.assertEqual(data["expires_at"], "2026-01-01T00:00:30Z")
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

    def test_trust_and_canonical_addresses(self):
        self.setup_service(mint_per_ip=1, trusted_proxy_cidrs=["192.0.2.0/24"])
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
        self.service.sweep()
        self.assertFalse(self.service.rates)

    def test_concurrent_mint_claim_and_expiry(self):
        def attempt(fn):
            try:
                return fn()
            except Denied:
                return None
        with ThreadPoolExecutor(12) as executor:
            issued = list(filter(None, executor.map(attempt, [self.service.mint] * 50)))
            self.assertEqual(len(issued), 3)
            m = issued[0]
            args = (m["device_id"], m["client_id"], m["websocket"]["token"])
            with self.assertRaises(Denied):
                self.service.claim("mismatch", *args[1:])
            winners = list(filter(None, executor.map(attempt, [lambda: self.service.claim(*args)] * 12)))
            self.assertEqual(len(winners), 1)
        self.clock.advance(31)
        self.service.sweep()
        self.assertEqual(len(self.ledger.held), 2)
        self.service.release(winners[0])
        self.assertFalse(self.ledger.held)

    def test_upgrade_exact_path_and_origin(self):
        ws = f.Socket(self.service)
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
