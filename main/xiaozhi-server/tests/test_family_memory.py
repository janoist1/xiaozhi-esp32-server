"""Offline tests for Mikrobi's family memory (family_core, the family_memory tool, the <family> prompt block)."""

import datetime as dt
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.ai_robot_paths import ROOT, load_module, patch_path

core = load_module("family_core")
DAY = dt.date(2026, 12, 20)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "family.json"
        self.store = core.FamilyStore(str(self.path))

    def tearDown(self):
        self.tmp.cleanup()

    def test_remember_creates_file_and_merges_by_name(self):
        ok, text = self.store.remember("home", "Peti", "Anna öccse", 7, source="introduced", today=DAY)
        self.assertTrue(ok)
        self.assertEqual(text, "Megjegyeztem, ismerős: Peti: Anna öccse, 7 éves")
        ok, _ = self.store.remember("home", "péti", fact="szereti a dínókat.", source="introduced", today=DAY)
        self.assertTrue(ok)
        self.store.remember("home", "Peti", fact="Szereti a dínókat", source="introduced", today=DAY)  # duplicate
        self.store.remember("home", "Peti", fact="szereti a dínókat", today=DAY)  # heard, already confirmed
        data = json.loads(self.path.read_text(encoding="utf-8"))
        [peti] = data["households"]["home"]["members"]
        self.assertEqual(peti["name"], "Peti")
        self.assertEqual(peti["facts"], ["szereti a dínókat"])
        self.assertEqual(peti["age_set"], "2026-12-20")

    def test_households_are_separate(self):
        self.store.remember("home", "Peti", today=DAY)
        self.store.remember("guest", "Zoli", today=DAY)
        self.assertEqual([m["name"] for m in self.store.members("home")], ["Peti"])
        self.assertEqual([m["name"] for m in self.store.members("guest")], ["Zoli"])
        self.assertEqual(self.store.members("nobody"), [])

    def test_age_grows_with_time(self):
        self.store.remember("home", "Anna", age=9, today=DAY)
        [anna] = self.store.members("home")
        self.assertEqual(core.current_age(anna, dt.date(2027, 12, 19)), 9)
        self.assertEqual(core.current_age(anna, dt.date(2027, 12, 20)), 10)

    def test_bad_input_is_rejected_or_dropped(self):
        self.assertFalse(self.store.remember("home", "  ", today=DAY)[0])
        self.assertFalse(self.path.exists())
        self.store.remember("home", "Anna", age="sok", today=DAY)
        self.store.remember("home", "Anna", age=500, today=DAY)
        [anna] = self.store.members("home")
        self.assertNotIn("age", anna)
        self.store.remember("home", "Anna", fact="x" * 500, today=DAY)
        self.assertEqual(len(self.store.members("home")[0]["heard"][0]), core.MAX_TEXT)

    def test_limits(self):
        for i in range(core.MAX_FACTS + 3):
            self.store.remember("home", "Anna", fact=f"tény {i}", source="introduced", today=DAY)
        facts = self.store.members("home")[0]["facts"]
        self.assertEqual(len(facts), core.MAX_FACTS)
        self.assertEqual(facts[-1], f"tény {core.MAX_FACTS + 2}")
        for i in range(core.MAX_MEMBERS):
            self.store.remember("big", f"Ember {i}", today=DAY)
        ok, _ = self.store.remember("big", "Még egy", today=DAY)
        self.assertFalse(ok)

    def test_forget_fact_and_person(self):
        self.store.remember("home", "Peti", fact="szereti a dínókat", source="introduced", today=DAY)
        self.store.remember("home", "Peti", fact="van egy macskája", today=DAY)  # heard
        ok, text = self.store.forget("home", "peti", "dínó")
        self.assertTrue(ok)
        self.assertEqual(self.store.members("home")[0]["facts"], [])
        self.assertTrue(self.store.forget("home", "Peti", "macska")[0])
        self.assertNotIn("heard", self.store.members("home")[0])
        self.assertFalse(self.store.forget("home", "Peti", "zongora")[0])
        self.assertTrue(self.store.forget("home", "Peti")[0])
        self.assertEqual(self.store.members("home"), [])
        self.assertFalse(self.store.forget("home", "Senki")[0])

    def test_hand_edits_are_picked_up_and_broken_file_is_empty(self):
        self.store.remember("home", "Peti", today=DAY)
        self.path.write_text(json.dumps({"households": {"home": {"members": [{"name": "Anna"}]}}}),
                             encoding="utf-8")
        import os
        os.utime(self.path, (1, 1))  # force a different mtime
        self.assertEqual([m["name"] for m in self.store.members("home")], ["Anna"])
        self.path.write_text("{nem json", encoding="utf-8")
        os.utime(self.path, (2, 2))
        self.assertEqual(self.store.members("home"), [])

    def test_render(self):
        self.store.remember("home", "Anna", today=DAY)  # only heard of
        self.store.remember("home", "Peti", "Anna öccse", 7, "szereti a dínókat", "introduced", today=DAY)
        self.store.remember("home", "Peti", fact="van egy kutyája", today=DAY)
        self.assertEqual(core.render(self.store.members("home"), DAY),
                         "- Peti: Anna öccse, 7 éves, szereti a dínókat; hallottam: van egy kutyája\n"
                         "- (csak hallottam róla, még nem mutatkozott be) Anna")

    def test_hearsay_never_overrides_an_introduction(self):
        self.store.remember("home", "Anna", "Peti nővére", 9, source="introduced", today=DAY)
        ok, text = self.store.remember("home", "Anna", "Peti húga", 5, "szereti a lovakat", today=DAY)
        self.assertTrue(ok)
        [anna] = self.store.members("home")
        self.assertEqual((anna["relation"], anna["age"], anna["source"]), ("Peti nővére", 9, "introduced"))
        self.assertEqual(anna["heard"], ["szereti a lovakat"])
        self.assertIn("ismerős", text)

    def test_introduction_upgrades_and_confirms_hearsay(self):
        ok, text = self.store.remember("home", "anna", "Peti húga", 5, "szereti a lovakat", today=DAY)
        self.assertIn("csak hallottam", text)
        self.assertEqual(self.store.members("home")[0]["source"], "heard")
        self.store.remember("home", "Anna", "Peti nővére", 9, "szereti a lovakat", "introduced", today=DAY)
        [anna] = self.store.members("home")
        self.assertEqual((anna["name"], anna["source"], anna["relation"], anna["age"]),
                         ("Anna", "introduced", "Peti nővére", 9))
        self.assertEqual(anna["facts"], ["szereti a lovakat"])
        self.assertNotIn("heard", anna)
        self.assertEqual(self.store.remember("home", "Zoli", source="bogus", today=DAY)[1][:30],
                         "Megjegyeztem, de csak hallotta")

    def test_old_entries_without_source_count_as_acquaintances(self):
        self.assertEqual(core.level({"name": "Peti"}), "introduced")


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = str(Path(self.tmp.name) / "family.json")
        self.logger = Mock()
        self.households = Mock()
        self.households.device_info.return_value = ({}, "home", {}, {})
        self.register = Mock(return_value=lambda func: func)
        modules = {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.logger),
            "core": SimpleNamespace(households=self.households),
            "plugins_func.register": SimpleNamespace(
                Action=SimpleNamespace(RESPONSE="resp"),
                ActionResponse=lambda *args: args,
                ToolType=SimpleNamespace(SYSTEM_CTL="ctl"),
                register_function=self.register,
            ),
            "offline_family": SimpleNamespace(family_core=core),
            "offline_family.family_core": core,
        }
        spec = importlib.util.spec_from_file_location("offline_family.family_memory", patch_path("family_memory"))
        self.plugin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.plugin)
        self.config = {
            "plugins": {"family_memory": {"file": self.file}},
            "selected_module": {"Intent": "function_call"},
            "Intent": {"function_call": {"functions": ["family_memory"]}},
        }
        self.conn = SimpleNamespace(common_config=self.config, config={}, headers={"device-id": "robot"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_remember_speaks_reply_and_prompt_block_lists_person(self):
        self.register.assert_called_once_with("family_memory", self.plugin.DESC, "ctl")
        self.assertEqual(self.plugin.prompt_block(self.config, "robot"), "")
        action, status, spoken = self.plugin.family_memory(
            self.conn, action="remember", name="Peti", age=7, reply="Szia, Peti! Megjegyeztem.",
            source="introduced")
        self.assertEqual((action, spoken), ("resp", "Szia, Peti! Megjegyeztem."))
        self.assertIn("Peti", status)
        self.households.device_info.assert_called_with(self.config, "robot")
        self.assertIn("- Peti: ", self.plugin.prompt_block(self.config, "robot"))

    def test_follow_up_is_armed_only_after_a_save(self):
        armed = []
        fake = SimpleNamespace(arm=lambda conn, text, delay=None: armed.append((text, delay)))
        self.config["plugins"]["family_memory"]["follow_up_ms"] = 3000
        with patch.dict(sys.modules, {"core.utils": SimpleNamespace(follow_up=fake), "core.utils.follow_up": fake}):
            self.plugin.family_memory(self.conn, name="Peti", reply="Szia!", follow_up="Hány éves vagy?")
            self.plugin.family_memory(self.conn, action="forget", name="Senki", follow_up="Ki az?")
            self.plugin.family_memory(self.conn, name="Anna")
        self.assertEqual(armed, [("Hány éves vagy?", 3000)])

    def test_failure_speaks_status_not_reply(self):
        _, status, spoken = self.plugin.family_memory(self.conn, action="forget", name="Senki", reply="Kész!")
        self.assertEqual(spoken, status)
        self.assertIn("nem ismerem", spoken)

    def test_storage_error_is_spoken_gently(self):
        self.plugin._stores.clear()
        with patch.object(core.FamilyStore, "remember", side_effect=OSError("disk")):
            _, _, spoken = self.plugin.family_memory(self.conn, name="Peti", reply="Megjegyeztem!")
        self.assertEqual(spoken, "Most nem sikerült megjegyeznem, bocsi.")

    def test_unknown_device_uses_default_household_and_disabled_tool_gives_none(self):
        self.households.enabled.return_value = False
        self.households.device_info.return_value = None
        self.plugin.family_memory(self.conn, name="Zoli")
        data = json.loads(Path(self.file).read_text(encoding="utf-8"))
        self.assertIn("default", data["households"])
        self.config["Intent"]["function_call"]["functions"] = []
        self.assertIsNone(self.plugin.prompt_block(self.config, "robot"))


class TemplateTests(unittest.TestCase):
    def render(self, **kw):
        from jinja2 import Template

        text = (ROOT / "prompts" / "agent-prompt.txt").read_text(encoding="utf-8")
        return Template(text).render(base_prompt="Always answer in Hungarian.", language="magyar",
                                     emoji_enabled=True, current_time="", today_date="", today_weekday="",
                                     dynamic_context="", **kw)

    def test_family_block(self):
        self.assertNotIn("<family>", self.render())            # tool off / old callers
        self.assertNotIn("<family>", self.render(family=None))
        empty = self.render(family="")
        self.assertIn("<family>", empty)
        self.assertIn("do not know the people of this home yet", empty)
        known = self.render(family="- Peti: 7 éves")
        self.assertIn("<people>\n- Peti: 7 éves\n</people>", known)
        self.assertNotIn("<people>\n", empty)
        self.assertIn("source introduced", known)
        self.assertIn("Mikrobi", known)


if __name__ == "__main__":
    unittest.main()
