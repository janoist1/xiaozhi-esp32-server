"""Offline streaming tests using the 0.9.9 buffer, quote and number handling."""
from tests.ai_robot_paths import ROOT, patch_path, patch_dir_for  # noqa: E402
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import pytest


@pytest.fixture(scope="module")
def provider():
    server = Path(__file__).resolve().parents[1]
    core = ROOT / "core"  # this tree is upstream 0.9.9 + ai-robot
    modules = {name: ModuleType(name) for name in (
        "config", "config.logger", "core", "core.utils", "core.handle",
        "core.handle.sendAudioHandle",
    )}
    modules["config.logger"].setup_logging = Mock
    modules["core"].__path__ = [str(core)]
    modules["core.utils"].__path__ = [str(core / "utils")]
    modules["core"].handle = modules["core.handle"]
    modules["core.handle"].sendAudioHandle = modules["core.handle.sendAudioHandle"]
    modules["core.handle.sendAudioHandle"].sendAudioMessage = Mock()
    modules["core.handle.sendAudioHandle"].send_tts_message = Mock()
    for name in ("core.utils.tts", "core.utils.output_counter", "core.utils.util",
                 "core.handle.reportHandle", "core.utils.opus_encoder_utils", "core.utils.pcm_encoder_utils"):
        modules[name] = Mock()

    spec = importlib.util.spec_from_file_location("tts_azure", patch_path("tts_azure.py"))
    azure = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules), patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(azure)
    azure.requests = Mock()
    return lambda **config: azure.TTSProvider({"api_key": "test", "region": "test", **config}, False)


def feed(tts, text):
    """Drain each 2-5 character chunk as the upstream worker does, without LAST."""
    segments = []
    while text:
        size = 4 if len(text) > 5 else len(text)
        tts.tts_text_buff.append(text[:size])
        text = text[size:]
        while segment := tts._get_segment_text():
            segments.append(segment)
    return segments


def test_first_word_break_and_emotion(provider):
    tts = provider()
    prefix = "🙂 A kíváncsi kismackó lassan elindult hazafelé"
    assert len(prefix) == 46
    assert feed(tts, prefix) == []
    assert feed(tts, " v") == ["A kíváncsi kismackó lassan elindult hazafelé"]
    assert tts.processed_chars == len(prefix)
    assert not tts.is_first_sentence
    assert tts._segment_emoji == "🙂"
    assert feed(tts, "acsorázni!") == ["vacsorázni"]


def test_trailing_whitespace_and_incomplete_word(provider):
    tts = provider(first_segment_force_chars=18)
    assert feed(tts, "  Indulhat a nap    ") == []
    assert feed(tts, "rövidesen") == ["Indulhat a nap"]
    tts = provider(first_segment_force_chars=14)
    assert feed(tts, "Megszentségteleníthetetlenséges   ") == []
    assert feed(tts, "szó") == ["Megszentségteleníthetetlenséges"]


@pytest.mark.parametrize("ending", ["a", "AZ", "egy", "és", "még", "the", "és hogy a", "az 🙂"])
def test_back_up_over_function_words(provider, ending):
    prefix = "Ma elindulunk a nagy erdőbe"
    text = f"{prefix} {ending} kis"
    tts = provider(first_segment_force_chars=len(text))
    assert feed(tts, text) == [prefix]
    assert text[tts.processed_chars:] == f" {ending} kis"


def test_wait_for_safe_boundary_after_minimum(provider):
    tts = provider(first_segment_min_chars=18, first_segment_force_chars=20)
    assert feed(tts, "  Indulhat a nap és valami   ") == []
    assert feed(tts, "új") == ["Indulhat a nap és valami"]


@pytest.mark.parametrize("phrase", ["19. december", "3 500 forint", "5 perc", "1,280 forint", "3.5 liter"])
def test_number_and_following_word_stay_together(provider, phrase):
    text = "Holnap reggel " + phrase
    tts = provider(first_segment_force_chars=14)
    assert feed(tts, text) == []
    assert feed(tts, " múlva") == [text]


def test_back_up_before_number_group(provider):
    prefix = "A vonatjegy ára pontosan"
    text = prefix + " 3 500 for"
    tts = provider(first_segment_force_chars=len(text))
    assert feed(tts, text) == [prefix]
    assert feed(tts, "int!") == ["3 500 forint"]


def test_comma_minimum_and_override(provider):
    assert feed(provider(), "Indulhat a nap, aztán") == ["Indulhat a nap"]
    assert feed(provider(), "Indul a nap, aztán") == []
    assert feed(provider(first_segment_min_chars=20), "Indulhat a nap, aztán") == []


def test_punctuation_wins_when_force_threshold_is_reached(provider):
    text = "A kis mókus ma elindul,"
    tts = provider(first_segment_force_chars=len(text))
    assert feed(tts, text) == [text[:-1]]
    assert tts.processed_chars == len(text)


def test_later_segments_keep_old_cuts(provider):
    tts = provider()
    paragraph = (
        "Szia! Kint süt a nap, és a madarak vidáman énekelnek a magas fákon, "
        "miközben a kis mókus 3 500 forintot keres. Te is látod?"
    )
    assert feed(tts, paragraph) == [
        "Szia", "Kint süt a nap, és a madarak vidáman énekelnek a magas fákon",
        "miközben a kis mókus 3 500 forintot keres", "Te is látod?",
    ]


def test_force_disabled_waits_for_last(provider):
    tts = provider(first_segment_force_chars=0)
    text = "Az erdei ösvényen sétálva egyszer csak megpillantottunk valamit"
    assert feed(tts, text) == []
    tts.to_tts_stream = Mock()
    tts._process_remaining_text_stream()
    tts.to_tts_stream.assert_called_once_with(text, opus_handler=None)


@pytest.mark.parametrize("opening,closing", [('"', '"'), ("“", "”"), ("„", "”")])
def test_wait_for_closed_quote_and_next_word(provider, opening, closing):
    tts = provider(first_segment_force_chars=20)
    text = f'Mondta {opening}ma hosszú útra indulunk{closing}'
    assert feed(tts, text + "   ") == []
    assert feed(tts, "aztán") == [text.rstrip('"”')]
    assert tts.processed_chars == len(text)


def test_back_up_before_open_quote_with_punctuation(provider):
    prefix = "A kis mókus így szólt"
    text = prefix + ' "Induljunk! Menjünk tovább'
    tts = provider(first_segment_force_chars=len(text))
    assert feed(tts, text) == [prefix]


@pytest.mark.parametrize("quotes", ["„”", "„“", '„"', '""', "“”"])
def test_a_tale_with_dialogue_is_spoken_sentence_by_sentence(provider, quotes):
    o, c = quotes
    tale = (f"Arra jött egy kis egér. {o}Jé, egy kis házikó!{c} – mondta. Bebújt a kesztyűbe.\n\nJött egy béka. {o}Ki lakik itt?{c} – kérdezte. "
            f"{o}Én, az egér. Gyere be!{c} A béka beugrott.\n\nJött egy nyúl. {o}Befér még egy?{c} {o}Befér!{c} Bent volt a nyúl is. Vége")
    tts, segments = provider(), []
    for ch in tale:  # As it streams in.
        tts.tts_text_buff.append(ch)
        while segment := tts._get_segment_text():
            segments.append(segment)
    assert len(segments) == 11 and max(map(len, segments)) < 45
    assert any("házikó" in s and s.endswith("mondta") for s in segments) and any("lakik" in s and s.endswith("kérdezte") for s in segments)


@pytest.mark.parametrize("text, cuts", [
    ("Jött egy óriás. „Ki lakik itt?” – kérdezte a 2,5 méteres óriás. Aztán elment. Vége",
     ["Jött egy óriás", "„Ki lakik itt?” – kérdezte a 2,5 méteres óriás", "Aztán elment"]),
    ("Jött egy óriás. „Ki lakik itt?” – kérdezte a nagy, kövér óriás 19. december este. Vége",
     ["Jött egy óriás", "„Ki lakik itt?” – kérdezte a nagy, kövér óriás 19. december este"]),
    ("Jött egy óriás [nagyon nagy!] – és leült. Vége", ["Jött egy óriás [nagyon nagy", "– és leült"])])
def test_after_a_quote_the_same_cuts_count(provider, text, cuts):
    tts, segments = provider(), []
    for ch in text:
        tts.tts_text_buff.append(ch)
        while segment := tts._get_segment_text():
            segments.append(segment)
    assert segments == cuts


def test_an_open_quote_waits(provider):
    tts = provider()
    tts.is_first_sentence = False
    tts.tts_text_buff = ["„Gyere be! Van még hely. "]
    assert tts._get_segment_text() is None


def test_a_reply_without_quotes_is_cut_as_before(provider):
    """_sentence_cut only matters when there are quotes."""
    text = ("Szia, Zsófi, örülök, hogy itt vagy! Ma 3,5 fok van, 19. december óta esik. Kérsz mesét, viccet vagy találós kérdést? "
            "Az állatkertben zsiráfok, elefántok, oroszlánok, tigrisek, medvék, pingvinek, fókák és papagájok laknak, meg még sok más állat is… "
            "Jó – mondjuk most ennyi. Vége")

    def cuts(tts):
        found = []
        for ch in text:
            tts.tts_text_buff.append(ch)
            while segment := tts._get_segment_text():
                found.append((segment, tts.processed_chars))
        return found

    now, before = provider(), provider()
    before._sentence_cut = lambda text, pos, marks, limit: before._quote_safe_cut(text, pos, marks)
    assert cuts(now) == cuts(before) and len(cuts(provider())) > 4
