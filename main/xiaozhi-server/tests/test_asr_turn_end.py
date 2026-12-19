"""Run from the checkout with python3 -m unittest tests/test_asr_turn_end.py."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core" / "providers" / "asr"))
from turn_end import adapt_short_ms, classify, turn_end_wait


class HungarianTurnEndTests(unittest.TestCase):
    def assert_kind(self, kind, examples):
        for text in examples:
            with self.subTest(text=text):
                self.assertEqual(classify(text), kind)

    def test_quick(self):
        self.assert_kind("quick", [
            "Mondd újra.", "mondd újra", "Mondd újra!", "ismételd meg", "Mi?",
            "Mikor jön a busz?", "mikor jön a busz", "Hogy vagy?", "mit látsz", "Robi, mit látsz?",
            "hangosabban", "szia", "Szia!", "mit látsz, Robi?", "jó éjt", "Mikrobi, mikor jön a villamos?",
            "Robi, mondd meg!", "  JÓ,   ÉJT. ", "Mit fogunk ma este együtt csinálni?",
        ])

    def test_lone_question_word_is_not_quick(self):
        # a partial "mit" / "mi" is the start of a question ("Mit látsz…"), not a finished one
        self.assert_kind("incomplete", ["mit", "mi", "Mit", "Robi, mit"])

    def test_custom_quick_phrases(self):
        params = {"quick_phrases": ["Mesélj nekem!"]}
        self.assertEqual(turn_end_wait("MESÉLJ nekem", params), (450, "quick"))
        self.assertEqual(turn_end_wait("igen", params), (800, "complete"))
        self.assertEqual(turn_end_wait("mit", {"quick_phrases": []}), (1800, "incomplete"))
        self.assertEqual(turn_end_wait("Hogy vagy?", params), (450, "quick"))

    def test_complete(self):
        self.assert_kind("complete", [
            "Mesélj egy mesét.", "varázsolj a táskára egy cicát", "kapcsold ki a táskát",
            "milyen idő lesz holnap", "fotózd le", "kapcsold ki", "Köszönöm szépen.",
            "A téma egész este", "A téma egész este igen.", "Most például nem várod meg a beszédem végét.",
            "Meg tudod mondani mikor jön holnap az első villamos?",
            "Mit fogunk ma este együtt itthon csinálni?",
        ])

    def test_detached_preverb(self):
        self.assert_kind("complete", [
            "nézd meg", "csináld meg",
            "mondjad meg", "mutasd meg", "keress meg", "állj meg", "Várj meg.",
        ])
        self.assert_kind("incomplete", [
            "kenyér meg", "vaj meg", "tej meg", "pad meg", "meg", "nézd meg,",
        ])

    def test_incomplete(self):
        self.assert_kind("incomplete", [
            "mesélj egy", "Robi, mesélj egy", "mondd, hogy", "mert", "szeretnék",
            "mikor jön a", "öö", "Robi, mit", "Mesélj,", "Robi, mesélj,",
            "az", "megint egy…", "hé Mikrobi, mikor", "és", "ööőő", "hmmm",
            "tudnál", "egy cica...", "varázs-", "nagyon", "szia,",
        ])

    def test_vocative(self):
        self.assert_kind("vocative", [
            "Robi", "Robi,", "szia Robi", "hé Mikrobi", "  ROBI,  ", "Kedves Robika!",
            "Szia, Mikrobi!", "Jó reggelt, robot!", "Robi…",
        ])

    def test_vocative_name_prefixes(self):
        self.assert_kind("vocative", ["rob", "mikro", "szia rob,"])
        self.assert_kind("complete", ["rosszul"])

    def test_empty(self):
        self.assert_kind("empty", ["", "  ", "...", "…", "?!", None])

    def test_custom_names(self):
        self.assertEqual(classify("Szia, Lili,", ["LILI"]), "vocative")
        self.assertEqual(classify("Lili, mit", ["Lili"]), "incomplete")
        self.assertEqual(classify("Robi", ["Lili"]), "complete")
        self.assertEqual(turn_end_wait("Boti,", names=["boti"]), (2000, "vocative"))

    def test_waits(self):
        params = dict(quick_ms=300, short_ms=0, long_ms="900", vocative_ms=1700, empty_ms=500, max_wait_ms=2000)
        for text, kind, default, custom in [
            ("halkabban", "quick", 450, 300),
            ("mesélj egy mesét", "complete", 800, 0),
            ("mondd", "incomplete", 1800, 900),
            ("Robi,", "vocative", 2000, 1700),
            ("", "empty", 1200, 500),
        ]:
            with self.subTest(text=text):
                self.assertEqual(turn_end_wait(text, params), (custom, kind))
                self.assertEqual(turn_end_wait(text), (default, kind))
        self.assertEqual(turn_end_wait("kapcsold ki", {"short_ms": None}), (800, "complete"))

    def test_adaptive_short_wait(self):
        self.assertEqual(adapt_short_ms(800, [], 0), 800)
        self.assertEqual(adapt_short_ms(800, [300, 1200], 0), 800)
        self.assertEqual(adapt_short_ms(800, [450, 550, 650], 0), 750)
        self.assertEqual(adapt_short_ms(800, [500, 600, 900], 0), 900)
        self.assertEqual(adapt_short_ms(800, [250, 300, 350], 0), 600)
        self.assertEqual(adapt_short_ms(800, [250, 300, 350], 1, min_short_ms=680), 830)
        self.assertEqual(adapt_short_ms(800, [], 2), 1100)
        self.assertEqual(adapt_short_ms(800, [500, 600, 900], 2), 1200)
        self.assertEqual(adapt_short_ms(800, [1200, 1300, 1400], 0), 1300)
        self.assertEqual(adapt_short_ms(800, [900, 950, 1000], 2), 1300)
        self.assertEqual(adapt_short_ms(800, [900, 950, 1000], 2, max_ms=1150), 1150)


if __name__ == "__main__":
    unittest.main()
