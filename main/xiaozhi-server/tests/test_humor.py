"""Offline catalog, device history and server plugin tests."""

import asyncio
import importlib
import json
import random
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from core.agent_policy import AgentPolicy
from core.utils import humor


JOKES = [
    dict(id="j0001", setup="Hol a tű?", punchline="A párnán!", category="everyday",
         min_age=4, topics=["öltés"], quality=6),
    dict(id="j0002", setup="Ki csönget?", punchline="A postás.", category="everyday",
         min_age=7, topics=["levél"], quality=10),
    dict(id="j0003", setup="Ki tanul?", punchline="A bagoly.", category="school",
         min_age=10, topics=["könyv"], quality=8),
    dict(id="j0004", setup="Ki főz?", punchline="A szakács.", category="food",
         min_age=14, topics=["ebéd"], quality=9),
]
RIDDLES = [
    dict(id="r0001", question="Mi zöld?", answer="fű", accept=["a pázsit"],
         hints=["A kertben nő.", "Nyírni szokták."], explanation="Zöldek a fűszálak.",
         category="nature", min_age=4, topics=["rét"], quality=8, difficulty=1),
    dict(id="r0002", question="Mi kék?", answer="ég", accept=["az égbolt"],
         hints=["Nézz fel!", "Felhőket látsz rajta."], explanation="Derült időben kék az ég.",
         category="nature", min_age=7, topics=["időjárás"], quality=9, difficulty=2),
]


class CatalogTests(unittest.TestCase):
    def test_shipped_schema(self):
        for kind in ("jokes", "riddles"):
            with self.subTest(kind=kind):
                path = humor.ASSETS / f"{kind}_hu.json"
                humor.validate(kind, json.loads(path.read_text(encoding="utf-8")))

    def test_invalid_items(self):
        for invalid in (dict(id="r0002"), dict(answer=" "), dict(hints=["egy"]),
                        dict(quality=5), dict(min_age=5), dict(difficulty=True),
                        dict(category="school"), dict(topics=[""]), dict(accept=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                humor.validate("riddles", dict(version=1, items=[dict(RIDDLES[0], **invalid), RIDDLES[1]]))


class HumorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()
        assets = patch.object(humor, "ASSETS", self.assets)
        assets.start()
        self.addCleanup(assets.stop)
        for kind, items in (("jokes", JOKES), ("riddles", RIDDLES)):
            (self.assets / f"{kind}_hu.json").write_text(json.dumps(dict(version=1, items=items)))
        for cache in (humor._catalog, humor._history, humor._round):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        self.conn = self.robot("aa:bb")
        self.path = self.root / "humor.json"

    def robot(self, device):
        scope = NS(device_id=device, path=self.root.joinpath, policy=AgentPolicy(), current=lambda: True)
        return NS(scope=scope, device_id="ignored", config={"selected_module": {"Intent": "I"}, "Intent": {"I": {}}})

    def pick(self, conn=None, kind="jokes", **filters):
        item, relaxed = humor.pick(conn or self.conn, kind, rng=random.Random(9), **filters)
        return item and item["id"], relaxed

    def test_filters_and_relaxation(self):
        for term in ("OLTES", "tU", "PÁRNAN"):
            self.assertEqual(self.pick(topic=term), ("j0001", False))
        self.assertEqual(self.pick(category="school"), ("j0003", False))
        self.assertEqual(self.pick(age=14, category="food"), ("j0004", False))
        self.assertTrue(self.pick(category="food")[1])
        self.assertEqual(self.pick(category="school", topic="levél"), ("j0003", True))
        self.assertEqual(self.pick(category="animals", topic="levél", age=6), ("j0001", True))
        self.assertEqual(self.pick(age=3), (None, False))
        self.assertEqual(self.pick(kind="riddles", difficulty=2, topic="EG"), ("r0002", False))
        self.assertEqual(self.pick(kind="riddles", difficulty=2, age=4), (None, False))
        self.assertEqual(self.pick(kind="riddles", difficulty=1, topic="égbolt"), ("r0001", True))

    def test_seeded_quality_weights(self):
        # Seed 9 draws 0.463, between 6/16 (weighted) and 1/2 (uniform).
        self.assertEqual(self.pick(category="everyday"), ("j0002", False))

    def test_concurrent_draws_then_least_recent(self):
        with ThreadPoolExecutor(2) as pool:
            picks = list(pool.map(lambda _: self.pick(category="everyday")[0], range(2)))
        self.assertEqual(set(picks), {"j0001", "j0002"})
        first, second = json.loads(self.path.read_text())["aa:bb"]["jokes"]
        self.assertEqual(self.pick(category="everyday")[0], first)
        self.assertEqual(self.pick(category="everyday")[0], second)

    def test_full_pool_larger_than_recent_window(self):
        draws = [self.pick(age=14)[0] for _ in range(9)]
        for start in (0, 4):
            self.assertEqual(len(set(draws[start:start + 4])), 4)
            self.assertEqual(draws[start + 4], draws[start])
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["jokes"], draws[-2:])

    def test_large_catalog_caps_history_at_150(self):
        items = [dict(JOKES[0], id=f"j{i:04}") for i in range(300)]
        (self.assets / "jokes_hu.json").write_text(json.dumps(dict(version=1, items=items)))
        with patch.object(humor, "atomic_json") as write:
            draws = [self.pick()[0] for _ in range(155)]
        self.assertEqual(len(set(draws)), len(draws))
        self.assertEqual(write.call_args.args[1]["aa:bb"]["jokes"], draws[-150:])

    def test_history_write_failure_keeps_playing(self):
        with patch.object(humor, "atomic_json", side_effect=OSError), self.assertLogs(humor.log, "ERROR"):
            self.assertEqual(self.pick(category="everyday")[0], "j0002")
        self.assertEqual(self.pick(category="everyday")[0], "j0001")

    def test_device_and_kind_isolation_across_restart(self):
        self.pick(category="everyday")
        self.pick(kind="riddles", difficulty=1)
        self.assertEqual(json.loads(self.path.read_text()),
                         {"aa:bb": {"jokes": ["j0002"], "riddles": ["r0001"]}})
        humor._history.cache_clear()
        humor._round.cache_clear()
        self.assertEqual(self.pick(self.robot("cc:dd"), category="everyday")[0], "j0002")
        self.assertEqual(self.pick(self.robot("AA-BB"), category="everyday")[0], "j0001")
        self.pick(category="school")
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["jokes"], ["j0001", "j0003"])

    def test_demo_memory_only(self):
        with patch.object(humor, "atomic_json") as write:
            for device in ("demo-first", "demo-second"):
                demo = NS(lease=NS(device=device))
                self.assertEqual(self.pick(demo, category="everyday")[0], "j0002")
                self.assertEqual(self.pick(NS(device_id=device), category="everyday")[0], "j0001")
            write.assert_not_called()

    def test_broken_catalog_cached_and_isolated(self):
        (self.assets / "jokes_hu.json").write_text('{"version":1,"items":[{}]}')
        with self.assertLogs(humor.log, "ERROR") as errors:
            for _ in range(2):
                response = self.plugin.tell_joke(self.conn)
                self.assertIs(response.action, self.plugin.Action.RESPONSE)
                self.assertTrue(response.response)
        self.assertEqual(len(errors.records), 1)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.pick(kind="riddles", difficulty=1)[0], "r0001")

    @classmethod
    def setUpClass(cls):
        # Use the real registry without loading a deployment's data/.config.yaml.
        with patch.dict(sys.modules, {"config.logger": NS(setup_logging=Mock)}):
            cls.plugin = importlib.import_module("plugins_func.functions.humor")
            cls.executor = importlib.import_module("core.providers.tools.server_plugins").ServerPluginExecutor

    def test_local_tools_without_grants(self):
        executor = self.executor(self.conn)
        tools = executor.get_tools()
        for name in ("tell_joke", "get_riddle"):
            self.assertIn(name, tools)
            self.assertLess(len(tools[name].description["function"]["description"]), 300)
            self.assertFalse(self.conn.scope.policy.allows("device_mcp", name))
            self.assertFalse(AgentPolicy(demo=True).allows("server_plugin", name))
        result = asyncio.run(executor.execute(self.conn, "tell_joke", {"age": 4}))
        self.assertIs(result.action, self.plugin.Action.RESPONSE)
        self.assertEqual(result.response, "Hol a tű?\nA párnán!")

    def test_relaxed_joke_informs_dialogue(self):
        result = self.plugin.tell_joke(self.conn, category="school", topic="nincs")
        self.assertIn("No match", result.result)
        self.assertTrue(result.response.endswith("Ki tanul?\nA bagoly."))

    def test_riddle_secret_and_spoken_fallback(self):
        result = self.plugin.get_riddle(self.conn, difficulty=1, topic="nincs")
        self.assertIs(result.action, self.plugin.Action.REQLLM)
        r = RIDDLES[0]
        self.assertEqual(result.response, r["question"])
        for part in ("No match", r["question"], "SECRET", r["answer"], *r["accept"], *r["hints"], r["explanation"]):
            self.assertIn(part, result.result)
        self.assertLess(result.result.index(r["hints"][0]), result.result.index(r["hints"][1]))
