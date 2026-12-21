"""Run with python3 -m unittest tests/test_asr_phrases.py."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.ai_robot_paths import load_module

load_module("asr_phrases", "phrases")
from phrases import (
    build_phrases,
    extract_context_phrases,
    extract_prompt_phrases,
    extract_tool_phrases,
    extract_tool_results,
)


def message(role, content, **fields):
    return SimpleNamespace(role=role, content=content, **fields)


class PhraseTests(unittest.TestCase):
    def test_priority_deduplication_and_limit(self):
        sources = [
            ("prompt", 10, ["robi", "hej", "busz"]),
            ("learned", 30, ["  Robi ", "Na\u0301ndi   táskája", "r"]),
            ("config", 20, ["NÁNDI táskája", "metró", "BKV"]),
            ("tools", 10, iter(["BKV", "Pillangó"])),
            ("households", 0, []),
        ]
        phrases, counts = build_phrases(sources, limit=6)
        self.assertEqual(phrases, ["Robi", "Nándi táskája", "metró", "BKV", "hej", "busz"])
        self.assertEqual(counts, {"learned": 2, "config": 2, "prompt": 2, "tools": 0, "households": 0})

    def test_stable_priority_ties_and_repeated_source_names(self):
        sources = [("tools", 1, ["metró"]), ("prompt", 1, ["Robi"]), ("tools", 0, ["busz", "rObI"])]
        phrases, counts = build_phrases(sources)
        self.assertEqual(phrases, ["metró", "Robi", "busz"])
        self.assertEqual(counts, {"tools": 2, "prompt": 1})
        self.assertEqual(build_phrases(sources, limit=0), ([], {"tools": 0, "prompt": 0}))

    def test_lengths_and_non_strings(self):
        items = ["", "ő", "a" * 51, "egy kettő három négy öt hat hét", None, 7,
                 "ab", "a" * 50, "egy kettő három négy öt hat"]
        self.assertEqual(build_phrases([("config", 1, items)])[0], items[-3:])

    def test_extract_and_cache_prompt_phrases(self):
        prompt = (
            'Use "varázsolj a táskára", “mikor jön a busz”, and \'nézd meg\'. '
            'Use „fotózd le” or "mit latsz", with Nándi and Pöttyös Panni. '
            '"ez a nagyon hosszú mondat hat" and "English only" are examples. '
            "Általában mondjuk, hogy otthon van. Speak to Alice Brown."
        )
        phrases = extract_prompt_phrases(prompt)
        for expected in ["varázsolj a táskára", "mikor jön a busz", "nézd meg", "fotózd le",
                         "mit latsz", "Nándi", "Pöttyös Panni"]:
            self.assertIn(expected, phrases)
        for excluded in ["English only", "ez a nagyon hosszú mondat hat", "Általában", "Alice Brown"]:
            self.assertNotIn(excluded, phrases)
        self.assertIs(extract_prompt_phrases(prompt), phrases)
        self.assertNotIn("Nándi", extract_prompt_phrases('Use "mit látsz".'))
        self.assertEqual(extract_prompt_phrases(None), ())

    def test_tool_definitions(self):
        tools = [
            {"type": "function", "function": {
                "name": "bag_play",
                "description": 'Play an animation if told "tedd fel a táskára". Also supports "turn it off".',
                "parameters": {"properties": {
                    "bag": {"description": 'Choose “Kamilla táskája”.', "enum": ["Viola", "Nándi", 1]},
                    "filters": {"items": {"properties": {"route": {"enum": ["7E", "M2"]}}}},
                }},
            }},
            {"name": "camera", "description": "Use 'fotózd le'."},
            {"function": {"name": "get_riddle", "description": 'Use "találós kérdés".'}},
            {"function": {"name": "tell_joke", "parameters": {"enum": ["animals"]}}},
        ]
        self.assertEqual(list(extract_tool_phrases(tools)),
                         ["tedd fel a táskára", "Kamilla táskája", "Viola", "Nándi", "7E", "M2", "fotózd le"])

    def test_tool_results(self):
        messages = [
            message("tool", 'A járat: "Móricz Zs. körtér", "7E".'),
            message("tool", '{"name":"Nándi táskája","results":[{"title":"Kék pillangó","status":"ok"},'
                            '{"stop":"Deák Ferenc tér", "url":"https://example.test"}]}'),
            message("tool", {"name": "ASCII Bag"}),
            message("tool", '{"name":"Minta táska"}', is_temporary=True),
            message("assistant", '{"name":"Másik táska"}'),
        ]
        self.assertEqual(list(extract_tool_results(messages)),
                         ["ASCII Bag", "Nándi táskája", "Kék pillangó", "Deák Ferenc tér", "Móricz Zs. körtér", "7E"])

    def test_context_uses_recent_conversation_and_filters_words(self):
        messages = [message("user", "Itt régen volt Távoli Tádé.")]
        messages += [message("assistant", "Rendben, köszönöm.") for _ in range(4)]
        messages += [
            message("user", "Láttam Pöttyös Panni táskáját, a szivárvánnyal."),
            message("assistant", "Általában esik. Láttam egy hófehérkét. Szivárvánnyal érkezett."),
            message("tool", "Itt szerepel Rejtett Róbert."),
            message("user", "Itt szerepel Ideiglenes Írisz.", is_temporary=True),
        ]
        phrases = extract_context_phrases(messages)
        self.assertEqual(phrases[0], "Pöttyös Panni")
        self.assertIn("hófehérkét", phrases)
        for excluded in ["Távoli Tádé", "Rejtett Róbert", "Ideiglenes Írisz", "köszönöm",
                         "szivárvánnyal", "Szivárvánnyal"]:
            self.assertNotIn(excluded, phrases)

    def test_context_limits_unique_phrases(self):
        words = ["gyöngyvirág" + chr(97 + a) + chr(97 + b) for a in range(2) for b in range(26)]
        phrases = extract_context_phrases([message("user", " ".join(words))])
        self.assertEqual(phrases, words[:40])


if __name__ == "__main__":
    unittest.main()
