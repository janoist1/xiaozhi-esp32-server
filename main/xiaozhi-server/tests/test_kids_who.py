"""Who the robot is talking to: names, ages and people taking over, without voice recognition. Invented names only."""
import json
import logging
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from core.kids import boards, first_names, games, languages, lines, listener as who, modes, quiz
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import enter, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import HOME, LEGS, ask, checked, conn as voiced, live, play, shown  # noqa: F401 (fixtures)
from tests.test_learning_lesson import heard, say as teach, scope

RIDDLE, TALE = "Mondj egy találós kérdést!", "Mesélj egy mesét!"


@pytest.fixture
def conn(voiced):  # noqa: F811
    voiced.config = {}
    return voiced


def family(conn, **ages):
    for name, age in ages.items():
        conn.services.family.remember(HOME, name, age=age, source="introduced")


def is_line(text, *keys, **slots):
    return any(text == option.format(**slots) for key in keys for option in lines.catalog()[key])


# --- Names -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, known, means, maybe", [
    ("Anna", ["Anna", "Hanna"], "Anna", ""), ("anna", ["Anna"], "Anna", ""), ("Hanna", ["Anna"], "", "Anna"), ("Anna", ["Hanna"], "", "Hanna"),
    ("Matyi", ["Máté"], "", "Máté"), ("Máté", ["Matyi"], "", "Matyi"), ("Benedek", ["Bence"], "", ""), ("Bence", ["Benedek"], "", ""),
    ("Zsombi", ["Zsombor"], "Zsombor", ""), ("Zsombi", ["Zsófi", "Zsombor"], "Zsombor", ""), ("Annuska", ["Anna", "Bence"], "Anna", ""), ("Ferkó", ["Ferenc"], "Ferenc", ""), ("Zsombi", ["Zsombor", "Zsombék"], "", "Zsombor"), ("Hana", ["Anna", "Hanna"], "Hanna", ""), ("Zsófika", ["Zsófi"], "Zsófi", ""), ("Bense", ["Bence"], "Bence", ""), ("Zsófi", ["Zsófia"], "", "Zsófia"),
    ("Bense", ["Bence", "Benke"], "", "Bence"), ("Lili", ["Bence"], "", ""), ("Ada", ["Ida"], "", "Ida"), ("Bence", [], "", "")])
def test_which_person_a_name_means(name, known, means, maybe):
    assert first_names.match(name, known) == (means, maybe)


@pytest.mark.parametrize("text, name", [
    ("Zsófi vagyok!", "Zsófi"), ("De most én vagyok Zsombi, engem is kérdezz!", "Zsombi"), ("Szia, a nevem Kovács Zsófi.", "Zsófi"), ("Máténak hívnak.", "Máté"),
    ("Éhes vagyok.", ""), ("Fáradt vagyok, Robi.", ""), ("Pizza vagyok!", ""), ("Játsszuk, hogy Anna vagyok!", ""), ("Nem Anna vagyok.", ""),
    ("Nem Anna, én Lili vagyok.", "Lili"), ("Szerinted Anna vagyok?", ""), ("Ha Bence vagyok, akkor nyertem.", ""), ("Robi vagyok!", ""), ("Anna a barátnőm.", "")])
def test_only_a_clear_introduction_counts(text, name):
    assert who.introduction(text) == name


@pytest.mark.parametrize("text, name, age", [
    ("Mesélj az unokámnak, Bencének, hatéves!", "Bence", 6), ("Mondj egy mesét a hatéves unokámnak, Bencének!", "Bence", 6),
    ("Az unokám, Bence, szívesen hallana egy mesét.", "Bence", None), ("Mesélj a lányomnak!", "", None), ("Mesélj Annának egy mesét!", "Anna", None),
    ("Az öcsémnek, Zsombinak kérek egy mesét, öt éves.", "Zsombi", 5), ("Hetven éves vagyok, az unokámnak kérek egy mesét.", "", None)])
def test_for_whom_a_request_is(text, name, age):
    person, _ = who._whom(text)
    assert (person.name, person.age) == (name, age) and person.introduced


@pytest.mark.parametrize("text", ["Mesélj egy mesét!", "Mesélj Annának a kutyájáról!", "Bencének hívnak.", "Az unokám iskolás.", "Mesélj a sárkánynak!"])
def test_a_request_for_the_speaker(text):
    assert who._whom(text) is None


# --- The person stays --------------------------------------------------------------------------------------------------

def test_an_introduced_person_stays_for_every_mode(conn):
    family(conn, Zsófi=8)
    ask(conn, "Szia, Zsófi vagyok!")
    for text in (RIDDLE, "Kvízezzünk!", TALE, "Játsszunk szókitalálót!"):
        plan = ask(conn, text)
        assert not plan.question and (plan.listener.name, plan.listener.age, plan.listener.source) == ("Zsófi", 8, who.FAMILY)
    assert teach(conn, "Tanuljunk matekot!").child == "Zsófi" and conn.lesson.grade == 2


def test_somebody_else_takes_over_and_nothing_is_reused(conn):
    family(conn, Zsófi=8, Zsombor=5)
    ask(conn, "Zsófi vagyok, kilenc éves. Mondj egy találós kérdést!")
    conn.kids_language = "language:de"
    assert conn.kids_person.age == 9
    plan = ask(conn, "Zsombor vagyok, mondj egy találós kérdést!")
    assert plan.listener.age == 5 and conn.kids_language is None and is_line(plan.lead, "who.hello", name="Zsombor")
    plan = ask(conn, "Lili vagyok, mondj egy találós kérdést!")
    assert plan.move.action == "ask_age" and is_line(plan.move.text, "who.age", name="Lili") and plan.listener.age is None
    assert ask(conn, "Hét.").listener.age == 7


def test_the_same_person_keeps_the_age_that_was_said(conn):
    ask(conn, "Lili vagyok, tíz éves.")
    assert ask(conn, "Lili vagyok, mondj egy találós kérdést!").listener.age == 10


def test_an_age_without_a_name_is_not_passed_on(conn):
    ask(conn, "Mondj egy találós kérdést, tíz éves vagyok!")
    assert ask(conn, "Lili vagyok, mondj egy találós kérdést!").move.action == "ask_age"


def test_a_voice_never_replaces_an_introduced_person(voiced):  # noqa: F811
    family(voiced, Zsófi=8, Zsombor=5)
    ask(voiced, "Zsófi vagyok!")
    assert ask(voiced, RIDDLE, heard("Zsombor")).listener.name == "Zsófi"
    assert teach(voiced, "Tanuljunk matekot!", heard("Zsombor")).child == "Zsófi"
    assert teach(voiced, "Tanuljunk olvasást!", heard("Zsombor")).child == "Zsófi"


def test_a_new_connection_forgets_the_person_and_not_the_family(conn):
    family(conn, Zsófi=8)
    ask(conn, "Zsófi vagyok!")
    later = NS(**{**vars(conn), "kids_person": None, "kids_asked": False})
    assert ask(later, RIDDLE).move.action == "ask_age"
    assert ask(later, "Zsófi.").listener.age == 8


def test_two_devices_do_not_share_the_person(conn):
    other = NS(**{**vars(conn), "device_id": "b"})
    ask(conn, "Lili vagyok, tíz éves.")
    assert ask(other, RIDDLE).move.action == "ask_age" and ask(conn, RIDDLE).listener.age == 10


# --- Asking ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("request_, key", [(RIDDLE, "who.name.play"), ("Kvízezzünk!", "who.name.play"), (TALE, "who.name.story")])
def test_nobody_is_known(conn, request_, key):
    plan = ask(conn, request_)
    assert is_line(plan.move.text, key) and plan.question.step == who.NAME


def test_a_known_name_is_greeted_and_not_asked_for_the_age(conn):
    family(conn, Zsófi=8)
    ask(conn, RIDDLE)
    plan = ask(conn, "Zsófi.")
    assert plan.move.action == "get_riddle" and plan.listener.age == 8 and is_line(plan.lead, "who.hello", name="Zsófi")


def test_the_request_survives_both_questions(conn):
    ask(conn, "Mesélj egy mesét a sárkányról!")
    conn.story_active = False
    plan = ask(conn, "Lili.")
    assert is_line(plan.move.text, "who.age", name="Lili") and not plan.story
    plan = ask(conn, "Hét.")
    assert plan.story and "sárkányról" in plan.request and plan.listener.age == 7 and plan.lead == ""
    assert ask(conn, RIDDLE).move.action == "get_riddle"
    assert conn.services.family.members(HOME) == []  # A visitor is written down nowhere.


@pytest.mark.parametrize("reply", ["Lili vagyok, hét éves.", "Lili, hét.", "Lilinek hívnak és hét éves vagyok."])
def test_both_at_once_ask_nothing_more(conn, reply):
    ask(conn, RIDDLE)
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and (plan.listener.name, plan.listener.age) == ("Lili", 7)


@pytest.mark.parametrize("reply, key", [("Titok!", "who.skip.name"), ("Nem mondom meg.", "who.skip.name"), ("Mindegy", "who.skip.name"), ("Nem.", "who.skip.name"),
                                        ("Kezdjük!", "who.skip"), ("Öö...", "who.skip")])
def test_a_refusal_starts_at_the_easiest_level_and_is_final(conn, reply, key):
    ask(conn, RIDDLE)
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and is_line(plan.lead, key) and plan.listener.band["id"] == "4-6"
    assert ask(conn, "Kvízezzünk!").move.action == "quiz"


def test_a_filler_is_no_age(conn):
    ask(conn, RIDDLE)
    assert is_line(ask(conn, "Hát én a Lili vagyok.").move.text, "who.age", name="Lili")
    assert ask(conn, "Hát.").listener.age == 6  # What the recogniser often makes of "hat".
    assert who.answered_age("Hát, hét.", "") == 7 and who.answered_age("Hát én nem is tudom", "") is None


@pytest.mark.parametrize("reply, name", [("Lilivel.", "Lili"), ("Annával!", "Anna"), ("Péterrel", "Péter"), ("Bencének.", "Bence"), ("Hát Mátéval.", "Máté")])
def test_an_inflected_name_is_an_answer(conn, reply, name):
    ask(conn, TALE)
    assert is_line(ask(conn, reply).move.text, "who.age", name=name)


@pytest.mark.parametrize("reply", ["Pizzával.", "Az autóval."])
def test_an_inflected_thing_is_no_name(conn, reply):
    ask(conn, RIDDLE)
    assert ask(conn, reply).move.action == "ordinary" and not getattr(conn, "kids_person", None)


@pytest.mark.parametrize("text", ["Mesélj a Jancsinak meg a Juliskának a kalandjairól!", "Mesélj Jancsinak és Juliskának a történetéről!",
                                  "Mesélj egy mesét Jancsinak és Juliskának a kalandjairól!", "Mesélj egy mesét Annának az új kutyájáról!", "Mesélj egy mesét Jancsiról!"])
def test_a_character_of_a_tale_is_nobody_here(conn, text):
    ask(conn, text)
    person = getattr(conn, "kids_person", None)
    assert not (person and person.name) and not (conn.kids_question and conn.kids_question.step == who.AGE)


def test_a_refused_age_starts_too(conn):
    ask(conn, RIDDLE)
    ask(conn, "Lili.")
    plan = ask(conn, "Nem mondom meg.")
    assert plan.move.action == "get_riddle" and is_line(plan.lead, "who.skip") and plan.listener.name == "Lili"
    assert ask(conn, "Kvízezzünk!").move.action == "quiz"


def test_another_request_wins(conn):
    ask(conn, RIDDLE)
    plan = ask(conn, "Kvízezzünk!")
    assert plan.move.action == "quiz" and conn.kids_question is None


def test_a_request_for_the_grandchild(conn):
    plan = ask(conn, "Mesélj egy mesét az unokámnak, Bencének, hatéves!")
    assert not plan.question and (plan.listener.name, plan.listener.age) == ("Bence", 6) and is_line(plan.lead, "who.hello", name="Bence")
    conn.kids_person = None
    plan = ask(conn, "Mesélj egy mesét az unokámnak!")
    assert is_line(plan.move.text, "who.name.story")
    assert is_line(ask(conn, "Bencének.").move.text, "who.age", name="Bence")
    assert ask(conn, "Ő hat éves.").listener.age == 6


@pytest.mark.parametrize("name, reply, age", [
    ("Bence", "Jaj, köszönöm szépen, hogy megkérdezi! Bence hat éves, kedves kis robot.", 6), ("Panni", "Kilenc! Én kilenc vagyok! Zsombi öt, de ő is akar!", 9),
    ("Eszter", "Tizennégy. De ne kezelj úgy, mint egy ovist, jó?", 14), ("Lili", "Hét. És neked van kutyád?", 7), ("Lili", "Lili hét éves, a tesója meg öt éves.", 7)])
def test_an_age_among_other_words_starts_the_mode(conn, name, reply, age):
    ask(conn, RIDDLE)
    ask(conn, f"{name} vagyok.")
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and (plan.listener.name, plan.listener.age) == (name, age)


@pytest.mark.parametrize("reply", ["A tesóm hat éves.", "Az öt perc letelt már? Mennyi idő van?", "Zsombi öt éves.", "Hat óra van?", "Mesélj a hatéves királyfiról!"])
def test_an_age_of_somebody_else_does_not_count(conn, reply):
    ask(conn, RIDDLE)
    ask(conn, "Lili vagyok.")
    ask(conn, reply)
    assert not conn.kids_person.told


@pytest.mark.parametrize("reply", ["Én Dani vagyok! Te tényleg Robi vagy? Vicces név.", "Dani vagyok! Szép a hangod."])
def test_a_name_among_other_words_is_an_answer(conn, reply):
    ask(conn, "Játsszunk szókitalálót!")
    plan = ask(conn, reply)
    assert is_line(plan.move.text, "who.age", name="Dani") and plan.question.mode == "game"


@pytest.mark.parametrize("reply", ["Én Ilona vagyok, hetvenegy éves, a kisunokám pedig Bence, ő hat éves, itt ül mellettem.",
                                   "Ilona vagyok, az unokám neve Bence, hat éves.", "Az unokámat Bencének hívják, hatéves."])
def test_an_answer_with_two_people_starts_the_tale_for_the_child(conn, reply):
    ask(conn, "Mesélj egy mesét az unokámnak a sárkányról!")
    conn.story_active = False
    plan = ask(conn, reply)
    assert plan.story and "sárkányról" in plan.request and (plan.listener.name, plan.listener.age) == ("Bence", 6) and not plan.listener.adult


def test_the_adult_is_not_the_child(conn):
    family(conn, Ilona=70)
    ask(conn, "Ilona vagyok!")
    plan = ask(conn, "Mesélj egy mesét az unokámnak, Bencének!")
    assert plan.listener.name == "Bence" and plan.move.action == "ask_age" and not plan.listener.adult


# --- A misheard name ---------------------------------------------------------------------------------------------------

def test_a_slip_is_corrected_without_a_question(conn):
    family(conn, Bence=9)
    ask(conn, RIDDLE)
    plan = ask(conn, "Bense vagyok.")
    assert plan.move.action == "get_riddle" and plan.listener.name == "Bence" and plan.listener.age == 9


def test_a_similar_real_name_is_confirmed(conn):
    family(conn, Anna=9)
    ask(conn, RIDDLE)
    plan = ask(conn, "Hanna.")
    assert is_line(plan.move.text, "who.confirm", name="Anna")
    plan = ask(conn, "Igen!")
    assert plan.move.action == "get_riddle" and (plan.listener.name, plan.listener.age) == ("Anna", 9)


@pytest.mark.parametrize("reply", ["Nem, Hanna vagyok!", "Nem Anna, hanem Hanna.", "Hanna."])
def test_a_denied_name_is_new(conn, reply):
    family(conn, Anna=9)
    ask(conn, RIDDLE)
    ask(conn, "Hanna.")
    plan = ask(conn, reply)
    assert is_line(plan.move.text, "who.age", name="Hanna") and ask(conn, "Hat.").listener.age == 6
    assert [m["age"] for m in conn.services.family.members(HOME)] == [9]


def test_a_bare_no_asks_the_name_once_more(conn):
    family(conn, Anna=9)
    ask(conn, RIDDLE)
    ask(conn, "Hanna.")
    assert is_line(ask(conn, "Nem.").move.text, "who.name.again")
    assert is_line(ask(conn, "Hanna!").move.text, "who.age", name="Hanna")


def test_a_similar_name_in_an_introduction_is_confirmed_before_a_mode(conn):
    family(conn, Anna=9)
    plan = ask(conn, "Hanna vagyok, mondj egy találós kérdést!")
    assert is_line(plan.move.text, "who.confirm", name="Anna")


def test_an_age_is_stored_only_for_a_clear_name(conn):
    for name in ("Bence", "Anna"):
        conn.services.family.remember(HOME, name, source="introduced")
    ask(conn, "Bense vagyok, hét éves.")
    ask(conn, "Hanna vagyok, hét éves.")
    ask(conn, "Mondj egy találós kérdést, Hanna vagyok, hét éves!")
    assert not any("age" in m for m in conn.services.family.members(HOME))
    ask(conn, "Mondj egy találós kérdést, Bence vagyok, hét éves!")
    assert {m["name"]: m.get("age") for m in conn.services.family.members(HOME)} == {"Bence": 7, "Anna": None}


# --- Other households and settings -------------------------------------------------------------------------------------

def test_without_the_grant_the_family_is_not_read(conn):
    family(conn, Zsófi=8)
    conn.scope = scope(grants=())
    listener = who.resolve(conn, conn.services, "Zsófi vagyok!")
    assert (listener.name, listener.age) == ("Zsófi", None)
    who.save(conn, conn.services, who.resolve(conn, conn.services, "Zsófi vagyok, öt éves."))
    assert conn.services.family.members(HOME)[0]["age"] == 8


def test_disabled_kids_ask_nothing(conn):
    conn.config = {"kids": {"enabled": False}}
    assert ask(conn, "Zsófi vagyok!").overheard is None and ask(conn, RIDDLE).question is None


def test_no_name_is_logged(conn, caplog):
    caplog.set_level(logging.DEBUG)
    family(conn, Anna=9)
    for text in (RIDDLE, "Hanna.", "Nem.", "Hanna.", "Hét.", "Zsombi vagyok, kvízezzünk!"):
        ask(conn, text)
    assert "Hanna" not in caplog.text and "Zsombi" not in caplog.text and "Anna" not in repr(conn.kids_person) and "Anna" not in repr(conn.kids_question)


# --- Taking over in a game ---------------------------------------------------------------------------------------------

def _quiz(conn, **state):
    return quiz.Quiz(LEGS, (LEGS["wrong"][0], LEGS["answer"], LEGS["wrong"][1]), humor.time.monotonic(), **state)


def test_a_second_child_answers_the_running_question(conn):
    family(conn, Zsombor=5)
    conn.active_riddle = _quiz(conn, asked=4, right=3, streak=3)
    plan = ask(conn, "Zsombor vagyok, a második!")
    assert plan.move.action == "quiz_right" and plan.move.game.right == plan.move.game.streak == plan.move.game.asked == 1
    assert conn.kids_person.name == "Zsombor"


def test_a_second_child_takes_the_offered_next_round(conn):
    family(conn, Zsombor=5)
    conn.active_riddle = _quiz(conn, solved=True, asked=4, right=3)
    plan = ask(conn, "De most én vagyok Zsombi, engem is kérdezz, valami könnyűt!")
    assert plan.move.action == "quiz" and plan.listener.name == "Zsombor" and plan.listener.age == 5
    assert is_line(plan.lead, "who.hello", name="Zsombor")


def test_an_unknown_second_child_is_asked_for_the_age_first(conn):
    ask(conn, "Lili vagyok, tíz éves.")
    conn.active_riddle = _quiz(conn, solved=True)
    plan = ask(conn, "De most én vagyok Zsombi, engem is kérdezz, valami könnyűt!")
    assert is_line(plan.move.text, "who.age", name="Zsombi")
    plan = ask(conn, "Öt.")
    assert plan.move.action == "quiz" and plan.listener.band["id"] == "4-6"


def test_the_running_round_stays_open_after_a_bare_introduction(live, robot):  # noqa: F811
    real, b = live
    family(real, Zsombor=5)
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.active_riddle = _quiz(real, asked=4, right=3)
    real.chat("Zsombor vagyok!")
    assert real.active_riddle.item is LEGS and real.kids_person.name == "Zsombor"


# --- The board ---------------------------------------------------------------------------------------------------------

def test_the_board_asks_who_is_playing_until_it_is_answered(live, checked):  # noqa: F811
    real, b = live
    b.subscribe()
    checked("quiz", [LEGS])
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat("Kvízezzünk!")
    assert "Kivel játszom?" not in shown(b)  # Not before the voice.
    play(real)
    assert "Kivel játszom?" in shown(b)
    real.chat("Lili.")
    play(real)
    assert "Kivel játszom?" in shown(b)
    real.chat("Öt.")
    play(real)
    assert "Kivel játszom?" not in shown(b) and LEGS["question"] in shown(b)


def test_the_question_leaves_the_board_with_an_ordinary_answer(live):  # noqa: F811
    real, b = live
    b.subscribe()
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(RIDDLE)
    play(real)
    assert "Kivel játszom?" in shown(b)
    real.chat("Hány óra van?")
    play(real)
    assert "Kivel játszom?" not in shown(b)


def test_the_first_picture_of_a_tale_replaces_the_question(live):  # noqa: F811
    real, b = live
    b.subscribe()
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(TALE)
    play(real)
    real.sentence_id, real._pending_board = "t", ("t", boards.unask(real))
    real.storyboard = boards.Storyboard("t", scenes=[(0, {"op": "text", "id": "scene", "text": "🐻 Maci"})])
    play(real)
    assert "Maci" in shown(b) and "Kivel játszom?" not in shown(b)


def test_the_waiting_tale_is_told_and_nothing_else_is_done(talk):  # noqa: F811
    """The model once saved the visitor and only promised the tale."""
    real, _, say = talk
    real.func_handler.get_functions = lambda: [{"function": {"name": name}} for name in ("family_memory", "start_mode", "story_tempo")]
    offered = lambda: {f["function"]["name"] for f in real.llm.response_with_functions.call_args.kwargs["functions"]}  # noqa: E731
    say(TALE)
    play(real)
    say("Lili vagyok, öt éves.", "Egyszer volt.")
    assert real.story_active and "story_tempo" in offered() and not offered() & {"family_memory", "start_mode"}
    say("Hány óra van?", "Három.")
    assert {"family_memory", "start_mode"} <= offered()
