"""Offline tests, runnable with either pytest or Python's unittest runner."""

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module, patch_path

core = load_module("departures_core")

HERE = Path(__file__).resolve().parent
DEMO = json.loads((HERE / "fixtures/homestop-demo.json").read_text(encoding="utf-8"))
NOW = DEMO["stops"][0]["fetchedAt"] // 1000


def board_fixture():
    # The demo uses stopId/stopName and includes more than four trips per stop.
    return {
        "serverTime": NOW,
        "layout": "demo",
        "stops": [
            {
                "id": s["stopId"],
                "name": s["stopName"],
                "departures": [dict(d) for d in s["departures"][:4]],
            }
            for s in DEMO["stops"]
        ],
        "attribution": "Data: BKK",
    }


def render(payload, now=NOW, age=0, stale=False, **filters):
    return core.result_text(core.Snapshot(core.parse_board(payload), age, stale), now, **filters)


class TokenTests(unittest.TestCase):
    def test_dotenv(self):
        tokens = core.parse_tokens(
            """
          # ignored
          invalid
          1invalid=bad
          export HOMESTOP_TOKEN = "first" # comment
          HOMESTOP_TOKEN = 'second'
          HOME_Á = private
          BAD = no spaces
          EMPTY =
        """
        )
        self.assertEqual(tokens, {"HOMESTOP_TOKEN": "second", "HOME_Á": "private"})

    def test_resolution(self):
        tokens = {"HOMESTOP_TOKEN": "shared", "HOMESTOP_TOKEN_HÁZ_2_A": "local", "ALT": "named"}
        self.assertEqual(core.resolve_token(tokens), "shared")
        self.assertEqual(core.resolve_token(tokens, "other"), "shared")
        self.assertEqual(core.resolve_token(tokens, "ház-2 a"), "local")
        self.assertEqual(
            core.resolve_token(tokens, "ház-2 a", {"homestop_token_env": "ALT"}), "named"
        )
        self.assertIsNone(core.resolve_token(tokens, "a", {"homestop_token_env": "missing"}))
        self.assertIsNone(core.resolve_token({}))

    def test_mtime_reload_and_deletion(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            path = Path(tmp) / "test.env"
            reader = core.TokenFile()
            path.write_text("HOMESTOP_TOKEN=old")
            self.assertEqual(core.resolve_token(reader.read(path)), "old")
            later = path.stat().st_mtime + 2
            path.write_text("HOMESTOP_TOKEN=new")
            os.utime(path, (later, later))
            self.assertEqual(core.resolve_token(reader.read(path)), "new")
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                reader.read(path)


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.payload = board_fixture()
        self.stops = self.payload["stops"]
        self.rows = self.stops[0]["departures"]

    def test_parse_and_main_stop(self):
        self.rows[0]["scheduledTime"] = None
        board = core.parse_board(self.payload)
        self.assertEqual(board.server_time, NOW)
        self.assertEqual(board.stops[0].departures[0].time, NOW + 86)
        text = render(self.payload)
        self.assertIn("Deák Ferenc tér: M3 (Újpest-központ felé) 1 perc múlva [menetrend szerint], 6 perc múlva [menetrend szerint].", text)
        # no filter: every stop and line is listed, the LLM picks what was asked
        self.assertIn("Astoria: M2", text)
        self.assertIn("Jászai Mari tér: 6 (Móricz Zsigmond körtér M felé)", text)
        self.assertIn("összes beállított megállója", text)
        self.assertTrue(text.endswith(core.INSTRUCTION))

    def test_normalization(self):
        for inputs, expected in [
            (["hetes", "hetest", "7-es", "7", "7-est"], {"7"}),
            (["M3", "m3", "M 3", "hármas metró", "3-as metró"], {"M3"}),
            (["4-6", "négyes-hatos", "4 – 6"], {"4", "6"}),
            (["h5", "ötös HÉV"], {"H5"}),
            (["7e"], {"7E"}),
            (["", None, "  "], set()),
        ]:
            for value in inputs:
                self.assertEqual(core.normalize_route(value), expected, value)

    def test_route_and_partial_stop(self):
        text = render(self.payload, stop="JASZAI ma", route="négyes-hatos")
        self.assertIn("6 (Móricz Zsigmond körtér M felé) most [élő]", text)
        self.assertIn("4 (Újbuda-központ M felé) 2 perc múlva [élő]", text)
        self.assertNotIn("Deák", text)
        self.assertIn("Astoria", render(self.payload, route="M2"))
        self.assertIn("Deák", render(self.payload, stop="deak", route="hármas metró"))

    def test_count_is_per_line_and_groups_chronological(self):
        self.rows.reverse()
        text = render(self.payload, stop="ter", count=3)
        self.assertLess(text.index("most [élő]"), text.index("1 perc múlva"))
        self.assertLess(text.index("1 perc múlva"), text.index("Jászai Mari tér: 4"))
        for count, expected in [(0, 1), ("3", 3), (10, 3), (None, 2)]:
            self.assertEqual(
                render(self.payload, route="m3", count=count).count("[menetrend szerint]"), expected
            )

    def test_minute_edges_and_past(self):
        for delta, expected in [(-0.1, None), (0, 0), (59.99, 0), (60, 1), (119, 1), (120, 2)]:
            self.assertEqual(core.minutes(delta, 0), expected)
        self.rows[0].update(departureTime=NOW - 1, headsign="Gone")
        self.rows[1]["departureTime"] = NOW
        text = render(self.payload, route="m3")
        self.assertNotIn("Gone", text)
        self.assertIn("most [menetrend szerint]", text)
        self.assertEqual(text.count("[menetrend szerint]"), 2)

    def test_local_clock_and_skew_on_cached_board(self):
        self.assertIn("most [", render(self.payload, now=NOW + 27))
        for skew in (-3600, 3600):
            text = render(self.payload, now=NOW + skew, age=87, stale=True)
            self.assertIn("korábbi adatok", text)
            self.assertIn("4 perc múlva", text)
            self.assertNotIn("most [", text)

    def test_cancellations_do_not_use_slots(self):
        self.rows[0].update(canceled=True, headsign="Canceled")
        text = render(self.payload, route="m3")
        self.assertIn("Törölt indulás: M3", text)
        self.assertNotIn("Canceled", text)
        self.assertEqual(text.count("[menetrend szerint]"), 2)
        for row in self.rows:
            row["canceled"] = True
        text = render(self.payload, route="m3")
        self.assertIn("Törölt indulás", text)
        self.assertNotIn("[menetrend szerint]", text)

    def test_unmatched_filters(self):
        for filters in [{"stop": "Keleti"}, {"route": "7-es"}, {"route": "6", "stop": "Deák"}]:
            text = render(self.payload, **filters)
            self.assertIn("Elérhető megállók: Deák Ferenc tér, Jászai Mari tér, Astoria.", text)
            self.assertNotIn("perc múlva", text)

    def test_failed_stop_is_distinct_from_empty(self):
        self.stops[0].update(name=None, departures=None)
        text = render(self.payload)
        self.assertIn("Nem érkezett adat innen: F00954", text)
        self.assertNotIn(core.EMPTY, text)
        self.assertIn("most [élő]", render(self.payload, route="6"))
        self.stops[0]["departures"] = []
        self.assertIn(core.EMPTY, render(self.payload, stop="F00954"))
        self.stops.clear()
        self.assertIn("nincs beállítva megálló", render(self.payload))

    def test_bad_payload(self):
        self.rows[0]["departureTime"] *= 1000
        for payload in [None, {}, {"stops": []}, self.payload]:
            with self.assertRaises(ValueError):
                core.parse_board(payload)

    def test_partial_board_and_empty_window(self):
        self.stops[0]["departures"] = None
        self.stops[1]["departures"] = []
        text = render(self.payload, stop="tér")
        self.assertIn("Nem érkezett adat innen: Deák Ferenc tér", text)
        self.assertIn("Megálló: Jászai Mari tér. " + core.EMPTY, text)
        self.assertIn("Astoria", render(self.payload, route="M2"))

    def test_cache_boundaries_and_isolation(self):
        now = 0
        cache = core.BoardCache(clock=lambda: now)
        cache.put("a", core.parse_board(self.payload))
        self.assertIsNone(cache.get("b", allow_stale=True))
        now = 19.9
        self.assertFalse(cache.get("a").stale)
        now = 20
        self.assertIsNone(cache.get("a"))
        now = 90
        self.assertTrue(cache.get("a", allow_stale=True).stale)
        now = 90.1
        self.assertIsNone(cache.get("a", allow_stale=True))


class PluginTests(unittest.IsolatedAsyncioTestCase):
    """Load the real plugin with an offline client and minimal server interfaces."""

    def setUp(self):
        self.clock = 0
        self.client = AsyncMock()
        self.response = Mock(status_code=200)
        self.response.json.return_value = board_fixture()
        self.client.get.return_value = self.response
        self.http = Mock(HTTPError=OSError, Response=Mock)
        self.http.AsyncClient.return_value = AsyncMock()
        self.http.AsyncClient.return_value.__aenter__.return_value = self.client
        self.logger = Mock()
        self.households = Mock()
        self.households.device_info.return_value = ({}, "test", {}, {})
        self.register = Mock(return_value=lambda func: func)
        modules = {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logger),
            "core": SimpleNamespace(households=self.households),
            "plugins_func.register": SimpleNamespace(
                Action=SimpleNamespace(REQLLM="req"),
                ActionResponse=lambda *args: args,
                ToolType=SimpleNamespace(SYSTEM_CTL="ctl"),
                register_function=self.register,
            ),
            "httpx": self.http,
            "offline_plugins": SimpleNamespace(departures_core=core),
        }
        spec = importlib.util.spec_from_file_location(
            "offline_plugins.get_departures", patch_path("get_departures.py")
        )
        self.plugin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.plugin)
        self.plugin._cache = core.BoardCache(clock=lambda: self.clock)
        self.plugin.time = SimpleNamespace(time=lambda: NOW + self.clock)
        self.tokens = {"HOMESTOP_TOKEN_TEST": "fake-secret", "HOMESTOP_TOKEN": "shared"}
        self.plugin._tokens = Mock()
        self.plugin._tokens.read.return_value = self.tokens
        self.settings = {}
        self.conn = SimpleNamespace(
            common_config={"plugins": {"get_departures": self.settings}},
            config={},
            headers={"device-id": "robot"},
        )

    async def call(self, **filters):
        action, text, response = await self.plugin.get_departures(self.conn, **filters)
        self.assertEqual((action, response), ("req", None))
        self.assertNotIn("fake-secret", text + str(self.logger.mock_calls))
        return text

    async def test_scoped_board_lookups_run_off_loop(self):
        workers = []

        def record_worker(*args):
            workers.append(threading.get_ident())
            return DEFAULT

        self.households.device_info.return_value = (
            {"grants": ["get_departures"]}, "test", {"homestop_token_env": "display"}, {}
        )
        self.households.device_info.side_effect = record_worker
        self.plugin._tokens.read.side_effect = record_worker
        with patch("core.device_scope.store_path", side_effect=record_worker, return_value="scoped/file"):
            result = await self.plugin._load_board({"_scope_root": "scoped"}, "robot")
        self.assertEqual(result, core.NO_TOKEN)
        self.assertEqual(len(workers), 3)
        self.assertNotIn(threading.get_ident(), workers)

    async def test_revoked_during_token_read_blocks_tool_and_display(self):
        scope = self.conn.scope = Mock()
        scope.current.side_effect = lambda: not self.plugin._tokens.read.called
        self.assertEqual(await self.call(), core.UNAVAILABLE)
        self.plugin._tokens.read.reset_mock()
        self.assertIsNone(await self.plugin.get_scheduled_departures(self.conn.common_config, "robot", scope=scope))
        self.assertEqual(scope.current.call_count, 2)
        self.client.get.assert_not_awaited()

    async def test_dispatch_request_and_cache(self):
        self.register.assert_called_once_with("get_departures", self.plugin.DESC, "ctl")
        self.assertIn("most [élő]", await self.call(route="6"))
        self.households.device_info.assert_called_once_with(self.conn.common_config, "robot")
        self.plugin._tokens.read.assert_called_once_with("data/homestop.env")
        self.http.Timeout.assert_called_once_with(3.0, connect=2.0)
        self.client.get.assert_awaited_once_with(
            "https://homestop.dev/api/v1/display/board",
            headers={"Authorization": "Bearer fake-secret"},
        )
        self.clock = 5
        self.assertNotIn("most [élő]", await self.call(route="6"))
        self.assertIn("Deák", await self.call())
        self.assertEqual(self.client.get.await_count, 1)
        self.tokens["HOMESTOP_TOKEN_TEST"] = "rotated"
        await self.call()
        self.assertEqual(self.client.get.await_count, 2)

    async def test_settings_and_global_fallback(self):
        self.households.device_info.return_value = None
        self.conn.config, self.conn.common_config = self.conn.common_config, None
        self.settings.update(base_url="https://test.invalid/prefix/", tokens_file="other.env")
        await self.call()
        self.plugin._tokens.read.assert_called_once_with("other.env")
        self.client.get.assert_awaited_once_with(
            "https://test.invalid/prefix/api/v1/display/board",
            headers={"Authorization": "Bearer shared"},
        )

    async def test_missing_token(self):
        self.tokens.clear()
        self.assertIn("homestop.dev-en", await self.call())
        self.plugin._tokens.read.side_effect = FileNotFoundError
        self.assertEqual(await self.call(), core.NO_TOKEN)
        self.client.get.assert_not_awaited()

    async def test_unauthorized_invalidates_stale(self):
        await self.call()
        self.clock = 21
        self.response.status_code = 401
        self.assertEqual(await self.call(), core.INVALID_TOKEN)
        self.client.get.side_effect = OSError("fake-secret")
        self.assertEqual(await self.call(), core.UNAVAILABLE)

    async def test_transient_failure_and_expiry(self):
        await self.call()
        self.clock = 30
        self.client.get.side_effect = asyncio.TimeoutError("fake-secret")
        text = await self.call()
        self.assertIn("korábbi adatok", text)
        self.assertIn("most [", text)
        self.clock = 91
        self.assertEqual(await self.call(), core.UNAVAILABLE)

    async def test_malformed_board_and_secret_safe_errors(self):
        self.response.json.return_value = {"error": "fake-secret"}
        self.assertEqual(await self.call(), core.UNAVAILABLE)
        self.settings["base_url"] = "https://test.invalid/?key=fake-secret"
        self.assertEqual(await self.call(), core.UNAVAILABLE)
        self.assertEqual(self.client.get.await_count, 1)

    async def test_refresh_failure_checks_age_after_request(self):
        await self.call()
        self.clock = 89

        async def late_failure(*args, **kwargs):
            self.clock += 2
            raise OSError("fake-secret")

        self.client.get.side_effect = late_failure
        self.assertEqual(await self.call(), core.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
