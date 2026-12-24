"""Offline catalog, device history and local playback tests."""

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
from queue import Queue
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from core import voiceid
from core.agent_policy import AgentPolicy
from core.kids import lines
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
                        game = humor.Riddle(item, 0)
                        for guess in [item["answer"], *item["accept"]]:
                            self.assertTrue(humor.correct_guess(item, guess), item["id"])
                            move = humor.route_riddle(game, f"Szerintem {guess}")
                            self.assertEqual(move.action, "correct", (item["id"], guess))

    def test_similar_words_never_solve_each_other(self):
        catalog = {item["answer"]: item for item in humor._catalog("riddles")}
        for answer, guess in (("a villa", "A villám"), ("a villám", "A villa")):
            game = humor.Riddle(catalog[answer], 0)
            self.assertFalse(humor.correct_guess(game.item, guess))
            # Close enough to be a mishearing, so ask again.
            self.assertEqual(humor.route_riddle(game, guess).action, "unclear")

    def test_answers_survive_filler_and_mishearing(self):
        """2026-12-21: "Könnyű, katica!" ended the game and the robot forgot its own riddle."""
        ladybug = next(item for item in humor._catalog("riddles") if item["id"] == "r0010")
        game = humor.Riddle(ladybug, 0)
        for text, action in {
            "Könnyű Katica.": "correct", "Te egy katica vagy!": "correct", "Katicára gondolok": "correct",
            "Azt mondtam, katica!": "correct", "Vidám katica": "correct",
            "Katica?": "correct", "Te egy katica vagy?": "unclear", "A katica az?": "unclear", "Piros katica": "correct", "Hát persze, a katicabogár": "correct",
            "Nem, hanem a találós kérdésedre Nem a Katica a választ.": "repeat",
            "Nem emlékszel a találós kérdésre?": "repeat",
            "nem a katica": "unclear", "Nem katica": "unclear", "katica vagy pók": "unclear",
            "pók, katica": "unclear", "Katika": "unclear", "Katika?": "unclear", "Kati ca": "unclear",
            "Nem tudom, mi az": "unclear", "Az egy pók?": "unclear", "Nem értem": "unclear",
            "Láttam egy katicát a kertben": "ordinary", "Boldog vagyok": "ordinary",
            "Foci az iskolában": "ordinary", "Van katicád?": "ordinary", "Szeretem a fagyit": "ordinary", "pók": "wrong", "Egy pók?": "wrong",
            "A kis piros pöttyös katica": "correct", "Egy pici katica": "correct", "Teknős, katica.": "unclear",
            "Katica vagy…": "unclear", "Katica vagy": "unclear",
            "Te katica vagy?": "ordinary", "Te egy katica vagy?!": "unclear", "Katica, katicabogár": "unclear", "Katica! Katica!": "correct",
            "Nem tudom, köszönöm": "unclear", "Köszönöm": "ordinary", "Ugorj!": "ordinary",
            "Fáj a hasam.": "ordinary", "Éhes vagyok": "ordinary", "Hát nem tudom, egy kicsit még gondolkodnom kell": "unclear",
            "Hogy hívnak?": "ordinary", "Rajzolj!": "ordinary", "Beszéljünk másról!": "ordinary",
            "Szereted a katicát?": "ordinary", "Mondasz egy találós kérdést?": "ordinary",
            "Mondd újra! " + ladybug["question"]: "repeat", "Nem, köszönöm": "wait",
            "Várj!": "wait", "Várj, gondolkodom!": "wait", "Jó": "wait", "Nem": "wait", "Ne áruld el": "wait",
            "Ki vagy?": "ordinary", "Hány éves vagy?": "ordinary", "Te robot vagy?": "ordinary",
            "Tudsz úszni?": "ordinary", "Szereted a csokit?": "ordinary", "Vonat indulás": "ordinary",
            "Nem kérek találós kérdést": "ordinary", "Mesélj a katicáról!": "ordinary", "Csend!": "ordinary",
            "Dobd el a piros szívet!": "ordinary", "Menj aludni.": "ordinary", "„Katica”": "ordinary",
        }.items():
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, action, text)
            if action in ("unclear", "wrong", "wait"):
                self.assertNotIn("katica", humor.fold(move.text), text)
                self.assertEqual(move.game.item, ladybug)
        for item in humor._catalog("riddles"):
            for answer in (item["answer"], *item["accept"]):
                if len(humor.fold(answer)) > 3 and not humor.is_exit_phrase(answer):
                    self.assertIn(humor.route_riddle(humor.Riddle(item, 0), f"Nem a {answer}, hanem").action,
                                  ("unclear", "repeat"), answer)
                live = humor.Riddle(item, 0)
                self.assertNotEqual(humor.route_riddle(live, f"Nem {answer}").action, "correct", answer)
                # The note "mi" is also the question "what". Question answers only match exactly.
                if item["id"] != "r0246" and not answer.endswith("?"):
                    self.assertEqual(humor.route_riddle(live, f"Könnyű, {answer}!").action, "correct", answer)

    def test_accents_tell_an_inflected_answer_from_another_word(self):
        camel = next(item for item in humor._catalog("riddles") if item["answer"] in ("teve", "a teve"))
        game = humor.Riddle(camel, 0)
        for text in ("Tevét!", "tevet", "Tevére gondolok"):
            self.assertEqual(humor.route_riddle(game, text).action, "correct", text)
        for text in ("Tévét", "Könnyű, tévét", "Tévére gondolok"):
            self.assertNotEqual(humor.route_riddle(game, text).action, "correct", text)

    def test_repeating_a_given_hint_stays_local(self):
        for item in humor._catalog("riddles"):
            for given, hint in enumerate(item["hints"], 1):
                move = humor.route_riddle(humor.Riddle(item, 0, hints_given=given), hint)
                self.assertEqual(move.action, "repeat", (item["id"], hint))
                self.assertIn(move.text, (item["question"], *item["hints"]))
                asked = humor.route_riddle(humor.Riddle(item, 0, hints_given=given), f"Miért {hint}?")
                self.assertNotEqual(asked.text, hint)

    def test_a_request_for_the_answer_is_not_a_guess(self):
        """Without accents, "kérek" (please) looks like "kerek" (round)."""
        for item in humor._catalog("riddles"):
            for answer in (item["answer"], *item["accept"]):
                move = humor.route_riddle(humor.Riddle(item, 0), f"Kérek {answer}!")
                self.assertNotEqual(move.action, "correct", answer)

    def test_repeated_unclear_replies_offer_a_hint(self):
        def play(*texts, game=None):
            game = game or humor.Riddle(RIDDLES[0], 0)
            for text in texts:
                move = humor.route_riddle(game, text)
                game = move.game
            return move

        self.assertNotIn("tippet", play("Pazsi tó").text)
        for texts in (("Pazsi tó", "Pazsi tó"), ("Nem tudom, mi az",)):
            offer = play(*texts)
            self.assertTrue(offer.text.endswith("Kérsz egy tippet?"))
            for yes in ("Igen", "Jó", "Igen, kérek egy tippet", "Igen, kérek egy kis tippet",
                        "Nem tudom", "Nem tudom, köszönöm"):
                self.assertEqual(play(yes, game=offer.game).text, RIDDLES[0]["hints"][0])
            for no in ("Nem kérek", "Nem, köszönöm", "Nem kérek egy kis tippet"):
                self.assertEqual(play(no, game=offer.game).action, "continue")
            self.assertNotEqual(play("Nem tudom, köszönöm", game=offer.game).action, "reveal")
            self.assertEqual(play("Nem", "Várj", "Várj", "Várj", "Nem tudom", game=offer.game).action, "confirm")
            # The offer lasts one turn.
            self.assertEqual(play("Kutya", "Igen", game=offer.game).action, "wait")
        self.assertNotIn("tippet", play("Pazsi tó", "Kutya", "Pazsi tó").text)
        spent = humor.Riddle(RIDDLES[0], 0, hints_given=2)
        self.assertNotIn("tippet", play("Pazsi tó", "Pazsi tó", game=spent).text)

    def test_standalone_stop_wins_over_catalog_alias(self):
        item = next(item for item in humor._catalog("riddles") if item["id"] == "r0159")
        game = humor.Riddle(item, 0)
        stops = [text for text in humor.DEFAULT_STOP_PHRASES if text not in ("várj", "várjál")]
        for text in ("Csend!", "Csönd!", *stops):
            self.assertEqual(humor.route_riddle(game, text).action, "ordinary", text)
        self.assertEqual(humor.route_riddle(game, "Szerintem a csend").action, "correct")

    def test_repeating_a_catalog_clue_keeps_the_same_game(self):
        for item in humor._catalog("riddles"):
            game = humor.Riddle(item, 0, hints_given=1, misses=2)
            words = humor.fold(item["question"]).split()
            for text in (item["question"], " ".join(words[1:-2]).upper()):
                move = humor.route_riddle(game, text)
                self.assertEqual((move.action, move.text, move.game), ("repeat", item["question"], game), item["id"])
        self.assertEqual(humor.route_riddle(game, "Mi az?").action, "unclear")

    def test_shortened_and_reordered_clue_repeats(self):
        bee = next(item for item in humor._catalog("riddles") if item["id"] == "r0008")
        game = humor.Riddle(bee, 0, hints_given=1, misses=2)
        for text in ("Amit a kaptárban készítek, ki vagyok?", "Sárga nadrágban virágra repülök.",
                     "Vajas kenyérre kened", "Kaptarban keszitek, sarga ruhaban jarok"):
            move = humor.route_riddle(game, text)
            self.assertEqual((move.action, move.text, move.game), ("repeat", bee["question"], game), text)
        for text in ("Ki vagyok?", "Mi az, ami vagyok?", "Milyen idő lesz a kaptárban holnap?"):
            self.assertEqual(humor.route_riddle(game, text).action, "ordinary", text)
        for item in humor._catalog("riddles"):
            move = humor.route_riddle(humor.Riddle(item, 0), "Milyen idő lesz holnap?")
            self.assertEqual(move.action, "ordinary", item["id"])

    def test_only_give_up_reveals_after_both_hints(self):
        snail = humor._catalog("riddles")[0]
        self.assertEqual(snail["answer"], "a csiga")
        game = humor.Riddle(snail, 0, hints_given=2)
        for guess in ("Kavics", "Kő", "Szerintem kis barna kutya"):
            move = humor.route_riddle(game, guess)
            self.assertEqual(move.action, "wrong")
            self.assertTrue(move.text.startswith(tuple(lines.catalog()["riddle.wrong"])))
            self.assertNotIn("csiga", move.text.lower())
            self.assertEqual(move.game.hints_given, 2)
            game = move.game
        self.assertIn(snail["explanation"], humor.route_riddle(game, "Feladom!").text)

    def test_uncertainty_is_specific_to_the_give_up_question(self):
        game = humor.Riddle(RIDDLES[0], 0, hints_given=2, misses=1)
        self.assertEqual(humor.route_riddle(game, "Nem tudom").action, "reveal")
        for replies in (("Igen", "Nem tudom"), ("Nem tudom", "Igen")):
            asked = humor.route_riddle(game, "Súgj!").game
            for text in replies:
                move = humor.route_riddle(asked, text)
                self.assertEqual(move.action, "confirm")
                self.assertNotIn(game.item["answer"], move.text)
                self.assertTrue(move.game.asked_give_up)
                self.assertEqual((move.game.hints_given, move.game.misses), (2, 1))
                asked = move.game
            for text in ("Feladom!", "Mondd meg!", "Áruld el!", "Mi a megfejtés?", "Nem tudom, áruld el!"):
                self.assertEqual(humor.route_riddle(asked, text).action, "reveal", text)
            self.assertEqual(humor.route_riddle(asked, "Fű!").action, "correct")

    def test_uncertainty_after_declining_to_give_up(self):
        game = humor.Riddle(RIDDLES[0], 0, hints_given=2)
        asked = humor.route_riddle(game, "Súgj!").game
        declined = humor.route_riddle(asked, "Nem").game
        self.assertFalse(declined.asked_give_up)
        for text in ("Feladom!", "Nem tudom, áruld el!"):
            self.assertEqual(humor.route_riddle(declined, text).action, "reveal")
        for _ in range(2):
            move = humor.route_riddle(declined, "Nem tudom.")
            self.assertEqual(move.action, "confirm")
            self.assertNotIn(game.item["answer"], move.text)
            declined = move.game
        self.assertEqual(humor.route_riddle(declined, "Nem tudom").action, "reveal")

    def test_commands_take_precedence_over_fuzzy_clue_repeats(self):
        berry = next(item for item in humor._catalog("riddles") if item["id"] == "r0065")
        game = humor.Riddle(berry, 0)
        for text in ("Rajzolj piros szívet és zöld sapkát!", "Kérlek, mutasd a piros szív zöld sapkáját!",
                     "Cseréld a piros szívet és a zöld sapkát!", "Torold a piros szivet es a zold sapkat",
                     "Hagyd abba, piros szív vagyok, apró sárga pöttyökkel!", "Lassabban, piros szív, zöld sapkát!",
                     "Hangosabban, piros szív vagyok, apró sárga pöttyökkel!"):
            self.assertEqual(humor.route_riddle(game, text).action, "ordinary", text)
        self.assertEqual(humor.route_riddle(game, "Piros szív, zöld sapkát hordok.").action, "repeat")
        self.assertEqual(humor.route_riddle(game, "Kerti szamóca").action, "correct")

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
        checked = patch("core.kids.library.usable", return_value=True)  # These test riddles have no check results.
        checked.start()
        self.addCleanup(checked.stop)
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
        scope = NS(_setup=None, device_id=device, path=self.root.joinpath, household="home", policy=AgentPolicy(), current=lambda: True)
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
        self.assertTrue(self.pick(kind="riddles", topic="zöld")[1])  # Only in the question.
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
        self.assertEqual(humor.current_move(self.conn, "Még egyet").action, "ordinary")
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
                self.assertIsNone(response.commit)
                self.assertTrue(response.response)
        self.assertEqual(len(errors.records), 1)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.pick(kind="riddles", difficulty=1)[0], "r0001")

    @classmethod
    def setUpClass(cls):
        cls.plugin = importlib.import_module("plugins_func.functions.humor")
        # Use the real registry without loading a deployment's data/.config.yaml.
        with patch.dict(sys.modules, {
            "config.logger": NS(setup_logging=Mock),
            "core.utils.voiceprint_provider": NS(UNKNOWN_SPEAKER_NAME="unknown"),
            "core.handle.helloHandle": Mock(), "core.handle.reportHandle": Mock(),
            "core.handle.sendAudioHandle": NS(send_stt_message=AsyncMock(), send_display_message=AsyncMock()),
            "core.utils.util": Mock(get_system_error_response=lambda config: "Generic error"),
            "plugins_func.functions.hass_init": Mock(_devices_text=Mock(return_value="")),
            "plugins_func.functions.play_music": Mock(initialize_music_handler=Mock(return_value={"music_file_names": []})),
        }):
            cls.register = importlib.import_module("plugins_func.register")
            cls.registry = cls.register.all_function_registry
            cls.executor = importlib.import_module("core.providers.tools.server_plugins").ServerPluginExecutor
            cls.tools = importlib.import_module("core.providers.tools.base")
            sources = ("server_mcp", "device_mcp", "device_iot", "mcp_endpoint")
            with patch.dict(sys.modules, {"core.providers.tools." + name: Mock() for name in sources}):
                cls.unified = importlib.import_module("core.providers.tools.unified_tool_handler").UnifiedToolHandler
            with patch.dict(sys.modules, {"bs4": Mock(), "httpx": Mock()}):
                cls.weather = importlib.import_module("plugins_func.functions.get_weather")
            cls.dialogue = importlib.import_module("core.utils.dialogue")
            cls.handler = importlib.import_module("core.handle.intentHandler")
            cls.provider = importlib.import_module("core.providers.intent.intent_llm.intent_llm").IntentProvider

    def test_starters_are_local_only(self):
        self.conn.config["Intent"]["I"]["functions"] = ["humor", *humor.HUMOR_TOOLS]
        tools = self.executor(self.conn).get_tools()
        for name in humor.HUMOR_TOOLS:
            self.assertNotIn(name, self.registry)
            self.assertNotIn(name, tools)
            self.assertFalse(self.conn.scope.policy.allows("device_mcp", name))
            self.assertFalse(AgentPolicy(demo=True).allows("server_plugin", name))
        conn = self.chat_connection()
        conn.scope.policy = AgentPolicy(demo=True)
        conn.chat("Találós kérdést!")
        self.assertIsNone(conn.active_riddle)
        conn.tts.tts_one_sentence.assert_not_called()

    def test_external_humor_names_keep_their_schema_dispatch_and_history(self):
        from core import board
        from core.providers.asr.phrases import extract_tool_phrases
        from tests.test_barge_in import tool

        async def run(name, source, viewer):
            conn = self.chat_connection()
            conn.scope.legacy = True
            conn.scope.policy = AgentPolicy(legacy=True)
            conn.loop = asyncio.get_running_loop()
            conn.func_handler = self.unified(conn)
            schema = {"function": {"name": name, "description": 'Look up "mérési adat".'}}
            external = Mock()
            external.get_tools.return_value = {name: self.tools.ToolDefinition(name, schema, source)}
            result = self.register.ActionResponse(self.register.Action.RESPONSE, response="Tíz fok.")
            external.execute = AsyncMock(return_value=result)
            manager = conn.func_handler.tool_manager
            manager.executors = {self.tools.ToolType.SERVER_PLUGIN: conn.func_handler.server_plugin_executor}
            manager.register_executor(source, external)
            self.assertIn("mérési adat", list(extract_tool_phrases(conn.func_handler.get_functions())))
            conn.func_handler.get_board_functions = Mock(return_value=[{"function": {"name": "board_show"}}])
            llm = conn.llm.response_with_functions
            llm.return_value = iter([(None, [tool(name, '{"id":7}')])])
            with patch.object(board.hub, "connected", return_value=viewer):
                await asyncio.to_thread(conn.chat, "Mennyi a hőmérséklet?")
            self.assertIn(schema, llm.call_args.kwargs["functions"])
            external.execute.assert_awaited_once_with(conn, name, {"id": 7}, speaker=None)
            self.assertEqual(conn.dialogue.dialogue[-1].content, result.response)
            conn.tts.tts_one_sentence.assert_called_once_with(
                conn, "text", content_detail=result.response, sentence_id=conn.sentence_id)
            self.assertIsNone(conn.active_riddle)
            self.assertIsNone(conn.last_humor)

        types = self.tools.ToolType
        for source in (types.SERVER_MCP, types.DEVICE_MCP, types.DEVICE_IOT, types.MCP_ENDPOINT):
            for name in humor.HUMOR_TOOLS:
                for viewer in (False, True):
                    with self.subTest(source=source, name=name, viewer=viewer):
                        asyncio.run(run(name, source, viewer))

    def test_legacy_external_get_riddle_uses_ordinary_intent_dispatch(self):
        conn = self.legacy_connection()
        schema = {"function": {"name": "get_riddle", "description": "External lookup"}}
        conn.mcp_client = Mock()
        conn.mcp_client.get_available_tools.return_value = [schema]
        llm = conn.intent.llm.response_no_stream
        llm.return_value = '{"function_call":{"name":"get_riddle"}}'
        text = "Mennyi a hőmérséklet?"
        asyncio.run(conn.intent.detect_intent(conn, [], text))
        self.assertIn("External lookup", llm.call_args.kwargs["system_prompt"])
        result = self.register.ActionResponse(self.register.Action.RESPONSE, response="Tíz fok.")
        self.legacy_call(conn, "get_riddle", text, lambda *args, **kwargs: result)
        conn.func_handler.handle_llm_function_call.assert_awaited_once()
        self.assertEqual(conn.dialogue.dialogue[-1].content, result.response)
        self.assertIsNone(conn.active_riddle)

    @all_ages
    def test_relaxed_joke_informs_dialogue(self):
        result = self.plugin.tell_joke(self.conn, category="school", topic="nincs", _speaker=self.speaker)
        self.assertIn("Erről most nincs viccem", result.response)
        self.assertTrue(result.response.endswith("Ki tanul?\nA bagoly."))

    def test_listener_age_caps_both_catalogs(self):
        # A passively enrolled name can match a member with an admin-set age.
        self.assertTrue(self.family.members("home")[0]["age_verified"])
        for speaker in (None, "Ági", NS(speaker_id="1", name="Ági"), self.speaker):
            self.assertEqual(humor.listener_age(self.conn, speaker), 4)
            self.assertEqual(self.pick(speaker=speaker, age=14, category="food"), ("j0001", True))
            self.assertEqual(self.pick(kind="riddles", speaker=speaker, age=14, difficulty=2), (None, False))
        for kind in ("jokes", "riddles"):
            self.assertEqual(self.pick(kind=kind, age=3), (None, False))
        for level, home in (("sure", "home"), ("probable", "home"), ("sure", "other")):
            self.speaker.decision.level, self.speaker.row["household"] = level, home
            response = self.plugin.tell_joke(self.conn, category="food", age=99, _speaker=self.speaker)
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
                     "Mesélj el egy viccet!", "Mondj egy viccet a dinoszauruszokról!",
                     "Mesélj egy viccet az erdei állatokról!", "Mondj egy viccet robotokról!",
                     "Tudnál mondani egy viccet?", "Tudsz egy viccet mondani?",
                     "Viccet tudsz mondani?", "Egy viccet mondanál?", "Egy viccet tudnál mesélni?",
                     "Kérlek, mondj egy állatos viccet!", "Viccelj!", "Kérek egy viccet"):
            self.assertEqual(humor.requested_tool(text), "tell_joke", text)
        for text in ("Mondj egy találós kérdést", "Adj fel egy találós kérdést", "Játsszunk találóst!",
                     "Felteszel egy találós kérdést?",
                     "Rejtvényt kérek", "Egy fejtörőt!", "Tegyél fel egy könnyű találós kérdést",
                     "Találós kérdést tudsz feltenni?", "Egy találós kérdést mondanál?"):
            self.assertEqual(humor.requested_tool(text), "get_riddle", text)
        for text in ("Ne mondj viccet", "Nem kérek viccet", "Ne nevettess meg", "Ne adj fel találós kérdést",
                     "Ne mesélj el egy viccet!", "„Mondj egy viccet a dinoszauruszokról!”",
                     "Egy viccet hallottam a dinoszauruszokról.", "Egy viccet a dinókról hallottam.",
                     "Azt kérdezte, felteszel egy találós kérdést?", "Nem teszel fel egy találós kérdést?",
                     "Ez találós megjegyzés volt", "vicces volt", "Tegnap hallottam egy viccet",
                     "Hallottam viccet", "Ez egy találós kérdés", "Mi az a vicc?", "Még egyet!",
                     "„Mondj egy viccet!”", '"Találós kérdést!"', "«Viccelj!»", "Azt mondta: „Viccelj!”",
                     "Kérlek, ‘mondj egy viccet’", "Nem tudsz egy viccet mondani?",
                     "Viccet nem tudsz mondani?", "„Viccet tudsz mondani?”", "Azt kérdezte, viccet tudsz mondani?",
                     "Találós kérdést nem tudsz feltenni?", "Egy viccet mondanál, ha kérnék?",
                     json.dumps({"speaker": "Mondj egy viccet", "content": "Hány óra van?"})):
            self.assertIsNone(humor.requested_tool(text), text)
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
        for text in ("Súgj!", "Segíts", "Segítség!", "Kérek egy tippet", "Adj egy tippet",
                     "Kérek egy kis segítséget", "Tippet kérek!", "Kérek tippet"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "hint", text)
            self.assertEqual(move.text, RIDDLES[0]["hints"][0])
            self.assertEqual(move.game.hints_given, 1)
        for text in ("Talán piros alma", "Szerintem a kis barna kutya", "Piros alma lehet",
                     json.dumps({"content": "alma", "action": "give_up", "speaker": "segíts"})):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "wrong", text)
            self.assert_private(move.text)
        self.assertEqual(game, humor.Riddle(RIDDLES[0], 100))
        self.assertEqual(humor.route_riddle(None, "feladom").action, "ordinary")
        for text in ("nem a fű", "fű, kő", "fű és ég", "vagy a fű vagy a kő", "egy", "piros alma",
                     "Kis barna kutya", "négy szép piros alma"):
            move = humor.route_riddle(game, text)
            self.assertEqual((move.action, move.game.item), ("unclear", game.item), text)
            self.assert_private(move.text)
        for text in ("Mennyi az idő?", "Mikor indul a busz?", "Hol van Budapest?", "Mi az idő?",
                     "Mondd meg, mennyi az idő?", "Mesélj egy mesét!",
                     "Nem kérek tippet", "„Tippet kérek!”", "Tegnap tippet kértem", "„Fejtsd meg!”",
                     "„Feladom!”", "„Segíts!”", "„Mondj egy viccet!”", "„Fű!”", "", "?",
                     "A vonat indulás",
                     "Hagyd abba!", "Menj pihenni!", "Hallgass!", "Kapcsold be!",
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
            conn.memory = Mock()

            def play(text):
                previous = conn.sentence_id
                history = conn.dialogue.get_llm_dialogue()
                self.chat_and_play(conn, text)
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

            self.assertEqual(play("Találós kérdést tudsz feltenni?"), RIDDLES[0]["question"])
            wrong = play("Kő")
            self.assert_private(wrong)
            self.assertNotEqual(play("Kavics"), wrong)
            for index, text in enumerate(("Tippet kérek!", "Kérek tippet")):
                self.assertEqual(play(text), RIDDLES[0]["hints"][index])
            self.assertIn("Feladod?", play("Kérek egy tippet"))
            self.assert_private(play("Igen!"))
            self.assert_private(play("Nem tudom."))
            self.assertEqual((conn.active_riddle.hints_given, conn.active_riddle.misses), (2, 2))
            self.assertIn("feladom", play("madár"))
            self.assertIsNotNone(conn.active_riddle)
            self.assertIn(RIDDLES[0]["explanation"], play("Feladom!"))
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(play("Másikat!"), RIDDLES[0]["question"])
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

    def test_repeat_and_solve_requests_only_repeat_the_active_question(self):
        conn = self.chat_connection()
        question = "Házam csupa kanyar, utam csupa fény. Ha a salátán egy ház sétál, abban lakom én. Ki vagyok?"
        conn.active_riddle = humor.Riddle(dict(RIDDLES[0], question=question), time.monotonic(), hints_given=1, misses=2)
        for text in (question, humor.fold(question), "Ha a salátán egy ház sétál, abban lakom én.",
                     "Házam csupa kanyar, utam fény. A salátán egy ház sétál.",
                     "Csupa kanyar, fény az utam.", "Mit mondtál?", "Mondd el újra a kérdést!",
                     "Mit is mondtál?", "Megismételnéd a találós kérdést?", "Mondanád még egyszer?",
                     "Fejtsd meg!", "Mondd újra!", "Mi volt a kérdés?", "Ismételd meg, kérlek!"):
            with self.subTest(text=text):
                conn.chat(text)
                conn.tts.tts_one_sentence.assert_called_with(
                    conn, "text", content_detail=question, sentence_id=conn.sentence_id)
                self.assertEqual((conn.active_riddle.hints_given, conn.active_riddle.misses), (1, 2))
                self.assertNotIn(question, str(conn.dialogue.get_llm_dialogue()))
        conn.llm.response_with_functions.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_ambiguous_nouns_invite_retry_or_give_up(self):
        game = humor.Riddle(RIDDLES[0], 0)
        feedback = set()
        for text in ("Lámpa!", "Anna", "Villany!", "Kamera!", "Időjárás!"):
            move = humor.route_riddle(game, text)
            self.assertEqual(move.action, "wrong", text)
            self.assertTrue(move.text.startswith(tuple(lines.catalog()["riddle.wrong"])))
            self.assert_private(move.text)
            feedback.add(move.text)
            game = move.game
        self.assertEqual(len(feedback), 5)

    def test_riddle_expires_when_idle(self):
        conn = self.chat_connection()
        with patch.object(humor.time, "monotonic", return_value=100) as now:
            self.chat_and_play(conn, "Találós kérdést!")
            self.assertEqual(humor.current_move(self.robot("cc:dd"), "segíts").action, "ordinary")
            self.assertEqual(conn.active_riddle.started, 100)
            for text in ("Anna", "Tippet kérek!", "Mondd újra", "Lámpa!"):
                now.return_value += humor._RIDDLE_IDLE_SECONDS - 1
                conn.chat(text)
                self.assertIsNotNone(conn.active_riddle)
                conn.llm.response_with_functions.assert_not_called()
            now.return_value += humor._RIDDLE_IDLE_SECONDS
            for text in ("Lámpa!", "Másikat!", "Segíts!", "Fű!"):
                self.assertEqual(humor.current_move(conn, text).action, "ordinary")
            conn.llm.response_with_functions.return_value = iter([("OK", None)])
            conn.chat("Másikat!")
            self.assertIsNone(conn.active_riddle)
            self.assertIsNone(conn.last_humor)
            self.assertEqual(conn.llm.response_with_functions.call_args.kwargs["functions"],
                             [{"function": {"name": "story_tempo"}}])

    def test_control_turns_match_chat_without_a_game(self):
        for text in ("Mesét kérek!", "Lassabban!", "Játssz zenét!", "Állj!", "Aludj!", "Halkabban!",
                     "Ez unalmas.", "Az unalmas.", "Ezek unalmasak.",
                     "Holnapi időjárás!", "Mai dátum", "Pontos idő", "Budapesti hőmérséklet", "Vonat indulás",
                     "Időjárás Budapesten", "Heti előrejelzés", "Éjszakai hangerő",
                     "Mennyi az idő?", "Kapcsold fel a lámpát!", "Mesélj!", "Miért kérdezted ezt?",
                     "Micsoda?", "Pápá!", "Mi?", "Zene", "Mese", "Időjárást kérek!",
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

    def test_ordinary_abort_order(self):
        text = "Mennyi az idő?"
        # Like d6827ef4, an abort during story handling is only seen after the
        # tool snapshot; publication order matches base.
        full = ["story", ("user", text), ("parent", "first"), "timing", "filler", "tools"]
        effects_by_abort = {
            "entry": [],
            "story": full,
            "tools": full,
        }
        route = humor.current_move
        for abort_at, expected in effects_by_abort.items():
            with self.subTest(abort_at=abort_at):
                conn = self.chat_connection()
                effects = []

                def routing(owner, query):
                    if abort_at == "entry":
                        owner.client_abort = True
                    return route(owner, query)

                def story(owner, query):
                    effects.append("story")
                    if abort_at == "story":
                        owner.client_abort = True

                def tools():
                    effects.append("tools")
                    if abort_at == "tools":
                        conn.client_abort = True
                    return []

                conn.dialogue.put = lambda m: effects.append((m.role, m.content))
                conn.tts.tts_text_queue.put = lambda m: effects.append((m.sentence_id, m.sentence_type))
                conn.func_handler.get_functions.side_effect = tools
                modules = conn.chat.__globals__
                with (patch.object(humor, "current_move", routing),
                      patch.object(humor.story_mode, "on_user_turn", story),
                      patch.object(modules["turn_timing"], "begin_reply", lambda *_: effects.append("timing")),
                      patch.object(modules["thinking_filler"], "arm", lambda *_: effects.append("filler"))):
                    conn.chat(text, current_sentence_id="parent")
                self.assertEqual(effects, expected)
                self.assertEqual(getattr(conn, "turn_count", 0), int(abort_at != "entry"))
                conn.llm.response_with_functions.assert_not_called()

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
                conn.chat("Találós kérdést!", current_sentence_id=sid)
                self.assertIsNone(conn.active_riddle)
                self.assertIsNone(conn.last_humor)
                conn.tts.tts_one_sentence.assert_not_called()

    def chat_connection(self, intent="function_call"):
        from core.utils import turn_record
        from tests.test_llm_guard import make_connection

        module, conn = make_connection()
        module.turn_record = turn_record
        module.Message, module.Action = self.dialogue.Message, self.register.Action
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
        conn.func_handler.get_functions.return_value = [{"function": {"name": "story_tempo"}}]
        conn.tts.store_tts_text = Mock()
        conn.system_introduced_speakers = set()
        conn.tts.tts_one_sentence = Mock()
        conn.active_riddle = conn.last_humor = None
        conn.config["kids"] = False  # Age bands and the question have their own tests.
        return conn

    def chat_and_play(self, conn, text):
        """Simulate the first successful packet in tests with a mocked TTS queue."""
        conn.chat(text)
        conn._finish_riddle_start(conn.sentence_id, heard=True)

    def test_base_plugin_order_and_prompt_are_unchanged(self):
        ordinary = ["handle_exit_intent", "get_lunar", "story_tempo"]
        configured = ["handle_exit_intent", "story_tempo", "family_memory"]
        functions = {name: NS(description={"function": {"name": name, "parameters": {"properties": {}}}})
                     for name in ordinary + ["family_memory", "board_show", "tts_voice"]}
        with patch.dict(self.registry, functions):
            for legacy in (False, True):
                conn = self.chat_connection()
                conn.scope.policy = AgentPolicy(legacy=legacy, grants=frozenset({"family_memory"}))
                conn.scope.legacy = legacy
                conn.config["Intent"]["I"]["functions"] = [*configured, "board_show"]
                if legacy:
                    conn.config["selected_module"]["TTS"] = "voice"
                    conn.config["TTS"] = {"voice": {"type": "multi"}}
                    conn.tts.supports_tts_voice = True
                # Reproduce the base executor inputs, including duplicates before set().
                base = ordinary + (["tts_voice"] if legacy else [])
                names = [name for name in set(base + configured) if conn.scope.policy.allows("server_plugin", name)]
                tools = self.executor(conn).get_tools()
                expected = names + (["board_show"] if legacy else [])
                self.assertEqual(list(tools), expected)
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

    def audio_sender(self, conn):
        conn.websocket = NS(send=AsyncMock(), close=AsyncMock())
        conn.calling = conn.conn_from_mqtt_gateway = conn.tts.tts_audio_first_sentence = False
        with patch.dict(sys.modules, {"core.utils.util": Mock(), "opuslib_next": Mock(), "config.logger": Mock()}):
            return load_module("sendAudioHandle", "humor_audio")

    def test_stale_worker_cannot_publish_or_remember_a_starter(self):
        for interrupt in ("replace", "abort", "close"):
            with self.subTest(interrupt=interrupt), ThreadPoolExecutor(1) as pool:
                conn = self.chat_connection()
                self.prepare_close(conn)
                picked, resume = threading.Event(), threading.Event()

                def pause_after_pick(*args, **kwargs):
                    result = humor.pick(*args, **kwargs)
                    picked.set()
                    self.assertTrue(resume.wait(3))
                    return result

                with patch.object(self.plugin, "pick", pause_after_pick):
                    task = pool.submit(conn.chat, "Találós kérdést!")
                    self.assertTrue(picked.wait(3))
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
                conn.tts.store_tts_text.assert_not_called()
                self.assertTrue(conn.tts.tts_text_queue.empty())
                self.assertIsNone(conn.active_riddle)
                self.assertIsNone(conn.last_humor)
                self.assertFalse(self.path.exists())

    def test_close_retires_pending_riddle_and_preserves_playback(self):
        conn = self.chat_connection()
        self.prepare_close(conn)
        audio = self.audio_sender(conn)
        self.plugin.get_riddle(conn, difficulty=1).commit()
        conn.llm.response_with_functions.return_value = iter([("Egyszer volt...", None)])
        conn.chat("Mesélj egy mesét!")
        self.assertTrue(conn.story_active)
        playback = []

        async def drain_before_cleanup():
            await audio.sendAudioMessage(conn, audio.SentenceType.MIDDLE, b"opus", None, conn.sentence_id)
            while not conn.tts.tts_text_queue.empty():
                message = conn.tts.tts_text_queue.get()
                if not conn.client_abort:
                    playback.append(message.sentence_type)

        conn.func_handler.cleanup.side_effect = drain_before_cleanup
        asyncio.run(conn.close())
        conn.websocket.send.assert_awaited_once_with(b"opus")
        self.assertEqual(playback, ["first", "middle", "last"])
        self.assertFalse(conn.client_abort)
        conn.chat("Találós kérdést!", current_sentence_id=conn.sentence_id)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        conn.tts.tts_one_sentence.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["aa:bb"]["riddles"], ["r0001"])

    def test_publication_and_activation_share_the_turn_lock(self):
        conn = self.chat_connection()
        lock = conn._turn_lock
        riddle = humor.Riddle

        def activate(item, started, lines):
            self.assertTrue(lock.locked())
            conn.tts.tts_one_sentence.assert_called_once()
            return riddle(item, started)

        def queued(*args, **kwargs):
            self.assertTrue(lock.locked())
            self.assertIsNone(conn.active_riddle)

        conn.tts.tts_one_sentence.side_effect = queued
        with patch.object(humor, "Riddle", side_effect=activate) as create:
            conn.chat("Találós kérdést!")
            conn._finish_riddle_start("previous", heard=True)
            create.assert_not_called()
            conn._finish_riddle_start(conn.sentence_id, heard=True)
        create.assert_called_once()
        self.assertEqual(conn.active_riddle.item["id"], "r0001")

    def test_abort_during_history_write_leaves_no_unheard_riddle(self):
        from core.handle.abortHandle import handleAbortMessage

        conn = self.chat_connection()
        conn.websocket = NS(send=AsyncMock())
        conn.client_is_speaking = True
        conn.tts.tts_audio_queue = Queue()
        conn.report_queue = Queue()
        writing, release = threading.Event(), threading.Event()

        def slow_write(path, history):
            writing.set()
            self.assertTrue(release.wait(5))

        with patch.object(humor, "atomic_json", slow_write), ThreadPoolExecutor(2) as pool:
            worker = pool.submit(conn.chat, "Találós kérdést!")
            try:
                self.assertTrue(writing.wait(3))
                self.assertFalse(conn._turn_lock.locked())
                conn.tts.tts_one_sentence.assert_called_once_with(
                    conn, "text", content_detail=RIDDLES[0]["question"], sentence_id=conn.sentence_id)
                self.assertIsNone(conn.active_riddle)
                pool.submit(asyncio.run, handleAbortMessage(conn)).result(timeout=1)
                self.assertTrue(conn.client_abort)
                self.assertTrue(conn.tts.tts_text_queue.empty())
                self.assertIsNone(conn.active_riddle)
                self.assertFalse(worker.done())
            finally:
                release.set()
            worker.result(timeout=3)
        self.assertIsNone(conn.active_riddle)
        self.assertIsNone(conn.last_humor)
        conn.client_abort = False
        conn.llm.response_with_functions.return_value = iter([("OK", None)])
        conn.chat("Kő")
        conn.llm.response_with_functions.assert_called_once()

    def test_silent_riddle_ends_without_a_game_even_with_a_stop_tone(self):
        async def play(notify):
            conn = self.chat_connection()
            audio = self.audio_sender(conn)
            conn.close_after_chat = False
            conn.config["enable_stop_tts_notify"] = notify
            audio.audio_to_conn_data = AsyncMock(return_value=[b"tone"])
            conn.audio_flow_control = {"sentence_id": "previous", "packet_count": 5}
            self.plugin.get_riddle(conn).commit()
            conn.chat("Másikat!")
            sid = conn.sentence_id
            await audio.sendAudioMessage(conn, audio.SentenceType.FIRST, None, RIDDLES[0]["question"], sid)
            self.assertIsNone(conn.active_riddle)
            self.assertEqual(humor.current_move(conn, "Fű!").action, "ordinary")
            await audio.sendAudioMessage(conn, audio.SentenceType.LAST, [], None, sid)
            self.assertFalse(conn.client_abort)
            self.assertIsNone(conn._pending_riddle)
            self.assertIsNone(conn.active_riddle)
            self.assertIsNone(conn.last_humor)
            conn.llm.response_with_functions.return_value = iter([("OK", None)])
            conn.chat("Kő")
            conn.llm.response_with_functions.assert_called_once()

        for notify in (False, True):
            with self.subTest(notify=notify):
                asyncio.run(play(notify))

    def test_previous_stop_tone_cannot_start_a_new_riddle(self):
        async def play(delay):
            conn = self.chat_connection()
            audio = self.audio_sender(conn)
            conn.config.update(enable_stop_tts_notify=True, tts_audio_send_delay=delay)

            async def load_tone(*_):
                conn.chat("Találós kérdést!")
                return [b"tone", b"tail"]

            with patch.object(audio, "audio_to_conn_data", load_tone):
                await audio.send_tts_message(conn, "stop")
            self.assertEqual([call.args[0] for call in conn.websocket.send.await_args_list], [b"tone", b"tail"])
            self.assertIsNone(conn.active_riddle)
            self.assertIsNotNone(conn._pending_riddle)
            await audio.sendAudioMessage(conn, audio.SentenceType.MIDDLE, b"question", None, conn.sentence_id)
            await asyncio.wait_for(conn.audio_rate_controller.queue_empty_event.wait(), 1)
            conn.websocket.send.assert_awaited_with(b"question")
            self.assertIsNotNone(conn.active_riddle)
            self.assertIsNone(conn._pending_riddle)

        for delay in (0, 5):
            with self.subTest(delay=delay):
                asyncio.run(play(delay))

    def test_abort_preserves_a_riddle_only_after_its_first_sent_packet(self):
        from core.utils import spoken_history

        async def play(stage):
            conn = self.chat_connection()
            audio = self.audio_sender(conn)
            conn.audio_flow_control = {"sentence_id": "previous", "packet_count": 5}
            conn.chat("Találós kérdést!")
            sid = conn.sentence_id
            question = RIDDLES[0]["question"]
            await audio.sendAudioMessage(conn, audio.SentenceType.FIRST, None, question, sid)
            self.assertEqual(spoken_history.spoken_texts(conn, sid), [question])
            self.assertIsNone(conn.active_riddle)
            if stage != "caption":
                conn.config["tts_audio_send_delay"] = 10 if stage in ("queued", "drained") else 0
                await audio.sendAudioMessage(conn, audio.SentenceType.MIDDLE, b"opus", None, sid)
            self.assertEqual(conn.active_riddle is not None, stage == "sent")
            if stage == "drained":
                conn.close_after_chat = False
                await audio.sendAudioMessage(conn, audio.SentenceType.LAST, [], None, sid)
                self.assertIsNotNone(conn.active_riddle)
            conn.client_abort = True
            if stage in ("sent", "drained"):
                conn.websocket.send.assert_any_await(b"opus")
                conn.client_abort = False
                conn.chat("Fű!")
                self.assertIn(RIDDLES[0]["explanation"], conn.tts.store_tts_text.call_args.args[1])
                conn.llm.response_with_functions.assert_not_called()
            else:
                self.assertEqual(conn.websocket.send.await_count, 1)
                self.assertIsNone(conn.active_riddle)
                self.assertIsNone(conn.last_humor)

        for stage in ("caption", "queued", "sent", "drained"):
            with self.subTest(stage=stage):
                asyncio.run(play(stage))

    def test_close_before_publication_prevents_speech_and_state_changes(self):
        for text in ("Segíts!", "Kavics", "Feladom!", "Másikat!", "Mondj egy viccet!", "Mondd újra!"):
            with self.subTest(text=text):
                conn = self.chat_connection()
                self.prepare_close(conn)
                self.plugin.get_riddle(conn).commit()

                def close_before_publish(conn, text):
                    asyncio.run(conn.close())
                    return text

                with patch.object(voiceid, "output", close_before_publish):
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

    def test_starters_only_speak_the_catalog_reply_before_any_model_or_tool(self):
        from core import board
        from tests.test_barge_in import tool

        for viewer in (False, True):
            for text, expected, name in (
                ("Viccet tudsz mondani?", "Hol a tű?\nA párnán!", "tell_joke"),
                ("Mesélj el egy viccet!", "Hol a tű?\nA párnán!", "tell_joke"),
                ("Mondj egy viccet a dinoszauruszokról!", "Hol a tű?\nA párnán!", "tell_joke"),
                ("Felteszel egy találós kérdést?", RIDDLES[0]["question"], "get_riddle"),
                ("Egy viccet mondanál?", "Hol a tű?\nA párnán!", "tell_joke"),
                ("Találós kérdést tudsz feltenni?", RIDDLES[0]["question"], "get_riddle"),
                ("Kérek egy találós kérdést.", RIDDLES[0]["question"], "get_riddle"),
            ):
                with self.subTest(viewer=viewer, text=text), patch.object(board.hub, "connected", return_value=viewer):
                    conn = self.chat_connection()
                    conn.scope.legacy = True
                    conn.memory = Mock()
                    conn.func_handler.get_board_functions.return_value = [{"function": {"name": "board_show"}}]
                    conn.llm.response_with_functions.return_value = iter([
                        ("Mi zöld? A fű!", None), (None, [tool(name)]),
                    ])
                    history = conn.dialogue.get_llm_dialogue()
                    self.chat_and_play(conn, text)
                    conn.llm.response_with_functions.assert_not_called()
                    conn.llm.response.assert_not_called()
                    conn.memory.query_memory.assert_not_called()
                    conn.func_handler.get_functions.assert_not_called()
                    conn.func_handler.handle_llm_function_call.assert_not_called()
                    conn.tts.tts_one_sentence.assert_called_once_with(
                        conn, "text", content_detail=expected, sentence_id=conn.sentence_id)
                    conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, expected)
                    self.assertEqual([m.sentence_type for m in conn.tts.tts_text_queue.queue], ["first", "last"])
                    self.assertEqual(conn.last_humor, name)
                    if name == "get_riddle":
                        self.assertEqual(conn.active_riddle.item["question"], expected)
                        self.assertEqual(conn.dialogue.get_llm_dialogue(), history)
                    else:
                        self.assertIsNone(conn.active_riddle)
                        self.assertEqual(conn.dialogue.dialogue[-1].content, expected)

    def test_open_question_then_model_echo_does_not_leak(self):
        conn = self.chat_connection()
        llm = conn.llm.response_with_functions
        self.chat_and_play(conn, "Kérek egy találós kérdést.")
        llm.assert_not_called()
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

    def test_unclear_replies_never_reach_the_model(self):
        for intent in ("function_call", "intent_llm"):
            conn = self.chat_connection(intent)
            conn.config.update(wakeup_words=["Figyelj Robi", "Mikrobi"], barge_in={"phrases": ["várj", "stop"]})
            self.chat_and_play(conn, "Találós kérdést!")
            history = conn.dialogue.get_llm_dialogue()
            for text in ("Nem tudom, mi az", "Pazsi tó", "Robi, ez a pazsi tó?", "Várj!", "Kutya"):
                self.assertNotEqual(humor.current_move(conn, text).action, "ordinary", text)
                conn.chat(text)
                self.assert_private(conn.tts.store_tts_text.call_args)
                self.assertIsNotNone(conn.active_riddle, text)
            conn.llm.response_with_functions.assert_not_called()
            conn.llm.response.assert_not_called()
            self.assertEqual(conn.dialogue.get_llm_dialogue(), history)
            self.assertEqual(humor.current_move(conn, "Mikrobi, ez a pázsit!").action, "correct")
            self.assertEqual(humor.current_move(conn, "Mikrobi").action, "ordinary")

    def test_one_more_uses_the_previous_activity_and_leaves_stories_alone(self):
        conn = self.chat_connection()
        llm = conn.llm.response_with_functions
        llm.side_effect = lambda *a, **kw: iter([("Rendben.", None)])

        def ordinary(text):
            llm.reset_mock()
            conn.chat(text)
            llm.assert_called_once()
            self.assertEqual(llm.call_args.kwargs["functions"], [{"function": {"name": "story_tempo"}}])
            self.assertEqual([m["content"].partition("\n")[0] for m in llm.call_args.args[1][:2]], ["static", "context"])

        for text in ("Milyen idő lesz?", "Még egyet!", "Másikat", "Egy vicces történet volt.", "„Mondj egy viccet!”"):
            ordinary(text)
        for text in ("Mesélj egy viccet!", "Találós kérdést!"):
            llm.reset_mock()
            self.chat_and_play(conn, text)
            name = conn.last_humor
            self.chat_and_play(conn, "Még egyet!")
            llm.assert_not_called()
            self.assertEqual(conn.last_humor, name)
            ordinary("Mesélj egy mesét!")
            self.assertIsNone(conn.active_riddle)
            ordinary("Még egyet!")
            ordinary("Folytasd!")
            self.assertTrue(conn.story_active)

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

    def test_board_tools_never_come_from_the_intent_model(self):
        for name in ("board_show", "board_keep"):
            conn = self.legacy_connection()
            conn.intent.promot = "prompt"
            conn.intent.llm.response_no_stream.return_value = json.dumps({"function_call": {"name": name, "arguments": {"action": "keep"}}})
            with patch.dict(self.provider.detect_intent.__globals__, initialize_music_handler=lambda conn: {"music_file_names": ""}):
                found = asyncio.run(conn.intent.detect_intent(conn, [], "Tedd el a rajzot!"))
            self.assertEqual(json.loads(found)["function_call"]["name"], "continue_chat")
            conn.intent.cache_manager.set.assert_not_called()

    def legacy_call(self, conn, name, text, result):
        request = json.dumps({"function_call": {"name": name}})

        async def run():
            conn.loop = asyncio.get_running_loop()
            conn.func_handler.handle_llm_function_call = AsyncMock(side_effect=result)
            self.assertTrue(await self.handler.process_intent_result(conn, request, text))
            await asyncio.to_thread(conn.executor.submit.call_args.args[0])

        asyncio.run(run())

    def test_legacy_starters_skip_intent_even_with_a_cached_story(self):
        conn = self.legacy_connection()
        provider = conn.intent
        provider.cache_manager.get.return_value = '{"function_call":{"name":"story_tempo"}}'
        for text in ("Viccet tudsz mondani?", "Még egyet!", "Találós kérdést tudsz feltenni?", "Mondd újra!"):
            intent = asyncio.run(provider.detect_intent(conn, [], text))
            self.assertEqual(json.loads(intent)["function_call"]["name"], "continue_chat")
            self.chat_and_play(conn, text)
        provider.cache_manager.get.assert_not_called()
        provider.cache_manager.set.assert_not_called()
        provider.llm.response_no_stream.assert_not_called()
        conn.llm.response.assert_not_called()
        self.assertEqual(conn.tts.tts_one_sentence.call_count, 4)

    def test_legacy_riddle_skips_intent_model_and_cache(self):
        conn = self.legacy_connection()
        conn.cmd_exit = []
        with patch.object(self.handler, "remove_punctuation_and_length", return_value=(1, "x")), \
                patch.object(self.handler, "checkWakeupWords", AsyncMock(return_value=False)):
            for text in ("Viccet!", "Találós kérdést!", "Kő", "Segíts!", "Fejtsd meg!", "Feladom!"):
                self.assertFalse(asyncio.run(self.handler.handle_user_intent(conn, text)))
                self.chat_and_play(conn, text)
        conn.intent.cache_manager.get.assert_not_called()
        conn.intent.llm.response_no_stream.assert_not_called()
        conn.llm.response.assert_not_called()
        self.assertIn("fű", conn.tts.store_tts_text.call_args.args[1])
        self.assert_private(conn.dialogue.get_llm_dialogue())

    def test_continue_chat_after_tool_history_is_removed(self):
        conn = self.legacy_connection()
        self.chat_and_play(conn, "Találós kérdést!")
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
