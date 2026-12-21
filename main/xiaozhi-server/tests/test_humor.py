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
    def test_topics_match_word_starts(self):
        items = [dict(JOKES[0], id="j0005", setup="A góllövők edzenek.", topics=["foci"]),
                 dict(JOKES[1], id="j0006", punchline="Fut a ló.", topics=["állat"])]
        for item in items:
            item["_search"] = "\n".join(map(humor.fold, [*item["topics"], item["setup"], item["punchline"]]))
        hits, relaxed = humor._pool(items, None, None, "ló", None)
        self.assertFalse(relaxed)
        self.assertEqual([item["id"] for item in hits], ["j0006"])
        hits, relaxed = humor._pool(items, None, None, "GÓLLÖV", None)
        self.assertFalse(relaxed)
        self.assertEqual([item["id"] for item in hits], ["j0005"])
        self.assertTrue(humor._pool(items[:1], None, None, "ló", None)[1])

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
        self.assertEqual(self.pick(kind="riddles", topic="zöld"), ("r0001", False))
        self.assertTrue(self.pick(kind="riddles", topic="derült")[1])  # Explanation only.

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
        self.conn.sentence_id = "ask"
        result = self.plugin.get_riddle(self.conn, difficulty=1, topic="nincs")
        self.assertIs(result.action, self.plugin.Action.REQLLM)
        r = RIDDLES[0]
        self.assertEqual(result.response, r["question"])
        self.assertIn("No match", result.result)
        self.assertIn(r["question"], result.result)
        self.assertIn("No hints or answer this turn", result.result)
        self.assertIsNone(humor.riddle_context(self.conn, "ask"))
        secret = humor.riddle_context(self.conn, "guess")
        for part in ("SECRET", r["answer"], *r["accept"], *r["hints"], r["explanation"]):
            self.assertNotIn(part, result.result)
            self.assertIn(part, secret)
        self.assertLess(secret.index(r["hints"][0]), secret.index(r["hints"][1]))
        self.assertIn("Correct guess: praise and explain", secret)
        self.assertIn("encourage and offer the next hint", secret)
        self.assertIn("feladom, mondd meg, nem tudom", secret)
        self.assertIn("miss after both hints: reveal the answer and explain", secret)

    def test_riddle_is_local_replaced_and_expires(self):
        with patch.object(humor.time, "monotonic", return_value=100) as now:
            self.plugin.get_riddle(self.conn, difficulty=1)
            self.assertIsNone(humor.riddle_context(self.robot("cc:dd"), "guess"))
            self.plugin.get_riddle(self.conn, difficulty=2)
            secret = humor.riddle_context(self.conn, "guess")
            self.assertIn(RIDDLES[1]["explanation"], secret)
            self.assertNotIn(RIDDLES[0]["explanation"], secret)
            now.return_value += 15 * 60
            self.assertIsNone(humor.riddle_context(self.conn, "later"))
            self.assertIsNone(self.conn.active_riddle)

    def chat_connection(self, intent):
        from tests.test_llm_guard import make_connection

        module, conn = make_connection()
        with patch.dict(sys.modules, {"core.utils.voiceprint_provider": NS(UNKNOWN_SPEAKER_NAME="unknown")}):
            dialogue = importlib.import_module("core.utils.dialogue")
        module.Message, module.Action, module.humor = dialogue.Message, self.plugin.Action, humor
        conn.dialogue = dialogue.Dialogue()
        conn.dialogue.update_system_message("static<!-- dynamic -->context")
        conn.scope = self.conn.scope
        conn.scope.legacy = intent != "function_call"
        conn.intent_type = intent
        conn.features = {"emoji": False}
        conn.func_handler = Mock()
        conn.func_handler.get_functions.return_value = [self.plugin.RIDDLE]
        conn.tts.store_tts_text = Mock()
        conn.tts.tts_one_sentence = Mock()
        return conn

    def test_continue_chat_after_tool_history_is_removed(self):
        conn = self.chat_connection("intent_llm")
        result = self.plugin.get_riddle(conn, difficulty=1)
        # continue_chat keeps the spoken question but discards the tool message.
        conn.dialogue.put(NS(role="assistant", content=result.response, is_temporary=False, tool_calls=None))
        conn.llm.response.return_value = iter(["Segítek."])
        conn.chat("Segítesz?")
        messages = conn.llm.response.call_args.args[1]
        self.assertEqual(messages[0]["content"], "static")
        self.assertEqual(messages[1]["role"], "system")
        for part in (RIDDLES[0]["answer"], *RIDDLES[0]["accept"], *RIDDLES[0]["hints"]):
            self.assertIn(part, messages[1]["content"])
        self.assertNotIn("SECRET", str(conn.dialogue.get_llm_dialogue()))

    def test_function_call_spoken_fallback(self):
        def interrupted():
            yield "Mi ", None
            raise TimeoutError

        for mode in ("error", "stream_error", "empty", "blank", "success"):
            with self.subTest(mode=mode):
                conn = self.chat_connection("function_call")
                result = self.plugin.get_riddle(conn, difficulty=1)
                call = dict(id="one", name="get_riddle", arguments="{}")
                llm = conn.llm.response_with_functions
                if mode == "error":
                    llm.side_effect = TimeoutError
                elif mode == "stream_error":
                    llm.return_value = interrupted()
                elif mode == "empty":
                    llm.return_value = iter([])
                else:
                    llm.return_value = iter([(result.response if mode == "success" else " ", None)])
                conn._handle_function_result([(result, call)], 0, current_sentence_id=conn.sentence_id)
                self.assertNotIn("SECRET", str(llm.call_args.args[1]))
                if mode == "success":
                    conn.tts.tts_one_sentence.assert_not_called()
                else:
                    expected = "zöld?" if mode == "stream_error" else result.response
                    conn.tts.tts_one_sentence.assert_called_once_with(
                        conn, "text", content_detail=expected, sentence_id=conn.sentence_id
                    )
                self.assertEqual(conn.dialogue.dialogue[-1].content, result.response)
                conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, result.response)
                self.assertIn("SECRET", humor.riddle_context(conn, "guess"))

    def test_humor_rule_requires_both_tools(self):
        from jinja2 import Template

        template = Template((Path(__file__).resolve().parents[1] / "prompts/agent-prompt.txt").read_text())
        conn = self.chat_connection("nointent")
        conn.config["prompt"] = "Test"
        conn.common_config, conn.headers = {}, {}
        conn.device_id, conn.client_ip = "aa:bb", ""
        conn.prompt_manager = Mock()
        conn.prompt_manager.build_enhanced_prompt.side_effect = lambda *a, **kw: template.render(**kw)
        both = {"tell_joke", "get_riddle"}
        for tools in (set(), {"tell_joke"}, {"tts_voice"}, both, both | {"tts_voice"}):
            with self.subTest(tools=tools), patch.dict(sys.modules, {"plugins_func.functions.family_memory": Mock()}):
                conn.func_handler = NS(server_plugin_executor=NS(has_tool=tools.__contains__)) if tools else None
                conn._init_prompt_enhancement()
                self.assertEqual("tell_joke" in conn.prompt, both <= tools)
                self.assertEqual("get_riddle" in conn.prompt, both <= tools)
                if "tts_voice" in tools:
                    self.assertIn(f"{7 if both <= tools else 6}. Voice changes", conn.prompt)
                else:
                    self.assertNotIn("Voice changes", conn.prompt)
