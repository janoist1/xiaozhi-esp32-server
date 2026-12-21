"""Offline tests for the Home Assistant voice tool (home_control), pytest or unittest."""

import importlib.util
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module, patch_path

core = load_module("home_control_core")
dcore = load_module("departures_core")

HOUSEHOLD = {
    "profile": "own",
    "home_assistant": {
        "url": "http://homeassistant:8123/",
        "devices": [
            {"name": "álló lámpa", "entity": "light.allo_lampa", "area": "háló",
             "aliases": ["hálószobai lámpa"]},
            {"name": "folyosó lámpa", "entity": "light.folyoso", "area": "konyha"},
            {"name": "fűtés", "entity": "climate.panel", "area": "nappali", "min": 15, "max": 26},
            {"name": "nappali hőmérséklet", "entity": "sensor.panel_temp", "area": "nappali"},
            {"name": "bejárati zár", "entity": "lock.front"},           # never allowed
            {"name": "riasztó", "entity": "alarm_control_panel.home"},  # never allowed
            {"name": "redőny", "entity": "cover.living"},               # not in the allowlist
            {"name": "álló lámpa", "entity": "light.duplicate"},        # duplicate name, dropped
            {"name": "rossz", "entity": "light.Bad Id"},                 # invalid entity id
        ],
    },
}


def cfg():
    return core.parse_config(HOUSEHOLD)


class NumberTests(unittest.TestCase):
    def test_words(self):
        cases = {0: "nulla", 2: "két", 10: "tíz", 11: "tizenegy", 18: "tizennyolc", 20: "húsz",
                 22: "huszonkét", 30: "harminc", 84: "nyolcvannégy", 100: "száz",
                 101: "százegy", 250: "kétszázötven", -3: "mínusz három",
                 20.8: "húsz egész nyolc tized", 21.5: "huszonegy és fél",
                 19.96: "húsz", 0.4: "nulla egész négy tized"}
        for value, words in cases.items():
            self.assertEqual(core.say_number(value), words, value)

    def test_article(self):
        self.assertEqual(core.art("álló lámpa"), "az")
        self.assertEqual(core.art("fűtés"), "a")
        self.assertEqual(core.art("Íróasztal lámpa"), "az")


class ConfigTests(unittest.TestCase):
    def test_allowlist(self):
        c = cfg()
        self.assertEqual(c.url, "http://homeassistant:8123")
        self.assertEqual([d.entity for d in c.devices],
                         ["light.allo_lampa", "light.folyoso", "climate.panel", "sensor.panel_temp"])
        self.assertEqual((c.devices[2].min, c.devices[2].max), (15, 26))

    def test_no_config(self):
        for hh in (None, {}, {"home_assistant": {}}, {"home_assistant": {"url": "http://x"}},
                   {"home_assistant": {"url": "http://x", "devices": [{"name": "z", "entity": "lock.a"}]}}):
            self.assertIsNone(core.parse_config(hh))

    def test_limits_clamped(self):
        c = core.parse_config({"home_assistant": {"url": "http://x", "devices": [
            {"name": "f", "entity": "climate.a", "min": 2, "max": 90}]}})
        self.assertEqual((c.devices[0].min, c.devices[0].max), (core.TEMP_MIN, core.TEMP_MAX))

    def test_token(self):
        c = cfg()
        tokens = {"HA_TOKEN_HOME": "a", "HA_TOKEN": "b", "OTHER": "c"}
        self.assertEqual(core.resolve_token(tokens, "home", c), "a")
        self.assertEqual(core.resolve_token(tokens, "kovacs", c), "b")
        c.token_env = "OTHER"
        self.assertEqual(core.resolve_token(tokens, "home", c), "c")
        c.token_env = "MISSING"
        self.assertIsNone(core.resolve_token(tokens, "home", c))

    def test_find_device(self):
        c = cfg()
        for spoken, entity in [("álló lámpa", "light.allo_lampa"), ("Allo Lampa", "light.allo_lampa"),
                               ("hálószobai lámpa", "light.allo_lampa"), ("a fűtés", "climate.panel"),
                               ("nappali hőmérséklet", "sensor.panel_temp"),
                               ("folyosó", "light.folyoso")]:
            self.assertEqual(core.find_device(c, spoken).entity, entity, spoken)
        for spoken in ("lámpa", "", "bejárati zár", "riasztó", "redőny"):
            self.assertIsNone(core.find_device(c, spoken), spoken)

    def test_describe(self):
        d = core.describe(cfg())["function"]
        self.assertEqual(d["name"], "home_control")
        self.assertEqual(d["parameters"]["properties"]["device"]["enum"],
                         ["álló lámpa", "folyosó lámpa", "fűtés", "nappali hőmérséklet"])
        self.assertIn("hálószobai lámpa", d["description"])
        self.assertNotIn("zár", d["description"])


class PhraseTests(unittest.TestCase):
    def test_accusative(self):
        for name, acc in [("álló lámpa", "álló lámpát"), ("fűtés", "fűtést"), ("termosztát", "termosztátot"),
                          ("kis fény", "kis fényt"), ("csillár", "csillárt"), ("izzó", "izzót"),
                          ("led", "ledet"), ("tűzhely", "tűzhelyt"), ("ötös", "ötöst"), ("lüktető", "lüktetőt")]:
            self.assertEqual(core.accusative(name), acc, name)

    def test_asr_hints_from_schema(self):
        phrases = load_module("asr_phrases", "phrases")
        got = list(phrases.extract_tool_phrases([core.describe(cfg())]))
        for want in ("kapcsold le az álló lámpát", "kapcsold fel az álló lámpát", "kapcsold ki a folyosó lámpát",
                     "állítsd a fűtést", "kapcsold le", "álló lámpa", "nappali hőmérséklet"):
            self.assertIn(want, got)
        self.assertFalse([p for p in core.spoken_examples(cfg()) if len(p.split()) > 5])


class AlreadyTests(unittest.TestCase):
    def test_ask_back(self):
        c = cfg()
        on, off = {"state": "on"}, {"state": "off"}
        self.assertEqual(core.already(core.plan(c, "álló lámpa", "turn_on"), on), "Az álló lámpa már ég. Lekapcsoljam?")
        self.assertEqual(core.already(core.plan(c, "álló lámpa", "turn_off"), off),
                         "Az álló lámpa már nem ég. Felkapcsoljam?")
        self.assertEqual(core.already(core.plan(c, "fűtés", "turn_on"), {"state": "heat"}),
                         "A fűtés már be van kapcsolva. Kikapcsoljam?")
        self.assertIsNone(core.already(core.plan(c, "álló lámpa", "turn_on"), off))
        self.assertIsNone(core.already(core.plan(c, "álló lámpa", "turn_off"), on))
        self.assertIsNone(core.already(core.plan(c, "álló lámpa", "turn_on"), {"state": "unavailable"}))
        self.assertIsNone(core.already(core.plan(c, "fűtés", "set_temperature", 22), {"state": "heat"}))

    def test_no_be_hint(self):
        self.assertNotIn("kapcsold be", core.spoken_examples(cfg()))


class PlanTests(unittest.TestCase):
    def test_service_calls(self):
        c = cfg()
        p = core.plan(c, "álló lámpa", "turn_on")
        self.assertEqual((p.service, p.data), ("light.turn_on", {"entity_id": "light.allo_lampa"}))
        p = core.plan(c, "álló lámpa", "set_brightness", 70)
        self.assertEqual(p.data["brightness_pct"], 70)
        self.assertEqual(core.plan(c, "álló lámpa", "set_brightness", 0).service, "light.turn_off")
        self.assertEqual(core.plan(c, "álló lámpa", "set_brightness", 300).data["brightness_pct"], 100)
        p = core.plan(c, "fűtés", "set_temperature", 22)
        self.assertEqual((p.service, p.data["temperature"]), ("climate.set_temperature", 22.0))
        self.assertEqual(core.plan(c, "fűtés", "set_temperature", "21.3").data["temperature"], 21.5)
        self.assertIsNone(core.plan(c, "nappali hőmérséklet", "status").service)

    def test_refusals(self):
        c = cfg()
        self.assertIn("nem találok", core.plan(c, "bejárati zár", "turn_off"))
        self.assertIn("ezt nem tudja", core.plan(c, "nappali hőmérséklet", "turn_on"))
        self.assertIn("ezt nem tudja", core.plan(c, "álló lámpa", "set_temperature", 22))
        self.assertIn("ezt nem tudja", core.plan(c, "fűtés", "unlock"))
        self.assertIn("tizenöt és huszonhat fok", core.plan(c, "fűtés", "set_temperature", 35))
        self.assertIn("Hány fokra", core.plan(c, "fűtés", "set_temperature"))
        self.assertIn("Hány százalékra", core.plan(c, "álló lámpa", "set_brightness", "sok"))


class SpeechTests(unittest.TestCase):
    def test_confirm(self):
        c = cfg()
        say = lambda *a: core.confirm(core.plan(c, *a))
        self.assertEqual(say("álló lámpa", "turn_on"), "Az álló lámpa felkapcsolva.")
        self.assertEqual(say("folyosó lámpa", "turn_off"), "A folyosó lámpa lekapcsolva.")
        self.assertEqual(say("álló lámpa", "set_brightness", 70), "Az álló lámpa hetven százalékra állítva.")
        self.assertEqual(say("fűtés", "set_temperature", 22), "A fűtés huszonkét fokra állítva.")
        self.assertEqual(say("fűtés", "turn_off"), "A fűtés kikapcsolva.")

    def test_status(self):
        c = cfg()
        lamp, heat, temp = c.devices[0], c.devices[2], c.devices[3]
        self.assertEqual(core.status_text(lamp, {"state": "on", "attributes": {"brightness": 214}}),
                         "Az álló lámpa ég, nyolcvannégy százalékon.")
        self.assertEqual(core.status_text(lamp, {"state": "off", "attributes": {}}), "Az álló lámpa nem ég.")
        self.assertEqual(core.status_text(lamp, {"state": "unavailable"}), "Az álló lámpa most nem elérhető.")
        self.assertEqual(
            core.status_text(heat, {"state": "heat", "attributes": {
                "current_temperature": 20.8, "temperature": 18, "hvac_action": "idle"}}),
            "Bent húsz egész nyolc tized fok van. A fűtés tizennyolc fokra van állítva, és most nem fűt.")
        self.assertEqual(core.status_text(heat, {"state": "off", "attributes": {"current_temperature": 21}}),
                         "Bent huszonegy fok van. A fűtés ki van kapcsolva.")
        self.assertEqual(
            core.status_text(temp, {"state": "20.8", "attributes": {"unit_of_measurement": "°C"}}),
            "A nappali hőmérséklet húsz egész nyolc tized fok.")
        self.assertEqual(core.status_text(temp, {"state": "nan", "attributes": {}}),
                         "A nappali hőmérséklet értéke: nan.")
        for text in [core.status_text(temp, {"state": "21.5", "attributes": {"unit_of_measurement": "°C"}})]:
            self.assertFalse(any(ch.isdigit() for ch in text), text)


class PluginTests(unittest.IsolatedAsyncioTestCase):
    """The real plugin with an offline HTTP client and minimal server interfaces."""

    def setUp(self):
        self.client = AsyncMock()
        self.response = Mock(status_code=200)
        self.response.json.return_value = {"state": "20.8", "attributes": {"unit_of_measurement": "°C"}}
        self.client.request.return_value = self.response
        self.http = Mock(HTTPError=OSError)
        self.http.AsyncClient.return_value = AsyncMock()
        self.http.AsyncClient.return_value.__aenter__.return_value = self.client
        self.logger = Mock()
        self.households = Mock()
        self.households.device_info.return_value = ({}, "home", HOUSEHOLD, {})
        self.register = Mock(return_value=lambda func: func)
        pkg = SimpleNamespace(home_control_core=core, departures_core=dcore)
        modules = {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logger),
            "core": SimpleNamespace(households=self.households),
            "plugins_func.register": SimpleNamespace(
                Action=SimpleNamespace(RESPONSE="resp"),
                ActionResponse=lambda *args: args,
                ToolType=SimpleNamespace(SYSTEM_CTL="ctl"),
                register_function=self.register,
            ),
            "httpx": self.http,
            "offline_ha": pkg,
            "offline_ha.home_control_core": core,
            "offline_ha.departures_core": dcore,
        }
        spec = importlib.util.spec_from_file_location("offline_ha.home_control", patch_path("home_control"))
        self.plugin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.plugin)
        self.tokens = {"HA_TOKEN_HOME": "fake-secret", "HA_TOKEN": "shared"}
        self.plugin._tokens = Mock()
        self.plugin._tokens.read.return_value = self.tokens
        self.conn = SimpleNamespace(common_config={"plugins": {}}, config={},
                                    headers={"device-id": "robot"})

    async def call(self, **kw):
        action, text, response = await self.plugin.home_control(self.conn, **kw)
        self.assertEqual(action, "resp")
        self.assertEqual(text, response)
        self.assertNotIn("fake-secret", text + str(self.logger.mock_calls))
        return text

    async def test_read_temperature(self):
        self.register.assert_called_once_with("home_control", self.plugin.DESC, "ctl")
        text = await self.call(device="nappali hőmérséklet", action="status")
        self.assertEqual(text, "A nappali hőmérséklet húsz egész nyolc tized fok.")
        self.households.device_info.assert_called_once_with(self.conn.common_config, "robot")
        self.plugin._tokens.read.assert_called_once_with("data/home_assistant.env")
        self.client.request.assert_awaited_once()
        args, kwargs = self.client.request.call_args
        self.assertEqual(args, ("GET", "http://homeassistant:8123/api/states/sensor.panel_temp"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fake-secret")

    async def test_set_thermostat(self):
        self.assertEqual(await self.call(device="fűtés", action="set_temperature", value=22),
                         "A fűtés huszonkét fokra állítva.")
        args, kwargs = self.client.request.call_args
        self.assertEqual(args, ("POST", "http://homeassistant:8123/api/services/climate/set_temperature"))
        self.assertEqual(kwargs["json"], {"entity_id": "climate.panel", "temperature": 22.0})

    async def test_light(self):
        self.assertEqual(await self.call(device="álló lámpa", action="turn_off"), "Az álló lámpa lekapcsolva.")
        args, kwargs = self.client.request.call_args
        self.assertEqual(args[1], "http://homeassistant:8123/api/services/light/turn_off")

    async def test_ask_back_when_already_on(self):
        self.response.json.return_value = {"state": "on", "attributes": {}}
        self.assertEqual(await self.call(device="álló lámpa", action="turn_on"),
                         "Az álló lámpa már ég. Lekapcsoljam?")
        self.assertEqual([c.args[0] for c in self.client.request.call_args_list], ["GET"])
        self.client.request.reset_mock()
        self.assertEqual(await self.call(device="álló lámpa", action="turn_off"), "Az álló lámpa lekapcsolva.")
        self.assertEqual([c.args[0] for c in self.client.request.call_args_list], ["GET", "POST"])

    async def test_revoked_during_token_read_blocks_preliminary_get(self):
        scope = self.conn.scope = Mock()
        scope.current.side_effect = lambda: not self.plugin._tokens.read.called
        self.assertEqual(await self.call(device="álló lámpa", action="turn_on"), core.UNAVAILABLE)
        self.plugin._tokens.read.assert_called_once()
        self.client.request.assert_not_awaited()

    async def test_pre_check_failure_still_switches(self):
        ok = Mock(status_code=200)
        self.client.request.side_effect = [OSError("state read failed"), ok]
        self.assertEqual(await self.call(device="álló lámpa", action="turn_on"), "Az álló lámpa felkapcsolva.")

    async def test_refused_without_request(self):
        for kw in ({"device": "bejárati zár", "action": "turn_off"},
                   {"device": "riasztó", "action": "turn_off"},
                   {"device": "fűtés", "action": "set_temperature", "value": 40}):
            await self.call(**kw)
        self.client.request.assert_not_awaited()

    async def test_no_household_config(self):
        self.households.device_info.return_value = ({}, "kovacs", {"profile": "guest"}, {})
        self.assertEqual(await self.call(device="álló lámpa", action="turn_on"), core.NOT_CONFIGURED)
        self.assertIsNone(self.plugin.tool_description(self.conn))
        self.households.device_info.return_value = None
        self.assertIsNone(self.plugin.tool_description(self.conn))
        self.client.request.assert_not_awaited()

    async def test_tool_description(self):
        d = self.plugin.tool_description(self.conn)
        self.assertEqual(d["function"]["parameters"]["properties"]["device"]["enum"][0], "álló lámpa")
        self.households.device_info.side_effect = RuntimeError("broken yaml")
        self.assertIsNone(self.plugin.tool_description(self.conn))

    async def test_failures(self):
        self.tokens.clear()
        self.assertEqual(await self.call(device="fűtés", action="status"), core.UNAVAILABLE)
        self.tokens["HA_TOKEN_HOME"] = "fake-secret"
        self.plugin._tokens.read.side_effect = FileNotFoundError
        self.assertEqual(await self.call(device="fűtés", action="status"), core.UNAVAILABLE)
        self.plugin._tokens.read.side_effect = None
        self.client.request.side_effect = OSError("down")
        self.assertEqual(await self.call(device="fűtés", action="status"), core.UNAVAILABLE)
        self.client.request.side_effect = None
        for code in (401, 500):
            self.response.status_code = code
            text = await self.call(device="fűtés", action="turn_on")
            self.assertNotIn("bekapcsolva", text)
        self.response.status_code = 404
        self.assertIn("nem található", await self.call(device="fűtés", action="status"))

    async def test_bad_url(self):
        hh = {"home_assistant": dict(HOUSEHOLD["home_assistant"], url="http://user:pw@ha:8123")}
        self.households.device_info.return_value = ({}, "home", hh, {})
        self.assertEqual(await self.call(device="fűtés", action="status"), core.UNAVAILABLE)
        self.client.request.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
