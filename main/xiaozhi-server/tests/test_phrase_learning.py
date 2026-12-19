"""Offline phrase learning tests for unittest and pytest."""

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.ai_robot_paths import load_module

# config.logger needs data/.config.yaml: block it so phrase_learning falls back to stdlib logging
with patch.dict(sys.modules, {"config.logger": None}):
    learning = load_module("phrase_learning")

NOW = 1_800_000_000
DAY = 86400
DEVICE = "9C-01-AF"


class LearningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(learning.reset_for_tests)
        self.path = Path(directory.name) / "data" / "learned_phrases.json"
        self.reload()

    def reload(self):
        learning.reset_for_tests()
        learning.configure(path=self.path)

    def turn(self, text, t=0, device=DEVICE, **kwargs):
        return learning.record_turn(device, text, now=NOW + t, **kwargs)

    def phrases(self, t=0, **kwargs):
        return learning.learned_phrases(now=NOW + t, **kwargs)

    def stored(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_similarity(self):
        self.assertEqual(learning._ratio("  BKV-t, kérlek!", "bkv-t kérlek"), 1)
        self.assertLess(learning._ratio("kor", "kór"), 1)
        self.assertAlmostEqual(learning._soundalike("gond", "mondd"), 0.67, places=2)
        self.assertAlmostEqual(learning._soundalike("kamion", "Kamilla"), 0.62, places=2)
        self.assertLess(learning._soundalike("kutyáról", "macskáról"), 0.34)
        self.assertEqual(learning._best_ngram("kamion", "Mesélj a Kamionról!"), ("Kamionról", 0.8))

    def test_table(self):
        events = self.turn("Mondd újra.", raw_text="Gond újra.")
        self.assertEqual(events, [dict(phrase="Mondd újra", source="table", heard="Gond", weight=1.0)])
        self.assertEqual(self.phrases(), ["Mondd újra"])
        self.assertEqual(self.stored()["phrases"]["mondd újra"]["heard"], ["Gond"])

    def test_multiple_table_spans_and_speaker_wrapper(self):
        raw = json.dumps({"content": "kamion, gond újra!"})
        text = json.dumps({"speaker": "Tom", "content": "Kamilla, mondd újra!"})
        # Adjacent replacements form one span.
        self.assertEqual(self.turn(text, raw_text=raw)[0]["phrase"], "Kamilla mondd")
        events = self.turn("Kamilla kérlek mondd újra", device="B", raw_text="kamion kérlek gond újra")
        self.assertEqual([e["phrase"] for e in events], ["Kamilla", "mondd újra"])
        self.assertEqual(self.turn("Kamilla!", device="C", raw_text="KAMILLA"), [])

    def test_record_correction_and_variants(self):
        learning.record_correction(DEVICE, "kamion", "Kamilla", now=NOW)
        entry = self.stored()["phrases"]["kamilla"]
        self.assertEqual(entry, dict(text="Kamilla", score=1.0, count=1, sources={"table": 1},
                                     updated=NOW, first_seen=NOW, last_seen=NOW,
                                     heard=["kamion"], devices=["9c:01:af"]))
        for i, heard in enumerate(["Kamion", "kamion", "kamra", "Kaméleon", "Kanilla", "kanna", "kamil"]):
            learning.record_correction("9c:01:af", heard, "Kamilla", source="explicit", now=NOW + i)
        entry = self.stored()["phrases"]["kamilla"]
        self.assertEqual(entry["count"], 8)
        self.assertEqual(entry["sources"], {"table": 1, "explicit": 7})
        self.assertEqual(len(set(entry["heard"])), 5)
        self.assertEqual(entry["devices"], ["9c:01:af"])
        self.assertEqual(entry["last_seen"], NOW + 6)

    def test_contrasts(self):
        for i, correction in enumerate([
            "Nem kamion, hanem Kamilla!",
            "Nem, nem a kamion, hanem a Kamilla!",
            "Nem azt mondtam, hogy kamion, hanem hogy Kamilla.",
            "Nem azt kérdeztem, hogy kamion, hanem Kamilla akartam mondani.",
            "Kamilla, nem a kamion.",
        ]):
            with self.subTest(correction=correction):
                self.turn("Mesélj a kamionról!", device=str(i))
                self.assertEqual(self.turn(correction, 120, str(i)), [
                    dict(phrase="Kamilla", source="explicit", heard="kamion", weight=3.0)
                ])

    def test_contrast_needs_recent_echo_or_bot(self):
        self.assertEqual(self.turn("Nem kamion, hanem Kamilla"), [])
        self.turn("kamion", 1)
        self.assertEqual(self.turn("Nem kamion, hanem Kamilla", 122), [])
        self.turn("Mi az idő?", device="B")
        self.assertEqual(self.turn("Nem kamion, hanem Kamilla", 5, "B"), [])
        bot = "A kamion érdekel?"
        self.assertEqual(self.turn("Kamilla, nem kamion", device="C", bot_reply=bot), [])
        events = self.turn("Nem kamion, hanem Kamilla", device="D", bot_reply=bot)
        self.assertEqual(events[0]["phrase"], "Kamilla")

    def test_mondtam_forms(self):
        examples = [
            ("hívd fel kamion", "Kamillát mondtam", "Kamilla"),
            ("BKK", "BKV-t mondtam", "BKV"),
            ("Béla", "Bencét mondtam", "Bence"),
            ("hívd fel Pistát", "De én Pistit mondtam", "Pisti"),
            ("bicikli", "autót mondtam", "autó"),
            ("Péter", "Pált mondtam", "Pál"),
            ("villamos", "buszt mondtam", "busz"),
            ("ma", "holnapot mondtam", "holnapot"),
            ("kiflit", "kenyeret mondtam", "kenyeret"),
            ("a hegy", "Nagy Pált mondtam", "Nagy Pál"),
            ("merre", "Nem, én azt mondtam, hogy menjünk haza", "menjünk haza"),
            ("merre", "Azt mondtam, hogy nem megyek", "nem megyek"),
        ]
        for i, (prev, correction, expected) in enumerate(examples):
            with self.subTest(correction=correction):
                self.turn(prev, device=str(i))
                event, = self.turn(correction, 10, str(i))
                self.assertEqual((event["source"], event["phrase"]), ("explicit", expected))
                if i == 0:
                    self.assertEqual(event["heard"], "kamion")
                if prev == "ma":
                    self.assertIsNone(event["heard"])

    def test_mondtam_needs_recent_prev(self):
        self.assertEqual(self.turn("Kamillát mondtam"), [])
        self.turn("kamion", 10)
        self.assertEqual(self.turn("Kamillát mondtam", 131), [])

    def test_confirm(self):
        cases = [
            ("Kamillára gondolsz?", "Igen", "Kamilla"),
            ("Nem értettem, Kamillára gondolsz?", "Igen", "Kamilla"),
            ("Talán Bencére gondoltál?", "Hát igen!", "Bence"),
            ("Nem értem. Pistire gondolsz?", "Aha", "Pisti"),
            ("Arra gondolsz, hogy a kék busz?", "Igen, arra", "kék busz"),
            ("Úgy érted, hogy Józsi?", "Így van", "Józsi"),
            ("Úgy érted Miskolc?", "Ja", "Miskolc"),
            ("Azt mondtad, hogy az alma?", "Pontosan!", "alma"),
            ("BKV-t mondtad?", "Persze", "BKV"),
            ("Kamillát mondtad?", "Úgy van", "Kamilla"),
        ]
        for i, (bot, answer, expected) in enumerate(cases):
            with self.subTest(bot=bot):
                self.assertEqual(self.turn(answer, device=str(i), bot_reply=bot), [
                    dict(phrase=expected, source="confirm", heard=None, weight=2.5)
                ])

    def test_not_confirmed(self):
        for i, reply in enumerate(["Nem", "Nem, igen", "igenis", "Igen de most már elég"]):
            self.assertEqual(self.turn(reply, device=str(i), bot_reply="Kamillára gondolsz?"), [])
        self.assertEqual(self.turn("Igen", bot_reply="Kamillára gondolsz."), [])
        self.turn("Kamilla a kedvencem", 1)
        self.assertEqual(self.turn("Igen", 2, bot_reply="Kamillára gondolsz?"), [])
        self.assertEqual(self.phrases(2), [])

    def test_redo_preserves_previous_and_ignores_noise(self):
        for i, marker in enumerate(["Nem azt mondtam", "Nem ezt mondtam", "Nem erre gondoltam",
                                    "Nem ezt kérdeztem", "Nem azt kérdeztem", "Rosszul hallottad",
                                    "Nem jól hallottad", "Félreértettél", "Nem értetted"]):
            with self.subTest(marker=marker):
                self.turn("gond újra", device=str(i))
                self.assertEqual(self.turn(marker, 5, str(i)), [])
                self.assertEqual(self.turn("...?!", 10, str(i)), [])
                self.assertEqual(self.turn("", 20, str(i)), [])
                self.assertEqual(self.turn("mondd újra", 65, str(i)), [
                    dict(phrase="mondd újra", source="redo", heard="gond", weight=2.0)
                ])

    def test_redo_expiry_and_clarification_threshold(self):
        self.turn("gond újra")
        self.turn("Nem azt mondtam", 4)
        self.assertEqual(self.turn("mondd újra", 65)[0]["source"], "repeat")
        self.turn("Zsófi", device="B")
        self.assertEqual(self.turn("Zoli", 2, "B"), [])
        self.turn("Zsófi", device="C")
        events = self.turn("Zoli", 2, "C", bot_reply="Nem egészen értem. Megismételnéd?")
        self.assertEqual(events[0]["source"], "redo")

    def test_repeat_and_context(self):
        self.turn("gond újra")
        self.assertEqual(self.turn("mondd újra", 90, "9c:01:af"), [
            dict(phrase="mondd újra", source="repeat", heard="gond", weight=1.0)
        ])
        self.turn("hívd fel kamion", device="B")
        self.assertEqual(self.turn("hívd fel Kamilla", 1, "B")[0]["phrase"], "Kamilla")
        self.turn("újra gond", device="C")
        self.assertEqual(self.turn("újra mondd", 1, "C")[0]["phrase"], "újra mondd")

    def test_non_corrections(self):
        for i, (prev, current) in enumerate([
            ("mesélj a kutyáról", "mesélj a macskáról"),
            ("mennyi az idő", "mennyi az idő Szegeden"),
            ("mennyi az idő Szegeden", "mennyi az idő"),
            ("Mondd újra", "mondd újra!"),
            ("Mondd újra", "Mondd újra"),
            ("kamion", "Nem tudom, hogy mit mondtam"),
            ("kamion", "Nem tudom, hogy hol van"),
            ("kamion", "Nem hiszem, hogy esni fog"),
            ("mikor jön a busz", "Nem a buszra, hanem a villamosra"),
            ("a buszra", "Nem a buszra, hanem a villamosra"),
            ("mit szeretsz", "Nem a kutyát, hanem a macskát szeretem"),
            ("kamion", "Mit mondtam?"),
            ("kamion", "Én is ezt mondtam"),
            ("menjünk haza", "Azt mondtam, hogy menjünk haza"),
            ("hívd fel Kamillát", "Kamillát mondtam"),
            ("Kamilla", "Kamillát mondtam"),
            ("kamion", "Ez nem jó"),
        ]):
            with self.subTest(prev=prev, current=current):
                self.turn(prev, device=str(i))
                self.assertEqual(self.turn(current, 3, str(i)), [])
        self.assertEqual(self.phrases(3), [])
        self.assertFalse(self.path.exists())

    def test_repeat_window_and_device_isolation(self):
        self.turn("gond újra")
        self.assertEqual(self.turn("mondd újra", 1, "other"), [])
        self.assertEqual(self.turn("mondd újra", 91), [])

    def test_phrase_quality(self):
        for phrase in ["...", "a", "ez", "én is", "te és ő", "123", "12 34", "az 123",
                       "a talán egy", "egy kettő három négy öt hat", "X" * 41]:
            learning.record_correction(DEVICE, None, phrase, now=NOW)
        self.assertEqual(self.phrases(), [])
        learning.record_correction(DEVICE, None, "Hát, talán inkább a Kék-Busz!", now=NOW)
        self.assertEqual(self.phrases(), ["Kék-Busz"])

    def test_atomic_save_reload_and_no_unnecessary_writes(self):
        with patch.object(os, "replace", wraps=os.replace) as replace:
            self.turn("Mondd újra.", raw_text="Gond újra.")
            self.assertEqual(self.stored()["version"], 1)
            self.turn("Mondd újra.", 1)
            self.reload()
            self.assertEqual(self.phrases(1), ["Mondd újra"])
            self.assertEqual(self.turn("gond újra", 1), [])  # No conversation on disk.
            replace.assert_called_once()
            src, dst = replace.call_args.args
            self.assertEqual(Path(src).parent, self.path.parent)
            self.assertEqual(Path(dst), self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_manual_edit_reloads(self):
        learning.record_correction(DEVICE, "kamion", "Kamilla", now=NOW)
        data = self.stored()
        data["blocked"] = ["kamilla"]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(self.path, (NOW, NOW))
        self.assertEqual(self.phrases(), [])
        data["blocked"] = []
        self.path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(self.path, (NOW + 1, NOW + 1))
        self.assertEqual(self.phrases(), ["Kamilla"])

    def test_environment_path(self):
        with patch.dict(os.environ, {"PHRASE_LEARNING_FILE": str(self.path)}):
            learning.reset_for_tests()
            learning.record_correction(DEVICE, "kamion", "Kamilla", now=NOW)
            self.assertIn("kamilla", self.stored()["phrases"])
            learning.reset_for_tests()
            self.assertEqual(self.phrases(), ["Kamilla"])

    def test_corrupt_file(self):
        self.path.parent.mkdir()
        self.path.write_text("{broken", encoding="utf-8")
        with patch.object(learning, "_log") as log:
            self.assertEqual(self.phrases(), [])
            log.assert_called_once()
        self.assertEqual(Path(str(self.path) + ".bad").read_text(encoding="utf-8"), "{broken")
        learning.record_correction(DEVICE, "kamion", "Kamilla", now=NOW)
        self.assertIn("kamilla", self.stored()["phrases"])

    def test_cap_and_oldest_tie_break(self):
        learning.configure(max_entries=2)
        learning.record_correction(DEVICE, None, "Kamilla", "explicit", NOW)
        learning.record_correction(DEVICE, None, "Béla", now=NOW + 1)
        learning.record_correction(DEVICE, None, "Pisti", now=NOW + 2)
        self.assertEqual(self.phrases(2), ["Kamilla", "Pisti"])
        self.assertEqual(len(self.stored()["phrases"]), 2)
        # One day later, the old 2-point entry ties the new 1-point entry.
        learning.configure(half_life_days=1)
        learning.record_correction(DEVICE, None, "Béla", "redo", NOW + 3)
        learning.record_correction(DEVICE, None, "Bence", "table", NOW + 3 + DAY)
        self.assertEqual(self.phrases(3 + DAY), ["Kamilla", "Bence"])

    def test_evicted_candidate_does_not_rewrite_store(self):
        learning.configure(max_entries=1)
        learning.record_correction(DEVICE, "kamion", "Kamilla", "explicit", NOW)
        with patch.object(os, "replace", wraps=os.replace) as replace:
            self.assertEqual(self.turn("Mondd újra", 1, raw_text="Gond újra"), [])
            self.assertEqual(self.phrases(1), ["Kamilla"])
            replace.assert_not_called()

    def test_decay_scoring_and_pruning(self):
        learning.record_correction(DEVICE, None, "Kamilla", "explicit", NOW)
        learning.record_correction(DEVICE, None, "Pisti", now=NOW + 60 * DAY)
        self.assertEqual(self.phrases(60 * DAY), ["Pisti", "Kamilla"])
        self.assertEqual(self.phrases(60 * DAY, min_score=0.8), ["Pisti"])
        learning.record_correction(DEVICE, None, "Kamilla", now=NOW + 60 * DAY)
        entry = learning.learned_entries(now=NOW + 90 * DAY)[0]
        self.assertEqual(entry["score"], 1.75)
        self.assertEqual(entry["score_now"], 0.875)
        self.assertEqual(self.phrases(240 * DAY, min_score=0), [])
        self.assertEqual(self.stored()["phrases"], {})

    def test_device_boost_limit_and_snapshot(self):
        learning.record_correction(DEVICE, None, "Bence", "confirm", NOW)
        learning.record_correction("other", None, "Pisti", "explicit", NOW)
        self.assertEqual(self.phrases(limit=1), ["Pisti"])
        self.assertEqual(self.phrases(device_id="9c:01:AF"), ["Bence", "Pisti"])
        entry = learning.learned_entries(DEVICE, now=NOW)[0]
        self.assertEqual(entry["priority"], 3.75)
        entry["devices"].clear()
        self.assertEqual(self.phrases(device_id=DEVICE, limit=1), ["Bence"])

    def test_manual_forget_and_block(self):
        with patch.object(learning.time, "time", return_value=NOW):
            learning.add_phrase("a Kamilla", device_id=DEVICE)
            self.assertEqual(learning.learned_entries()[0]["sources"], {"manual": 1})
            self.assertEqual(learning.learned_entries()[0]["score"], 5.0)
            learning.forget("KAMILLA!", block=False)
            self.assertEqual(self.phrases(), [])
            learning.add_phrase("Kamilla", weight=4)
            self.assertEqual(learning.learned_entries()[0]["score"], 4)
            learning.forget("Kamilla")
            self.reload()
            self.assertEqual(self.stored()["blocked"], ["kamilla"])
            learning.add_phrase("Kamilla")
            self.assertEqual(self.turn("Kamilla", raw_text="kamion"), [])
            self.assertEqual(self.phrases(), [])

    def test_last_bot_reply(self):
        def message(role, text, calls=None):
            return SimpleNamespace(role=role, content=text, tool_calls=calls)
        messages = [
            message("assistant", "Szia!"), message("assistant", "Kamillára gondolsz?", []),
            message("assistant", "Megnézem.", ["tool"]), message("tool", "adat"),
            message("assistant", None), message("assistant", "  "),
            message("assistant", 123), message("user", "Igen"),
        ]
        conn = SimpleNamespace(dialogue=SimpleNamespace(dialogue=messages))
        self.assertEqual(learning.last_bot_reply(conn), "Kamillára gondolsz?")
        messages.clear()
        self.assertIsNone(learning.last_bot_reply(conn))
        with patch.object(learning, "_log"):
            self.assertIsNone(learning.last_bot_reply(None))

    def test_write_failure_does_not_break_asr(self):
        learning.record_correction(DEVICE, "kamion", "Kamilla", now=NOW)
        with patch.object(os, "replace", side_effect=OSError("read-only")), patch.object(learning, "_log"):
            self.assertEqual(self.turn("Mondd újra", raw_text="Gond újra"), [])
        self.assertEqual(self.phrases(), ["Kamilla"])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.reload()
        self.assertEqual(self.phrases(), ["Kamilla"])

    def test_concurrent_turns(self):
        def record(device):
            for i in range(10):
                self.turn("gond újra", i * 100, device)
                self.turn("mondd újra", i * 100 + 1, device)
                self.phrases(i * 100 + 1, device_id=device)
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(record, ["A", "B", "C", "D", "E"]))
        self.reload()
        entry, = learning.learned_entries(now=NOW + 1000)
        self.assertEqual(entry["count"], 50)
        self.assertEqual(entry["sources"], {"repeat": 50})
        self.assertEqual(set(entry["devices"]), set("abcde"))


if __name__ == "__main__":
    unittest.main()
