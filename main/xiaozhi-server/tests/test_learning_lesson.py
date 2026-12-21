import asyncio
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from core import voiceid
from core.learning import lesson
from core.learning.store import LearningStore
from core.voiceid.decide import VoiceDecision
from plugins_func.functions.family_core import FamilyStore
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)

HOME = "default"


def heard(name="", level="sure"):
    return voiceid.VoiceTurn({}, VoiceDecision(level, name, 0, 0, 0, False), None, 0, "")


@pytest.fixture
def conn(tmp_path):
    memories = Mock()
    memories.ask.return_value = '```json\n[{"subject":"matematika","topic":"törtek","status":"practice"}]\n```'
    services = NS(config={}, learning=LearningStore(tmp_path / "learning.json"), memories=memories, scope=None,
                  family=FamilyStore(tmp_path / "family.json"))
    return NS(config={"voiceprint_local": {"enabled": True}}, services=services, device_id="a", voice_household=HOME,
              dialogue=NS(dialogue=[]), lesson=None)


def say(conn, text, speaker=None, reply="Jó."):
    lesson.on_user_turn(conn, text, speaker)
    conn.dialogue.dialogue += [NS(role="user", content=text), NS(role="assistant", content=reply)]
    return conn.lesson


@pytest.mark.parametrize("text", [
    "Tanuljunk!", "Robi, tanuljunk matekot!", "Szeretnék angolt tanulni.", "Gyakoroljuk a szorzótáblát!", "Kvízezzünk!",
    "Csinálj egy kvízt az állatokról!", "Kérdezz ki történelemből!", "Segíts a matek háziban!", "Segíts a leckében!",
    "Taníts meg számolni!", '{"speaker": "Bence", "content": "Tanuljunk!"}',
])
def test_starts(text):
    assert lesson.starts(lesson._text(text))


@pytest.mark.parametrize("text", [
    "Mesélj egy mesét!", "Ne tanuljunk!", "Nem akarok tanulni.", "Ma az iskolában tanultunk a vulkánokról.",
    "Holnap tanulni fogunk az iskolában.", "Segíts, természetesen!", "Mikor jön a hetes busz?", "Mennyi kettő meg kettő?",
    "Segíts felkapcsolni a lámpát!", "", "{",
])
def test_ordinary_sentences_do_not_start(conn, text):
    assert say(conn, text) is None
    messages = [{"role": "system", "content": "dynamic"}]
    lesson.with_lesson(conn, messages)
    assert messages == [{"role": "system", "content": "dynamic"}]


@pytest.mark.parametrize("text", [
    "Elég a tanulásból!", "Hagyjuk abba!", "Most hagyjuk abba, Robi!", "Ne tanuljunk többet!", "Nem akarok már tanulni.",
    "Fejezzük be a tanulást!", "Elég volt.", "Vége a leckének!",
])
def test_stops(text):
    assert lesson.stops(text)


@pytest.mark.parametrize("text", [
    "Ezt még nem tanultuk.", "Elég nehéz ez a lecke.", "Elég nagy a szám?", "Nem tudom.", "A vége nyolc.", "B, a fele!",
    "Még egyet!", "Ezt nem gyakoroltuk.",
])
def test_answers_do_not_stop(text):
    assert not lesson.stops(text)


def test_profile_found_by_voice(conn):
    conn.services.learning.save_child(HOME, {"name": "Bence", "grade": 3, "subjects": ["matematika"], "homework": "hints"})
    conn.services.learning.save_child(HOME, {"name": "Lili", "grade": 5})
    now = say(conn, "Tanuljunk!", heard("Bence"))
    assert (now.child, now.grade, now.subject, now.homework) == ("Bence", 3, "matematika", "hints")
    text = lesson.instruction(now)
    assert "Child: Bence. School grade: 3" in text and "szorzótábla" in text and "never the final answer" in text


def test_probable_voice_sets_the_level_but_not_the_name(conn):
    conn.services.learning.save_child(HOME, {"name": "Bence", "grade": 3})
    now = say(conn, "Tanuljunk!", heard("Bence", "probable"))
    assert (now.child, now.grade, now.practised) == ("", 3, ())


def test_unknown_voice_is_not_the_only_child(conn):
    conn.services.learning.save_child(HOME, {"name": "Bence", "grade": 3})
    now = say(conn, "Tanuljunk!", heard(level="unknown"))
    assert (now.child, now.grade) == ("", None)
    assert "Ask once which grade" in lesson.instruction(now)
    conn.lesson = None
    assert say(conn, "Tanuljunk!").child == "Bence"  # No voice recognition this time.
    conn.lesson = None
    assert say(conn, "Bence vagyok, tanuljunk!", heard(level="unknown")).child == "Bence"


def test_grade_from_family_age(conn):
    conn.services.family.remember(HOME, "Lili", "", 9, "", "introduced")
    assert say(conn, "Tanuljunk!", heard("Lili")).grade == 3


def test_disabled_profile_and_config(conn):
    conn.services.learning.save_child(HOME, {"name": "Bence", "enabled": False})
    assert say(conn, "Tanuljunk!", heard("Bence")) is None
    conn.config["learning"] = {"enabled": False}
    assert say(conn, "Tanuljunk!", heard("Lili")) is None


def test_subject_and_grade_follow_the_child(conn):
    now = say(conn, "Tanuljunk!")
    assert (now.subject, now.grade) == (None, None)
    say(conn, "Matekot, harmadikos vagyok.")
    assert (now.subject, now.grade) == ("matematika", 3)
    say(conn, "Az angolok teát isznak, a bátyám ötödikes.")
    assert (now.subject, now.grade) == ("matematika", 3)
    say(conn, "Inkább angol legyen!")
    assert now.subject == "angol"
    assert "mention once" not in lesson.instruction(now)


def test_end_writes_notes_for_next_time(conn):
    say(conn, "Bevezető")
    conn.services.learning.save_child(HOME, {"name": "Bence", "grade": 3})
    say(conn, "Tanuljunk matekot!", heard("Bence"), reply="Mennyi egy negyed meg egy negyed?")
    now = say(conn, "Hagyjuk abba!", heard("Bence"))
    assert now.ending and "wants to stop" in lesson.instruction(now)
    worker = lesson.finish(conn)
    worker.join(5)
    assert conn.lesson is None and lesson.finish(conn) is None
    prompt = conn.services.memories.ask.call_args.args[1]
    assert "Bevezető" not in prompt and "negyed" in prompt
    assert [(r["child"], r["topic"]) for r in conn.services.learning.progress(HOME)] == [("Bence", "törtek")]
    again = say(conn, "Tanuljunk matekot!", heard("Bence"))
    assert "törtek (még gyakorolni kell" in lesson.instruction(again)


def test_turn_after_the_end_is_ordinary(conn):
    say(conn, "Tanuljunk!")
    say(conn, "Hagyjuk abba!")
    assert say(conn, "Hány óra van?") is None


def test_idle_lesson_expires(conn):
    say(conn, "Tanuljunk!").last = time.monotonic() - 601
    assert say(conn, "Hány óra van?") is None


def test_story_pauses_the_lesson(conn):
    say(conn, "Tanuljunk!")
    conn.story_active = True
    messages = [{"role": "system", "content": "x"}]
    lesson.with_lesson(conn, messages)
    assert messages[0]["content"] == "x"


def test_a_closed_socket_cannot_start(conn):
    conn._humor_closed = True
    assert say(conn, "Tanuljunk!") is None


def test_broken_store_never_breaks_the_turn(conn):
    conn.services.learning.path.write_text("{")
    assert say(conn, "Tanuljunk!") is None


@pytest.mark.parametrize("raw", ["", "none", "[]", '[1, {"subject":"x","topic":"y","status":"good"}]',
                                 '[{"subject":"angol","topic":" ","status":"good"}]',
                                 '[{"subject":["angol"],"topic":"a","status":"good"}]', '{"a": [1]}'])
def test_bad_notes_are_dropped(raw):
    assert lesson.parse_notes(raw) == []


@pytest.mark.parametrize("viewer", [False, True])
def test_chat_sends_the_lesson_in_the_dynamic_tail_only(tool, robot, conn, viewer):  # noqa: F811
    module, real, b = robot
    real.services, real.voice_household = conn.services, HOME
    real.dialogue.dialogue = []
    if viewer:
        b.subscribe()

    async def check():
        real.loop = asyncio.get_running_loop()
        for text in ("Hány óra van?", "Tanuljunk matekot!"):
            real.dialogue.get_llm_dialogue_with_memory.return_value = [
                {"role": "system", "content": "static"}, {"role": "system", "content": "dynamic"}]
            real.llm.response_with_functions.return_value = iter([("OK", None)])
            await asyncio.to_thread(real.chat, text)
        plain, taught = [c.args[1] for c in real.llm.response_with_functions.call_args_list]
        assert "<lesson>" not in json.dumps(plain)
        assert taught[0]["content"] == "static" and taught[1]["content"].endswith("</lesson>")
        assert ("A board is connected" in taught[1]["content"]) == viewer

    asyncio.run(check())
