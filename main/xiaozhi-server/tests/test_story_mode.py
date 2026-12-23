"""Offline tests for story mode (core/utils/story_mode.py and its TTS / tts-start hooks)."""

import importlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.utils import exit_phrases, story_mode

_saved = None

TALES = ("Mesélj egy mesét!", "Mondj egy mesét!", "Mondana egy mesét az unokámnak?", "Mesélj!", "Mesélj a kismalacról!", "Mesélj a kis malacról!",
         "Mesélj nekünk a három kismalacról!", "Mesélj nekünk egy történetet a tengerről!", "Kérek egy esti mesét!", "mondj egy mesét a rókáról", "Robi, mesélj!",
         "Mesélj, Robi!", "Szia Robi! Mesélj!", "Öö, mesélj!", "Hmm... mesélj egy mesét!", "Mesélnél valamit?", "Mesélj egyet!", "Mesélj még egyet!", "Mesét!",
         "Kérlek szépen, mesélj!", "Mesélj az unokámnak!", "Hét éves vagyok, mesélj!", "Zsófi vagyok, mesélj egy mesét!", "Hagyjuk abba, mesélj!",
         "Nem tudok aludni, mesélj egy mesét!", "Mesélj egy mesét, ami nem ijesztő!", "Mondj egy mesét a Holdról!", "Ne azt! Mesélj egy mesét a rókáról!",
         # Recognised without punctuation.
         "Nem tudok aludni mesélj egy mesét", "Nem akarok játszani mesélj egy mesét", "Nem ezt mesélj egy mesét a rókáról", "Mesélj egy mesét ami nem ijesztő",
         "Mesélj egy mesét ne legyen ijesztő", "Mesélj egy mesét mert nem tudok aludni", "Mesélj egy mesét de ne legyen benne farkas",
         "Nem tudok aludni kérek egy mesét", "Kérek egy mesét ami nem ijesztő", "Nem tudok aludni mesélj nekem egy történetet", "Azt szeretném hogy mesélj egy mesét",
         "Nem tudom mit csináljak mondj egy mesét", "Elmesélnél egy mesét", "Mesélsz egy mesét")
TALK = ("Mesélj valamit, mit tudsz csinálni?", "Mesélj valamit mit tud csinálni", "Robi, mesélj valamit, mit tudsz!", "Öö, mesélj valamit, mit tudsz csinálni?",
        "Mesélj magadról!", "Mesélj, milyen napod volt!", "Mesélj a Holdról!", "meselj a holdrol", "Mesélj a dinoszauruszokról!", "Mesélj, hogyan működik a hajó!",
        "Miről szól a mese?", "Szereted a meséket?", "Mondj valamit, szereted a meséket?", "Milyen meséket tudsz?", "Köszönöm a mesét", "Mi újság? Mesélj!",
        "Mesélj egy viccet!", "Mesélj egy találós kérdést!", "Mesélek neked egy mesét!", "Szeretnék mesélni neked egy mesét!", "Mesélj a kistestvéremről!",
        "Mesélj a kisbolygókról!", "Mesélj a kiskutyámról!", "Ne mesélj most", "Nem mondtam, hogy mesélj egy mesét!", "Nem szeretném, ha mesélnél!",
        "Elég a meséből", "Kérdezz ki a meséből!", "Milyen idő van?",
        "Ne mesélj egy mesét!", "Ne is mesélj egy mesét", "Ne most mesélj egy mesét", "Nem kérek mesét", "Nem kérek most mesét", "Nem akarok mesét hallgatni",
        "Mesét nem kérek", "Nem mondtam hogy mesélj egy mesét", "Nem szeretném ha mesélnél egy mesét", "Nem kérek mesét mondj egy viccet",
        "Mondj egy viccet ne mesét", "Nem tudom milyen meséket tudsz", "Miért nem mesélsz egy mesét", "Szeretnék mesét írni", "Kérek segítséget egy mesét kell írnom",
        "Mesélj egy történetet magadról", "Mesélj egy történetet a napodról", "Mesélj a kiskutyáról!")
OPEN = ("Mesélj a farkasról!", "Mesélj egy sárkányról!", "Mesélj a királylányról!", "Mesélj Annának a kutyájáról!", "Mesélj még!", "Esti mese?",
        "Mesélj valami szépet!", "Nem tudok aludni, mesélj!")


def setup_module(module):
    """Hermetic: never read a real data/admin/story.json (admin panel overrides)."""
    global _saved
    _saved = (story_mode.OVERRIDE_PATH, story_mode._override)
    story_mode.OVERRIDE_PATH = os.path.join(os.path.dirname(__file__), "_no_such_dir", "story.json")
    story_mode._override = {}


def teardown_module(module):
    story_mode.OVERRIDE_PATH, story_mode._override = _saved


def _import(name):
    """Import a module that sets up logging from data/.config.yaml at import, without that file."""
    if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "data", ".config.yaml")):
        return importlib.import_module(name)
    from loguru import logger
    import config.logger as config_logger
    import config.config_loader as config_loader
    real_read = config_loader.read_config

    def read_config(path):
        return {} if path.endswith("data/.config.yaml") and not os.path.exists(path) else real_read(path)

    with patch.object(config_logger, "setup_logging", lambda *a, **k: logger), \
            patch.object(config_loader, "read_config", read_config):
        return importlib.import_module(name)


def conn(**kw):
    c = SimpleNamespace(config={})
    c.__dict__.update(kw)
    return c


class DetectionTests(unittest.TestCase):
    def test_a_clear_tale(self):
        for text in TALES:
            for said in (text, exit_phrases._fold_accents(text.replace("Öö, ", "")), json.dumps({"speaker": "Anna", "content": text}, ensure_ascii=False)):
                self.assertTrue(story_mode.asks_tale(said), said)
                c = conn()
                story_mode.on_user_turn(c, said)
                self.assertTrue(story_mode.active(c), said)

    def test_ordinary_talk_and_what_the_model_decides(self):
        for text in (*TALK, *OPEN, "", None):
            self.assertFalse(story_mode.asks_tale(text), text)
            c = conn(story_active=False)
            story_mode.on_user_turn(c, text)
            self.assertFalse(story_mode.active(c), text)

    def test_a_running_tale_goes_on(self):
        for text in ("Folytasd!", "És aztán?", "Mi történt?", "Tovább!", "Még egyet!", "lassabban", "Mesélj még!", "Mesélj tovább!", "Folytasd a mesét!"):
            c = conn(story_active=True)
            story_mode.on_user_turn(c, text)
            self.assertTrue(story_mode.active(c), text)
        for text in ("Mesélj magadról!", "Mesélj a Holdról!", "Mesélj a farkasról!", "Milyen idő van?", "Köszönöm a mesét!", "Ne mesélj még!"):
            c = conn(story_active=True)
            story_mode.on_user_turn(c, text)
            self.assertFalse(story_mode.active(c), text)

    def test_turns(self):
        c = conn()
        story_mode.on_user_turn(c, "Mesélj egy mesét!")
        self.assertTrue(story_mode.active(c))
        story_mode.on_user_turn(c, "Folytasd!")  # the next chapter is a story too
        self.assertTrue(story_mode.active(c))
        story_mode.on_user_turn(c, "Milyen idő van?")
        self.assertFalse(story_mode.active(c))
        story_mode.on_user_turn(c, "Folytasd!")  # not after a non-story turn
        self.assertFalse(story_mode.active(c))

    def test_disabled_by_config(self):
        c = conn(config={"story_mode": {"enabled": False}})
        story_mode.on_user_turn(c, "Mesélj!")
        self.assertFalse(story_mode.active(c))

    def test_tts_params(self):
        c = conn(story_active=True)
        self.assertEqual(story_mode.tts_params(c), {"rate": -20, "pause_ms": 1500})
        c.config = {"story_mode": {"rate": -5, "pause_ms": 1000}}
        self.assertEqual(story_mode.tts_params(c), {"rate": -5, "pause_ms": 1000})
        self.assertIsNone(story_mode.tts_params(conn()))

    def test_sentence_end(self):
        self.assertTrue(story_mode.ends_sentence("Élt egy kis róka."))
        self.assertTrue(story_mode.ends_sentence('Azt mondta: "Jó éjt!"'))
        self.assertFalse(story_mode.ends_sentence("Élt egy kis róka, aki"))


class SsmlTests(unittest.TestCase):
    def provider(self, **conn_kw):
        TTSProvider = _import("core.providers.tts.azure").TTSProvider
        p = TTSProvider.__new__(TTSProvider)
        p.rate, p.pitch, p.voice, p.voice_lang, p.xml_lang = 0, 0, "hu-HU-NoemiNeural", "hu-HU", "hu-HU"
        p.conn = conn(**conn_kw)
        return p

    def test_story_sentence_gets_slower_and_a_pause(self):
        p = self.provider(story_active=True)
        p.rate = 8  # the robot voice's own rate
        ssml = p._ssml("Élt egy kis róka", sentence_end=True)
        self.assertIn("<prosody rate='-12%' pitch='+0%'>Élt egy kis róka</prosody><break time='1500ms'/>", ssml)

    def test_configured_pause_after_a_sentence(self):
        p = self.provider(story_active=True, config={"story_mode": {"pause_ms": 800}})
        self.assertIn("<break time='800ms'/>", p._ssml("Élt egy kis róka", sentence_end=True))

    def test_story_mid_sentence_piece_has_no_pause(self):
        ssml = self.provider(story_active=True)._ssml("Élt egy kis róka, aki")
        self.assertNotIn("<break", ssml)
        self.assertIn("rate='-20%'", ssml)

    def test_segments_remember_sentence_ends_without_punctuation(self):
        # The provider strips the punctuation from a segment (live test 2026-12-20: no pauses at all).
        p = self.provider(story_active=True)
        p.tts_text_buff, p.processed_chars, p.is_first_sentence = ["Élt egy kis róka. Aztán, egyszer"], 0, False
        p.punctuations = ("。", "？", "！", "；", "：", "?", "!", ";", ":")
        p.first_min_chars, p.soft_max_chars = 14, 50
        segment = p._get_segment_text()
        self.assertEqual(segment, "Élt egy kis róka")
        self.assertIn(segment, p._sentence_end_texts)

    def test_normal_reply_unchanged(self):
        ssml = self.provider()._ssml("Szia!")
        self.assertNotIn("<break", ssml)
        self.assertNotIn("<prosody", ssml)


class TtsStartTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, story):
        from unittest.mock import AsyncMock
        import json
        sendAudioHandle = _import("core.handle.sendAudioHandle")
        sent = []
        c = conn(story_active=story, session_id="s1", websocket=SimpleNamespace(send=AsyncMock(side_effect=sent.append)))
        await sendAudioHandle.send_tts_message(c, "start")
        return json.loads(sent[-1])

    async def test_story_start_has_no_barge_in(self):
        self.assertNotIn("barge_in", await self.send(True))

    async def test_stt_decides_the_story_turn(self):
        from unittest.mock import AsyncMock
        sendAudioHandle = _import("core.handle.sendAudioHandle")
        c = conn(session_id="s1", websocket=SimpleNamespace(send=AsyncMock()))
        await sendAudioHandle.send_stt_message(c, "Mesélj egy mesét!")
        self.assertTrue(story_mode.active(c))
        await sendAudioHandle.send_stt_message(c, "Milyen idő van?")
        self.assertFalse(story_mode.active(c))


# ai-robot: admin panel overrides (applied without a restart, persisted)
def test_admin_overrides(tmp_path, monkeypatch):
    import json
    import pytest

    monkeypatch.setattr(story_mode, "OVERRIDE_PATH", str(tmp_path / "admin" / "story.json"))
    monkeypatch.setattr(story_mode, "_override", None)
    conn = SimpleNamespace(config={"story_mode": {"pause_ms": 1000}}, story_active=True)
    assert story_mode.tts_params(conn) == {"rate": -20, "pause_ms": 1000}
    story_mode.set_overrides({"pause_ms": 750, "rate": -10})
    assert story_mode.tts_params(conn) == {"rate": -10, "pause_ms": 750}  # same connection, at once
    assert json.loads((tmp_path / "admin" / "story.json").read_text()) == {"pause_ms": 750, "rate": -10}
    monkeypatch.setattr(story_mode, "_override", None)  # restart: read back from the file
    assert story_mode.effective({"story_mode": {"pause_ms": 1000}}) == {"rate": -10, "pause_ms": 750}
    for bad in [{"pause_ms": 3001}, {"pause_ms": -1}, {"rate": 21}, {"rate": "5"}, {"other": 1}]:
        with pytest.raises(ValueError):
            story_mode.set_overrides(bad)
    story_mode.set_overrides({})
    assert story_mode.tts_params(conn) == {"rate": -20, "pause_ms": 1000}


class VoiceTempoTests(unittest.TestCase):
    """The child shifts the admin base by voice for one session (story_tempo)."""

    def setUp(self):
        p = patch.object(story_mode, "_override", {"rate": -20, "pause_ms": 1500})  # the admin base
        p.start()
        self.addCleanup(p.stop)

    def test_slower_and_longer_pauses_shift_the_base(self):
        c = conn(story_active=True)
        story_mode.adjust(c, "slower")
        story_mode.adjust(c, "longer_pauses", steps=2)
        self.assertEqual(story_mode.tts_params(c), {"rate": -25, "pause_ms": 2000})

    def test_normal_clears_the_shift_and_the_base_stays(self):
        c = conn(story_active=True)
        story_mode.adjust(c, "faster", steps=3)
        story_mode.adjust(c, "normal")
        self.assertEqual(story_mode.tts_params(c), {"rate": -20, "pause_ms": 1500})
        self.assertEqual(story_mode.overrides(), {"rate": -20, "pause_ms": 1500})

    def test_a_new_session_starts_from_the_base(self):
        story_mode.adjust(conn(story_active=True), "slower", steps=4)
        self.assertEqual(story_mode.tts_params(conn(story_active=True))["rate"], -20)

    def test_limits(self):
        c = conn(story_active=True)
        for _ in range(10):
            result = story_mode.adjust(c, "shorter_pauses", steps=4)
        self.assertTrue(result["at_limit"])
        self.assertEqual(story_mode.tts_params(c)["pause_ms"], 0)
        self.assertEqual(c.story_offset["pause_ms"], -1500)
        self.assertFalse(story_mode.adjust(conn(story_active=True), "slower")["at_limit"])

    def test_admin_base_change_still_applies_under_a_shift(self):
        c = conn(story_active=True)
        story_mode.adjust(c, "slower")
        story_mode._override = {"rate": -10, "pause_ms": 1500}
        self.assertEqual(story_mode.tts_params(c)["rate"], -15)

    def test_tempo_request_after_a_story_stays_a_story_turn(self):
        c = conn(story_active=True)
        story_mode.on_user_turn(c, "Lassabban!")
        self.assertTrue(story_mode.active(c))
        story_mode.on_user_turn(c, "Milyen idő van?")
        self.assertFalse(story_mode.active(c))
        story_mode.on_user_turn(c, "Rövidebb szünetekkel")
        self.assertFalse(story_mode.active(c))  # no story going: not a story turn

    def test_tool(self):
        story_tempo = _import("plugins_func.functions.story_tempo").story_tempo
        c = conn(story_active=True)
        response = story_tempo(c, change="slower", steps=2)
        self.assertIn("2 steps slower", response.result)
        self.assertEqual(story_mode.tts_params(c)["rate"], -30)
        self.assertIn("Unknown change", story_tempo(c, change="louder").result)
        for _ in range(3):
            response = story_tempo(c, change="slower", steps=4)
        self.assertIn("limit", response.result)
