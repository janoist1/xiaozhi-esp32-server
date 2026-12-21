"""Offline protocol and handler tests using public test keys."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import yaml
from multidict import CIMultiDict
from websockets.datastructures import Headers

from core import device_auth as protocol
from core.auth import AuthManager, AuthenticationError
from core.device_keys import b64url
from tests.ai_robot_paths import patch_path

KEY = bytes(range(32))
OTHER_KEY = bytes(range(32, 64))
DEVICE = "aa:bb:cc:dd:ee:ff"
OTHER_DEVICE = "11:22:33:44:55:66"
CLIENT = "Robot-Client"
TS = 1797854400
NONCE = "AAECAwQFBgcICQoLDA0ODw"
HTTP_SCOPE = "http:/xiaozhi/departures/line"
SIGNATURE = "kNTMtk2DHq8vNJ33vXMUavRf4iQmLnI8EVqrZccMX9E"
BAD_SIGNATURE = "A" * 43


def load_handler(name, stubs):
    spec = importlib.util.spec_from_file_location(name, patch_path(name))
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


def proof(scope, ts, nonce=NONCE, *, key=KEY, device_id=DEVICE, client_id=CLIENT):
    signature = protocol.sign(key, scope, device_id, client_id, ts, nonce)
    return f"v1 ts={ts} nonce={nonce} sig={signature}"


class TestDeviceAuth(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        allowlist = self.root / "allowlist"
        allowlist.write_text(f"{DEVICE}\n{OTHER_DEVICE}\n", encoding="utf-8")
        self.key_path = self.root / "keys.yaml"
        self.write_keys()
        self.auth_config = {
            "enabled": True,
            "known_devices_file": str(allowlist),
            "device_auth": {"mode": "enforce"},
            "device_keys_file": str(self.key_path),
        }
        self.config = {"server": {
            "auth": self.auth_config, "auth_key": "test-auth-key",
            "websocket": "ws://example.invalid/xiaozhi/v1/",
        }}
        self.service = protocol.DeviceAuth()
        self.now = TS
        self.elapsed = 100
        self.logs = Mock()
        log_patch = patch.object(protocol, "logger", self.logs)
        clock_patch = patch.object(protocol, "time", SimpleNamespace(
            time=lambda: self.now, monotonic=lambda: self.elapsed,
        ))
        for scoped_patch in (log_patch, clock_patch):
            scoped_patch.start()
            self.addCleanup(scoped_patch.stop)
        self.headers = {"Device-Id": "AA-BB-CC-DD-EE-FF", "Client-Id": CLIENT}
        self.peer = "192.0.2.1"
        self.legacy = AuthManager("test-auth-key").generate_token(CLIENT, self.headers["Device-Id"])
        self.ota = load_handler("ota_handler", {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logs),
            "core.utils.turn_record": SimpleNamespace(services=None),
            "core.utils.util": SimpleNamespace(get_local_ip=lambda: "127.0.0.1", get_vision_url=Mock()),
        })
        self.ota.turn_record = SimpleNamespace(services=None)
        self.ota.device_auth = self.service
        self.ota.time = SimpleNamespace(time=lambda: self.now)
        self.ota_handler = self.ota.OTAHandler(self.config)
        self.ota_handler.bin_dir = str(self.root / "bin")
        self.ws = load_handler("websocket_server", {
            "config.logger": SimpleNamespace(setup_logging=lambda _: self.logs),
            "core.connection": SimpleNamespace(ConnectionHandler=Mock()),
            "core.utils.llm_guard": SimpleNamespace(harden_llm_client=Mock(), selected_llm_config=Mock()),
            "core.utils.modules_initialize": SimpleNamespace(initialize_modules=Mock(return_value={})),
            "core.utils.util": SimpleNamespace(check_vad_update=Mock(), check_asr_update=Mock()),
            "config.config_loader": SimpleNamespace(get_config_from_api_async=AsyncMock()),
        })
        self.ws.device_auth = self.service
        self.ws_handler = self.ws.WebSocketServer({**self.config, "selected_module": {}})
        self.lookup = AsyncMock(return_value=(True, []))
        self.departures = load_handler("departures_line_handler", {
            "plugins_func.functions.get_departures": SimpleNamespace(get_scheduled_departures=self.lookup),
        })
        self.departures.departure_info_line = Mock(return_value="15: 4'")
        self.departures.device_auth = self.service
        self.departures_handler = self.departures.DeparturesLineHandler(self.config)

    def write_keys(self, *, require=False, devices=(DEVICE, OTHER_DEVICE)):
        temp = self.key_path.with_suffix(".new")
        temp.write_text(yaml.safe_dump({"devices": {
            device: {"key": b64url(KEY if device == DEVICE else OTHER_KEY),
                     "created": "2026-12-21T12:00:00Z", "require": require}
            for device in devices
        }}), encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(self.key_path)

    async def ota_post(self, *, headers=None, capability=True, **extra):
        headers = CIMultiDict(self.headers if headers is None else headers)
        if capability:
            headers["Device-Auth-Version"] = "1"
        headers.update(extra)
        response = await self.ota_handler.handle_post(SimpleNamespace(
            text=AsyncMock(return_value="{}"), method="POST", headers=headers, remote=self.peer,
        ))
        self.assertIn("Access-Control-Allow-Origin", response.headers)
        return response, json.loads(response.text)

    async def ota_challenge(self):
        response, payload = await self.ota_post()
        self.assertEqual(response.status, 401)
        self.assertEqual(payload, {
            "success": False, "error": "device_auth_required",
            "device_auth": {"version": 1, "challenge": payload["device_auth"]["challenge"],
                            "expires_in": 120, "server_time": int(self.now * 1000)},
        })
        return payload["device_auth"]["challenge"]

    async def retry(self, challenge, *, key=KEY, device_id=DEVICE, client_id=CLIENT, ts=None, signature=None,
                    capability=True):
        ts = ts if ts is not None else challenge.split(".")[0]
        value = proof("ota", ts, challenge, key=key, device_id=device_id, client_id=client_id)
        if signature is not None:
            value = value.rsplit("=", 1)[0] + "=" + signature
        return await self.ota_post(headers={"Device-Id": device_id, "Client-Id": client_id, "Device-Auth": value},
                                   capability=capability)

    async def ws_auth(self, value=None, *, extra=(), from_headers=True):
        headers = Headers(self.headers)
        if value is not None:
            headers["Device-Auth"] = value
        headers.update(extra)
        ws = SimpleNamespace(request=SimpleNamespace(headers=headers), remote_address=(self.peer, 54321))
        await self.ws_handler._handle_auth(ws, from_headers=from_headers)

    async def http_get(self, value=None, **extra):
        headers = CIMultiDict(self.headers, **extra)
        if value is not None:
            headers["Device-Auth"] = value
        return await self.departures_handler.handle_get(SimpleNamespace(
            headers=headers, remote=self.peer, path="/xiaozhi/departures/line",
            query=CIMultiDict({"route": "15"}),
        ))

    def assert_reason(self, reason):
        self.assertIn(f"device auth: {reason} ", self.logs.debug.call_args.args[0])

    def test_fixed_firmware_vector(self):
        canonical = f"xiaozhi-devauth-v1\nws\n{DEVICE}\n{CLIENT}\n{TS}\n{NONCE}".encode()
        self.assertEqual(protocol.canonical("ws", "AA-BB-CC-DD-EE-FF", CLIENT, TS, NONCE), canonical)
        self.assertEqual(protocol.sign(KEY, "ws", DEVICE, CLIENT, TS, NONCE), SIGNATURE)

    async def test_off_accepts_quoted_and_unquoted_yaml(self):
        for value in ('"off"', "off"):
            with self.subTest(value=value):
                self.auth_config.update(yaml.safe_load(f"device_auth: {{mode: {value}}}"))
                self.assertEqual((await self.ota_post(**{"Device-Auth": "ignored"}))[0].status, 200)
        self.logs.error.assert_not_called()

    async def test_invalid_mode_enforces_and_logs_once(self):
        with patch.object(protocol, "_invalid_mode_logged", False):
            for settings in ({}, None, "off", {"mode": None}, {"mode": "typo"}, {"mode": 0}, {"mode": True}):
                with self.subTest(settings=settings):
                    self.auth_config["device_auth"] = settings
                    self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
                    with self.assertRaises(AuthenticationError):
                        await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.logs.error.assert_called_once()

    async def test_ota_challenge_retry_success_and_replay(self):
        with patch.object(protocol.secrets, "token_bytes", return_value=bytes(range(16))):
            challenge = await self.ota_challenge()
        self.assertEqual(challenge, f"{TS}.{NONCE}.7ZbET7D7QRI8ojEv4JhOlg")
        response, result = await self.retry(challenge)
        self.assertEqual(response.status, 200)
        self.assertEqual(result["websocket"]["url"], self.config["server"]["websocket"])
        self.assertTrue(self.ota_handler.auth.verify_token(result["websocket"]["token"], CLIENT, DEVICE))
        self.assertIn("firmware", result)
        self.assertEqual(result["server_time"]["timestamp"], TS * 1000)
        response, result = await self.retry(challenge)
        self.assertEqual(response.status, 401)
        self.assertNotEqual(result["device_auth"]["challenge"], challenge)
        self.assert_reason("replay")
        self.assertNotIn(challenge, str(self.logs.mock_calls))
        self.assertNotIn(b64url(KEY), str(self.logs.mock_calls))

    async def test_ota_expired_and_future_challenge(self):
        challenge = await self.ota_challenge()
        self.now = TS + 121
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("expired")
        self.now = TS - 6
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("future")
        self.now = TS - 5
        self.assertEqual((await self.retry(challenge))[0].status, 200)

    async def test_ota_replay_after_wall_clock_rolls_back(self):
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge))[0].status, 200)
        self.elapsed += 121
        self.now -= 1
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("replay")

        self.now = TS + 121
        fresh = await self.ota_challenge()
        self.assertEqual((await self.retry(fresh))[0].status, 200)
        self.now = TS + 120
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("expired")

    async def test_duplicate_ota_version_headers_preserve_capability(self):
        for versions in (("1", "2"), ("2", "1"), ("1", "1")):
            with self.subTest(versions=versions):
                self.auth_config["device_auth"]["mode"] = "grace"
                headers = CIMultiDict(self.headers)
                for version in versions:
                    headers.add("Device-Auth-Version", version)
                response, payload = await self.ota_post(headers=headers, capability=False)
                self.assertEqual(response.status, 401)
                challenge = payload["device_auth"]["challenge"]
                headers.add("Device-Auth", proof("ota", TS, challenge))
                self.auth_config["device_auth"]["mode"] = "enforce"
                self.assertEqual((await self.ota_post(headers=headers, capability=False))[0].status, 200)

    async def test_ota_bound_to_device_client_and_timestamp(self):
        challenge = await self.ota_challenge()
        for mismatch in ({"device_id": OTHER_DEVICE, "key": OTHER_KEY},
                         {"client_id": CLIENT.lower()}, {"ts": TS + 1}):
            with self.subTest(mismatch=mismatch.keys()):
                self.assertEqual((await self.retry(challenge, **mismatch))[0].status, 401)
                self.assert_reason("bad_challenge")
        self.assertEqual((await self.retry(challenge))[0].status, 200)

    async def test_ota_bad_signature_does_not_consume_challenge(self):
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge, signature=BAD_SIGNATURE))[0].status, 401)
        self.assert_reason("bad_sig")
        self.assertEqual((await self.retry(challenge))[0].status, 200)
        self.assertNotIn(BAD_SIGNATURE, str(self.logs.mock_calls))

    async def test_ws_timestamp_window_and_nonce_replay(self):
        for offset, reason in ((-301, "expired"), (301, "future")):
            with self.assertRaises(AuthenticationError):
                await self.ws_auth(proof("ws", TS + offset))
            self.assert_reason(reason)
        await self.ws_auth(proof("ws", TS + 300))
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS - 300))
        self.assert_reason("replay")
        self.now += 600
        self.elapsed += 600
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS + 300))
        self.assert_reason("replay")
        self.now += 1
        self.elapsed += 1
        await self.ws_auth(proof("ws", self.now))

    async def test_nonce_replay_after_wall_clock_rolls_back(self):
        self.service._nonces = protocol._ReplayCache(1)
        value = proof("ws", TS + 300)
        await self.ws_auth(value)
        self.elapsed += 601
        self.now -= 1
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS + 299, "fresh-nonce"))
        self.assert_reason("rate_limited")
        self.now = TS
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(value)
        self.assert_reason("replay")

        self.now = TS + 601
        await self.ws_auth(proof("ws", self.now, "fresh-nonce"))
        self.now -= 1
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(value)
        self.assert_reason("expired")

    async def test_ws_bad_format_and_query_identity(self):
        valid = proof("ws", TS)
        malformed = (valid + "=" * 512, valid.replace("v1 ts", "v1  ts"),
                     valid.replace(NONCE, "n/"), valid.replace(NONCE, "n" * 129))
        for value in malformed:
            with self.subTest(length=len(value)), self.assertRaises(AuthenticationError):
                await self.ws_auth(value)
            self.assert_reason("bad_format")
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(valid, extra=[("Device-Auth", valid)])
        self.assert_reason("bad_format")
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(valid, from_headers=False)
        self.assert_reason("bad_format")

    async def test_grace_accepts_legacy_and_requires_capable_ota(self):
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post(capability=False))[0].status, 200)
        await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        response = await self.http_get(Authorization=f"Bearer {self.legacy}")
        self.assertEqual(response.status, 200)
        for scope in ("ota", "ws", "http"):
            self.logs.warning.assert_any_call(f"device auth: legacy {scope} access for {DEVICE}")
        await self.ota_challenge()
        with self.assertRaises(AuthenticationError):
            await self.ws_auth("invalid", extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.http_get("invalid", Authorization=f"Bearer {self.legacy}")).status, 401)
        self.write_keys(devices=())
        self.assertEqual((await self.ota_post())[0].status, 200)
        await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})

    async def test_grace_failed_legacy_counts_against_socket_ip(self):
        self.auth_config["device_auth"]["mode"] = "grace"
        for _ in range(9):
            with self.assertRaises(AuthenticationError):
                await self.ws_auth()
        response = await self.http_get(Authorization="Bearer invalid")
        self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
        response, _ = await self.ota_post(headers={"Device-Id": OTHER_DEVICE, "Client-Id": CLIENT})
        self.assertEqual(response.status, 429)

    async def test_enforce_rejects_legacy_and_unkeyed(self):
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge, capability=False))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 401)
        self.write_keys(devices=())
        self.assertEqual((await self.ota_post())[0].status, 403)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS))
        self.assert_reason("no_key")

    async def test_grace_unkeyed_device_with_proof_stays_legacy(self):
        # Robot provisioned before the server import: grace must not lock it out.
        self.auth_config["device_auth"]["mode"] = "grace"
        self.write_keys(devices=())
        await self.ws_auth(proof("ws", TS), extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.ota_post())[0].status, 200)

    async def test_require_in_grace_and_off_ignores_proof(self):
        self.write_keys(require=True)
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 401)
        del self.auth_config["device_auth"]
        self.assertEqual((await self.ota_post(**{"Device-Auth": "ignored"}))[0].status, 200)
        await self.ws_auth("ignored", extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.http_get("ignored", Authorization=f"Bearer {self.legacy}")).status, 200)

    async def test_rate_limit_shared_across_endpoints_by_ip_without_device_lockout(self):
        self.peer = "::1"
        attacker = {"CF-Connecting-IP": "198.51.100.1"}
        for _ in range(12):
            await self.ota_challenge()
        for _ in range(9):
            response, _ = await self.ota_post(**{"Device-Auth": "invalid", **attacker})
            self.assertEqual(response.status, 401)
        response, _ = await self.ota_post(**{"Device-Auth": "invalid", **attacker})
        self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS), extra=attacker)
        self.assert_reason("rate_limited")
        response = await self.http_get(proof(HTTP_SCOPE, TS + 1), **attacker)
        self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
        response, _ = await self.ota_post(headers={"Device-Id": OTHER_DEVICE, "Client-Id": CLIENT}, **attacker)
        self.assertEqual(response.status, 429)
        # The MAC is public: failures from another address must not lock the real device out.
        await self.ws_auth(proof("ws", TS))
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS, "fresh-nonce"))).status, 200)
        self.now += 300
        self.elapsed += 300
        await self.ws_auth(proof("ws", self.now, "after-block"), extra=attacker)

    async def test_direct_peer_cannot_spoof_client_ip(self):
        attacker = self.peer
        for attempt in range(10):
            response, _ = await self.ota_post(**{
                "Device-Auth": "invalid", "CF-Connecting-IP": f"198.51.100.{attempt + 1}",
            })
            self.assertEqual(response.status, 429 if attempt == 9 else 401)
        self.peer = "192.0.2.2"
        await self.ws_auth(proof("ws", TS), extra={"CF-Connecting-IP": attacker})

    def test_full_failure_limiter_evicts_oldest_on_new_failure(self):
        limiter = protocol._FailureLimiter(2)
        old = [("ip", "192.0.2.1")]
        recent = [("ip", "192.0.2.2")]
        new = [("ip", "192.0.2.3")]
        for attempt in range(10):
            limiter.fail(old, 100 + attempt)
        for attempt in range(10):
            limiter.fail(recent, 110 + attempt)
        self.assertGreater(limiter.retry_after(old, 120), 0)
        self.assertEqual(limiter.retry_after(new, 120), 0)
        self.assertEqual(limiter.fail(new, 120), 0)
        self.assertEqual(limiter.retry_after(old, 120), 0)
        self.assertGreater(limiter.retry_after(recent, 120), 0)

    async def test_departures_with_proof_and_cross_endpoint_replay(self):
        await self.ws_auth(proof("ws", TS))
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 401)
        self.assert_reason("replay")
        self.assertEqual((await self.http_get(proof("ws", TS, "fresh-ws-nonce"))).status, 401)
        self.assert_reason("bad_sig")
        response = await self.http_get(proof(HTTP_SCOPE, TS, "fresh-http-nonce"))
        self.assertEqual((response.status, response.text), (200, "15: 4'"))
        self.assertEqual(response.headers["X-Departures-Stale"], "1")
        self.lookup.assert_awaited_once_with(self.config, self.headers["Device-Id"], route="15")

    async def test_allowlist_is_checked_before_proof(self):
        Path(self.auth_config["known_devices_file"]).write_text("", encoding="utf-8")
        response, result = await self.ota_post()
        self.assertEqual((response.status, result["message"]), (403, "unknown device"))
        with self.assertRaisesRegex(AuthenticationError, "Unknown device"):
            await self.ws_auth(proof("ws", TS))
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 403)
        self.logs.debug.assert_not_called()

    async def test_missing_and_broken_key_store(self):
        self.key_path.unlink()
        self.assertEqual((await self.ota_post())[0].status, 403)
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post())[0].status, 200)
        self.logs.warning.assert_any_call(f"device auth: legacy ota access for {DEVICE}")
        self.logs.error.assert_called_once()
        self.auth_config["device_auth"]["mode"] = "enforce"
        self.write_keys(require=True)
        self.assertEqual((await self.ota_post())[0].status, 401)
        self.key_path.write_text("devices: [broken", encoding="utf-8")
        await self.ws_auth(proof("ws", TS))
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual(self.logs.error.call_count, 2)
        self.write_keys(devices=())
        self.assertEqual((await self.ota_post())[0].status, 200)
