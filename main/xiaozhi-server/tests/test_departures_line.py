"""Offline tests for the eyes line and HTTP handler."""
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.dont_write_bytecode = True

from tests.ai_robot_paths import load_module, patch_path

core = load_module("departures_core")

NOW = 1_767_225_600


def dep(route, minutes, canceled=False):
    return core.Departure(route, "Végállomás", NOW + minutes * 60, True, canceled)


def snapshot(*stops, age=0, stale=False):
    return core.Snapshot(core.Board(NOW, stops), age, stale)


class BuilderTest(unittest.TestCase):
    def setUp(self):
        self.board = snapshot(
            core.Stop("Deák Ferenc tér", (dep("15", 11), dep("15", 4), dep("7", 1, True), dep("3", -1))),
            core.Stop("Astoria", (dep("M2", 3), dep("M2", 9))),
            core.Stop("Blaha", None),
        )

    def rows(self, **filters):
        return core.scheduled_rows(self.board, NOW, **filters)

    def test_orders_both_stops_and_keeps_speech_on_first(self):
        rows = self.rows()
        self.assertEqual(core.departure_info_line(rows), "M2: 3' 15: 4'")
        self.assertIn("M2 (Végállomás felé) 3 perc múlva", core.departure_announcement_row(rows))

    def test_filters_and_groups_next_two_on_same_route(self):
        self.assertEqual(core.departure_info_line(self.rows(stop="deak", route="15")), "15: 4' 11'")
        self.assertEqual(core.departure_info_line(self.rows(route="M2")), "M2: 3' 9'")

    def test_no_matching_cancelled_or_expired_departures(self):
        for filters in ({"stop": "Blaha"}, {"route": "7"}, {"route": "3"}, {"stop": "missing"}):
            rows = self.rows(**filters)
            self.assertEqual(core.departure_info_line(rows), "")
            self.assertEqual(core.departure_announcement_row(rows), "")

    def test_stale_snapshot_advances_and_can_show_now(self):
        board = snapshot(core.Stop("Astoria", (dep("M2", 2), dep("7", 1))), age=65, stale=True)
        rows = core.scheduled_rows(board, NOW + 1000)
        self.assertEqual(core.departure_info_line(rows), "M2: 0'")
        self.assertIn("most", core.departure_announcement_row(rows))

    def test_unsupported_labels_and_second_departure_that_would_overflow(self):
        board = snapshot(core.Stop("Astoria", (dep("🚋", 1), dep("TOOLONG99", 2),
                                               dep("ABCD1234", 3), dep("ABCD5678", 4))))
        rows = core.scheduled_rows(board, NOW)
        line = core.departure_info_line(rows)
        self.assertEqual(line, "ABCD1234: 3'")
        self.assertLessEqual(len(line.encode("ascii")), 24)
        self.assertIn("ABCD1234", core.departure_announcement_row(rows))


def load_ephemeral(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EndpointTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lookup = AsyncMock(return_value=(False, core.scheduled_rows(
            snapshot(core.Stop("Deák", (dep("15", 4), dep("15", 11)))), NOW)))
        self.auth = Mock()
        self.auth.verify_token.side_effect = lambda bearer, client_id, username: (
            bearer, client_id, username) == ("fake", "client", "robot")
        self.households = Mock()
        self.households.enabled.return_value = True
        self.households.is_known.return_value = True

        def response(status=200, **kwargs):
            return SimpleNamespace(status=status, **kwargs)

        modules = {
            "aiohttp": SimpleNamespace(web=SimpleNamespace(Response=response)),
            "core": SimpleNamespace(households=self.households),
            "core.api.robot_privacy": Mock(),
            "core.auth": SimpleNamespace(AuthManager=lambda **_: self.auth),
            "core.device_auth": SimpleNamespace(
                mode=lambda _: "off", valid_ids=Mock(),
                device_auth=Mock(check=Mock(return_value=SimpleNamespace(status=None)), legacy_failure=Mock(return_value=0)),
            ),
            "plugins_func.functions.departures_core": core,
            "plugins_func.functions.get_departures": SimpleNamespace(get_scheduled_departures=self.lookup),
        }
        with patch.dict(sys.modules, modules):
            mod = load_ephemeral("departures_line_handler", patch_path("departures_line_handler.py"))
        self.config = {"server": {"auth_key": "test-key"}}
        self.endpoint = mod.DeparturesLineHandler(self.config)
        self.headers = {"Device-Id": "robot", "Client-Id": "client", "Authorization": "Bearer fake"}

    async def get(self, params=(), headers=None):
        request = SimpleNamespace(headers=self.headers if headers is None else headers,
                                  query=SimpleNamespace(items=lambda: params))
        response = await self.endpoint.handle_get(request)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        return response

    async def test_plain_text_and_stale_header(self):
        response = await self.get((("stop", "Deák tér"), ("route", "15")))
        self.lookup.assert_awaited_once_with(self.config, "robot", stop="Deák tér", route="15", scope=None)
        self.assertEqual((response.status, response.text, response.content_type), (200, "15: 4' 11'", "text/plain"))
        self.assertEqual(response.headers["X-Departures-Stale"], "0")
        self.lookup.return_value = (True, self.lookup.return_value[1])
        self.assertEqual((await self.get()).headers["X-Departures-Stale"], "1")

    async def test_empty_and_unavailable(self):
        self.lookup.return_value = (False, [])
        self.assertEqual((await self.get()).status, 204)
        self.lookup.return_value = None
        self.assertEqual((await self.get()).status, 503)

    async def test_missing_bearer_and_wrong_identity(self):
        self.assertEqual((await self.get(headers={})).status, 401)
        self.assertEqual((await self.get(headers={**self.headers, "Device-Id": "wrong"})).status, 401)
        self.assertEqual((await self.get(headers={**self.headers, "Client-Id": "wrong"})).status, 401)
        self.households.is_known.assert_not_called()
        self.lookup.assert_not_awaited()

    async def test_unknown_device_or_unconfigured_allowlist(self):
        self.households.is_known.return_value = False
        self.assertEqual((await self.get()).status, 403)
        self.households.is_known.return_value = True
        self.households.enabled.return_value = False
        self.assertEqual((await self.get()).status, 403)
        self.lookup.assert_not_awaited()

    async def test_invalid_queries(self):
        for query in ((("route", "7"), ("route", "8")), (("other", "x"),),
                      (("route", "a" * 50),), (("stop", "A\nB"),), (("stop", ""),)):
            self.assertEqual((await self.get(query)).status, 400)
        self.lookup.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
