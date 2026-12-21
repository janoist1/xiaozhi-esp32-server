"""Offline catalog, device history and server plugin tests."""

import asyncio
import importlib
import json
import random
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from core import voiceid
from core.agent_policy import AgentPolicy
from core.utils import humor
from plugins_func.functions import family_core
from tests.ai_robot_paths import load_module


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


def all_ages(test):
    """Exercise selection and history across the full fixture pool independently of Voice ID."""
    return patch.object(humor, "listener_age", lambda conn, speaker: 14)(test)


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

    def test_similar_words_never_solve_each_other(self):
        catalog = {item["answer"]: item for item in humor._catalog("riddles")}
        for answer, guess in (("a villa", "A villám"), ("a villám", "A villa")):
            game = humor.Riddle(catalog[answer], 0)
            self.assertFalse(humor.correct_guess(game.item, guess))
            self.assertEqual(humor.route_riddle(game, guess).action, "wrong")

    def test_standalone_stop_wins_over_catalog_alias(self):
        item = next(item for item in humor._catalog("riddles") if item["id"] == "r0159")
        game = humor.Riddle(item, 0)
        for text in ("Csend!", "Csönd!", *humor.DEFAULT_STOP_PHRASES):
            self.assertEqual(humor.route_riddle(game, text).action, "ordinary", text)
        self.assertEqual(humor.route_riddle(game, "Szerintem a csend").action, "correct")

    def test_only_give_up_reveals_after_both_hints(self):
        snail = humor._catalog("riddles")[0]
        self.assertEqual(snail["answer"], "a csiga")
        game = humor.Riddle(snail, 0, hints_given=2)
        for guess in ("Kavics", "Kő", "Kis barna kutya"):
            move = humor.route_riddle(game, guess)
            self.assertEqual(move.action, "wrong")
            self.assertIn("feladom", move.text.lower())
            self.assertNotIn("csiga", move.text.lower())
            self.assertEqual(move.game.hints_given, 2)
            game = move.game
        self.assertIn(snail["explanation"], humor.route_riddle(game, "Feladom!").text)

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

    @all_ages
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

    @all_ages
    def test_seeded_quality_weights(self):
        # Seed 9 draws 0.463, between 6/16 (weighted) and 1/2 (uniform).
        self.assertEqual(self.pick(category="everyday"), ("j0002", False))

    @all_ages
    def test_concurrent_draws_then_least_recent(self):
        with ThreadPoolExecutor(2) as pool:
            picks = list(pool.map(lambda _: self.pick(category="everyday")[0], range(2)))
        self.assertEqual(set(picks), {"j0001", "j0002"})
        first, second = json.loads(self.path.read_text())["aa:bb"]["jokes"]
        self.assertEqual(self.pick(category="everyday")[0], first)
        self.assertEqual(self.pick(category="everyday")[0], second)

    @all_ages
    def test_only_committed_jokes_affect_history(self):
        first = self.plugin.tell_joke(self.conn, category="everyday", _speaker=self.speaker)
        second = self.plugin.tell_joke(self.conn, category="everyday", _speaker=self.speaker)
        self.assertNotEqual(first.response, second.response)
        self.assertFalse(self.path.exists())
        self.assertFalse(humor.turn_tools(self.conn, "Még egyet"))
        second.commit()
        told = json.loads(self.path.read_text())["aa:bb"]["jokes"]
        self.assertEqual(told, ["j0001" if "párnán" in second.response else "j0002"])

    @all_ages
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

    @all_ages
    def test_history_write_failure_keeps_playing(self):
        with patch.object(humor, "atomic_json", side_effect=OSError), self.assertLogs(humor.log, "ERROR"):
            self.assertEqual(self.pick(category="everyday")[0], "j0002")
        self.assertEqual(self.pick(category="everyday")[0], "j0001")

    @all_ages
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

    @all_ages
    def test_demo_memory_only(self):
        with patch.object(humor, "atomic_json") as write:
            for device in ("demo-first", "demo-second"):
                demo = NS(lease=NS(device=device), config=self.conn.config, voice_household="home")
                self.assertEqual(self.pick(demo, category="everyday")[0], "j0002")
                demo.device_id = device
                self.assertEqual(self.pick(demo, category="everyday")[0], "j0001")
            write.assert_not_called()

    def test_connection_free_session_helpers(self):
        self.assertEqual(humor.requested_tool("Tudsz egy viccet mondani?"), "tell_joke")
        self.assertEqual(humor.requested_tool("Egy találós kérdést mondanál?"), "get_riddle")
        item = humor.pick_recent("riddles", 14, [], lambda r: True)
        self.assertEqual(item["min_age"], 4)
        self.assertIsNone(humor.pick_recent("riddles", 4, [], lambda r: False))
        game = humor.Riddle(item, 0)
        self.assertEqual(humor.route_riddle(game, "Feladom!").text, humor.riddle_reveal(item))
        self.assertFalse(self.path.exists())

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

    @all_ages
    def test_relaxed_joke_informs_dialogue(self):
        result = self.plugin.tell_joke(self.conn, category="school", topic="nincs", _speaker=self.speaker)
        self.assertIn("No match", result.result)
        self.assertTrue(result.response.endswith("Ki tanul?\nA bagoly."))

    def test_listener_age_caps_both_tools(self):
        # A passively enrolled name can match a member with an admin-set age.
        self.assertTrue(self.family.members("home")[0]["age_verified"])
        for speaker in (None, "Ági", NS(speaker_id="1", name="Ági"), self.speaker):
            self.assertEqual(humor.listener_age(self.conn, speaker), 4)
            self.assertEqual(self.pick(speaker=speaker, age=14, category="food"), ("j0001", True))
            self.assertEqual(self.pick(kind="riddles", speaker=speaker, age=14, difficulty=2), (None, False))
        for kind in ("jokes", "riddles"):
            self.assertEqual(self.pick(kind=kind, age=3), (None, False))
        executor = self.executor(self.conn)
        args = {"category": "food", "age": 99, "_speaker": self.speaker}
        for level, home in (("sure", "home"), ("probable", "home"), ("sure", "other")):
            self.speaker.decision.level, self.speaker.row["household"] = level, home
            response = asyncio.run(executor.execute(self.conn, "tell_joke", args, speaker=self.speaker))
            self.assertNotIn("szakács", response.response)
        self.speaker.row["household"] = "home"
        response = asyncio.run(executor.execute(self.conn, "tell_joke", args))
        self.assertNotIn("szakács", response.response)

    def test_conversation_cannot_verify_or_raise_age(self):
        self.family.replace_member("home", "Ági", dict(name="Ági", age=7))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.assertTrue(self.pick(category="school", age=14)[1])
        self.family.remember("home", "Ági", age=19, source=family_core.INTRODUCED)
        self.assertFalse(self.family.members("home")[0].get("age_verified"))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.remember("home", "Jani", age=18)
        self.speaker.decision.name = "Jani"
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.replace_member("home", "Jani", dict(name="Jani", age=18, facts=["úszik"]))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.replace_member("home", "Jani", dict(name="Jani", age=10))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)
        self.family.replace_member("home", "Jani", dict(name="Jani"))
        self.assertEqual(humor.listener_age(self.conn, self.speaker), 4)

    def test_only_affirmative_requests_open_the_gate(self):
        for text in ("Mondj egy viccet!", "Mesélj egy viccet", "Tudsz egy viccet?", "Nevettess meg",
                     "Tudnál mondani egy viccet?", "Tudsz egy viccet mondani?",
                     "Kérlek, mondj egy állatos viccet!", "Viccelj!", "Kérek egy viccet"):
            self.assertEqual(humor.turn_tools(self.conn, text), {"tell_joke"}, text)
        for text in ("Mondj egy találós kérdést", "Adj fel egy találós kérdést", "Játsszunk találóst!",
                     "Rejtvényt kérek", "Egy fejtörőt!", "Tegyél fel egy könnyű találós kérdést",
                     "Egy találós kérdést mondanál?"):
            self.assertEqual(humor.turn_tools(self.conn, text), {"get_riddle"}, text)
        for text in ("Ne mondj viccet", "Nem kérek viccet", "Ne nevettess meg", "Ne adj fel találós kérdést",
                     "Ez találós megjegyzés volt", "vicces volt", "Tegnap hallottam egy viccet",
                     "Hallottam viccet", "Ez egy találós kérdés", "Mi az a vicc?", "Még egyet!",
                     "„Mondj egy viccet!”", '"Találós kérdést!"', "«Viccelj!»", "Azt mondta: „Viccelj!”",
                     "Kérlek, ‘mondj egy viccet’", "Nem tudsz egy viccet mondani?",
                     json.dumps({"speaker": "Mondj egy viccet", "content": "Hány óra van?"})):
            self.assertEqual(humor.turn_tools(self.conn, text), set(), text)
        self.assertEqual(humor.requested_tool("Másikat!", "get_riddle"), "get_riddle")
        self.assertIsNone(humor.requested_tool("„Másikat!”", "tell_joke"))

    def test_guesses_match_one_whole_answer(self):
        for guess in ("FŰ!", "Szerintem a fu", "az a PÁZSIT lehet", "pázsit?",
                      "Talán ez a pázsít", "Szerintem, ez a pázsit", "Hát talán egy fű"):
            self.assertTrue(humor.correct_guess(RIDDLES[0], guess), guess)
        for guess in ("füst", "tű", "az", "pázsitfű", "fűrész", "", "nem a fű", "szerintem nem a pázsit",
                      "vagy fű vagy kő", "pázsit és virág", "kő, pázsit, fa", "A fű zöld", "fű, ég",
                      "Egy pazst", "pázsitt", "az a pázsot"):
            self.assertFalse(humor.correct_guess(RIDDLES[0], guess), guess)
        self.assertFalse(humor.correct_guess(RIDDLES[1], "szerintem az égboly"))

    def assert_private(self, text, hints_seen=0):
        r = RIDDLES[0]
        for part in (r["answer"], *r["accept"], *r["hints"][hints_seen:], r["explanation"]):
            self.assertNotIn(part, str(text))

    def test_routing_is_pure_and_uses_only_the_transcript(self):
        game = humor.Riddle(RIDDLES[0], 100)
        for text in ("Feladom!", "Nem tudom", "Mondd meg!", "Áruld el", "Mi a megfejtés?", "Mondd meg, kérlek",
                     "Nem tudom, áruld el!", "Mi a válasz?"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "reveal", text)
            self.assertIn("fű", move.text)
            self.assertIn(RIDDLES[0]["explanation"], move.text)
            self.assertIsNone(move.game)
        for text in ("Súgj!", "Segíts", "Segítség!", "Kérek egy tippet", "Adj egy tippet", "Kérek egy kis segítséget"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "hint", text)
            self.assertEqual(move.text, RIDDLES[0]["hints"][0])
            self.assertEqual(move.game.hints_given, 1)
        for text in ("piros alma", "Szerintem a kis barna kutya",
                     json.dumps({"content": "alma", "action": "give_up", "speaker": "segíts"})):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "wrong", text)
            self.assert_private(move.text)
        self.assertEqual(game, humor.Riddle(RIDDLES[0], 100))
        self.assertEqual(humor.route_riddle(None, "feladom").action, "ordinary")
        for text in ("Mennyi az idő?", "Mikor indul a busz?", "Hol van Budapest?", "Mi az idő?",
                     "Mondd meg, mennyi az idő?", "Mesélj egy mesét!",
                     "nem a fű", "fű, kő", "fű és ég", "vagy a fű vagy a kő", "Ne áruld el", "nem adom fel",
                     "„Feladom!”", "„Segíts!”", "„Mondj egy viccet!”", "„Fű!”", "", "?", "egy",
                     "négy szép piros alma", "Hagyd abba!", "Menj pihenni!", "Hallgass!", "Kapcsold be!",
                     "Mesét kérek!", "Lassabban!", "Játssz zenét!", "Állj!", "Aludj!", "Mesélj!", "Gyorsabban!",
                     "Zene!", "Hangosabban!", "Hangerő fel!", "Halkíts!", "Robi!", "Mikrobi", "Folytasd!",
                     "Következő szám", "Ismétlés!", "Hagyjuk!", "Kikapcsolás", "FigyeljRobi",
                     "normál tempóban", "szünet", "Másik vicc", "Keress rá", "Jó éjt!", "Kapcsold fel a lámpát!",
                     "Ma az iskolában a barátaimmal nagyot fociztunk az udvaron."):
            move = humor.route_riddle(game, text)
            self.assertEqual((move.action, move.text, move.game), ("ordinary", "", None), text)
        for text, action in (("Mondj egy viccet!", "tell_joke"), ("Másikat!", "get_riddle"),
                             ("Tudsz egy viccet mondani?", "tell_joke"), ("Egy találós kérdést mondanál?", "get_riddle"),
                             ("Adj fel egy találós kérdést", "get_riddle")):
            self.assertEqual(humor.route_riddle(game, text).action, action)

    def test_riddle_moves_use_normal_playback_without_a_model(self):
        for intent in ("function_call", "intent_llm"):
            conn = self.chat_connection(intent)
            self.plugin.get_riddle(conn, difficulty=1).commit()
            conn.memory = Mock()

            def play(text):
                previous = conn.sentence_id
                history = conn.dialogue.get_llm_dialogue()
                conn.chat(text)
                self.assertNotEqual(conn.sentence_id, previous)
                speech = conn.tts.tts_one_sentence.call_args.kwargs["content_detail"]
                if conn.last_humor == "tell_joke":
                    self.assertEqual(conn.dialogue.dialogue[-1].content, speech)
                else:
                    self.assertEqual(conn.dialogue.get_llm_dialogue(), history)
                self.assertEqual([(m.sentence_id, m.sentence_type) for m in conn.tts.tts_text_queue.queue],
                                 [(conn.sentence_id, "first"), (conn.sentence_id, "last")])
                conn.tts.tts_text_queue.queue.clear()
                conn.tts.tts_one_sentence.assert_called_with(
                    conn, "text", content_detail=speech, sentence_id=conn.sentence_id
                )
                conn.tts.store_tts_text.assert_called_with(conn.sentence_id, speech)
                return speech

            wrong = play("Kő")
            self.assert_private(wrong)
            self.assertNotEqual(play("Kavics"), wrong)
            for index, text in enumerate(("Súgj!", "Segítség!")):
                self.assertEqual(play(text), RIDDLES[0]["hints"][index])
            self.assertIn("Feladod?", play("Kérek egy tippet"))
            self.assertIn("feladom", play("madár"))
            self.assertIsNotNone(conn.active_riddle)
            self.assertIn(RIDDLES[0]["explanation"], play("Feladom!"))
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(humor.turn_tools(conn, "másikat"), {"get_riddle"})
            self.plugin.get_riddle(conn, difficulty=1).commit()
            self.assertIn(RIDDLES[0]["explanation"], play("Szerintem az a pázsit"))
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

    def test_control_turns_match_chat_without_a_game(self):
        for text in ("Mesét kérek!", "Lassabban!", "Játssz zenét!", "Állj!", "Aludj!", "Halkabban!",
                     "Mennyi az idő?", "Kapcsold fel a lámpát!", "Mesélj!", "Miért kérdezted ezt?",
                     "FigyeljRobi", "Borsó", "Mazsola", "Mazsola most", "„Mondj egy viccet!”"):
            with self.subTest(text=text):
                normal, playing = self.chat_connection(), self.chat_connection()
                self.plugin.get_riddle(playing).commit()
                for conn in (normal, playing):
                    conn.config.update(wakeup_words=["FigyeljRobi"], exit_commands=["Borsó"],
                                       barge_in={"phrases": ["Mazsola"]})
                    conn.llm.response_with_functions.return_value = iter([("OK", None)])
                    conn.chat(text)
                    conn.llm.response_with_functions.assert_called_once()
                    conn.tts.tts_one_sentence.assert_not_called()
                    self.assertIsNone(conn.active_riddle)
                    self.assertIsNone(conn.last_humor)
                    self.assertEqual([m.sentence_type for m in conn.tts.tts_text_queue.queue],
                                     ["first", "middle", "last"])
                self.assertEqual(playing.llm.response_with_functions.call_args,
                                 normal.llm.response_with_functions.call_args)
                self.assertEqual(playing.story_active, normal.story_active)
                self.assertEqual(playing.dialogue.get_llm_dialogue(), normal.dialogue.get_llm_dialogue())

    def test_sleep_bypasses_chat_and_clears_the_game(self):
        conn = self.chat_connection()
        self.plugin.get_riddle(conn).commit()
        self.assertTrue(asyncio.run(self.handler.handle_user_intent(conn, "Aludj!")))
        self.assertTrue(conn.close_after_chat)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        conn.tts.tts_one_sentence.assert_called_once_with(
            conn, self.handler.ContentType.TEXT, content_detail="Rendben, pihenek. Szólj, ha kellek!")

    def test_wake_only_retires_game_and_pending_worker(self):
        audio = Mock(send_tts_message=AsyncMock(), send_stt_message=AsyncMock(), sendAudioMessage=AsyncMock())
        with patch.dict(sys.modules, {
            "config.logger": Mock(), "core.utils.dialogue": self.dialogue, "core.utils.wakeup_word": Mock(),
            "core.handle.sendAudioHandle": audio, "core.handle.reportHandle": Mock(),
            "core.handle.receiveAudioHandle": Mock(), "core.providers.tools.device_mcp": Mock(),
            "core.utils.util": Mock(remove_punctuation_and_length=lambda text: (len(text), text),
                                    audio_to_conn_data=AsyncMock(return_value=[b"wake"])),
        }):
            listen = load_module("listenMessageHandler", "humor_listen")
            hello = load_module("helloHandle", "humor_hello")
        for cached in (False, True):
            with self.subTest(cached=cached):
                conn = self.chat_connection("intent_llm")
                conn.config.update(wakeup_words=["Mikrobi"], enable_greeting=cached,
                                   enable_wakeup_words_response_cache=cached)
                self.plugin.get_riddle(conn).commit()
                sid = conn.sentence_id
                pending = self.plugin.get_riddle(conn).commit
                if cached:
                    hello.wakeup_words_config.get_wakeup_response.return_value = dict(
                        file_path="fake", text="Hallgatlak!", time=time.time())
                    self.assertTrue(asyncio.run(hello.checkWakeupWords(conn, "Mikrobi")))
                    self.assertEqual(conn.dialogue.dialogue[-1].content, "Hallgatlak!")
                    audio.sendAudioMessage.assert_any_await(conn, hello.SentenceType.FIRST, [b"wake"], "Hallgatlak!")
                else:
                    conn.reset_audio_states = Mock()
                    asyncio.run(listen.ListenTextMessageHandler().handle(conn, {"state": "detect", "text": "Mikrobi"}))
                    audio.send_tts_message.assert_awaited_once_with(conn, "stop", None)
                    self.assertEqual(conn.sentence_id, sid)
                self.assertFalse(conn._commit_humor(sid, pending))
                self.assertIsNone(conn.active_riddle)
                self.assertIsNone(conn.last_humor)
                conn.tts.tts_one_sentence.assert_not_called()

    def chat_connection(self, intent="function_call"):
        from core.utils import turn_record
        from tests.test_llm_guard import make_connection

        module, conn = make_connection()
        module.turn_record = turn_record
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
        pending = self.plugin.get_riddle(conn, difficulty=1, _speaker=self.speaker)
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
        conn._handle_function_result([(pending, {"name": "get_riddle"})], 0, current_sentence_id=conn.sentence_id)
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

    def test_slow_humor_write_does_not_block_abort(self):
        conn = self.chat_connection()
        result = self.plugin.get_riddle(conn)
        writing, release = threading.Event(), threading.Event()

        def slow_write(path, history):
            writing.set()
            self.assertTrue(release.wait(5))

        with patch.object(humor, "atomic_json", slow_write), ThreadPoolExecutor(2) as pool:
            worker = pool.submit(conn._handle_function_result, [(result, {"name": "get_riddle"})],
                                 0, current_sentence_id=conn.sentence_id)
            try:
                self.assertTrue(writing.wait(3))
                self.assertFalse(conn._turn_lock.locked())
                pool.submit(setattr, conn, "client_abort", True).result(timeout=1)
                self.assertTrue(conn.client_abort)
                self.assertFalse(worker.done())
            finally:
                release.set()
            worker.result(timeout=3)
        conn.tts.tts_one_sentence.assert_not_called()
        conn.tts.store_tts_text.assert_not_called()

    def test_close_after_commit_prevents_humor_publication(self):
        from tests.test_barge_in import tool

        for text in ("Segíts!", "Kavics", "Feladom!", "Másikat!", "Mondj egy viccet!",
                     "tell_joke", "get_riddle", "legacy"):
            with self.subTest(text=text):
                conn = self.legacy_connection() if text == "legacy" else self.chat_connection()
                self.prepare_close(conn)
                original = conn._commit_humor

                def close_after_commit(sid, commit):
                    self.assertTrue(original(sid, commit))
                    asyncio.run(conn.close())
                    conn.tts.tts_text_queue.queue.clear()
                    return True

                conn._commit_humor = close_after_commit
                if text == "legacy":
                    conn.executor = Mock()
                    self.legacy_call(conn, "get_riddle", "Találós kérdést!",
                                     lambda *args, **kwargs: self.plugin.get_riddle(conn))
                elif text in humor.HUMOR_TOOLS:
                    result = self.registry[text].func(conn)
                    conn.llm.response_with_functions.return_value = iter([(None, [tool(text)])])
                    conn.func_handler.handle_llm_function_call = AsyncMock(return_value=result)

                    async def play():
                        conn.loop = asyncio.get_running_loop()
                        await asyncio.to_thread(conn.chat, "Viccet!" if text == "tell_joke" else "Találós kérdést!")

                    asyncio.run(play())
                else:
                    self.plugin.get_riddle(conn).commit()
                    conn.chat(text)
                self.assertTrue(conn._humor_closed)
                self.assertIsNone(conn.active_riddle)
                conn.tts.tts_one_sentence.assert_not_called()
                conn.tts.store_tts_text.assert_not_called()
                self.assertTrue(conn.tts.tts_text_queue.empty())
                self.assertFalse(any(m.role == "assistant" for m in conn.dialogue.dialogue))

    def test_spoken_hint_survives_abort_only_in_playback_history(self):
        from core.utils import memory_digest, spoken_history, turn_record

        conn = self.chat_connection()
        conn.services = NS(history=[])
        conn.dialogue.put(self.dialogue.Message(role="assistant", content="Korábbi válasz."))
        self.plugin.get_riddle(conn).commit()
        turn_record.begin(conn, conn.sentence_id, "Súgj!")
        conn.chat("Súgj!", current_sentence_id=conn.sentence_id)
        hint = conn.tts.store_tts_text.call_args.args[1]
        self.assertEqual(hint, RIDDLES[0]["hints"][0])
        turn_record.spoken(conn, conn.sentence_id, hint)
        spoken_history.spoken(conn, hint)
        conn.client_abort = conn.client_is_speaking = True
        turn_record.finish(conn, aborted=True)
        spoken_history.on_abort(conn)
        self.assertEqual(conn.services.history[0]["assistant"], hint)
        self.assertTrue(conn.services.history[0]["flags"]["aborted"])
        self.assertEqual(conn._spoken_turn["texts"], [hint])
        self.assertEqual(memory_digest._transcript(conn.services.history, 1000), "")
        self.assertNotIn(hint, str(conn.dialogue.get_llm_dialogue()))
        self.assertIn("Korábbi válasz.", str(conn.dialogue.get_llm_dialogue()))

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
        self.assertNotIn(question, str(conn.dialogue.get_llm_dialogue()))
        self.assertEqual(conn.active_riddle.item["id"], "r0001")
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["riddles"], ["r0001"])
        conn.chat("Segíts!")
        hint = RIDDLES[0]["hints"][0]
        conn.tts.store_tts_text.assert_called_with(conn.sentence_id, hint)
        self.assertNotIn(hint, str(conn.dialogue.get_llm_dialogue()))
        llm.side_effect = lambda sid, messages, functions: iter([(str(messages), None)])
        conn.chat("Miért kérdezted ezt?")
        self.assertNotIn(question, str(llm.call_args))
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

        for text in ("Milyen idő lesz?", "Még egyet!", "Másikat", "Egy vicces történet volt.", "„Mondj egy viccet!”"):
            check(text)
        check("Tudsz egy viccet mondani?", "tell_joke")
        check("Egy találós kérdést mondanál?", "get_riddle")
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
        conn.tts.store_tts_text.assert_called_with(conn.sentence_id, fallback.removeprefix(prefix))
        self.assertNotIn(fallback.removeprefix(prefix), str(conn.dialogue.get_llm_dialogue()))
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
                self.assertNotIn(expected, str(conn.dialogue.get_llm_dialogue()))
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
                    conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, RIDDLES[0]["question"])
                    self.assertNotIn(RIDDLES[0]["question"], str(conn.dialogue.get_llm_dialogue()))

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
        self.assertIn("fű", conn.tts.store_tts_text.call_args.args[1])
        self.assert_private(conn.dialogue.get_llm_dialogue())

    def test_continue_chat_after_tool_history_is_removed(self):
        conn = self.legacy_connection()
        self.legacy_call(conn, "get_riddle", "Találós kérdést!", lambda *a, **kw: self.plugin.get_riddle(conn))
        conn.chat("Segíts!")
        conn.dialogue.put(self.dialogue.Message(role="tool", content="Wrong."))
        conn.intent.llm.response_no_stream.return_value = '{"function_call":{"name":"continue_chat"}}'
        asyncio.run(conn.intent.detect_intent(conn, conn.dialogue.dialogue, "Hány óra van?"))
        prompt = str(conn.intent.llm.response_no_stream.call_args)
        self.assertNotIn(RIDDLES[0]["question"], prompt)
        self.assertNotIn(RIDDLES[0]["hints"][0], prompt)
        conn.llm.response.return_value = iter(["Kettő."])
        conn.chat("Hány óra van?")
        messages = conn.llm.response.call_args.args[1]
        self.assertFalse(any(m["role"] == "tool" for m in messages))
        self.assertNotIn(RIDDLES[0]["question"], str(messages))
        self.assert_private(messages)
        self.assertIsNone(conn.active_riddle)
