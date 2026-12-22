"""Offline tests for core/utils/spoken_dedupe.py: a tool reply does not repeat what was streamed before the call."""

import unittest

from tests.ai_robot_paths import load_module

d = load_module("spoken_dedupe", "ai_spoken_dedupe")


class UnspokenPartTests(unittest.TestCase):
    def test_repeated_greeting_is_dropped(self):
        streamed = "Szia, Peti! Én Mikrobi vagyok, de hívhatsz Robinak is."
        reply = "🙂 Szia, Peti!  Én Mikrobi vagyok, de hívhatsz Robinak is! De jó, hogy kikelt a csibe."
        self.assertEqual(d.unspoken_part(reply, streamed), "De jó, hogy kikelt a csibe.")

    def test_all_said_gives_empty(self):
        self.assertEqual(d.unspoken_part("Szia, Peti!", "Szia, Peti! Örülök."), "")

    def test_nothing_streamed_keeps_text(self):
        self.assertEqual(d.unspoken_part("Szia!", ""), "Szia!")
        self.assertEqual(d.unspoken_part("Szia!", "🙂"), "Szia!")
        self.assertEqual(d.unspoken_part("", "x"), "")

    def test_whole_words_only(self):
        self.assertEqual(d.unspoken_part("Igen.", "Igenis, kapitány!"), "Igen.")
        self.assertEqual(d.unspoken_part("Mehet?", "Mehetünk."), "Mehet?")


if __name__ == "__main__":
    unittest.main()
