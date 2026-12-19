"""Run from the checkout with python3 -m unittest tests/test_asr_turn_end.py."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core" / "providers" / "asr"))
from turn_end import classify, turn_end_wait


class HungarianTurnEndTests(unittest.TestCase):
    def assert_kind(self, kind, examples):
        for text in examples:
            with self.subTest(text=text):
                self.assertEqual(classify(text), kind)

    def test_complete(self):
        self.assert_kind("complete", [
            "Mesélj egy mesét.", "mikor jön a busz", "Mondd újra!", "mit látsz",
            "Robi, mit látsz?", "hangosabban", "varázsolj a táskára egy cicát",
            "kapcsold ki a táskát", "milyen idő lesz holnap", "szia", "Szia!",
            "fotózd le", "mit látsz, Robi?", "jó éjt", "kapcsold ki",
            "Mikrobi, mikor jön a villamos?", "Köszönöm szépen.",
        ])

    def test_detached_preverb(self):
        self.assert_kind("complete", [
            "ismételd meg", "nézd meg", "Robi, mondd meg!", "csináld meg",
            "mondjad meg", "mutasd meg", "keress meg", "állj meg", "Várj meg.",
        ])
        self.assert_kind("incomplete", [
            "kenyér meg", "vaj meg", "tej meg", "pad meg", "meg", "nézd meg,",
        ])

    def test_incomplete(self):
        self.assert_kind("incomplete", [
            "mesélj egy", "Robi, mesélj egy", "mondd, hogy", "mert", "szeretnék",
            "mikor jön a", "öö", "mit", "Robi, mit", "Mesélj,", "Robi, mesélj,",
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
        self.assertEqual(turn_end_wait("Boti,", names=["boti"]), (1800, "vocative"))

    def test_waits(self):
        params = dict(short_ms=0, long_ms="900", vocative_ms=1700, empty_ms=500, max_wait_ms=2000)
        for text, kind, default, custom in [
            ("halkabban", "complete", 350, 0),
            ("mondd", "incomplete", 1500, 900),
            ("Robi,", "vocative", 1800, 1700),
            ("", "empty", 1200, 500),
        ]:
            with self.subTest(text=text):
                self.assertEqual(turn_end_wait(text, params), (custom, kind))
                self.assertEqual(turn_end_wait(text), (default, kind))
        self.assertEqual(turn_end_wait("szia", {"short_ms": None}), (350, "complete"))


if __name__ == "__main__":
    unittest.main()
