from tests.ai_robot_paths import load_module  # noqa: E402
import copy
import sys
import unittest
from pathlib import Path

load_module("log_redact")
from log_redact import redact, safe_headers


class LogRedactTests(unittest.TestCase):
    def test_headers_are_allowlisted_case_insensitively(self):
        headers = {
            "Device-ID": "robot",
            "CLIENT-id": "client",
            "protocol-version": "3",
            "User-Agent": "test",
            "Authorization": "Bearer example",
            "Device-Auth": "v1 ts=1 nonce=test sig=example",
            "X-Token": "token",
            "Client-Id-Secret": "secret",
            "Sec-WebSocket-Key": "key",
            "Cookie": "session",
            "X-Password": "password",
            "X-Unlisted": "unknown",
        }
        self.assertEqual(safe_headers(headers), {
            "device-id": "robot",
            "client-id": "client",
            "protocol-version": "3",
            "user-agent": "test",
        })
        self.assertEqual(headers["Authorization"], "Bearer example")
        self.assertEqual(safe_headers({"authorization": "example"}), {})

    def test_bearer_in_allowlisted_header(self):
        self.assertEqual(safe_headers({"User-Agent": "test Bearer abc.123"}),
                         {"user-agent": "test Bearer ***"})

    def test_nested_credentials_are_masked_on_a_copy(self):
        payload = {
            "id": 1,
            "params": {"capabilities": {"vision": {"token": "vision", "url": "/vision"}}},
            "items": [
                {"Authorization": "Basic example", "PASSWORD": "mqtt"},
                [{"secret": "private", "api_key": "key", "access_token": "access"}],
                {"Device-Auth": "proof", "challenge": "challenge", "sig": "signature"},
                "Bearer example",
            ],
        }
        original = copy.deepcopy(payload)
        masked = redact(payload)
        self.assertEqual(masked, {
            "id": 1,
            "params": {"capabilities": {"vision": {"token": "***", "url": "/vision"}}},
            "items": [
                {"Authorization": "***", "PASSWORD": "***"},
                [{"secret": "***", "api_key": "***", "access_token": "***"}],
                {"Device-Auth": "***", "challenge": "***", "sig": "***"},
                "Bearer ***",
            ],
        })
        masked["items"][1].append(None)
        masked["params"]["capabilities"]["vision"]["url"] = "/changed"
        self.assertEqual(payload, original)

    def test_bearer_substrings(self):
        self.assertEqual(
            redact("auth='Bearer a-b_c.123', then bearer\tA+/== in text"),
            "auth='Bearer ***', then bearer *** in text",
        )
        self.assertEqual(redact("no credentials here"), "no credentials here")


if __name__ == "__main__":
    unittest.main()
