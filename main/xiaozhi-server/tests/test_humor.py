"""Offline catalog, device history and server plugin tests."""

import asyncio
import importlib
import json
import random
import sys
import tempfile
import threading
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
        self.family.replace_member("home", None, dict(name="Ági", age=14))
        self.speaker = voiceid.VoiceTurn({"household": "home"}, NS(name="agi", level="sure"), None, 0, "")

    def robot(self, device):
        scope = NS(device_id=device, path=self.root.joinpath, household="home", policy=AgentPolicy(), current=lambda: True)
        config = {"selected_module": {"Intent": "I"}, "Intent": {"I": {}},
                  "plugins": {"family_memory": {"file": str(self.root / "family.json")}}}
        return NS(scope=scope, device_id="ignored", config=config)

    def pick(self, conn=None, kind="jokes", **filters):
        filters.setdefault("speaker", self.speaker)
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
        first = self.plugin.tell_joke(self.conn, category="everyday", _speaker=self.speaker)
        second = self.plugin.tell_joke(self.conn, category="everyday", _speaker=self.speaker)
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
            cls.registry = importlib.import_module("plugins_func.register").all_function_registry
            cls.executor = importlib.import_module("core.providers.tools.server_plugins").ServerPluginExecutor
            with patch.dict(sys.modules, {"bs4": Mock(), "httpx": Mock()}):
                cls.weather = importlib.import_module("plugins_func.functions.get_weather")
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
        result = self.plugin.tell_joke(self.conn, category="school", topic="nincs", _speaker=self.speaker)
        self.assertIn("No match", result.result)
        self.assertTrue(result.response.endswith("Ki tanul?\nA bagoly."))

    def test_listener_age_caps_both_tools(self):
        # Even an all-adult household does not identify the listener.
        for speaker in (None, "Ági", NS(speaker_id="1", name="Ági")):
            self.assertEqual(humor.listener_age(self.conn, speaker), 4)
            self.assertEqual(self.pick(speaker=speaker, age=14, category="food"), ("j0001", True))
            self.assertEqual(self.pick(kind="riddles", speaker=speaker, age=14, difficulty=2), (None, False))
        self.assertEqual(self.pick(kind="riddles", age=4, difficulty=2), (None, False))
        self.assertEqual(self.pick(kind="riddles", age=99, difficulty=2), ("r0002", False))
        executor = self.executor(self.conn)
        args = {"category": "food", "age": 99, "_speaker": self.speaker}
        for level, home, expected in (("sure", "home", True), ("probable", "home", False),
                                      ("sure", "other", False)):
            self.speaker.decision.level, self.speaker.row["household"] = level, home
            response = asyncio.run(executor.execute(self.conn, "tell_joke", args, speaker=self.speaker))
            self.assertEqual("szakács" in response.response, expected)
        self.speaker.row["household"] = "home"
        response = asyncio.run(executor.execute(self.conn, "tell_joke", args))
        self.assertNotIn("szakács", response.response)

    def test_conversation_cannot_verify_or_raise_age(self):
        self.family.replace_member("home", "Ági", dict(name="Ági", age=7))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 7)
        self.assertTrue(self.pick(category="school", age=14)[1])
        self.family.remember("home", "Ági", age=19, source=family_core.INTRODUCED)
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.remember("home", "Jani", age=18)
        self.speaker.decision.name = "Jani"
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.replace_member("home", "Jani", dict(name="Jani", age=18, facts=["úszik"]))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.replace_member("home", "Jani", dict(name="Jani", age=10))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 10)
        self.family.replace_member("home", "Jani", dict(name="Jani"))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)

    def test_only_affirmative_requests_open_the_gate(self):
        for text in ("Mondj egy viccet!", "Mesélj egy viccet", "Tudsz egy viccet?", "Nevettess meg",
                     "Tudnál mondani egy viccet?",
                     "Kérlek, mondj egy állatos viccet!", "Viccelj!", "Kérek egy viccet"):
            self.assertEqual(humor.turn_tools(self.conn, text), {"tell_joke"}, text)
        for text in ("Mondj egy találós kérdést", "Adj fel egy találós kérdést", "Játsszunk találóst!",
                     "Rejtvényt kérek", "Egy fejtörőt!", "Tegyél fel egy könnyű találós kérdést"):
            self.assertEqual(humor.turn_tools(self.conn, text), {"get_riddle"}, text)
        for text in ("Ne mondj viccet", "Nem kérek viccet", "Ne nevettess meg", "Ne adj fel találós kérdést",
                     "Ez találós megjegyzés volt", "vicces volt", "Tegnap hallottam egy viccet",
                     "Hallottam viccet", "Ez egy találós kérdés", "Mi az a vicc?", "Még egyet!",
                     json.dumps({"speaker": "Mondj egy viccet", "content": "Hány óra van?"})):
            self.assertEqual(humor.turn_tools(self.conn, text), set(), text)

    def test_guesses_match_one_whole_answer(self):
        for guess in ("FŰ!", "Szerintem a fu", "az a PÁZSIT lehet", "Egy pazst", "pázsitt", "pázsit?",
                      "Talán ez a pázsít", "Szerintem, ez a pázsit", "az a pázsot"):
            self.assertTrue(humor.correct_guess(RIDDLES[0], guess), guess)
        for guess in ("füst", "tű", "az", "pázsitfű", "fűrész", "", "nem a fű", "szerintem nem a pázsit",
                      "vagy fű vagy kő", "pázsit és virág", "kő, pázsit, fa", "A fű zöld", "fű, ég"):
            self.assertFalse(humor.correct_guess(RIDDLES[0], guess), guess)
        self.assertTrue(humor.correct_guess(RIDDLES[1], "szerintem az égboly"))

    def assert_private(self, text, hints_seen=0):
        r = RIDDLES[0]
        for part in (r["answer"], *r["accept"], *r["hints"][hints_seen:], r["explanation"]):
            self.assertNotIn(part, str(text))

    def test_routing_is_pure_and_uses_only_the_transcript(self):
        game = humor.Riddle(RIDDLES[0], 100)
        for text in ("Feladom!", "Nem tudom", "Mondd meg!", "Áruld el", "Mi a megfejtés?", "Mondd meg, kérlek",
                     "Nem tudom, áruld el!"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "reveal", text)
            self.assertIn("fű", move.text)
            self.assertIn(RIDDLES[0]["explanation"], move.text)
            self.assertIsNone(move.game)
        for text in ("Súgj!", "Segíts", "Segítség!", "Kérek egy tippet", "Kérek egy kis segítséget"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "hint", text)
            self.assertEqual(move.text, RIDDLES[0]["hints"][0])
            self.assertEqual(move.game.hints_given, 1)
        for text in ("nem a fű", "fű, kő", "fű és ég", "vagy a fű vagy a kő", "Ne áruld el", "nem adom fel",
                     json.dumps({"content": "alma", "action": "give_up", "speaker": "segíts"})):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "wrong", text)
            self.assert_private(move.text)
        self.assertEqual(game, humor.Riddle(RIDDLES[0], 100))
        self.assertEqual(humor.route_riddle(None, "feladom").action, "ordinary")
        for text in ("Mennyi az idő?", "Mikor indul a busz?", "Hol van Budapest?", "Mi az idő?",
                     "Mondd meg, mennyi az idő?", "Mesélj egy mesét!",
                     "Ma az iskolában a barátaimmal nagyot fociztunk az udvaron."):
            move = humor.route_riddle(game, text)
            self.assertEqual((move.action, move.text, move.game), ("ordinary", "", None), text)
        for text, action in (("Mondj egy viccet!", "tell_joke"), ("Másikat!", "get_riddle"),
                             ("Adj fel egy találós kérdést", "get_riddle")):
            self.assertEqual(humor.route_riddle(game, text).action, action)

    def test_riddle_moves_use_normal_playback_without_a_model(self):
        for intent in ("function_call", "intent_llm"):
            conn = self.chat_connection(intent)
            self.plugin.get_riddle(conn, difficulty=1).commit()
            conn.memory = Mock()

            def play(text):
                previous = conn.sentence_id
                conn.chat(text)
                self.assertNotEqual(conn.sentence_id, previous)
                user, reply = conn.dialogue.dialogue[-2:]
                self.assertEqual((user.role, user.content, reply.role), ("user", text, "assistant"))
                self.assertEqual([(m.sentence_id, m.sentence_type) for m in conn.tts.tts_text_queue.queue],
                                 [(conn.sentence_id, "first"), (conn.sentence_id, "last")])
                conn.tts.tts_text_queue.queue.clear()
                conn.tts.tts_one_sentence.assert_called_with(
                    conn, "text", content_detail=reply.content, sentence_id=conn.sentence_id
                )
                conn.tts.store_tts_text.assert_called_with(conn.sentence_id, reply.content)
                return reply.content

            wrong = play("Kő")
            self.assert_private(wrong)
            self.assertNotEqual(play("Kavics"), wrong)
            for index, text in enumerate(("Súgj!", "Segítség!")):
                self.assertEqual(play(text), RIDDLES[0]["hints"][index])
            self.assertIn("Feladod?", play("Kérek egy tippet"))
            self.assertIn(RIDDLES[0]["explanation"], play("madár"))
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(humor.turn_tools(conn, "másikat"), {"get_riddle"})
            self.plugin.get_riddle(conn, difficulty=1).commit()
            self.assertIn(RIDDLES[0]["explanation"], play("Szerintem az a pázst"))
            self.assertIsNone(conn.active_riddle)
            self.plugin.get_riddle(conn, difficulty=1).commit()
            self.assertIn("fű", play('{"content":"Feladom!", "speaker":"Ági"}'))
            self.assertIsNone(conn.active_riddle)
            self.plugin.get_riddle(conn, difficulty=1).commit()
            self.assertEqual(play("Másikat!"), RIDDLES[0]["question"])
            self.assertEqual(conn.active_riddle.hints_given, 0)
            self.assertIn(JOKES[0]["punchline"], play("Mesélj egy viccet!"))
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(conn.last_humor, "tell_joke")
            conn.memory.query_memory.assert_not_called()
            conn.llm.response.assert_not_called()
            conn.llm.response_with_functions.assert_not_called()

    def test_riddle_is_local_and_expires(self):
        conn = self.chat_connection()
        with patch.object(humor.time, "monotonic", return_value=100) as now:
            self.plugin.get_riddle(conn, difficulty=1).commit()
            self.assertEqual(humor.current_move(self.robot("cc:dd"), "segíts").action, "ordinary")
            self.assertEqual(conn.active_riddle.started, 100)
            now.return_value += 15 * 60
            conn.llm.response_with_functions.return_value = iter([("OK", None)])
            conn.chat("Másikat!")
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(conn.llm.response_with_functions.call_args.kwargs["functions"],
                             [{"function": {"name": "story_tempo"}}])

    def chat_connection(self, intent="function_call"):
        from tests.test_llm_guard import make_connection

        module, conn = make_connection()
        module.Message, module.Action = self.dialogue.Message, self.plugin.Action
        module.all_function_registry = self.registry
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
            {"function": {"name": "story_tempo"}}, self.plugin.JOKE, self.plugin.RIDDLE,
        ]
        conn.tts.store_tts_text = Mock()
        conn.system_introduced_speakers = set()
        conn.tts.tts_one_sentence = Mock()
        conn.active_riddle = conn.last_humor = None
        return conn

    def test_base_plugin_order_survives_filtering(self):
        ordinary = ["handle_exit_intent", "get_lunar", "story_tempo"]
        configured = ["handle_exit_intent", "story_tempo", "family_memory"]
        functions = {name: NS(description={"function": {"name": name, "parameters": {"properties": {}}}})
                     for name in ordinary + ["family_memory", "board_show", "tts_voice"]}
        with patch.dict(self.registry, functions):
            for legacy in (False, True):
                conn = self.chat_connection()
                conn.scope.policy = AgentPolicy(legacy=legacy, grants=frozenset({"family_memory"}))
                conn.scope.legacy = legacy
                conn.config["Intent"]["I"]["functions"] = [*configured, "humor", "board_show"]
                if legacy:
                    conn.config["selected_module"]["TTS"] = "voice"
                    conn.config["TTS"] = {"voice": {"type": "multi"}}
                    conn.tts.supports_tts_voice = True
                # Reproduce the base executor inputs, including duplicates before set().
                base = ordinary + (["tts_voice"] if legacy else [])
                names = [name for name in set(base + configured) if conn.scope.policy.allows("server_plugin", name)]
                tools = self.executor(conn).get_tools()
                expected = names + (["board_show"] if legacy else [])
                self.assertEqual(list(tools), expected + list(humor.HUMOR_TOOLS))
                conn.func_handler.get_functions.return_value = [
                    tool.description for name, tool in tools.items() if name != "board_show"
                ]
                llm = conn.llm.response_with_functions
                llm.return_value = iter([("OK", None)])
                conn.chat("Ne mondj viccet!")
                self.assertEqual([f["function"]["name"] for f in llm.call_args.kwargs["functions"]],
                                 names + (["direct_answer"] if legacy else []))
                self.assertEqual(llm.call_args.args[1][:2], [{"role": "system", "content": "static"},
                                                          {"role": "system", "content": "context"}])
        self.assertNotIn("riddle_answer", self.registry)

    def prepare_close(self, conn):
        conn.stop_event = conn.timeout_task = conn.websocket = conn.asr = conn.executor = None
        conn.clear_queues = Mock()
        conn.func_handler.cleanup = AsyncMock()
        conn.tts.close = AsyncMock()

    def test_stale_commit_races_with_replacement_abort_and_close(self):
        for interrupt in ("replace", "abort", "close"):
            with self.subTest(interrupt=interrupt), ThreadPoolExecutor(1) as pool:
                conn = self.chat_connection()
                self.prepare_close(conn)
                result = self.plugin.get_riddle(conn, difficulty=1)
                checked, resume = threading.Event(), threading.Event()
                cancelled = conn._turn_cancelled

                def pause_after_check(sid):
                    stale = cancelled(sid)
                    if not checked.is_set():
                        checked.set()
                        self.assertTrue(resume.wait(3))
                    return stale

                conn._turn_cancelled = pause_after_check
                task = pool.submit(conn._handle_function_result, [(result, {"name": "get_riddle"})],
                                   0, current_sentence_id=conn.sentence_id)
                self.assertTrue(checked.wait(3))
                if interrupt == "replace":
                    conn.sentence_id = "next"
                elif interrupt == "abort":
                    conn.client_abort = True
                    conn.client_abort = False
                else:
                    asyncio.run(conn.close())
                resume.set()
                task.result(timeout=3)
                conn.tts.tts_one_sentence.assert_not_called()
                self.assertIsNone(conn.active_riddle)
                self.assertIsNone(conn.last_humor)
                self.assertFalse(self.path.exists())

    def test_close_retires_pending_riddle_and_preserves_playback(self):
        conn = self.chat_connection()
        self.prepare_close(conn)
        self.plugin.get_riddle(conn, difficulty=1).commit()
        pending = self.plugin.get_riddle(conn, difficulty=2, _speaker=self.speaker)
        conn.llm.response_with_functions.return_value = iter([("Egyszer volt...", None)])
        conn.chat("Mesélj egy mesét!")
        self.assertTrue(conn.story_active)
        playback = []

        async def drain_before_cleanup():
            while not conn.tts.tts_text_queue.empty():
                message = conn.tts.tts_text_queue.get()
                if not conn.client_abort:
                    playback.append(message.sentence_type)

        conn.func_handler.cleanup.side_effect = drain_before_cleanup
        asyncio.run(conn.close())
        self.assertEqual(playback, ["first", "middle", "last"])
        self.assertFalse(conn.client_abort)
        conn._handle_function_result([(pending, {})], 0, current_sentence_id=conn.sentence_id)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        conn.tts.tts_one_sentence.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["riddles"], ["r0001"])

    def test_turn_cannot_change_inside_a_commit(self):
        conn = self.chat_connection()
        sid = conn.sentence_id
        entered, attempted = threading.Event(), threading.Event()
        lock = conn._turn_lock

        class ObservedLock:
            def __enter__(self):
                if entered.is_set():
                    attempted.set()
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        def commit():
            entered.set()
            self.assertTrue(attempted.wait(3))
            self.assertEqual(conn.sentence_id, sid)
            self.assertTrue(lock.locked())

        conn._turn_lock = ObservedLock()
        with ThreadPoolExecutor(1) as pool:
            worker = pool.submit(conn._commit_humor, sid, commit)
            self.assertTrue(entered.wait(3))
            conn.sentence_id = "next"
            self.assertTrue(worker.result(timeout=3))
        self.assertEqual(conn.sentence_id, "next")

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
        self.assertIsNone(conn.active_riddle)
        self.assertEqual(llm.call_args.args[1][1]["content"], "context")
        self.assertEqual(llm.call_args.kwargs["functions"], [{"function": {"name": "story_tempo"}}])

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
        for text in ("TALÁLÓS KÉRDÉST", "Rejtvényt kérek", "Egy fejtörőt!"):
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
        check("Mesélj egy mesét!")
        self.assertIsNone(conn.active_riddle)
        check("Még egyet!")
        check("Folytasd!")
        self.assertEqual(len(conn.func_handler.get_functions.return_value), 3)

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

    def test_fallback_survives_a_second_tool_hop(self):
        from core import board

        for viewer in (False, True):
            for prefix in ("", "Mi "):
                with self.subTest(viewer=viewer, prefix=prefix), patch.object(board.hub, "connected", return_value=viewer):
                    self.check_second_hop(prefix)

    def check_second_hop(self, prefix):
        from tests.test_barge_in import tool

        conn = self.chat_connection()
        conn.func_handler.get_board_function.return_value = {"function": {"name": "board_show"}}
        fallback = "Mi zöld?"
        conn.llm.response_with_functions.side_effect = [
            iter([(None, [tool("get_riddle")])]), iter([(prefix, None), (None, [tool("story_tempo")])]), iter([]),
        ]
        conn.func_handler.handle_llm_function_call = AsyncMock(side_effect=[
            self.plugin.ActionResponse(self.plugin.Action.REQLLM, "private", fallback, spoken_fallback=True),
            self.plugin.ActionResponse(self.plugin.Action.REQLLM, "normal"),
        ])

        async def play():
            conn.loop = asyncio.get_running_loop()
            await asyncio.to_thread(conn.chat, "Mondj egy találós kérdést!")

        asyncio.run(play())
        self.assertEqual(conn.func_handler.handle_llm_function_call.await_count, 2)
        conn.tts.tts_one_sentence.assert_called_once_with(
            conn, "text", content_detail=fallback.removeprefix(prefix), sentence_id=conn.sentence_id
        )
        self.assertEqual(conn.dialogue.dialogue[-1].content, fallback.removeprefix(prefix))
        queue = list(conn.tts.tts_text_queue.queue)
        self.assertEqual("".join(m.content_detail for m in queue if m.sentence_type == "middle"), prefix)
        self.assertEqual([m.sentence_type for m in queue if m.sentence_type != "middle"], ["first", "last"])

    def test_weather_failure_keeps_base_behavior(self):
        conn = self.chat_connection()
        conn.client_ip = None
        cache = Mock()
        cache.cache_manager.get.return_value = None
        with patch.dict(sys.modules, {"core.utils.cache.manager": cache}), \
                patch.object(self.weather, "fetch_city_info", AsyncMock(return_value={"name": "Test"})), \
                patch.object(self.weather, "fetch_weather_data", AsyncMock(return_value=None)):
            result = asyncio.run(self.weather.get_weather(conn, location="Test"))
        self.assertEqual(result.response, "请求天气数据失败")
        self.assertIsNone(result.result)
        self.assertIsNone(humor.spoken_fallback("get_riddle", result))
        self.assertIsNone(humor.spoken_fallback("get_weather", NS(spoken_fallback=True, response="other")))
        call = dict(id="one", name="get_weather", arguments="{}")
        conn.llm.response_with_functions.return_value = iter([])
        conn._handle_function_result([(result, call)], 0, current_sentence_id=conn.sentence_id)
        conn.tts.tts_one_sentence.assert_not_called()
        conn.tts.store_tts_text.assert_not_called()
        self.assertNotIn(result.response, str(conn.dialogue.get_llm_dialogue()))
        legacy = self.legacy_connection()
        legacy.intent.llm.response_no_stream.side_effect = TimeoutError
        self.legacy_call(legacy, "get_weather", "Milyen idő lesz?", lambda *a, **kw: result)
        self.assertEqual(legacy.dialogue.dialogue[-1].content, "Generic error")
        legacy.tts.tts_one_sentence.assert_called_once_with(legacy, self.handler.ContentType.TEXT,
                                                            content_detail="Generic error")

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
                result = self.plugin.ActionResponse(self.plugin.Action.REQLLM, "private", "Mi zöld?",
                                                    spoken_fallback=True)
                self.legacy_call(conn, "get_riddle", "Találós kérdést!", lambda *a, **kw: result)
                expected = "Rendben." if mode == "success" else "Mi zöld?"
                self.assertEqual(conn.dialogue.dialogue[-1].content, expected)
                conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, expected)
                self.assert_private(llm.call_args)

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

    def test_legacy_riddle_skips_intent_model_and_cache(self):
        conn = self.legacy_connection()
        conn.cmd_exit = []
        self.plugin.get_riddle(conn, difficulty=1).commit()
        intent = asyncio.run(conn.intent.detect_intent(conn, [], "Segíts!"))
        self.assertEqual(json.loads(intent)["function_call"]["name"], "continue_chat")
        with patch.object(self.handler, "remove_punctuation_and_length", return_value=(1, "x")), \
                patch.object(self.handler, "checkWakeupWords", AsyncMock(return_value=False)):
            for text in ("Kő", "Segíts!", "Feladom!"):
                self.assertFalse(asyncio.run(self.handler.handle_user_intent(conn, text)))
                conn.chat(text)
        conn.intent.cache_manager.get.assert_not_called()
        conn.intent.llm.response_no_stream.assert_not_called()
        conn.llm.response.assert_not_called()
        self.assertIn("fű", conn.dialogue.dialogue[-1].content)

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
        self.assertIsNone(conn.active_riddle)
