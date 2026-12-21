"""Offline tests for key provisioning, atomic reload and console output."""

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import device_keys
from core.device_keys import DeviceKeyStore, b64url, decode_key, fingerprint

DEVICE = "aa:bb:cc:dd:ee:ff"
KEY = b64url(bytes(range(32)))
NEW_KEY = b64url(bytes(range(32, 64)))


class TestDeviceKeys(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "device_keys.yaml"
        self.output = self.path.with_name("provisioning.key")
        self.store = DeviceKeyStore()
        self.logs = Mock()

    def cli(self, *args, input=None, status=0):
        result = subprocess.run(
            [sys.executable, "-m", "core.device_keys", "--file", str(self.path), *map(str, args)],
            text=True, input=input, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def lookup(self, path=None, device=DEVICE):
        path = path or self.path
        self.store.refresh(path, self.logs)
        snapshot = self.store.snapshot(path)
        return snapshot.records.get(device) if snapshot else None

    def test_import_without_posix_provisioning(self):
        spec = importlib.util.spec_from_file_location("keys_without_fcntl", device_keys.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": None, spec.name: module}):
            spec.loader.exec_module(module)
            self.assertIsNone(module.DeviceKeyStore().snapshot(self.path))

    def test_docker_context_excludes_runtime_data_and_key_files(self):
        ignore = Path(__file__).resolve().parents[3] / ".dockerignore"
        patterns = ignore.read_text(encoding="utf-8").splitlines()
        self.assertIn("main/xiaozhi-server/data/", patterns)
        self.assertIn("**/device_keys*.yaml", patterns)

    def test_missing_is_not_a_validated_fallback(self):
        self.store.refresh(self.path, self.logs)
        self.assertEqual(self.store.snapshot(self.path).records, {})
        self.logs.error.assert_not_called()
        self.path.write_text("devices: [broken", encoding="utf-8")
        self.path.chmod(0o600)
        self.store.refresh(self.path, self.logs)
        self.assertIsNone(self.store.snapshot(self.path))
        self.logs.error.assert_called_once()
        self.path.write_text("devices: {}", encoding="utf-8")
        self.store.refresh(self.path, self.logs)
        self.assertEqual(self.store.snapshot(self.path).records, {})

    def test_import_require_reload_rotate_and_revoke(self):
        self.assertEqual(self.cli("import", "AA-BB-CC-DD-EE-FF", input=KEY + "\n").stdout, "")
        self.assertEqual(self.lookup().key, decode_key(KEY))
        self.assertFalse(self.lookup().require)
        self.cli("require", DEVICE, "on")
        self.assertTrue(self.lookup().require)
        self.cli("import", DEVICE, input=NEW_KEY)
        self.assertEqual(self.lookup().key, decode_key(NEW_KEY))
        self.assertTrue(self.lookup().require)
        listing = self.cli("list")
        self.assertNotIn(KEY, listing.stdout + listing.stderr)
        self.assertNotIn(NEW_KEY, listing.stdout + listing.stderr)
        device, created, require, safe_fingerprint = listing.stdout.strip().split("\t")
        self.assertEqual((device, require, safe_fingerprint),
                         (DEVICE, "true", fingerprint(decode_key(NEW_KEY))))
        self.assertRegex(created, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.cli("require", DEVICE, "off")
        self.assertFalse(self.lookup().require)
        self.cli("revoke", DEVICE)
        self.assertIsNone(self.lookup())
        self.logs.error.assert_not_called()

    def test_add_output_is_private_and_never_overwritten(self):
        result = self.cli("add", DEVICE, "--out", self.output, "--require")
        self.assertEqual((result.stdout, result.stderr), ("", ""))
        output = self.output.read_text(encoding="ascii").strip()
        self.assertEqual(decode_key(output), self.lookup().key)
        self.assertTrue(self.lookup().require)
        for path in (self.path, self.output):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.cli("add", "11:22:33:44:55:66", "--out", self.output, status=1)
        self.assertEqual(self.output.read_text(encoding="ascii").strip(), output)
        self.assertIsNone(self.lookup(device="11:22:33:44:55:66"))
        listing = self.cli("list")
        self.assertNotIn(output, listing.stdout + listing.stderr)
        self.cli("add", "11:22:33:44:55:66", status=2)

    def test_explicit_print_and_invalid_input_does_not_echo(self):
        result = self.cli("add", DEVICE, "--print")
        self.assertEqual(decode_key(result.stdout.strip()), self.lookup().key)
        refused = self.cli("import", DEVICE, input=KEY + "==", status=1)
        self.assertNotIn(KEY, refused.stdout + refused.stderr)
        refused = self.cli("import", DEVICE, KEY, status=2)
        self.assertNotIn(KEY, refused.stdout + refused.stderr)
        self.assertEqual(decode_key(result.stdout.strip()), self.lookup().key)

    def test_insecure_permissions_and_reserved_ids_fail_closed(self):
        self.cli("import", DEVICE, input=KEY)
        os.chmod(self.path, 0o644)
        self.assertIsNone(self.lookup())
        self.logs.error.assert_called_once()
        os.chmod(self.path, 0o600)
        for name in ("demo-browser", " DEMO-browser ", "demo:browser"):
            refused = self.cli("import", name, input=KEY, status=1)
            self.assertNotIn(KEY, refused.stdout + refused.stderr)
        store_text = self.path.read_text(encoding="utf-8")
        self.path.write_text(store_text.replace(DEVICE, "demo-browser"), encoding="utf-8")
        self.assertIsNone(self.lookup())
        self.assertIsNone(self.lookup(device="demo:browser"))
        self.assertEqual(self.logs.error.call_count, 2)

    def test_failed_reload_keeps_keys_and_logs_once_per_mtime(self):
        self.cli("import", DEVICE, "--require", input=KEY)
        snapshot = self.lookup()
        self.assertTrue(snapshot.require)
        self.path.chmod(0o644)
        self.assertEqual(self.lookup(), snapshot)
        self.path.chmod(0o400)
        self.assertEqual(self.lookup(), snapshot)
        self.logs.error.assert_called_once()

        self.path.chmod(0o600)
        mtime = self.path.stat().st_mtime_ns
        self.path.write_text("devices: [broken", encoding="utf-8")
        os.utime(self.path, ns=(mtime, mtime + 1_000_000_000))
        self.assertEqual(self.lookup(), snapshot)
        self.assertEqual(self.lookup(), snapshot)
        self.assertEqual(self.logs.error.call_count, 2)

        self.path.unlink()
        self.assertEqual(self.lookup(), snapshot)
        self.assertEqual(self.logs.error.call_count, 3)
        self.cli("import", DEVICE, input=NEW_KEY)
        self.assertEqual(self.lookup().key, decode_key(NEW_KEY))
        self.assertFalse(self.lookup().require)

    def test_snapshots_and_errors_are_scoped_to_the_configured_path(self):
        self.cli("import", DEVICE, input=KEY)
        snapshot = self.lookup()
        other_path = self.path.with_name("other_keys.yaml")
        other_path.write_text("devices: {}", encoding="utf-8")
        other_path.chmod(0o600)
        self.assertIsNone(self.lookup(other_path))
        self.path.unlink()
        self.assertEqual(self.lookup(), snapshot)
        other_path.unlink()
        self.assertIsNone(self.lookup(other_path))
        self.assertEqual(self.lookup(), snapshot)
        self.assertEqual(self.logs.error.call_count, 2)

    def test_broken_store_is_not_overwritten_or_exposed(self):
        corrupted = f"devices: [ {KEY}"
        self.path.write_text(corrupted, encoding="utf-8")
        self.path.chmod(0o600)
        self.assertIsNone(self.lookup())
        failure = self.cli("import", DEVICE, input=NEW_KEY, status=1)
        self.assertNotIn(KEY, failure.stdout + failure.stderr)
        self.assertNotIn(NEW_KEY, failure.stdout + failure.stderr)
        self.assertEqual(self.path.read_text(encoding="utf-8"), corrupted)
