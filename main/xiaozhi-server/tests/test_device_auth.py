"""Offline protocol and handler tests using public test keys."""

import asyncio
import hmac
import importlib.util
import itertools
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from multidict import CIMultiDict
from websockets.datastructures import Headers, MultipleValuesError

from config import config_loader
from core import device_auth as protocol, device_keys
from core.api.robot_privacy import PRIVATE_ROBOT
from core.auth import AuthManager, AuthenticationError
from core.device_keys import b64url
from core.log_privacy import private_logs
from core.ota.workers import MAX_PENDING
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


def load_handler(name, stubs, *, module_name=None):
    spec = importlib.util.spec_from_file_location(module_name or name, patch_path(name))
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

    async def asyncSetUp(self):
        # conftest accelerates asyncio.sleep. Refresh explicitly except in the watcher test.
        task = await self.service.start(self.config)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def refresh(self):
        self.service._store.refresh(str(self.key_path), self.logs)

    def write_keys(self, *, require=False, devices=(DEVICE, OTHER_DEVICE), refresh=True):
        temp = self.key_path.with_suffix(".new")
        temp.write_text(yaml.safe_dump({"devices": {
            device: {"key": b64url(KEY if device == DEVICE else OTHER_KEY),
                     "created": "2026-12-21T12:00:00Z", "require": require}
            for device in devices
        }}), encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(self.key_path)
        if refresh and hasattr(self, "service"):
            self.refresh()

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

    async def ota_challenge(self, *, headers=None):
        response, payload = await self.ota_post(headers=headers)
        self.assertEqual(response.status, 401)
        self.assertNotIn("Retry-After", response.headers)
        self.assertEqual(payload, {
            "success": False, "error": "device_auth_required",
            "device_auth": {"version": 1, "challenge": payload["device_auth"]["challenge"],
                            "expires_in": 120, "server_time": int(self.now * 1000)},
        })
        return payload["device_auth"]["challenge"]

    async def retry(self, challenge, *, key=KEY, device_id=DEVICE, client_id=CLIENT, ts=None, signature=None,
                    capability=True, **extra):
        ts = ts if ts is not None else challenge.split(".")[0]
        value = proof("ota", ts, challenge, key=key, device_id=device_id, client_id=client_id)
        if signature is not None:
            value = value.rsplit("=", 1)[0] + "=" + signature
        return await self.ota_post(headers={"Device-Id": device_id, "Client-Id": client_id, "Device-Auth": value},
                                   capability=capability, **extra)

    async def ws_auth(self, value=None, *, headers=None, extra=(), from_headers=True):
        headers = Headers(self.headers if headers is None else headers)
        if value is not None:
            headers["Device-Auth"] = value
        headers.update(extra)
        ws = SimpleNamespace(request=SimpleNamespace(headers=headers), remote_address=(self.peer, 54321))
        await self.ws_handler._handle_auth(ws, from_headers=from_headers)
        return ws

    async def http_get(self, value=None, *, headers=None, **extra):
        headers = CIMultiDict(self.headers if headers is None else headers, **extra)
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

    async def assert_closed(self):
        self.elapsed += 301
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS))
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 401)
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 401)

    async def test_manager_startup_and_reload_preserve_local_policy(self):
        self.ws_handler.config = self.config
        self.config["manager-api"] = {"url": "https://example.invalid"}
        with patch.object(config_loader, "init_service"), patch.object(
            config_loader, "get_server_config", AsyncMock(side_effect=lambda: {"server": {}})
        ):
            for policy in ("grace", "enforce"):
                self.auth_config["device_auth"]["mode"] = policy
                self.config["server"]["auth"] = self.auth_config
                for _ in range(2):
                    self.config.update(await config_loader.get_config_from_api_async(self.config))
                    self.assertEqual(protocol.mode(self.config), policy)
                self.assertIsNone(await self.service.start(self.config))
                self.assertIn("manager-api", self.logs.error.call_args.args[0])
                await self.assert_closed()

    async def test_unsupported_platform_refuses_only_active_modes(self):
        with patch.object(protocol, "os", SimpleNamespace(name="nt")):
            self.auth_config["device_auth"]["mode"] = "off"
            self.assertIsNone(await self.service.start(self.config))
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
            self.logs.error.assert_not_called()
            for policy in ("grace", "enforce"):
                self.auth_config["device_auth"]["mode"] = policy
                self.assertIsNone(await self.service.start(self.config))
                self.assertIn("POSIX", self.logs.error.call_args.args[0])
                await self.assert_closed()

    async def test_off_preserves_ws_headers_and_duplicate_errors(self):
        self.auth_config["device_auth"]["mode"] = "off"
        headers = Headers({**self.headers, "Authorization": f"Bearer {self.legacy}",
                           "Device-Auth": "ignored", "Device-Auth-Version": "1"})
        ws = SimpleNamespace(request=SimpleNamespace(path="/xiaozhi/v1/", headers=headers))
        with patch.object(self.ws, "single_header", side_effect=AssertionError), \
                patch.object(self.service, "check", side_effect=AssertionError):
            await self.ws_handler._handle_auth(ws)
            self.assertEqual(headers["Device-Auth"], "ignored")
            headers["Device-Auth-Version"] = "2"
            for handler in (self.ws_handler._handle_connection, self.ws_handler._handle_auth):
                with self.assertRaises(MultipleValuesError):
                    await handler(ws)

    async def test_active_ws_upgrades_require_robot_path_and_refuse_gateway_framing(self):
        respond = Mock(side_effect=lambda status, body: status)
        ws = SimpleNamespace(respond=respond)

        async def upgrade(path):
            request = SimpleNamespace(path=path, headers=Headers({"Connection": "Upgrade"}))
            return await self.ws_handler._http_response(ws, request)

        settings = self.auth_config["device_auth"]
        for policy in ("enforce", "grace"):
            settings.clear()
            settings["mode"] = policy
            for path in ("/xiaozhi/v1/", "/xiaozhi/v1", "/xiaozhi/v1/?health=1"):
                self.assertIsNone(await upgrade(path))
            for path in ("/", "/other", "/xiaozhi/v1/?from=mqtt_gateway", "/xiaozhi/v1/?from=mqtt_gateway&x=1",
                         "/xiaozhi/v1/?fr%6fm=mqtt_gateway", "/xiaozhi/v1/?x=?from=mqtt_gateway"):
                self.assertEqual(await upgrade(path), 403)
            settings["ws_paths"] = ["/custom/", "/other"]
            self.assertIsNone(await upgrade("/custom"))
            self.assertIsNone(await upgrade("/other/"))
            self.assertEqual(await upgrade("/xiaozhi/v1/"), 403)
            settings["ws_paths"] = []
            self.assertEqual(await upgrade("/custom/"), 403)
        settings["mode"] = "off"
        self.assertIsNone(await upgrade("/other?from=mqtt_gateway"))

    async def test_cold_store_failure_blocks_grace_until_recovery(self):
        self.auth_config["device_auth"]["mode"] = "grace"
        for failure in ("mode", "malformed", "permission"):
            self.write_keys(refresh=False)
            self.service._store = device_keys.DeviceKeyStore()
            self.logs.reset_mock()
            if failure == "mode":
                self.key_path.chmod(0o644)
            if failure == "malformed":
                self.key_path.write_text("devices: [broken", encoding="utf-8")
            with patch.object(device_keys, "_read_store",
                              side_effect=PermissionError if failure == "permission" else device_keys._read_store):
                self.refresh()
                self.refresh()
            self.logs.error.assert_called_once()
            await self.assert_closed()
            self.write_keys()
            self.assertEqual((await self.ota_post(capability=False))[0].status, 200)

    async def test_snapshot_primed_and_reloaded_off_loop(self):
        service = protocol.DeviceAuth()
        loop_thread = threading.get_ident()
        workers = []
        read_store = device_keys._read_store

        def read(path):
            workers.append(threading.get_ident())
            return read_store(path)

        with patch.object(device_keys, "_read_store", read):
            task = await service.start(self.config, interval=0.01)
            try:
                self.assertIn(DEVICE, service.snapshot(self.config).records)
                self.write_keys(devices=(), refresh=False)
                with patch.object(device_keys.os, "lstat", side_effect=AssertionError):
                    result = service.check(self.config, "ws", {**self.headers, "Device-Auth": proof("ws", TS)},
                                           DEVICE, self.peer)
                    self.assertEqual(result.status, 200)

                async def wait_for_reload():
                    while service.snapshot(self.config).records:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_reload(), 2)
                self.assertEqual(len(workers), 2)
                self.assertNotIn(loop_thread, workers)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def write_allowlist(self, path, text):
        # Never rely on the filesystem's time resolution to invalidate the cache.
        path.write_text(text)
        self.stamp = getattr(self, "stamp", 1_700_000_000) + 10
        os.utime(path, (self.stamp, self.stamp))

    def boot_scopes(self):
        from core.device_scope import ScopeRegistry

        path = Path(self.auth_config["known_devices_file"])
        self.write_allowlist(path, DEVICE + "\n")
        scopes = ScopeRegistry(self.config, self.root / "data", self.root / "tmp")
        self.addCleanup(scopes.close)
        self.ota_handler.scopes = self.departures_handler.scopes = scopes
        return path, scopes

    async def test_allowlist_recovers_before_retry_and_revocation_applies_immediately(self):
        path, scopes = self.boot_scopes()
        for registry in (None, scopes):
            self.ota_handler.scopes = registry
            path.unlink()
            with patch.object(self.ota.known_devices, "_data", side_effect=AssertionError("challenge I/O")) as read:
                challenge = await self.ota_challenge()
                read.assert_not_called()
            self.write_allowlist(path, DEVICE + "\n")
            with patch.object(self.ota_handler, "_observe"):
                response, body = await self.retry(challenge)
            self.assertEqual(response.status, 200)
            self.assertIn("websocket", body)
            challenge = await self.ota_challenge()
            self.write_allowlist(path, "")
            response, body = await self.retry(challenge)
            self.assertEqual(response.status, 401)
            self.assertEqual(set(body), {"success", "error", "device_auth"})
            self.assertFalse(self.service._limiter._failures)

    def assert_uncharged_challenge(self, result, previous):
        response, body = result
        self.assertEqual(response.status, 401)
        self.assertNotIn("Retry-After", response.headers)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(set(body), {"success", "error", "device_auth"})
        self.assertEqual(body["error"], "device_auth_required")
        fresh = body["device_auth"]["challenge"]
        self.assertNotEqual(fresh, previous)
        self.assertFalse(self.service._limiter._failures)
        return fresh

    async def test_verified_eligibility_timeout_retains_slot_then_recovers(self):
        handler = self.ota_handler
        handler.logger = Mock()
        release = threading.Event()
        lookup = handler._read_verified_eligibility
        loop = asyncio.get_running_loop()
        challenge = await self.ota_challenge()
        other = await self.ota_challenge(headers={**self.headers, "Device-Id": OTHER_DEVICE})

        def blocked(device):
            release.wait(5)
            return lookup(device)

        with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 0.05), \
                patch.object(self.ota, "MAX_VERIFIED_PENDING", 1), \
                patch.object(handler, "_read_verified_eligibility", side_effect=blocked) as read:
            try:
                start = loop.time()
                result = await asyncio.wait_for(self.retry(challenge), 1)
                self.assertGreaterEqual(loop.time() - start, 0.04)
                self.assertLess(loop.time() - start, 0.5)
                fresh = self.assert_uncharged_challenge(result, challenge)
                handler.logger.bind.return_value.warning.assert_called_with("Verified OTA eligibility timed out")
                job = handler._eligibility_jobs[DEVICE].task
                self.assertFalse(job.done())
                # The worker survives its waiter. A different proof-holder cannot
                # use that slot, even though a second pool thread is available.
                refused = await self.retry(other, device_id=OTHER_DEVICE, key=OTHER_KEY)
                self.assert_uncharged_challenge(refused, other)
                read.assert_called_once()
            finally:
                release.set()
                await asyncio.gather(*(j.task for j in handler._eligibility_jobs.values()))
        self.assertFalse(handler._eligibility_jobs)
        response, body = await self.retry(fresh)
        self.assertEqual(response.status, 200)
        self.assertIn("websocket", body)
        self.assertFalse(self.service._limiter._failures)

    async def test_late_waiter_shares_first_eligibility_deadline(self):
        handler = self.ota_handler
        first, second = await self.ota_challenge(), await self.ota_challenge()
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def blocked(device):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return True, None, True

        with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 0.3), \
                patch.object(handler, "_read_verified_eligibility", side_effect=blocked) as read:
            a = asyncio.create_task(self.retry(first))
            try:
                await asyncio.wait_for(started.wait(), 1)
                job = handler._eligibility_jobs[DEVICE]
                join = asyncio.Event()
                loop.call_at(job.deadline - 0.1, join.set)
                await join.wait()
                b = asyncio.create_task(self.retry(second))
                self.assert_uncharged_challenge(await a, first)
                self.assert_uncharged_challenge(await asyncio.wait_for(b, 0.1), second)
                self.assertFalse(job.task.done())
                read.assert_called_once()
            finally:
                release.set()
                await asyncio.gather(*(j.task for j in handler._eligibility_jobs.values()))

    async def test_overdue_eligibility_completion_cannot_win_timer_race(self):
        challenge = await self.ota_challenge()
        wait = asyncio.wait

        async def late_delivery(jobs, *, timeout):
            result = await wait(jobs, timeout=timeout)
            if timeout > 0.1:
                return result  # The body read has the whole boot budget.
            # Simulate the loop delivering success before an overdue timer.
            resume = asyncio.Event()
            asyncio.get_running_loop().call_later(timeout, resume.set)
            await resume.wait()
            return result

        with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 0.1), \
                patch.object(asyncio, "wait", late_delivery):
            self.assert_uncharged_challenge(await self.retry(challenge), challenge)

    async def test_replaced_allowlist_snapshot_is_read_again(self):
        path, scopes = self.boot_scopes()
        households = self.ota.known_devices
        load = households._data
        write = partial(self.write_allowlist, path)

        def fail_then_recover():
            path.unlink()
            failed = load(self.config)
            write(DEVICE + "\n")
            load(self.config)  # Another reader recovers before classification.
            return failed

        def revoke_then_fail():
            write("")
            revoked = load(self.config)
            path.unlink()
            load(self.config)  # Another reader fails before classification.
            write("")
            return revoked

        def allow_then_revoke():
            write(DEVICE + "\n")
            allowed = load(self.config)
            write("")
            load(self.config)
            return allowed

        for registry in (None, scopes):
            self.ota_handler.scopes = registry
            for race, admitted in ((fail_then_recover, True), (revoke_then_fail, False), (allow_then_revoke, False)):
                with self.subTest(race=race.__name__, scoped=registry is not None):
                    write(DEVICE + "\n")
                    challenge = await self.ota_challenge()
                    pending = [race]
                    with patch.object(households, "_data", side_effect=lambda config: (
                            pending.pop()() if pending else load(config))), \
                            patch.object(self.ota_handler, "_observe"):
                        result = await self.retry(challenge)
                    if admitted:
                        self.assertEqual(result[0].status, 200)
                        self.assertIn("websocket", result[1])
                    else:
                        self.assert_uncharged_challenge(result, challenge)
        self.assertFalse(self.service._limiter._failures)

    async def test_revocation_after_snapshot_denies_scoped_boot(self):
        path, scopes = self.boot_scopes()
        resolve = scopes.resolve_ota_snapshot

        def revoked_after(device, data):
            result = resolve(device, data)
            self.write_allowlist(path, "")
            return result

        challenge = await self.ota_challenge()
        with patch.object(scopes, "resolve_ota_snapshot", side_effect=revoked_after) as lookup:
            self.assert_uncharged_challenge(await self.retry(challenge), challenge)
        self.assertEqual(lookup.call_count, 2)  # The second read decides.

    async def test_cancellation_racing_with_completion_is_not_swallowed(self):
        loop = asyncio.get_running_loop()
        job = loop.create_future()
        waiter = asyncio.create_task(self.ota._wait_until(job, loop.time() + 5))
        await asyncio.sleep(0)
        job.set_result("done")
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter

    async def test_blocked_store_never_starves_eligibility_or_starts_late(self):
        handler = self.ota_handler
        handler.ota = Mock()
        handler.signed_ota_enabled = True
        handler.ota.next_observation.side_effect = range(1, 10)
        release = threading.Event()
        handler.ota.legacy_post.side_effect = lambda *args, **kwargs: release.wait(5) and None
        with patch.object(self.ota, "VERIFIED_BOOT_BUDGET", 0.6):  # Above a pause of the whole test process: 0.22 s on the Pi.
            try:
                for _ in range(4):
                    response, body = await asyncio.wait_for(self.retry(await self.ota_challenge()), 3)
                    self.assertEqual(response.status, 200)
                    self.assertIn("websocket", body)
                self.assertEqual(handler.ota.legacy_post.call_count, 2)
            finally:
                release.set()
            while handler._verified._pending:
                await asyncio.sleep(0.01)
        # The queued reports expired with their responses and must not run now.
        self.assertEqual(handler.ota.legacy_post.call_count, 2)

    async def test_verified_eligibility_retries_scope_exception_and_failed_file_load(self):
        path, scopes = self.boot_scopes()
        resolve = scopes.resolve_ota_snapshot
        load = self.ota.known_devices._load_txt
        # Force a cache miss. The first file error is swallowed by households._data.
        self.write_allowlist(path, DEVICE + "\n# updated\n")
        with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 1.0), \
                patch.object(scopes, "resolve_ota_snapshot", wraps=resolve,
                             side_effect=[OSError(), DEFAULT]) as lookup, \
                patch.object(self.ota.known_devices, "_load_txt", wraps=load, side_effect=[OSError(), DEFAULT]) as read, \
                patch.object(self.ota_handler, "_observe"):
            response, body = await self.retry(await self.ota_challenge())
        self.assertEqual(response.status, 200)
        self.assertIn("websocket", body)
        self.assertEqual(lookup.call_count, 2)  # The failed file load never reaches it.
        self.assertEqual(read.call_count, 2)
        self.assertFalse(self.service._limiter._failures)

    async def test_persistent_eligibility_failure_warns_without_request_details(self):
        handler = self.ota_handler
        handler.logger = Mock()
        warnings = []
        handler.logger.bind.return_value.warning.side_effect = lambda msg: warnings.append((private_logs.get(), msg))
        challenge = await self.ota_challenge()
        token = private_logs.set(True)
        try:
            with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 0.18), \
                    patch.object(handler, "_read_verified_eligibility", side_effect=OSError("private details")) as lookup:
                self.assert_uncharged_challenge(await self.retry(challenge), challenge)
            self.assertTrue(private_logs.get())
        finally:
            private_logs.reset(token)
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(warnings, [(False, "Verified OTA eligibility read failed after retries")])

    async def test_verified_eligibility_coalesces_normalized_device_at_capacity(self):
        handler = self.ota_handler
        first, second = await self.ota_challenge(), await self.ota_challenge()
        release = threading.Event()
        blocked = [handler._eligibility_workers.submit(release.wait, 5) for _ in range(2)]
        lookup = handler._read_verified_eligibility
        with patch.object(self.ota, "MAX_VERIFIED_PENDING", 1), \
                patch.object(handler, "_read_verified_eligibility", side_effect=lookup) as read:
            a = asyncio.create_task(self.retry(first))
            b = asyncio.create_task(self.retry(second, device_id=self.headers["Device-Id"]))
            try:
                while handler._eligibility_workers._pending < 3:
                    await asyncio.sleep(0)
                for _ in range(10):  # Both boots now wait for the same queued read.
                    await asyncio.sleep(0)
                self.assertFalse(a.done() or b.done())
            finally:
                release.set()
            results = await asyncio.gather(a, b, *blocked)
            read.assert_called_once()
        self.assertEqual([res.status for res, _ in results[:2]], [200, 200])
        self.assertFalse(handler._eligibility_jobs)
        self.assertFalse(self.service._limiter._failures)

    async def test_joined_boot_never_inherits_an_answer_older_than_itself(self):
        path, scopes = self.boot_scopes()
        handler = self.ota_handler
        loop = asyncio.get_running_loop()
        lookup = handler._read_verified_eligibility
        for before, after, status in ((DEVICE + "\n", "", 401), ("", DEVICE + "\n", 200)):
            with self.subTest(status=status):
                self.write_allowlist(path, before)
                first, second = await self.ota_challenge(), await self.ota_challenge()
                decided, release = asyncio.Event(), threading.Event()

                def paused(device):
                    result = lookup(device)
                    loop.call_soon_threadsafe(decided.set)
                    release.wait(5)
                    return result

                with patch.object(handler, "_read_verified_eligibility", side_effect=paused) as read, \
                        patch.object(handler, "_observe"):
                    older = asyncio.create_task(self.retry(first))
                    await asyncio.wait_for(decided.wait(), 1)
                    older.cancel()  # The robot dropped its first request. The shared read goes on.
                    with self.assertRaises(asyncio.CancelledError):
                        await older
                    self.write_allowlist(path, after)
                    newer = asyncio.create_task(self.retry(second))
                    try:
                        for _ in range(10):
                            await asyncio.sleep(0)
                        read.assert_called_once()
                    finally:
                        release.set()
                    response, _ = await asyncio.wait_for(newer, 2)
                self.assertEqual(response.status, status)
                self.assertEqual(read.call_count, 2)
        self.assertFalse(self.service._limiter._failures)

    async def test_joined_boot_asks_again_only_within_its_own_budget(self):
        handler = self.ota_handler
        loop = asyncio.get_running_loop()
        first, second = await self.ota_challenge(), await self.ota_challenge()
        started = asyncio.Event()

        def slow(device):
            loop.call_soon_threadsafe(started.set)
            time.sleep(0.25)
            return True, None, True

        with patch.object(self.ota, "VERIFIED_ELIGIBILITY_BUDGET", 0.4), \
                patch.object(handler, "_read_verified_eligibility", side_effect=slow) as read:
            older = asyncio.create_task(self.retry(first))
            await asyncio.wait_for(started.wait(), 1)
            start = loop.time()
            self.assert_uncharged_challenge(await self.retry(second), second)
            self.assertLess(loop.time() - start, 0.6)
            self.assertEqual((await older)[0].status, 200)
            await asyncio.gather(*(job.task for job in handler._eligibility_jobs.values()))
        self.assertEqual(read.call_count, 2)

    async def test_v1_order_follows_proofs_even_when_an_older_body_arrives_last(self):
        handler = self.ota_handler
        handler.ota = Mock()
        handler.ota.legacy_post.return_value = None
        handler.ota.next_observation.side_effect = itertools.count(1)
        handler.signed_ota_enabled = True
        reading, arrive = asyncio.Event(), asyncio.Event()

        async def slow_body():
            reading.set()
            await arrive.wait()
            return json.dumps({"application": {"version": "old"}})

        nonce = await self.ota_challenge()
        headers = CIMultiDict({**self.headers, "Device-Auth-Version": "1", "Device-Auth": proof("ota", TS, nonce)})
        older = asyncio.create_task(handler.handle_post(
            SimpleNamespace(headers=headers, method="POST", remote=self.peer, text=slow_body)))
        await asyncio.wait_for(reading.wait(), 1)
        response, _ = await self.retry(await self.ota_challenge())
        self.assertEqual(response.status, 200)
        arrive.set()
        self.assertEqual((await asyncio.wait_for(older, 1)).status, 200)
        self.assertEqual([call.kwargs["observation"] for call in handler.ota.legacy_post.call_args_list], [2, 1])

    async def test_expired_eligibility_reads_never_run_ahead_of_a_fresh_boot(self):
        for budget in ("VERIFIED_ELIGIBILITY_BUDGET", "VERIFIED_BOOT_BUDGET"):
            with self.subTest(budget=budget):
                await self.check_expired_eligibility_read(budget)

    async def check_expired_eligibility_read(self, budget):
        handler = self.ota_handler
        release = threading.Event()
        blocked = [handler._eligibility_workers.submit(release.wait, 5) for _ in range(2)]
        reads = []
        read = handler._read_verified_eligibility

        def record(device):
            reads.append(device)
            return read(device)

        with patch.object(handler, "_read_verified_eligibility", side_effect=record):
            try:
                challenge = await self.ota_challenge()
                with patch.object(self.ota, budget, 0.1):
                    self.assert_uncharged_challenge(await self.retry(challenge), challenge)
            finally:
                release.set()
            await asyncio.gather(*blocked, *(job.task for job in handler._eligibility_jobs.values()))
            self.assertEqual(reads, [])
            response, _ = await self.retry(await self.ota_challenge())
        self.assertEqual(response.status, 200)
        self.assertEqual(reads, [DEVICE])

    async def test_worker_cutoff_is_never_later_than_the_loop_deadline(self):
        loop = asyncio.get_running_loop()
        until = loop.time() + 1

        def paused():
            now = time.monotonic()
            time.sleep(0.02)  # The thread is descheduled between the two clock reads.
            return now

        with patch.object(self.ota, "monotonic", side_effect=paused):
            cutoff = self.ota._monotonic_cutoff(until)
        now = time.monotonic()
        self.assertLessEqual(cutoff - now, until - loop.time())

    async def test_v1_order_is_allocated_inline_and_full_pool_only_omits_the_offer(self):
        handler = self.ota_handler
        handler.logger = Mock()
        handler.ota = Mock()
        handler.ota.legacy_post.return_value = None
        handler.signed_ota_enabled = True
        handler.ota.next_observation.side_effect = [11, 12, 13]
        with patch.object(self.ota, "MAX_VERIFIED_PENDING", 1):
            for order in (11, 12):
                response, body = await asyncio.wait_for(self.retry(await self.ota_challenge()), 1)
                self.assertEqual(response.status, 200)
                self.assertIn("websocket", body)
                self.assertEqual(handler.ota.legacy_post.call_args.kwargs["observation"], order)
            release = threading.Event()
            busy = handler._verified.submit(release.wait, 5)
            try:
                response, body = await asyncio.wait_for(self.retry(await self.ota_challenge()), 1)
                self.assertEqual(response.status, 200)
                self.assertIn("websocket", body)
            finally:
                release.set()
                await busy
        self.assertEqual(handler.ota.next_observation.call_count, 3)
        self.assertEqual(handler.ota.legacy_post.call_count, 2)
        handler.logger.bind.return_value.warning.assert_called_once_with(
            "OTA legacy offer skipped (verified pool full)")

    async def test_verified_body_timeout_gives_fresh_challenge_before_eligibility(self):
        challenge = await self.ota_challenge()
        headers = CIMultiDict({**self.headers, "Device-Auth-Version": "1",
                               "Device-Auth": proof("ota", TS, challenge)})
        req = SimpleNamespace(headers=headers, method="POST", remote=self.peer, text=asyncio.Event().wait)
        with patch.object(self.ota, "VERIFIED_BOOT_BUDGET", 0.05), \
                patch.object(self.ota_handler, "_read_verified_eligibility") as lookup:
            response = await asyncio.wait_for(self.ota_handler.handle_post(req), 1)
            self.assert_uncharged_challenge((response, json.loads(response.text)), challenge)
            lookup.assert_not_called()

    async def test_verified_oversize_body_stops_before_eligibility(self):
        nonce = await self.ota_challenge()
        headers = {**self.headers, "Device-Auth-Version": "1", "Device-Auth": proof("ota", TS, nonce)}
        stream = Mock(readany=AsyncMock(side_effect=[b"x" * 64, b""]))
        req = make_mocked_request("POST", "/xiaozhi/ota/", headers=headers, payload=stream, client_max_size=32)
        with patch.object(self.ota_handler, "_read_verified_eligibility") as lookup:
            with self.assertRaises(web.HTTPRequestEntityTooLarge):
                await self.ota_handler.handle_post(req)
            lookup.assert_not_called()

    async def test_revocation_while_reading_verified_body_denies_boot(self):
        path, scopes = self.boot_scopes()
        nonce = await self.ota_challenge()
        headers = CIMultiDict({**self.headers, "Device-Auth-Version": "1", "Device-Auth": proof("ota", TS, nonce)})
        threads = []
        resolve = scopes.resolve_ota_snapshot

        def lookup(device, data):
            threads.append(threading.get_ident())
            return resolve(device, data)

        async def read_body():
            self.assertFalse(threads)
            self.assertIn((DEVICE, nonce), self.service._challenges._keys)
            self.write_allowlist(path, "")
            return "{}"

        req = SimpleNamespace(headers=headers, method="POST", remote=self.peer, text=read_body)
        with patch.object(scopes, "resolve_ota_snapshot", lookup), patch.object(self.ota_handler, "_observe") as observe:
            response = await self.ota_handler.handle_post(req)
        self.assertEqual(response.status, 401)
        self.assertEqual(set(json.loads(response.text)), {"success", "error", "device_auth"})
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.get_ident(), threads)
        observe.assert_not_called()

    async def test_departures_resolves_only_after_authentication_and_off_loop(self):
        path, scopes = self.boot_scopes()
        threads = []
        resolve = scopes.resolve_ota

        def lookup(device):
            threads.append(threading.get_ident())
            return resolve(device)

        with patch.object(scopes, "resolve_ota", lookup):
            self.assertEqual((await self.http_get("invalid")).status, 401)
            self.assertEqual((await self.http_get()).status, 401)
            self.assertFalse(threads)
            path.unlink()
            self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 401)
            self.lookup.assert_not_awaited()
            self.write_allowlist(path, DEVICE + "\n")
            self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS, "fresh"))).status, 200)
            self.assertEqual(self.lookup.await_args.kwargs["scope"].device_id, DEVICE)
        self.assertEqual(len(threads), 2)
        self.assertNotIn(threading.get_ident(), threads)

    async def test_vision_rechecks_verified_subject_and_strict_revocation(self):
        vision = load_handler("vision_handler", {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logs),
            "core.utils.util": Mock(), "core.utils.vllm": Mock(), "core.utils.auth": Mock(),
            "plugins_func.register": Mock(),
        })
        vision.device_auth = self.service
        self.config["server"]["vision_test_client"] = True
        handler = vision.VisionHandler(self.config)
        handler.auth.verify_token.return_value = (True, DEVICE)
        test = SimpleNamespace(headers={"Client-Id": "web_test_client", "Device-Id": DEVICE})
        req = SimpleNamespace(headers={"Authorization": "Bearer fixture", "Device-Id": DEVICE})
        allowlist = Path(self.auth_config["known_devices_file"])
        for policy in ("enforce", "grace"):
            self.auth_config["device_auth"]["mode"] = policy
            self.write_keys(require=policy == "grace")
            self.assertFalse(handler._verify_auth_token(test)[0])
            self.assertEqual(handler._verify_auth_token(req), (True, DEVICE))
            handler.auth.verify_token.assert_called_with("fixture", key_fingerprint=device_keys.fingerprint(KEY, full=True))
            req.headers["Device-Id"] = OTHER_DEVICE
            self.assertFalse(handler._verify_auth_token(req)[0])
            req.headers["Device-Id"] = DEVICE
            allowlist.write_text("", encoding="utf-8")
            self.assertFalse(handler._verify_auth_token(req)[0])
            allowlist.write_text(DEVICE, encoding="utf-8")
            self.write_keys(devices=())
            self.assertFalse(handler._verify_auth_token(req)[0])
            self.assertFalse(handler._verify_auth_token(test)[0])
        self.write_keys(require=False)
        self.assertTrue(handler._verify_auth_token(test)[0])
        self.assertTrue(handler._verify_auth_token(req)[0])
        handler.auth.verify_token.assert_called_with("fixture", key_fingerprint=None)

    async def test_vision_scope_checks_run_off_loop_and_reject_revocation(self):
        vision = load_handler("vision_handler", {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logs),
            "core.utils.util": Mock(), "core.utils.vllm": Mock(), "core.utils.auth": Mock(),
            "plugins_func.register": Mock(),
        })
        workers = []

        def current():
            workers.append(threading.get_ident())
            return False

        def resolve(device):
            workers.append(threading.get_ident())
            return SimpleNamespace(policy=Mock(), current=current)

        handler = vision.VisionHandler(self.config, SimpleNamespace(resolve_robot=resolve))
        handler._verify_auth_token = Mock(return_value=(True, DEVICE))
        question = SimpleNamespace(text=AsyncMock(return_value="question"))
        image = SimpleNamespace(read=AsyncMock(return_value=b"image"))
        reader = SimpleNamespace(next=AsyncMock(side_effect=[question, image]))
        request = SimpleNamespace(headers={"Device-Id": DEVICE}, multipart=AsyncMock(return_value=reader))
        response = await handler.handle_post(request)
        self.assertEqual(response.status, 403)
        self.assertEqual(len(workers), 2)
        self.assertNotIn(threading.get_ident(), workers)
        vision.create_instance.assert_not_called()

    async def test_mcp_uses_key_at_ws_authentication_for_vision_token(self):
        auth = Mock()
        mcp = load_handler("mcp_handler", {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logs),
            "core.utils.util": SimpleNamespace(get_vision_url=lambda _: "https://example.invalid/vision"),
            "core.utils.auth": SimpleNamespace(AuthToken=Mock(return_value=auth)),
            "core.providers.tools.device_mcp.mcp_client": Mock(),
        }, module_name="core.providers.tools.device_mcp.mcp_handler")
        mcp.send_mcp_message = AsyncMock()
        conn = SimpleNamespace(config=self.config, headers={"device-id": DEVICE})
        conn.websocket = await self.ws_auth(proof("ws", TS))
        self.assertNotIn("Device-Auth", conn.websocket.request.headers)

        self.key_path.write_text(self.key_path.read_text().replace(b64url(KEY), b64url(OTHER_KEY)))
        self.refresh()
        await mcp.send_mcp_initialize_message(conn)
        auth.generate_token.assert_called_with(DEVICE, key_fingerprint=device_keys.fingerprint(KEY, full=True))
        conn.websocket = await self.ws_auth(proof("ws", TS, "rotated", key=OTHER_KEY))
        await mcp.send_mcp_initialize_message(conn)
        auth.generate_token.assert_called_with(DEVICE, key_fingerprint=device_keys.fingerprint(OTHER_KEY, full=True))

        for policy in ("off", "grace"):
            self.auth_config["device_auth"]["mode"] = policy
            conn.websocket = await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
            await mcp.send_mcp_initialize_message(conn)
            auth.generate_token.assert_called_with(DEVICE, key_fingerprint=None)

    async def test_dummy_challenge_cannot_verify_even_after_provisioning(self):
        self.write_keys(devices=())
        with patch.object(protocol.hmac, "digest", wraps=protocol.hmac.digest) as digest:
            challenge = await self.ota_challenge()
            work = digest.call_count
            self.assertGreater(work, 0)
            response, _ = await self.retry(challenge, key=bytes(32))
            self.assertEqual(response.status, 401)
            self.assert_reason("no_key")
            dummy_work = digest.call_count
            self.write_keys()
            digest.reset_mock()
            real = await self.ota_challenge()
            self.assertEqual(digest.call_count, work)
            await self.retry(real, key=OTHER_KEY)
            self.assertEqual(digest.call_count, dummy_work)
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("bad_challenge")

    def test_proxy_peers_and_header_validation(self):
        forwarded = "198.51.100.1"
        headers = Headers({"CF-Connecting-IP": forwarded})
        peers = protocol._trusted_proxies(self.config)
        self.assertEqual(protocol._client_ip(headers, "127.0.0.2", peers), "127.0.0.2")
        self.config["demo"] = {"trusted_proxies": ["192.0.2.0/24"]}
        peers = protocol._trusted_proxies(self.config)
        self.assertEqual(protocol._client_ip(headers, (self.peer, 54321), peers), forwarded)
        self.assertEqual(protocol._client_ip(headers, "::1", peers), "::1")
        self.auth_config["device_auth"]["trusted_proxies"] = []
        self.assertEqual(protocol._client_ip(headers, self.peer, protocol._trusted_proxies(self.config)), self.peer)
        headers["CF-Connecting-IP"] = "198.51.100.2"
        self.assertEqual(protocol._client_ip(headers, self.peer, peers), self.peer)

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
        challenge = await self.ota_challenge()
        self.assertRegex(challenge, rf"^{TS}\.[A-Za-z0-9_-]{{22}}\.[A-Za-z0-9_-]{{22}}$")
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

    async def test_real_http_boot_bypasses_saturated_executors_and_forged_proofs(self):
        from core.device_scope import ScopeRegistry

        # Use the listener's actual router and middleware, without opening a socket.
        http = load_handler("http_server", {
            "config.logger": SimpleNamespace(setup_logging=Mock()),
            "core.api.ota_handler": self.ota,
            "core.api.departures_line_handler": self.departures,
            "core.api.vision_handler": SimpleNamespace(VisionHandler=Mock()),
        })
        allowlist = Path(self.auth_config["known_devices_file"])
        allowlist.write_text(OTHER_DEVICE + "\n")
        scopes = ScopeRegistry(self.config, self.root / "data", self.root / "tmp")
        self.addCleanup(scopes.close)
        allowlist.write_text(f"{OTHER_DEVICE}\n{DEVICE}\n")
        server = http.SimpleHttpServer(self.config, scopes=scopes)
        handler = server.ota_handler
        successes = []

        def capture_success(message):
            if message.startswith("device auth ok ota "):
                successes.append((private_logs.get(), message))

        self.logs.info.side_effect = capture_success
        handler.logger = Mock()
        handler.logger.bind.return_value.info.side_effect = capture_success
        handler.bin_dir = self.ota_handler.bin_dir
        with patch.object(web, "TCPSite") as site:
            site.return_value.start = AsyncMock(side_effect=asyncio.CancelledError)
            with self.assertRaises(asyncio.CancelledError):
                await server.start()
        runner = site.call_args.args[0]
        self.addAsyncCleanup(runner.cleanup)
        app = runner.app

        async def send(headers, *, board=False, private=True, revoked=False):
            body = b'{"application":{"version":"2.6.0-r35b"}}'
            stream = Mock(readany=AsyncMock(side_effect=[body, b""]))
            method, path = ("GET", "/xiaozhi/departures/line") if board else ("POST", "/xiaozhi/ota/")
            req = make_mocked_request(method, path, headers=headers, payload=stream, app=app).clone(remote=self.peer)
            result = await asyncio.wait_for(app._handle(req), 1)
            self.assertIs(req.get(PRIVATE_ROBOT), private)
            self.assertFalse(http.private_logs.get())
            if revoked:
                stream.readany.assert_awaited()  # Valid proof, then a failed eligibility check.
            elif result.status in (401, 429):
                stream.readany.assert_not_awaited()
            return result

        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        # A status GET uses the default executor. Proof-less, unkeyed grace
        # POSTs use the legacy pool. Hold both through the actual middleware.
        unknown_id = "02:00:00:00:00:01"
        headers = {**self.headers, "Device-Auth-Version": "1"}
        legacy = {**headers, "Device-Id": unknown_id}
        resolve = scopes.resolve_ota
        default_busy = asyncio.Event()

        def slow_lookup(device):
            if device == unknown_id:
                loop.call_soon_threadsafe(default_busy.set)
                release.wait(10)
            return resolve(device)

        lookup_patch = patch.object(scopes, "resolve_ota", slow_lookup)
        lookup_patch.start()
        self.addCleanup(lookup_patch.stop)  # TestCase.enterContext needs Python 3.11.
        self.auth_config["device_auth"]["mode"] = "grace"
        status = make_mocked_request("GET", "/xiaozhi/ota/", headers=legacy, app=app)
        blocked = [asyncio.create_task(app._handle(status))]
        try:
            await asyncio.wait_for(default_busy.wait(), 1)
            for _ in range(MAX_PENDING):
                stream = Mock(readany=AsyncMock(return_value=b""))
                req = make_mocked_request("POST", "/xiaozhi/ota/", headers=legacy, app=app, payload=stream)
                blocked.append(asyncio.create_task(app._handle(req)))
            await asyncio.sleep(0)
            self.assertEqual((await send(legacy)).status, 503)
            self.auth_config["device_auth"]["mode"] = "enforce"
            with patch.object(scopes, "resolve_ota", wraps=scopes.resolve_ota) as lookup:
                for invalid in ({"Device-Id": DEVICE}, {"Client-Id": CLIENT},
                                {**headers, "Device-Id": " "}, {**headers, "Client-Id": " "},
                                [*headers.items(), ("Device-Id", DEVICE)]):
                    for board in (False, True):
                        self.assertEqual((await send(invalid, board=board)).status, 401)
                lookup.assert_not_called()
                self.assertFalse(self.service._limiter._failures)

            with patch.object(loop, "run_in_executor", wraps=loop.run_in_executor) as submit:
                for _ in range(MAX_PENDING):
                    self.assertEqual((await send(headers)).status, 401)
                # This invalid departures proof also spends one of the ten shared failures.
                self.assertEqual((await send({**headers, "Device-Auth": "invalid"}, board=True)).status, 401)
                seed = await send(headers)
                nonce = json.loads(seed.text)["device_auth"]["challenge"]
                forged = proof("ota", TS, nonce, key=OTHER_KEY)
                for attempt in range(MAX_PENDING):
                    bad = await send({**headers, "Device-Auth": forged if attempt % 2 else "garbage"})
                    self.assertEqual(bad.status, 401 if attempt + 2 < protocol.FAILURE_LIMIT else 429)
                unknown = await send(legacy)
                challenge = await send(headers)
                self.assertEqual((unknown.status, challenge.status), (401, 401))
                nonce = json.loads(challenge.text)["device_auth"]["challenge"]
                submit.assert_not_called()
                signed = {**headers, "Device-Auth": proof("ota", TS, nonce)}
                observing = asyncio.Event()

                def observe(*args):
                    loop.call_soon_threadsafe(observing.set)
                    release.wait(10)

                with patch.object(handler, "_observe", observe):
                    result = await send(signed)
                    await asyncio.wait_for(observing.wait(), 1)
                    self.assertFalse(release.is_set())
                self.assertEqual(result.status, 200)
                payload = json.loads(result.text)
                self.assertEqual(payload["server_time"]["timestamp"], TS * 1000)
                self.assertEqual(payload["websocket"]["url"], self.config["server"]["websocket"])
                self.assertTrue(handler.auth.verify_token(payload["websocket"]["token"], CLIENT,
                                                          headers["Device-Id"]))
                self.assertEqual(payload["firmware"]["url"], "")
                self.assertEqual((await send(signed)).status, 429)
                self.assert_reason("replay")

                # Only a verified, eligible public owner can lift log suppression.
                self.auth_config["device_auth"]["mode"] = "grace"
                self.assertEqual(successes, [])
                owner = {**headers, "Device-Id": OTHER_DEVICE.replace(":", "-")}
                challenge = await send(owner)
                self.assertEqual(challenge.status, 401)
                nonce = json.loads(challenge.text)["device_auth"]["challenge"]
                owner["Device-Auth"] = proof("ota", TS, nonce, key=OTHER_KEY, device_id=OTHER_DEVICE)
                with patch.object(handler, "_observe"):
                    self.assertEqual((await send(owner, private=False)).status, 200)
                allowlist.write_text(DEVICE + "\n")
                del owner["Device-Auth"]
                challenge = await send(owner)
                nonce = json.loads(challenge.text)["device_auth"]["challenge"]
                owner["Device-Auth"] = proof("ota", TS, nonce, key=OTHER_KEY, device_id=OTHER_DEVICE)
                self.assertEqual((await send(owner, revoked=True)).status, 401)
                self.assertEqual(successes, [(False, f"device auth ok ota {OTHER_DEVICE}")])
                pools = [call.args[0] for call in submit.call_args_list]
                self.assertEqual(set(pools), {handler._eligibility_workers._pool, handler._status_workers._pool})
                self.assertEqual(pools.count(handler._status_workers._pool), 2)
                self.assertFalse(any(job.done() for job in blocked))
        finally:
            release.set()
            await asyncio.gather(*blocked)
            handler._legacy.close()
            handler._verified.close()
            handler._eligibility_workers.close()
            handler._status_workers.close()

    async def drain_observations(self):
        # Completion of the running write can start one coalesced update.
        for _ in range(2):
            jobs = self.ota_handler._observation_futures
            if jobs:
                _, pending = await asyncio.wait(jobs, timeout=2)
                self.assertFalse(pending)
        self.assertFalse(self.ota_handler._observation_futures)

    async def test_observation_failure_logs_only_device_hash_and_exception_type(self):
        handler = self.ota_handler
        handler.logger = Mock()
        self.ota.turn_record.services = Mock()
        self.ota.turn_record.services.devices.ota.side_effect = ValueError("private message")
        response, _ = await self.retry(await self.ota_challenge())
        self.assertEqual(response.status, 200)
        await self.drain_observations()
        error = handler.logger.bind.return_value.error
        error.assert_called_once()
        self.assertRegex(error.call_args.args[0], r"^OTA observation failed for device #[0-9a-f]{10}: ValueError$")
        self.assertNotIn("private message", str(error.call_args))

    async def test_blocked_store_expires_with_the_boot_and_never_writes(self):
        from core.ota.store import OtaStore

        handler = self.ota_handler
        store = OtaStore({**self.config, "ota": {}, "log": {"data_dir": str(self.root)}})
        self.addCleanup(store.workers.close)
        handler.ota = store
        handler.signed_ota_enabled = True
        handler.logger = Mock()
        loop = asyncio.get_running_loop()
        nonce = await self.ota_challenge()
        with patch.object(self.ota, "VERIFIED_BOOT_BUDGET", 0.4), store._lock:
            start = loop.time()
            response, payload = await asyncio.wait_for(self.retry(nonce, **{"Device-Version": "1"}), 1)
            self.assertLess(loop.time() - start, 0.55)
            self.assertEqual(response.status, 200)
            self.assertIn("server_time", payload)
            self.assertIn("websocket", payload)
            self.assertEqual(payload["firmware"], {"version": "1", "url": ""})
            handler.logger.bind.return_value.warning.assert_called_once_with(
                "Verified OTA firmware lookup timed out, offer omitted")
            # The worker gives up by itself, even though the lock is still held.
            self.assertEqual(handler._verified._pending, 0)
        self.assertIsNone(store.view()["devices"][DEVICE].get("running"))
        response, _ = await self.retry(await self.ota_challenge(), **{"Device-Version": "1"})
        self.assertEqual(response.status, 200)
        self.assertEqual(store.view()["devices"][DEVICE]["running"], "1")

    async def test_timed_out_firmware_scan_cannot_populate_next_boot(self):
        handler = self.ota_handler
        handler.logger = Mock()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def scan():
            release.wait(10)
            loop.call_soon_threadsafe(finished.set)
            return {"default": [("2", "default_2.bin")]}

        # The scan must have started before the budget ends. A garbage collection
        # stops the whole test process for up to 0.63 s on the Pi.
        with patch.object(self.ota, "VERIFIED_BOOT_BUDGET", 1.0), \
                patch.object(handler, "_scan_firmware", side_effect=scan):
            try:
                response, body = await asyncio.wait_for(
                    self.retry(await self.ota_challenge(), **{"Device-Version": "1"}), 5)
                self.assertEqual(response.status, 200)
                self.assertIn("websocket", body)
                self.assertEqual(body["firmware"], {"version": "1", "url": ""})
                handler.logger.bind.return_value.warning.assert_called_once_with(
                    "Verified OTA firmware lookup timed out, offer omitted")
            finally:
                release.set()
                await asyncio.wait_for(finished.wait(), 5)
        with patch.object(handler, "_signed_download_url", return_value="unexpected"):
            _, body = await self.retry(await self.ota_challenge(), **{"Device-Version": "1"})
        self.assertEqual(body["firmware"], {"version": "1", "url": ""})

    def test_error_detail_keeps_only_fixed_text(self):
        for error, expected in (
                (sqlite3.OperationalError("database is\nlocked"), "OperationalError: database is locked"),
                (OSError(28, "No space left on device", "/data/ota/secret"), "OSError: No space left on device"),
                (OSError(f"custom text {DEVICE}"), "OSError"),
                (ValueError(f"{DEVICE} at https://host/x?token=abc"), "ValueError"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.ota._error_detail(error), expected)

    async def test_order_failure_still_records_boot_and_logs_visibly(self):
        handler = self.ota_handler
        handler.logger = Mock()
        handler.ota = Mock()
        handler.ota.legacy_post.return_value = None
        handler.signed_ota_enabled = True
        handler.ota.next_observation.side_effect = RuntimeError("private message")
        response, body = await asyncio.wait_for(self.retry(await self.ota_challenge()), 1)
        self.assertEqual(response.status, 200)
        self.assertIn("websocket", body)
        handler.ota.legacy_post.assert_called_once()
        self.assertIsNone(handler.ota.legacy_post.call_args.kwargs["observation"])
        warnings = [c.args[0] for c in handler.logger.bind.return_value.warning.call_args_list]
        self.assertIn("OTA observation order unavailable: RuntimeError", warnings)
        self.assertFalse(any(DEVICE in w or "private" in w for w in warnings))

    async def test_bootstrap_failure_is_logged_without_device_id(self):
        handler = self.ota_handler
        handler.logger = Mock()
        handler.ota = Mock()
        handler.signed_ota_enabled = True
        handler.ota.next_observation.return_value = 7
        handler.ota.legacy_post.side_effect = RuntimeError(f"disk error for {DEVICE.upper()}\nmore")
        response, body = await asyncio.wait_for(self.retry(await self.ota_challenge()), 1)
        self.assertEqual(response.status, 200)
        self.assertIn("websocket", body)
        warnings = [c.args[0] for c in handler.logger.bind.return_value.warning.call_args_list]
        self.assertEqual(warnings, ["OTA bootstrap lookup failed: RuntimeError"])

    async def test_blocked_observations_keep_futures_and_coalesce_without_delaying_boot(self):
        handler = self.ota_handler
        self.ota.turn_record.services = Mock()
        loop = asyncio.get_running_loop()
        started = {device: asyncio.Event() for device in (DEVICE, OTHER_DEVICE)}
        release = threading.Event()
        writes = []

        def record(device, version, model, remote):
            device = self.ota.known_devices.normalize(device)
            if version == "1":
                loop.call_soon_threadsafe(started[device].set)
                release.wait(5)
            writes.append((device, version))

        self.ota.turn_record.services.devices.ota.side_effect = record

        async def boot(device, key, version):
            challenge = await self.ota_challenge(headers={"Device-Id": device, "Client-Id": CLIENT})
            retry = self.retry(challenge, device_id=device, key=key, **{"Device-Version": version})
            response, body = await asyncio.wait_for(retry, 1)
            self.assertEqual(response.status, 200)
            self.assertIn("websocket", body)

        try:
            for device, key in ((DEVICE, KEY), (OTHER_DEVICE, OTHER_KEY)):
                await boot(device, key, "1")
                await asyncio.wait_for(started[device].wait(), 1)
            self.assertEqual(len(handler._observation_futures), 2)
            self.assertTrue(all(not job.done() for job in handler._observation_futures))
            await boot(DEVICE, KEY, "2")
            await boot(self.headers["Device-Id"], KEY, "3")
            self.assertEqual(len(handler._observation_futures), 2)
            self.assertFalse(writes)
        finally:
            release.set()
            await self.drain_observations()
        self.assertEqual([version for device, version in writes if device == DEVICE], ["1", "3"])
        self.assertFalse(handler._observation_futures)

    async def test_slow_older_body_cannot_overwrite_completed_newer_status(self):
        self.ota.turn_record.services = Mock()
        record = self.ota.turn_record.services.devices.ota
        nonce = await self.ota_challenge()
        headers = CIMultiDict({**self.headers, "Device-Auth-Version": "1", "Device-Auth": proof("ota", TS, nonce)})

        async def slow_body():
            response, _ = await self.retry(await self.ota_challenge(), **{"Device-Version": "2"})
            self.assertEqual(response.status, 200)
            await self.drain_observations()
            return '{"application":{"version":"1"}}'

        request = SimpleNamespace(headers=headers, method="POST", remote=self.peer, text=slow_body)
        response = await self.ota_handler.handle_post(request)
        self.assertEqual(response.status, 200)
        await self.drain_observations()
        record.assert_called_once_with(DEVICE, "2", "default", self.peer)

    async def test_legacy_saturation_does_not_consume_verified_admission(self):
        handler = self.ota_handler
        release = threading.Event()
        blocked = [handler._legacy.submit(release.wait, 5) for _ in range(MAX_PENDING)]
        try:
            self.auth_config["device_auth"]["mode"] = "off"
            response, _ = await self.ota_post()
            self.assertEqual(response.status, 503)
            self.assertEqual(response.headers["Retry-After"], "1")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.auth_config["device_auth"]["mode"] = "grace"
            challenge = await self.ota_challenge()
            response, _ = await self.retry(challenge, **{"Device-Version": "1.2"})
            self.assertEqual(response.status, 200)
        finally:
            release.set()
            await asyncio.gather(*blocked)

    async def test_verified_boot_waits_past_full_pool_without_rechecking_or_rejecting(self):
        workers = self.ota_handler._verified
        release = threading.Event()
        blocked = [workers.submit(release.wait, 5) for _ in range(MAX_PENDING)]
        try:
            challenge = await self.ota_challenge()
            with patch.object(self.service, "check", wraps=self.service.check) as check:
                task = asyncio.create_task(self.retry(challenge, **{"Device-Version": "1.0"}))
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                check.assert_called_once()
                release.set()
                response, payload = await asyncio.wait_for(task, 2)
                self.assertEqual(response.status, 200)
                self.assertIn("websocket", payload)
                check.assert_called_once()
        finally:
            release.set()
            await asyncio.gather(*blocked)

    async def test_scoped_preauth_avoids_default_executor_even_when_off(self):
        self.ota_handler.scopes = Mock()
        scope = Mock()
        scope.current.return_value = False
        self.ota_handler.scopes.resolve_ota.return_value = scope, True
        loop = asyncio.get_running_loop()
        for policy, status, jobs in (("enforce", 401, 0), ("off", 403, 2)):
            self.auth_config["device_auth"]["mode"] = policy
            scope.current.reset_mock()
            with patch.object(loop, "run_in_executor", wraps=loop.run_in_executor) as submit:
                response, _ = await self.ota_post()
                self.assertEqual(response.status, status)
                self.assertEqual(scope.current.call_count, int(policy == "off"))
                self.assertEqual(submit.call_count, jobs)
                self.assertTrue(all(call.args[0] is not None for call in submit.call_args_list))

    async def test_legacy_offer_uses_strict_integer_segments_and_length(self):
        folder = Path(self.ota_handler.bin_dir)
        folder.mkdir()
        for version in ("2147483648", "3..0", "2.6.0"):
            (folder / f"default_{version}.bin").touch()
        with patch.object(self.ota_handler, "_signed_download_url", return_value="signed") as sign:
            for version in ("", "2.６", "2.", "2..1", "2.+1", "2.5 ", "2.6.0", "2.6.0.0", "2.10"):
                with self.subTest(version=version):
                    _, payload = await self.retry(await self.ota_challenge(), **{"Device-Version": version})
                    self.assertEqual(payload["firmware"], {"version": version.strip() or "0.0.0", "url": ""})
            sign.assert_not_called()
            _, payload = await self.retry(await self.ota_challenge(), **{"Device-Version": "02.6"})
            self.assertEqual(payload["firmware"], {"version": "2.6.0", "url": "signed"})
            sign.assert_called_once()

    async def test_signed_int32_segments_and_candidate_order(self):
        parse = self.ota._legacy_version
        self.assertEqual(parse("-2147483648.-0.0002147483647"), (-2147483648, 0, 2147483647))
        self.assertEqual(parse("-" + "0" * 5000 + "1"), (-1,))
        for invalid in ("", "1.", ".2", "1..2", "+2", "1.+2", "--1", "-", " -2", "-2 ",
                        "2147483648", "-2147483649", "2.6.0-r35b", "1.３"):
            self.assertIsNone(parse(invalid), invalid)
        folder = Path(self.ota_handler.bin_dir)
        folder.mkdir()
        for version in ("-3", "-1.-20", "-1.-2", "-1.-2.-5", "+2", "0..1", "0.2147483648"):
            (folder / f"default_{version}.bin").touch()
        with patch.object(self.ota_handler, "_signed_download_url", return_value="signed"):
            _, payload = await self.retry(await self.ota_challenge(), **{"Device-Version": "-1.-2"})
        self.assertEqual(payload["firmware"], {"version": "-1.-2.-5", "url": "signed"})

    async def test_ota_firmware_url_requires_proof_and_authorizes_a_headerless_get(self):
        folder = Path(self.ota_handler.bin_dir)
        folder.mkdir()
        filename = "default_2.0.bin"
        (folder / filename).write_bytes(b"test firmware")
        (folder / "other_2.0.bin").write_bytes(b"other firmware")
        path = f"/xiaozhi/ota/download/{filename}"
        app = web.Application()
        app.router.add_get("/xiaozhi/ota/download/{filename}", self.ota_handler.handle_download)
        app.freeze()

        async def download(target):
            return await app._handle(make_mocked_request("GET", target, app=app))

        self.ota.get_vision_url.return_value = "https://example.invalid/mcp/vision/explain"
        self.auth_config["device_auth"]["mode"] = "off"
        _, payload = await self.ota_post(capability=False, **{"Device-Version": "1.0"})
        self.assertEqual(payload["firmware"], {"version": "2.0", "url": f"https://example.invalid{path}"})
        self.assertIsInstance(await download(path), web.FileResponse)
        self.assertEqual((await download("/xiaozhi/ota/download/invalid")).status, 400)

        self.auth_config["device_auth"]["mode"] = "grace"
        with patch.object(self.ota_handler, "_refresh_bin_cache_if_needed") as scan:
            _, payload = await self.ota_post(capability=False, **{"Device-Version": "1.0"})
            scan.assert_not_called()
        self.assertEqual(payload["firmware"], {"version": "1.0", "url": ""})

        for policy, vision_url, origin in (
            ("grace", "https://example.invalid/mcp/vision/explain?other=value#fragment", "https://example.invalid"),
            ("enforce", "", "http://127.0.0.1:8003"),
        ):
            with self.subTest(policy=policy):
                self.now = TS
                self.auth_config["device_auth"]["mode"] = policy
                self.ota.get_vision_url.return_value = vision_url
                response, payload = await self.retry(await self.ota_challenge(), **{"Device-Version": "1.0"})
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                self.assertEqual(payload["firmware"]["version"], "2.0")
                url = urlsplit(payload["firmware"]["url"])
                self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", f"{origin}{path}")
                self.assertFalse(url.fragment)
                exp = str(TS + 900)
                derived_key = hmac.digest(b"test-auth-key", b"devauth-download", "sha256")
                sig = b64url(hmac.digest(derived_key, f"{filename}|{exp}".encode(), "sha256"))
                self.assertEqual(parse_qs(url.query), {"exp": [exp], "sig": [sig]})
                target = f"{url.path}?{url.query}"
                self.now = TS + 899
                firmware = await download(target)
                self.assertIsInstance(firmware, web.FileResponse)
                self.assertEqual(firmware.status, 200)
                self.assertEqual(firmware.headers["Cache-Control"], "private, no-store")

                missing = "/xiaozhi/ota/download/missing_2.0.bin"
                for invalid in (
                    path, missing, f"{missing}?{url.query}", target.replace("default", "other"),
                    target.replace("default", "sub%2Fdefault"), f"{target}&sig={sig}", f"{target}&exp={exp}",
                    f"{path}?{urlencode({'exp': exp, 'sig': 'A' * 43})}",
                    f"{path}?{urlencode({'exp': TS + 901, 'sig': sig})}",
                    f"{path}?{urlencode({'exp': 'invalid', 'sig': sig})}",
                ):
                    denied = await download(invalid)
                    self.assertEqual((denied.status, denied.text), (404, "404: Not Found"))
                    self.assertEqual(denied.headers["Cache-Control"], "private, no-store")
                self.now = TS + 900
                self.assertEqual((await download(target)).status, 404)

    def test_signed_download_query_is_excluded_from_access_logs(self):
        http = load_handler("http_server", {
            "config.logger": SimpleNamespace(setup_logging=Mock()),
            "core.api.ota_handler": self.ota,
            "core.api.departures_line_handler": self.departures,
            "core.api.vision_handler": SimpleNamespace(VisionHandler=Mock()),
        })
        app = web.Application()
        app[http.SIGNED_FIRMWARE] = True
        access = http.AccessLogger(Mock(), "%r")
        target = "/xiaozhi/ota/download/default_2.0.bin?exp=1&sig=test"
        with patch.object(web.AccessLogger, "log") as shared_log:
            access.log(make_mocked_request("GET", target, app=app), web.Response(status=404), 0)
            shared_log.assert_not_called()
            app[http.SIGNED_FIRMWARE] = False
            access.log(make_mocked_request("GET", target, app=app), web.Response(status=200), 0)
            shared_log.assert_called_once()

    async def test_ota_cancellation_keeps_newest_firmware_scan(self):
        self.auth_config["device_auth"]["mode"] = "grace"
        old_challenge = await self.ota_challenge()
        new_challenge = await self.ota_challenge()
        old_scanning = asyncio.Event()
        old_finished = asyncio.Event()
        release_old = threading.Event()
        loop = asyncio.get_running_loop()
        refresh = self.ota_handler._scan_firmware
        first = True

        def scan(_):
            nonlocal first
            if first:
                first = False
                loop.call_soon_threadsafe(old_scanning.set)
                release_old.wait(5)
                return ["robot_1.0.bin"]
            return ["robot_2.0.bin"]

        def refresh_and_signal():
            try:
                return refresh()
            finally:
                if release_old.is_set():
                    loop.call_soon_threadsafe(old_finished.set)

        with patch.object(self.ota.glob, "glob", scan), patch.object(
            self.ota_handler, "_scan_firmware", refresh_and_signal
        ):
            old_request = asyncio.create_task(self.retry(old_challenge, **{"Device-Version": "1.0"}))
            try:
                await asyncio.wait_for(old_scanning.wait(), 2)
                old_request.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await old_request
                self.now += 1
                response, _ = await self.retry(new_challenge, **{"Device-Version": "1.0"})
                self.assertEqual(response.status, 200)
            finally:
                release_old.set()
                await asyncio.wait_for(old_finished.wait(), 2)
            self.assertEqual(self.ota_handler._bin_cache["files_by_model"], {"robot": [("2.0", "robot_2.0.bin")]})
            self.assertEqual(self.ota_handler._bin_cache["updated_at"], self.now)

    async def test_ota_challenge_lifetime_and_cache_use_only_monotonic_time(self):
        old = await self.ota_challenge()
        self.assertEqual((await self.retry(old))[0].status, 200)
        unused = await self.ota_challenge()
        self.elapsed += protocol.CHALLENGE_TTL + 1
        self.assertEqual((await self.retry(unused))[0].status, 401)
        self.assert_reason("expired")

        # Consuming a fresh challenge purges the first, despite the earlier wall timestamp.
        self.now -= 3600
        fresh = await self.ota_challenge()
        self.assertEqual((await self.retry(fresh))[0].status, 200)
        self.assertNotIn((DEVICE, old), self.service._challenges._keys)
        self.assertEqual((await self.retry(old))[0].status, 401)
        self.assert_reason("expired")

    async def test_wall_clock_rollback_between_challenge_and_proof(self):
        challenge = await self.ota_challenge()
        self.elapsed += 1
        self.now -= 3600
        response, body = await self.retry(challenge)
        self.assertEqual(response.status, 200)
        self.assertEqual(body["server_time"]["timestamp"], self.now * 1000)
        self.assertIn("websocket", body)
        self.now += 7200
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        self.assert_reason("replay")

    async def test_restart_reissues_challenge_without_charging_even_at_failure_limit(self):
        challenge = await self.ota_challenge()
        for failures in (0, protocol.FAILURE_LIMIT):
            with self.subTest(failures=failures):
                self.ota.device_auth = self.service = protocol.DeviceAuth()
                self.refresh()
                limiter = self.service._limiter
                for attempt in range(failures):
                    response, _ = await self.retry(challenge, key=OTHER_KEY)
                    self.assertEqual(response.status, 429 if attempt + 1 == protocol.FAILURE_LIMIT else 401)
                    self.assertEqual(len(limiter._failures[("ip", self.peer)]), attempt + 1)

                with patch.object(limiter, "fail", wraps=limiter.fail) as fail:
                    response, body = await self.retry(challenge)
                    self.assertEqual(response.status, 401)
                    self.assertNotIn("Retry-After", response.headers)
                    self.assertEqual(set(body), {"success", "error", "device_auth"})
                    self.assertEqual(body["error"], "device_auth_required")
                    fresh = body["device_auth"]["challenge"]
                    self.assertNotEqual(fresh, challenge)
                    self.assertFalse(self.service._challenges._keys)
                    response, body = await self.retry(fresh)
                    self.assertEqual(response.status, 200)
                    self.assertIn("websocket", body)
                    fail.assert_not_called()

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

    async def test_full_replay_cache_rejects_without_charging_failures(self):
        self.service._nonces = protocol._ReplayCache(1)
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 200)
        limiter = self.service._limiter
        with patch.object(limiter, "fail", wraps=limiter.fail) as fail:
            for nonce in ("fresh-one", "fresh-two"):
                response = await self.http_get(proof(HTTP_SCOPE, TS, nonce))
                self.assertEqual((response.status, response.headers["Retry-After"]), (429, "1"))
            fail.assert_not_called()
            self.logs.warning.assert_called_once_with("device auth: replay_cache_full")
            self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 401)
            self.assert_reason("replay")
            fail.assert_called_once()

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
        await self.ota_challenge(headers={"Device-Id": OTHER_DEVICE, "Client-Id": CLIENT})

    async def test_enforce_rejects_legacy_and_unkeyed(self):
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge, capability=False))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 401)
        self.write_keys(devices=())
        await self.ota_challenge()
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(proof("ws", TS))
        self.assert_reason("no_key")

    async def test_grace_unkeyed_device_with_proof_stays_legacy(self):
        # Robot provisioned before the server import: grace must not lock it out.
        self.auth_config["device_auth"]["mode"] = "grace"
        self.write_keys(devices=())
        await self.ws_auth(proof("ws", TS), extra={"Authorization": f"Bearer {self.legacy}"})
        self.assertEqual((await self.ota_post())[0].status, 200)

    async def test_explicit_ota_proof_never_enters_grace_legacy_workers(self):
        challenge = await self.ota_challenge()
        self.auth_config["device_auth"]["mode"] = "grace"
        self.write_keys(devices=())
        with patch.object(self.ota_handler._legacy, "run") as legacy:
            self.assertEqual((await self.retry(challenge))[0].status, 401)
            self.assertEqual((await self.ota_post(**{"Device-Auth": "invalid"}))[0].status, 401)
            legacy.assert_not_awaited()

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
        unknown = {"Device-Id": "02:00:00:00:00:01", "Client-Id": CLIENT}
        for _ in range(12):
            await self.ota_challenge()
        for attempt in range(11):
            response, _ = await self.ota_post(headers={**unknown, "Device-Auth": "invalid"})
            self.assertEqual(response.status, 401 if attempt < 9 else 429)

        self.elapsed += 1
        ws_proof = proof("ws", TS)
        departures_proof = proof(HTTP_SCOPE, TS, "fresh-nonce")
        limiter = self.service._limiter
        with patch.object(limiter, "fail", wraps=limiter.fail) as fail:
            await self.ota_challenge(headers=unknown)
            challenge = await self.ota_challenge()
            self.assertEqual((await self.retry(challenge))[0].status, 200)
            await self.ws_auth(ws_proof)
            self.assertEqual((await self.http_get(departures_proof)).status, 200)
            fail.assert_not_called()

            response, payload = await self.retry(challenge)
            self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
            self.assertEqual(payload, {"success": False, "error": "rate_limited"})
            self.assert_reason("replay")
            with self.assertRaisesRegex(AuthenticationError, "Device authentication failed"):
                await self.ws_auth(ws_proof)
            self.assert_reason("replay")
            response = await self.http_get(departures_proof)
            self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
            self.assert_reason("replay")
            self.assertEqual(fail.call_count, 3)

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
        self.lookup.assert_awaited_once_with(self.config, self.headers["Device-Id"], route="15", scope=None)

    async def test_allowlist_refusal_matches_failed_proof(self):
        Path(self.auth_config["known_devices_file"]).write_text("", encoding="utf-8")
        challenge = await self.ota_challenge()
        self.assertEqual((await self.retry(challenge))[0].status, 401)
        with self.assertRaisesRegex(AuthenticationError, "Device authentication failed"):
            await self.ws_auth(proof("ws", TS))
        self.assertEqual((await self.http_get(proof(HTTP_SCOPE, TS))).status, 401)
        self.lookup.assert_not_awaited()
        self.auth_config["device_auth"]["mode"] = "grace"
        await self.ota_challenge()
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 401)
        self.auth_config["device_auth"]["mode"] = "off"
        self.assertEqual((await self.ota_post())[0].status, 403)
        self.assertEqual((await self.http_get(Authorization=f"Bearer {self.legacy}")).status, 403)

    async def test_known_and_unknown_failures_share_the_three_endpoint_limits(self):
        unknown = "02:00:00:00:00:01"
        for policy in ("grace", "enforce"):
            self.auth_config["device_auth"]["mode"] = policy
            for device in (DEVICE, unknown):
                with self.subTest(policy=policy, device=device):
                    self.elapsed += 301
                    headers = {"Device-Id": device, "Client-Id": CLIENT, "Device-Auth": "invalid"}
                    for _ in range(3):
                        ota, payload = await self.ota_post(headers=headers)
                        self.assertEqual(ota.status, 401)
                        self.assertNotIn("Retry-After", ota.headers)
                        self.assertEqual(payload["error"], "device_auth_required")
                        self.assertEqual(payload["device_auth"]["expires_in"], 120)
                        with self.assertRaisesRegex(AuthenticationError, "Device authentication failed"):
                            await self.ws_auth(headers=headers)
                        response = await self.http_get(headers=headers)
                        self.assertEqual((response.status, response.text), (401, None))
                        self.assertNotIn("Retry-After", response.headers)

                    keys = [("ip", self.peer), ("device_ip", device, self.peer)]
                    for key in keys:
                        self.assertEqual(len(self.service._limiter._failures[key]), 9)
                    # The tenth failure also throttles failures for other device IDs on this IP.
                    response = await self.http_get(headers=headers)
                    self.assertEqual((response.status, response.headers["Retry-After"]), (429, "300"))
                    ota, payload = await self.ota_post(headers={**headers, "Device-Id": OTHER_DEVICE})
                    self.assertEqual((ota.status, ota.headers["Retry-After"]), (429, "300"))
                    self.assertEqual(payload, {"success": False, "error": "rate_limited"})
                    with self.assertRaisesRegex(AuthenticationError, "Device authentication failed"):
                        await self.ws_auth(headers=headers)
                    self.assert_reason("bad_format")

    async def test_missing_ids_do_not_use_or_expose_failure_budget(self):
        limiter = self.service._limiter
        missing = {"Device-Id": DEVICE}
        expected = {"success": False, "error": "device_auth_required"}
        with patch.object(limiter, "fail", wraps=limiter.fail) as fail, patch.object(
            limiter, "retry_after", wraps=limiter.retry_after
        ) as retry_after:
            for _ in range(20):
                response, payload = await self.ota_post(headers=missing)
                self.assertEqual((response.status, payload), (401, expected))
                self.assertNotIn("Retry-After", response.headers)
            fail.assert_not_called()
            retry_after.assert_not_called()

            challenge = await self.ota_challenge()
            for attempt in range(10):
                response, _ = await self.retry(challenge, signature=BAD_SIGNATURE)
                self.assertEqual(response.status, 401 if attempt < 9 else 429)
                self.assert_reason("bad_sig")
            self.assertEqual(fail.call_count, 10)
            fail.reset_mock()
            retry_after.reset_mock()
            for headers in (missing, {"Client-Id": CLIENT}, {**self.headers, "Device-Id": " "}):
                response, payload = await self.ota_post(headers=headers)
                self.assertEqual((response.status, payload), (401, expected))
                self.assertNotIn("Retry-After", response.headers)
                response = await self.http_get(headers=headers)
                self.assertEqual(response.status, 401)
                self.assertNotIn("Retry-After", response.headers)
            fail.assert_not_called()
            retry_after.assert_not_called()

    async def test_missing_and_blank_ids_use_active_mode_refusals(self):
        for policy in ("grace", "enforce"):
            self.auth_config["device_auth"]["mode"] = policy
            for name in ("Device-Id", "Client-Id"):
                for value in (None, "", " \t "):
                    with self.subTest(policy=policy, header=name, value=value):
                        self.elapsed += 301
                        headers = {**self.headers, "Authorization": f"Bearer {self.legacy}"}
                        if value is None:
                            del headers[name]
                        else:
                            headers[name] = value
                        ota, payload = await self.ota_post(headers=headers, capability=False)
                        self.assertEqual(ota.status, 401)
                        self.assertEqual(payload, {"success": False, "error": "device_auth_required"})
                        self.assertEqual((await self.http_get(headers=headers)).status, 401)

                        for path in ("/xiaozhi/v1/", f"/xiaozhi/v1/?device-id={DEVICE}&client-id={CLIENT}"):
                            request = SimpleNamespace(path=path, headers=Headers(headers))
                            ws = SimpleNamespace(request=request, remote_address=(self.peer, 54321),
                                                 send=AsyncMock(), close=AsyncMock())
                            await self.ws_handler._handle_connection(ws)
                            ws.send.assert_awaited_once_with("认证失败")
                            ws.close.assert_awaited_once_with()

        self.auth_config["device_auth"]["mode"] = "off"
        ota, payload = await self.ota_post(headers={"Device-Id": DEVICE}, capability=False)
        self.assertEqual((ota.status, payload), (200, {"success": False, "message": "request error."}))

    async def test_missing_and_broken_key_store(self):
        self.key_path.unlink()
        self.service._store = device_keys.DeviceKeyStore()
        self.refresh()
        await self.ota_challenge()
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post())[0].status, 200)
        self.logs.warning.assert_any_call(f"device auth: legacy ota access for {DEVICE}")
        self.logs.error.assert_not_called()
        self.auth_config["device_auth"]["mode"] = "enforce"
        self.write_keys(require=True)
        self.assertEqual((await self.ota_post())[0].status, 401)
        self.key_path.write_text("devices: [broken", encoding="utf-8")
        self.refresh()
        await self.ws_auth(proof("ws", TS))
        self.auth_config["device_auth"]["mode"] = "grace"
        self.assertEqual((await self.ota_post(capability=False))[0].status, 401)
        with self.assertRaises(AuthenticationError):
            await self.ws_auth(extra={"Authorization": f"Bearer {self.legacy}"})
        self.logs.error.assert_called_once()
        self.write_keys(devices=())
        self.assertEqual((await self.ota_post())[0].status, 200)

    async def test_require_store_cold_start_defaults_and_override(self):
        settings = self.auth_config["device_auth"]
        self.key_path.unlink()
        for policy, required, unavailable in (("enforce", None, True), ("enforce", False, False),
                                               ("grace", None, False), ("grace", True, True)):
            with self.subTest(policy=policy, required=required):
                settings.clear()
                settings["mode"] = policy
                if required is not None:
                    settings["require_store"] = required
                self.service._store = device_keys.DeviceKeyStore()
                self.logs.reset_mock()
                task = await self.service.start(self.config)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self.assertEqual(self.service.snapshot(self.config) is None, unavailable)
                self.assertEqual(self.logs.error.call_count, int(unavailable))
                if policy == "grace" and unavailable:
                    await self.assert_closed()
        self.write_keys()
        self.assertEqual((await self.ota_post(capability=False))[0].status, 200)
        self.key_path.unlink()
        self.service._store.refresh(str(self.key_path), self.logs, require_store=True)
        self.assertIn(DEVICE, self.service.snapshot(self.config).records)
