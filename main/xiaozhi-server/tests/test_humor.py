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
from unittest.mock import AsyncMock, Mock, patch

from core import voiceid
from core.agent_policy import AgentPolicy
from core.utils import humor
from plugins_func.functions import family_core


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
        hits, relaxed = humor._pool(items, None, 7, "ló", None)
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
                items = humor.validate(kind, json.loads(path.read_text(encoding="utf-8")))
                if kind == "riddles":
                    for item in items:
                        for guess in [item["answer"], *item["accept"]]:
                            self.assertTrue(humor.correct_guess(item, guess), item["id"])

    def test_invalid_items(self):
        for invalid in (dict(id="r0002"), dict(answer=" "), dict(hints=["egy"]),
                        dict(quality=5), dict(min_age=5), dict(difficulty=True),
                        dict(category="school"), dict(topics=[""]), dict(accept=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                humor.validate("riddles", dict(version=1, items=[dict(RIDDLES[0], **invalid), RIDDLES[1]]))

    def test_szaloncukor_clue(self):
        data = json.loads((humor.ASSETS / "riddles_hu.json").read_text())
        item = next(r for r in data["items"] if r["id"] == "r0233")
        self.assertEqual(item["answer"], "a szaloncukor")
        self.assertIn("csillogó papír", item["question"].lower())
        self.assertNotRegex(str(item), "üres|senki|sejt|visszacsavar")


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
        self.family = family_core.configured_store(self.conn.config)
        self.family.remember("home", "Ági", age=14)

    def robot(self, device):
        scope = NS(device_id=device, path=self.root.joinpath, household="home", policy=AgentPolicy(), current=lambda: True)
        config = {"selected_module": {"Intent": "I"}, "Intent": {"I": {}},
                  "plugins": {"family_memory": {"file": str(self.root / "family.json")}}}
        return NS(scope=scope, device_id="ignored", config=config)

    def pick(self, conn=None, kind="jokes", **filters):
        item, relaxed, commit = humor.pick(conn or self.conn, kind, rng=random.Random(9), **filters)
        if commit:
            commit()
        return item and item["id"], relaxed

    def test_filters_and_relaxation(self):
        for term in ("OLTES", "tU", "PÁRNAN"):
            self.assertEqual(self.pick(topic=term), ("j0001", False))
        self.assertEqual(self.pick(category="school"), ("j0003", False))
        self.assertEqual(self.pick(age=14, category="food"), ("j0004", False))
        self.assertTrue(self.pick(category="food", age=10)[1])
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

    def test_only_committed_jokes_affect_history(self):
        first = self.plugin.tell_joke(self.conn, category="everyday")
        second = self.plugin.tell_joke(self.conn, category="everyday")
        self.assertNotEqual(first.response, second.response)
        self.assertFalse(self.path.exists())
        self.assertFalse(humor.turn_tools(self.conn, "Még egyet"))
        second.commit()
        told = json.loads(self.path.read_text())["aa:bb"]["jokes"]
        self.assertEqual(told, ["j0001" if "párnán" in second.response else "j0002"])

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
                demo = NS(lease=NS(device=device), config=self.conn.config, voice_household="home")
                self.assertEqual(self.pick(demo, category="everyday")[0], "j0002")
                demo.device_id = device
                self.assertEqual(self.pick(demo, category="everyday")[0], "j0001")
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
        with patch.dict(sys.modules, {
            "config.logger": NS(setup_logging=Mock),
            "core.utils.voiceprint_provider": NS(UNKNOWN_SPEAKER_NAME="unknown"),
            "core.handle.helloHandle": Mock(), "core.handle.reportHandle": Mock(),
            "core.handle.sendAudioHandle": NS(send_stt_message=AsyncMock()),
            "core.utils.util": Mock(get_system_error_response=lambda config: "Generic error"),
            "plugins_func.functions.hass_init": Mock(_devices_text=Mock(return_value="")),
            "plugins_func.functions.play_music": Mock(initialize_music_handler=Mock(return_value={"music_file_names": []})),
        }):
            cls.plugin = importlib.import_module("plugins_func.functions.humor")
            cls.executor = importlib.import_module("core.providers.tools.server_plugins").ServerPluginExecutor
            cls.dialogue = importlib.import_module("core.utils.dialogue")
            cls.handler = importlib.import_module("core.handle.intentHandler")
            cls.provider = importlib.import_module("core.providers.intent.intent_llm.intent_llm").IntentProvider

    def test_local_tools_without_grants(self):
        executor = self.executor(self.conn)
        tools = executor.get_tools()
        for name in humor.HUMOR_TOOLS:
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

    def test_listener_age_caps_both_tools(self):
        self.conn.voice_household = "unknown"
        self.conn.current_speaker = "Ági"  # Display text alone is untrusted.
        for age in (None, 14):
            self.assertEqual(self.pick(age=age, category="food"), ("j0001", True))
            self.assertEqual(self.pick(kind="riddles", age=age, difficulty=2), (None, False))
        self.conn.voice_household = "home"
        self.family.remember("home", "Bori", age=7)
        self.family.remember("other", "Jani", age=4)
        self.assertEqual(self.pick(kind="riddles", difficulty=2), ("r0002", False))
        self.assertTrue(self.pick(category="school", age=14)[1])
        self.assertEqual(self.pick(kind="riddles", age=4, difficulty=2), (None, False))
        speaker = voiceid.VoiceTurn({"household": "home"}, NS(name="agi", level="sure"), None, 0, "")
        executor = self.executor(self.conn)
        args = {"category": "food", "age": 14, "_speaker": speaker}
        for level, home, expected in (("sure", "home", True), ("probable", "home", False),
                                      ("sure", "other", False)):
            speaker.decision.level, speaker.row["household"] = level, home
            response = asyncio.run(executor.execute(self.conn, "tell_joke", args, speaker=speaker))
            self.assertEqual("szakács" in response.response, expected)
        response = asyncio.run(executor.execute(self.conn, "tell_joke", args))
        self.assertNotIn("szakács", response.response)
        self.assertEqual(humor.listener_age(self.conn, NS(speaker_id="1", name="Ági")), 14)

    def test_judge_articles_filler_accents_and_noise(self):
        for guess in ("FŰ!", "Szerintem a fu", "az a PÁZSIT lehet", "Egy pazst", "pázsitt", "pázsit?"):
            self.assertTrue(humor.correct_guess(RIDDLES[0], guess), guess)
        for guess in ("füst", "tű", "az", "pázsitfű", "fűrész", ""):
            self.assertFalse(humor.correct_guess(RIDDLES[0], guess), guess)
        self.assertTrue(humor.correct_guess(RIDDLES[1], "szerintem az égboly"))

    def start_game(self, **kwargs):
        response = self.plugin.get_riddle(self.conn, difficulty=1, **kwargs)
        self.assertIs(response.action, self.plugin.Action.RESPONSE)
        response.commit()
        return response

    def move(self, action, guess=None):
        response = self.plugin.riddle_answer(self.conn, action, guess)
        self.assertIs(response.action, self.plugin.Action.REQLLM)
        response.commit()
        return response

    def assert_private(self, text, hints_seen=0):
        r = RIDDLES[0]
        for part in (r["answer"], *r["accept"], *r["hints"][hints_seen:], r["explanation"]):
            self.assertNotIn(part, str(text))

    def test_riddle_hints_then_miss(self):
        question = self.start_game(topic="nincs")
        self.assertTrue(question.response.endswith(RIDDLES[0]["question"]))
        self.assert_private((question.result, question.response))
        for index, hint in enumerate(RIDDLES[0]["hints"]):
            wrong = self.move("guess", "kő")
            self.assertIn("Wrong", wrong.result)
            self.assert_private((wrong.result, wrong.response))
            self.assertEqual(self.conn.active_riddle.wrong_after_hints, 0)
            response = self.move("hint")
            self.assertEqual(response.response, hint)
            self.assertIn(hint, response.result)
            self.assert_private((response.result, response.response), index + 1)
            self.assertEqual(self.conn.active_riddle.hints_given, index + 1)
        empty = self.move("hint")
        self.assertIn("No hints left", empty.result)
        self.assert_private((empty.result, empty.response))
        self.assert_private(self.move("guess", " ").result)
        reveal = self.move("guess", "kő")
        self.assertIn(RIDDLES[0]["answer"], reveal.result)
        self.assertIn(RIDDLES[0]["explanation"], reveal.result)
        self.assertIsNone(self.conn.active_riddle)

    def test_correct_give_up_and_no_active_game(self):
        self.start_game()
        correct = self.move("guess", "a pázsit")
        self.assertIn("Correct", correct.result)
        self.assertIn(RIDDLES[0]["explanation"], correct.result)
        self.assertIsNone(self.conn.active_riddle)
        self.assertEqual(humor.turn_tools(self.conn, "másikat"), {"get_riddle"})
        self.start_game()
        give_up = self.move("give_up")
        for part in ("fű", RIDDLES[0]["explanation"]):
            self.assertIn(part, give_up.result)
            self.assertIn(part, give_up.response)
        self.assertIsNone(self.conn.active_riddle)
        inactive = self.plugin.riddle_answer(self.conn, "give_up")
        self.assert_private((inactive.result, inactive.response))

    def test_riddle_is_local_replaced_and_expires(self):
        with patch.object(humor.time, "monotonic", return_value=100) as now:
            self.start_game()
            self.assertFalse(humor.turn_tools(self.robot("cc:dd"), "segíts"))
            pending = self.plugin.riddle_answer(self.conn, "give_up")
            self.plugin.get_riddle(self.conn, difficulty=2).commit()
            self.assertFalse(pending.commit())
            self.assertEqual(self.conn.active_riddle.item["id"], "r0002")
            self.assertEqual(self.conn.active_riddle.started, 100)
            now.return_value += 15 * 60
            self.assertFalse(humor.turn_tools(self.conn, "segíts"))
            self.assertIsNone(self.conn.active_riddle)

    def chat_connection(self, intent="function_call"):
        from tests.test_llm_guard import make_connection

        module, conn = make_connection()
        module.Message, module.Action = self.dialogue.Message, self.plugin.Action
        conn.dialogue = self.dialogue.Dialogue()
        conn.dialogue.update_system_message("static<!-- dynamic -->context")
        conn.scope = self.conn.scope
        conn.scope.legacy = intent != "function_call"
        conn.device_id = conn.scope.device_id
        conn.config.update(self.conn.config)
        conn.intent_type = intent
        conn.features = {"emoji": False}
        conn.func_handler = Mock()
        conn.func_handler.get_functions.return_value = [
            {"function": {"name": "story_tempo"}}, self.plugin.JOKE, self.plugin.RIDDLE, self.plugin.ANSWER,
        ]
        conn.tts.store_tts_text = Mock()
        conn.tts.tts_one_sentence = Mock()
        conn.active_riddle = conn.last_humor = None
        return conn

    def test_stale_worker_cannot_commit(self):
        conn = self.chat_connection()
        sid = conn.sentence_id
        conn.sentence_id = "new"
        result = self.plugin.get_riddle(conn, difficulty=1)
        self.assertIsNone(conn.active_riddle)
        self.assertFalse(self.path.exists())
        conn._handle_function_result([(result, {"name": "get_riddle"})], 0, current_sentence_id=sid)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        self.assertFalse(self.path.exists())
        conn.tts.tts_one_sentence.assert_not_called()
        self.plugin.get_riddle(conn, difficulty=1).commit()
        conn.client_abort = True
        for action in ("hint", "give_up"):
            result = self.plugin.riddle_answer(conn, action)
            conn._handle_function_result([(result, {})], 0, current_sentence_id=conn.sentence_id)
        self.assertEqual(conn.active_riddle.hints_given, 0)
        conn.llm.response_with_functions.assert_not_called()

    def test_close_retires_pending_riddle(self):
        conn = self.chat_connection()
        self.plugin.get_riddle(conn, difficulty=1).commit()
        pending = self.plugin.get_riddle(conn, difficulty=2)
        conn.stop_event = conn.timeout_task = conn.websocket = conn.asr = conn.executor = None
        conn.clear_queues = Mock()
        conn.func_handler.cleanup = conn.tts.close = AsyncMock()
        asyncio.run(conn.close())
        conn._handle_function_result([(pending, {})], 0, current_sentence_id=conn.sentence_id)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["riddles"], ["r0001"])

    def test_open_question_then_model_echo_does_not_leak(self):
        from tests.test_barge_in import tool

        conn = self.chat_connection()
        llm = conn.llm.response_with_functions
        llm.return_value = iter([(None, [tool("get_riddle", '{"difficulty":1}')])])

        async def invoke(conn, data, speaker):
            return await self.executor(conn).execute(conn, data["name"], json.loads(data["arguments"]), speaker)

        async def play():
            conn.loop = asyncio.get_running_loop()
            conn.func_handler.handle_llm_function_call.side_effect = invoke
            await asyncio.to_thread(conn.chat, "Kérek egy találós kérdést.")

        asyncio.run(play())
        llm.assert_called_once()
        question = RIDDLES[0]["question"]
        conn.tts.tts_one_sentence.assert_called_once_with(
            conn, "text", content_detail=question, sentence_id=conn.sentence_id
        )
        self.assertEqual(conn.dialogue.dialogue[-1].content, question)
        self.assertEqual(conn.active_riddle.item["id"], "r0001")
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["riddles"], ["r0001"])
        llm.side_effect = lambda sid, messages, functions: iter([(str(messages), None)])
        conn.chat("Mennyi az idő?")
        self.assert_private(llm.call_args)
        self.assert_private([getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue])
        self.assert_private(conn.dialogue.get_llm_dialogue())
        self.assertIn("riddle_answer", llm.call_args.args[1][1]["content"])

    def test_turn_schemas_rule_and_story_continuation(self):
        conn = self.chat_connection()
        llm = conn.llm.response_with_functions
        llm.side_effect = lambda *a, **kw: iter([("Rendben.", None)])

        def check(text, *expected):
            conn.chat(text)
            schemas = llm.call_args.kwargs["functions"]
            self.assertEqual({s["function"]["name"] for s in schemas}, {"story_tempo", *expected})
            messages = llm.call_args.args[1]
            self.assertEqual(messages[0]["content"], "static")
            context = messages[1]["content"]
            self.assertEqual("Jokes/riddles" in context, bool(expected))
            for name in humor.HUMOR_TOOLS:
                self.assertEqual(name in context, name in expected)
            self.assertNotIn("Jokes/riddles", str(conn.dialogue.get_llm_dialogue()))

        for text in ("Milyen idő lesz?", "Még egyet!", "Másikat", "Egy vicces történet volt."):
            check(text)
        check(json.dumps({"speaker": "Vicc", "content": "Hány óra van?"}))
        for text in ("Mondj egy viccet!", "Nevettess meg!", "Mondj valami vicceset!", "Viccelj!"):
            check(text, "tell_joke")
        for text in ("TALÁLÓS KÉRDÉS", "Rejtvényt kérek", "Egy fejtörőt!"):
            check(text, "get_riddle")
        self.plugin.tell_joke(conn).commit()
        check("Még egyet!", "tell_joke")
        check("Még egy viccet!", "tell_joke")
        self.plugin.tell_joke(conn).commit()
        check("Mesélj egy mesét!")
        check("Még egyet!")
        self.assertTrue(conn.story_active)
        check("Folytasd!")
        self.assertTrue(conn.story_active)
        self.plugin.get_riddle(conn, difficulty=1).commit()
        check("Másikat!", "get_riddle", "riddle_answer")
        check("Kérek egy kis segítséget", "riddle_answer")
        check("Mesélj egy mesét!", "riddle_answer")
        check("Még egyet!")
        check("Folytasd!")
        self.assertEqual(len(conn.func_handler.get_functions.return_value), 4)

    def test_prompts_leave_humor_to_the_turn(self):
        from jinja2 import Template

        root = Path(__file__).resolve().parents[1] / "prompts"
        for file in ("agent-prompt.txt", "isolated-robot-hu.txt"):
            prompt = (root / file).read_text()
            for name in (*humor.HUMOR_TOOLS, "humor_enabled"):
                self.assertNotIn(name, prompt)
        template = Template((root / "agent-prompt.txt").read_text())
        self.assertIn("6. Voice changes", template.render(tts_voice_enabled=True))
        self.assertNotIn("Voice changes", template.render(tts_voice_enabled=False))

    def test_tool_fallback_history_and_last(self):
        def interrupted(prefix):
            yield prefix, None
            raise TimeoutError

        fallback = "Mi zöld?"
        for depth in (0, 1):
            for prefix in (None, "", " ", "Mi ", "Segítek. ", fallback):
                with self.subTest(depth=depth, prefix=prefix):
                    conn = self.chat_connection()
                    llm = conn.llm.response_with_functions
                    if prefix is None:
                        llm.side_effect = TimeoutError
                    elif not prefix.strip():
                        llm.return_value = iter([(prefix, None)])
                    else:
                        llm.return_value = interrupted(prefix)
                    conn.chat("Segíts", depth=depth, current_sentence_id=conn.sentence_id, tool_fallback=fallback)
                    queued = list(conn.tts.tts_text_queue.queue)
                    speech = "".join(m.content_detail for m in queued if m.sentence_type == "middle")
                    self.assertEqual(speech, prefix or "")
                    remaining = fallback.removeprefix(speech)
                    if remaining:
                        conn.tts.tts_one_sentence.assert_called_once_with(
                            conn, "text", content_detail=remaining, sentence_id=conn.sentence_id
                        )
                    else:
                        conn.tts.tts_one_sentence.assert_not_called()
                    expected = speech + remaining
                    self.assertEqual(conn.dialogue.dialogue[-1].content, expected)
                    conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, expected)
                    edges = [m.sentence_type for m in queued if m.sentence_type != "middle"]
                    self.assertEqual(edges, ["first", "last"] if depth == 0 else [])

    def test_wrong_guess_followup_does_not_get_another_move(self):
        conn = self.chat_connection()
        self.plugin.get_riddle(conn, difficulty=1).commit()
        result = self.plugin.riddle_answer(conn, "guess", "kő")
        call = dict(id="one", name="riddle_answer", arguments='{"action":"guess","guess":"kő"}')
        llm = conn.llm.response_with_functions
        llm.return_value = iter([])
        conn._handle_function_result([(result, call)], 0, current_sentence_id=conn.sentence_id)
        self.assert_private(llm.call_args)
        self.assertNotIn("riddle_answer", str(llm.call_args.kwargs["functions"]))
        self.assertEqual(conn.dialogue.dialogue[-1].content, result.response)
        self.assertIsNotNone(conn.active_riddle)

    def test_tool_fallback_only_includes_speech_from_tool_stream(self):
        from tests.test_barge_in import tool

        def interrupted():
            yield None, [tool("direct_answer", '{"response":"Segítek.12345"}')]
            raise TimeoutError

        for stream, prefix in ((interrupted(), "Segítek."), (iter([("<tool_call>broken", None)]), "")):
            conn = self.chat_connection()
            conn.scope.legacy = True
            conn.llm.response_with_functions.return_value = stream
            conn.chat("Segíts", tool_fallback="Mi zöld?")
            self.assertEqual(conn.dialogue.dialogue[-1].content, prefix + "Mi zöld?")
            self.assertEqual(conn.tts.tts_text_queue.queue[-1].sentence_type, "last")

    def legacy_connection(self):
        conn = self.chat_connection("intent_llm")
        conn.executor = Mock()
        conn.intent = provider = self.provider.__new__(self.provider)
        provider.config = conn.config
        provider.llm = Mock()
        provider.promot = ""
        provider.CacheType = NS(INTENT="intent")
        provider.cache_manager = Mock()
        provider.cache_manager.get.return_value = None
        provider.history_count = 4
        return conn

    def legacy_call(self, conn, name, text, result):
        request = json.dumps({"function_call": {"name": name}})

        async def run():
            conn.loop = asyncio.get_running_loop()
            conn.func_handler.handle_llm_function_call = AsyncMock(side_effect=result)
            self.assertTrue(await self.handler.process_intent_result(conn, request, text))
            await asyncio.to_thread(conn.executor.submit.call_args.args[0])

        asyncio.run(run())

    def test_legacy_provider_signals_failure_and_speaks_fallback(self):
        for mode in ("error", "empty", "blank", "success"):
            with self.subTest(mode=mode):
                conn = self.legacy_connection()
                llm = conn.intent.llm.response_no_stream
                if mode == "error":
                    llm.side_effect = TimeoutError
                    self.assertEqual(asyncio.run(conn.intent.replyResult("x", "y")), "Generic error")
                    with self.assertRaises(TimeoutError):
                        asyncio.run(conn.intent.replyResult("x", "y", raise_on_error=True))
                else:
                    llm.return_value = {"empty": "", "blank": "  ", "success": "Rendben."}[mode]
                self.plugin.get_riddle(conn, difficulty=1).commit()
                result = self.plugin.riddle_answer(conn, "hint")
                self.legacy_call(conn, "riddle_answer", "Segíts!", lambda *a, **kw: result)
                expected = "Rendben." if mode == "success" else RIDDLES[0]["hints"][0]
                self.assertEqual(conn.dialogue.dialogue[-1].content, expected)
                conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, expected)
                self.assertEqual(conn.active_riddle.hints_given, 1)
                self.assert_private(llm.call_args, 1)

    def test_legacy_turn_ownership(self):
        for stale in (True, False):
            with self.subTest(stale=stale):
                conn = self.legacy_connection()

                def worker(*a, **kw):
                    if stale:
                        conn.sentence_id = "next"
                    return self.plugin.get_riddle(conn, difficulty=1)

                self.legacy_call(conn, "get_riddle", "Találós kérdést!", worker)
                conn.intent.llm.response_no_stream.assert_not_called()
                if stale:
                    conn.tts.tts_one_sentence.assert_not_called()
                    self.assertIsNone(conn.active_riddle)
                    self.assertFalse(self.path.exists())
                else:
                    self.assertEqual(conn.active_riddle.item["id"], "r0001")
                    self.assertEqual(conn.dialogue.dialogue[-1].content, RIDDLES[0]["question"])

    def test_legacy_gate_does_not_cache_humor_or_reuse_story_intent(self):
        conn = self.legacy_connection()
        provider = conn.intent
        llm = provider.llm.response_no_stream
        llm.return_value = '{"function_call":{"name":"continue_chat"}}'

        def detect():
            asyncio.run(provider.detect_intent(conn, [], "Még egyet!"))
            return llm.call_args.kwargs["system_prompt"]

        self.assertNotIn("tell_joke", detect())
        self.plugin.tell_joke(conn).commit()
        self.assertIn("tell_joke", detect())
        self.assertEqual(provider.cache_manager.get.call_count, 1)
        self.assertEqual(provider.cache_manager.set.call_count, 1)
        conn.last_humor = None
        self.assertNotIn("tell_joke", detect())
        self.plugin.get_riddle(conn, difficulty=1).commit()
        self.assertIn("riddle_answer", detect())
        self.assert_private(llm.call_args)

    def test_continue_chat_after_tool_history_is_removed(self):
        conn = self.legacy_connection()
        question = self.plugin.get_riddle(conn, difficulty=1)
        question.commit()
        conn.dialogue.put(self.dialogue.Message(role="assistant", content=question.response))
        conn.dialogue.put(self.dialogue.Message(role="tool", content="Wrong."))
        conn.intent.llm.response_no_stream.return_value = '{"function_call":{"name":"continue_chat"}}'
        asyncio.run(conn.intent.detect_intent(conn, conn.dialogue.dialogue, "Hány óra van?"))
        conn.llm.response.return_value = iter(["Kettő."])
        conn.chat("Hány óra van?")
        messages = conn.llm.response.call_args.args[1]
        self.assertFalse(any(m["role"] == "tool" for m in messages))
        self.assert_private(messages)
        self.assertEqual(conn.active_riddle.item["id"], "r0001")
