"""Test vision authorization with actual JWT issuance and verification."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from aiohttp.test_utils import make_mocked_request

from core.device_keys import fingerprint
from core.utils.auth import AuthToken
from tests.test_device_auth import DEVICE, KEY, OTHER_KEY, load_handler


class TestVisionBinding(unittest.TestCase):
    def test_strict_vision_accepts_only_the_current_fingerprint(self):
        vision = load_handler("vision_handler", {
            "config.logger": SimpleNamespace(setup_logging=Mock()),
            "core.utils.util": Mock(), "core.utils.vllm": Mock(), "plugins_func.register": Mock(),
            "core.utils.auth": SimpleNamespace(AuthToken=AuthToken),
        })
        with tempfile.TemporaryDirectory() as temporary:
            allowlist = Path(temporary) / "allowlist"
            allowlist.write_text(DEVICE + "\n")
            settings = {"mode": "enforce"}
            handler = vision.VisionHandler({"server": {
                "auth_key": "unit-test-server-key-at-least-32-bytes",
                "auth": {"device_auth": settings, "known_devices_file": str(allowlist)},
            }})
            legacy = handler.auth.generate_token(DEVICE)
            bound = handler.auth.generate_token(DEVICE, key_fingerprint=fingerprint(KEY, full=True))
            rotated = handler.auth.generate_token(DEVICE, key_fingerprint=fingerprint(OTHER_KEY, full=True))
            record = SimpleNamespace(key=KEY, require=True)
            vision.device_auth = Mock(snapshot=Mock(return_value=SimpleNamespace(
                records={DEVICE: record}, revoked_required=frozenset(),
            )))

            def verify(token):
                request = make_mocked_request("POST", "/mcp/vision/explain", headers={
                    "Authorization": f"Bearer {token}", "Device-Id": DEVICE,
                })
                return handler._verify_auth_token(request)

            for policy in ("enforce", "grace"):
                settings["mode"] = policy
                record.key = KEY
                self.assertEqual(verify(legacy), (False, None))
                self.assertEqual(verify(bound), (True, DEVICE))
                record.key = OTHER_KEY
                self.assertEqual(verify(bound), (False, None))
                self.assertEqual(verify(rotated), (True, DEVICE))

            record.require = False
            self.assertEqual(verify(legacy), (True, DEVICE))
            settings["mode"] = "off"
            self.assertEqual(verify(legacy), (True, DEVICE))
