"""Exercise the probe's requests and status-only output without a network."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from tests.test_device_auth import CLIENT, KEY, NONCE, TS, proof
from tools import devauth_probe


def context(value):
    manager = MagicMock()
    manager.__aenter__.return_value = value
    return manager


class TestProbe(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.args = SimpleNamespace(base="http://127.0.0.1:8003", ws_url="ws://127.0.0.1:8000/xiaozhi/v1/",
                                    device_id="AA-BB-CC-DD-EE-FF", client_id=CLIENT)

    async def test_signed_ota_and_ws_hello_emit_only_status(self):
        challenge = f"{TS}.{NONCE}.{NONCE}"
        initial = SimpleNamespace(status=401, json=AsyncMock(return_value={"device_auth": {"challenge": challenge}}))
        retry = SimpleNamespace(status=200, json=AsyncMock(return_value={"server_time": {"timestamp": TS * 1000},
                                                                        "websocket": {"token": "test-token"}}))
        ws = SimpleNamespace(send_json=AsyncMock(), receive=AsyncMock(return_value=SimpleNamespace(
            type=aiohttp.WSMsgType.TEXT, data='{"type":"hello","session_id":"test-session"}',
        )))
        http = MagicMock()
        posts = []

        def post(url, *, headers, json, allow_redirects):
            self.assertEqual(url, self.args.base + "/xiaozhi/ota/")
            self.assertFalse(allow_redirects)
            posts.append(dict(headers))
            return context(initial if len(posts) == 1 else retry)

        http.post.side_effect = post
        http.ws_connect.return_value = context(ws)
        output = io.StringIO()
        with patch.object(devauth_probe.aiohttp, "ClientSession", return_value=context(http)), patch.object(
            devauth_probe.secrets, "token_bytes", return_value=bytes(range(16))
        ), redirect_stdout(output):
            self.assertEqual(await devauth_probe.probe(self.args, KEY), 0)
        identity = {"Device-Id": self.args.device_id, "Client-Id": CLIENT}
        capability = {**identity, "Device-Auth-Version": "1"}
        self.assertEqual(posts, [capability, {**capability, "Device-Auth": proof("ota", TS, challenge)}])
        http.ws_connect.assert_called_once_with(self.args.ws_url, headers={**identity, "Device-Auth": proof("ws", TS)})
        self.assertEqual(ws.send_json.await_args.args[0]["type"], "hello")
        self.assertEqual(output.getvalue().splitlines(), ["ota challenge HTTP 401", "ota retry HTTP 200", "ws ok"])

    async def test_malformed_challenge_stops_without_echoing_response(self):
        response = SimpleNamespace(status=401, json=AsyncMock(return_value={"device_auth": {"challenge": "test-value"}}))
        http = MagicMock()
        http.post.return_value = context(response)
        output = io.StringIO()
        with patch.object(devauth_probe.aiohttp, "ClientSession", return_value=context(http)), redirect_stdout(output):
            self.assertEqual(await devauth_probe.probe(self.args, KEY), 1)
        self.assertEqual(http.post.call_count, 1)
        http.ws_connect.assert_not_called()
        self.assertEqual(output.getvalue().splitlines(), ["ota challenge HTTP 401", "ota challenge invalid response"])

    def test_key_file_requires_canonical_encoding_and_mode_0600(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "probe.key"
            path.write_bytes(devauth_probe.b64url(KEY) + b"\n")
            path.chmod(0o600)
            self.assertEqual(devauth_probe.read_key(path), KEY)
            linked = path.with_suffix(".link")
            linked.symlink_to(path)
            with self.assertRaises(OSError):
                devauth_probe.read_key(linked)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                devauth_probe.read_key(path)
            path.chmod(0o600)
            path.write_bytes(devauth_probe.b64url(KEY) + b"=\n")
            with self.assertRaises(ValueError):
                devauth_probe.read_key(path)


class CleartextGuard(unittest.TestCase):
    def test_refuses_cleartext_to_non_loopback_hosts(self):
        guard = devauth_probe.cleartext_off_host
        for url in ("http://127.0.0.1:8003", "ws://[::1]:8000/xiaozhi/v1/", "http://localhost:8003",
                    "https://mikrobi.example/", "wss://mikrobi.example/xiaozhi/v1/"):
            self.assertFalse(guard(url), url)
        for url in ("http://192.168.1.10:8003", "ws://mikrobi.example/xiaozhi/v1/", "http://10.0.0.1"):
            self.assertTrue(guard(url), url)
