"""Who the robot is talking to: names, ages and people taking over, without voice recognition. Invented names only."""
import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import pytest

from core.kids import boards, entry, first_names, games, languages, lines, listener as who, modes, passed_on, quiz
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import enter, play as play_inside, talk  # noqa: F401 (fixture)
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


def through_the_model(conn, text, kind="riddle", **told):
    """The sentence is more than an answer: the model reads it and calls start_mode with what it has understood."""
    assert ask(conn, text).waits and "<waiting>" in entry.waiting(conn)
    plan = entry.plan(conn, entry.choice(kind, **told), text, None)
    modes.settle(conn, plan)
    if heard_ := modes.when_heard(conn, plan):
        heard_()
    return plan


def is_line(text, *keys, **slots):
    return any(text == option.format(**slots) for key in keys for option in lines.catalog()[key])


# --- Names -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, known, means, maybe", [
    ("Anna", ["Anna", "Hanna"], "Anna", ""), ("anna", ["Anna"], "Anna", ""), ("Hanna", ["Anna"], "", "Anna"), ("Anna", ["Hanna"], "", "Hanna"),
    ("Matyi", ["Máté"], "", ""), ("Máté", ["Matyi"], "", ""), ("Benedek", ["Bence"], "", ""), ("Bence", ["Benedek"], "", ""),
    ("Zsombi", ["Zsombor"], "Zsombor", ""), ("Zsombi", ["Zsófi", "Zsombor"], "Zsombor", ""), ("Annuska", ["Anna", "Bence"], "Anna", ""), ("Ferkó", ["Ferenc"], "Ferenc", ""), ("Bori", ["Borbála", "Boróka"], "", "Boróka"), ("Hana", ["Anna", "Hanna"], "", "Hanna"), ("Boti", ["Bori"], "", ""), ("Mati", ["Kati"], "", ""),
    ("Andi", ["András"], "", ""), ("Andi", ["Andrea", "András"], "Andrea", ""), ("Zsombor", ["Zsombi"], "Zsombi", ""), ("Zsófika", ["Zsófi"], "Zsófi", ""), ("Bense", ["Bence"], "", "Bence"), ("Zsófi", ["Zsófia"], "Zsófia", ""),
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
    person, _ = who._whom(text, {"anna", "bence"})
    assert (person.name, person.age) == (name, age) and person.introduced


@pytest.mark.parametrize("text", ["Mesélj egy mesét!", "Mesélj Annának a kutyájáról!", "Bencének hívnak.", "Az unokám iskolás.", "Mesélj a sárkánynak!", "Rajzolj egy lovat Annának!",
    "Mesélj egy mesét, ahol Bencének van egy sárkánya!", "Mesélj arról, hogy Annának szárnya nőtt!", "Mesélj egy mesét, ahol a hős azt mondja: Én Bence vagyok!"])
def test_a_request_for_the_speaker(text):
    assert who._whom(text, {"anna", "bence"}) is None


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
    assert who.answered_age("Hát, hét.") == 7 and who.answered_age("Hát én nem is tudom") is None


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
    assert is_line(plan.move.text, "who.name.other")
    assert is_line(ask(conn, "Bencének.").move.text, "who.age.other", name="Bence")
    assert ask(conn, "Ő hat éves.").listener.age == 6


@pytest.mark.parametrize("reply", ["A tesóm hat éves.", "Az öt perc letelt már? Mennyi idő van?", "Zsombi öt éves.", "Hat óra van?", "Mesélj a hatéves királyfiról!"])
def test_an_age_of_somebody_else_does_not_count(conn, reply):
    ask(conn, RIDDLE)
    ask(conn, "Lili vagyok.")
    ask(conn, reply)
    assert not conn.kids_person.told


def test_the_adult_is_not_the_child(conn):
    family(conn, Ilona=70)
    ask(conn, "Ilona vagyok!")
    plan = ask(conn, "Mesélj egy mesét az unokámnak, Bencének!")
    assert plan.listener.name == "Bence" and plan.move.action == "ask_age" and not plan.listener.adult


# --- More than an answer -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("text", [
    "A tesómnak vérzik az orra!", "A húgomnak láza van!", "Rajzolj egy lovat Annának!", "Bencének fáj a foga!", "Lili vagyok, rajzolj egy lovat!",
    "Hét éves vagyok, és fáj a hasam!", "Hét éves vagyok! Segítség, elestem!", "Hét éves vagyok, hagyjuk!", "Én Dani vagyok! Te tényleg Robi vagy?", "Lili. Te hány éves vagy?"])
def test_something_else_goes_to_the_model_and_the_request_waits(conn, text, named):
    ask(conn, RIDDLE)
    if named:
        ask(conn, "Panka.")
    plan = ask(conn, text)
    assert plan.move.action == "ordinary" and plan.waits and conn.kids_question.mode == "riddle" and conn.kids_question.request == RIDDLE
    assert "kind riddle" in entry.waiting(conn) and "pain" in entry.waiting(conn)


@pytest.mark.parametrize("text, name, age", [
    ("Kovács Bence.", "Bence", None), ("Bence a nevem.", "Bence", None), ("Itt Bence.", "Bence", None), ("Én, Bence.", "Bence", None), ("Kincső.", "Kincső", None),
    ("Öt, majdnem hat.", "", 5), ("Hat és háromnegyed.", "", 6), ("Négy vagyok, de mindjárt öt!", "", 4), ("Hét és fél.", "", 7), ("Majdnem hat.", "", 6),
    ("Én Lili vagyok, hét.", "Lili", 7), ("Bence hat éves.", "Bence", 6), ("A nevem Bodorka.", "Bodorka", None), ("Anya.", "Anya", None), ("Apa vagyok.", "Apa", None)])
def test_a_whole_answer(text, name, age):
    assert who.understood(text) == who.Said(name, age)


@pytest.mark.parametrize("text", ["Pizza.", "Tényleg.", "Lili és Bence.", "Peti és öt.", "Hét, de a húgom négy.", "Nem hat, hanem hét.", "A tesóm öt, én hét.", "Anna?", "Öt hat.",
                                  "Öt, majdnem kilenc.", "Már mondtam, hogy Lili!", "Tegnap volt a szülinapom, hét lettem.", "Szia!", "Vagyok."])
def test_no_whole_answer(text):
    assert who.understood(text) is None


@pytest.mark.parametrize("reply", ["Anya.", "Apa vagyok."])
def test_a_parent_answers(conn, reply):
    ask(conn, RIDDLE)
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and plan.listener.adult and conn.services.family.members(HOME) == []


@pytest.mark.parametrize("text, told, name, age", [
    ("Már mondtam, hogy Lili!", dict(who="Lili"), "Lili", None), ("Hét, de a húgom négy.", dict(age=7), "", 7), ("Hét, de a húgom négy.", dict(), "", 7), ("A tesóm öt, én hét.", dict(), "", 7),
    ("A tesóm öt, én hét.", dict(age=7), "", 7),
    ("Hat, de a húgom négy.", dict(age=4), "", 6), ("Hat de a húgom négy", dict(age=4), "", 6), ("Hat vagyok és a húgom négy", dict(age=4), "", 6),
    ("A húgom négy, én meg hat.", dict(age=4), "", 6), ("Lili vagyok, tíz, a húgom Anna meg négy.", dict(who="Lili", age=4), "Lili", 10),
    ("A húgom négy éves, ő játszik.", dict(age=4), "", 4),  # Nothing else in the sentence is an age.
    ("Tegnap volt a szülinapom, hét lettem.", dict(age=7), "", 7), ("Nem hat, hanem hét.", dict(age=7), "", 7), ("Peti és öt.", dict(who="Peti", age=5), "Peti", 5),
    ("Jaj, köszönöm szépen, hogy megkérdezi! Bence hat éves, kedves kis robot.", dict(who="Bence", age=6), "Bence", 6),
    ("Tizennégy. De ne kezelj úgy, mint egy ovist, jó?", dict(age=14), "", 14), ("Az unokám Bencének hívják, hatéves.", dict(who="Bence", age=6), "Bence", 6)])
def test_the_model_reads_a_longer_answer(conn, text, told, name, age):
    ask(conn, RIDDLE)
    plan = through_the_model(conn, text, **told)
    assert (plan.listener.name, plan.listener.age) == (name, age)
    assert plan.move.action == ("get_riddle" if age else "ask_age")
    if not age:
        assert is_line(plan.move.text, "who.age", name=name) and ask(conn, "Hét.").listener.age == 7


@pytest.mark.parametrize("text, told", [("Na jó, akkor kezdhetjük végre?", dict(who="Zoli", age=9)), ("Nem hat, hanem hét.", dict(age=6)), ("Hát én nem is tudom", dict(age=6)),
                                        ("Kezdhetnénk végre?", dict(who="", age="hat")), ("Kezdhetnénk végre?", dict(who=None, age=True))])
def test_only_what_the_child_said_is_taken_from_the_model(conn, text, told):
    ask(conn, RIDDLE)
    plan = through_the_model(conn, text, **told)
    assert plan.move.action == "get_riddle" and not plan.listener.known and not plan.listener.name


def test_after_a_turn_of_talk_nothing_is_an_answer_without_the_model(conn):
    family(conn, Lili=None)
    ask(conn, RIDDLE)
    ask(conn, "Lili.")
    ask(conn, "Szerinted hány foga van a cápának?")
    for text in ("Tíz.", "Igen."):
        conn.kids_question = who.replace(conn.kids_question, turns=1)
        assert ask(conn, text).waits
    assert not conn.services.family.members(HOME)[0].get("age") and not conn.kids_person.told


@pytest.mark.parametrize("told", [dict(age=7), dict(who="Lili", age=7), {}])
def test_what_came_through_the_model_is_never_stored(conn, told):
    family(conn, Lili=None)
    ask(conn, RIDDLE)
    ask(conn, "Hát nekem Lili a becsületes nevem, tudod?") if "who" in told else ask(conn, "Lili.")
    plan = through_the_model(conn, "Hét lettem, Lili meg én is örülünk!", **told)
    modes.finish(conn, plan)
    assert plan.listener.age == 7 and not conn.services.family.members(HOME)[0].get("age")


def test_an_age_said_locally_after_a_name_from_the_model_is_not_stored(conn):
    family(conn, Lili=None)
    ask(conn, RIDDLE)
    through_the_model(conn, "Már mondtam, hogy Lili!", who="Lili")
    assert ask(conn, "Hét.").listener.age == 7 and not conn.services.family.members(HOME)[0].get("age")


def test_a_whole_answer_is_stored(conn):
    family(conn, Lili=None)
    ask(conn, RIDDLE)
    ask(conn, "Lili.")
    ask(conn, "Hét.")
    assert conn.services.family.members(HOME)[0]["age"] == 7


@pytest.mark.parametrize("said, sentence, name", [
    ("Anna", "Már mondtam, hogy Hanna!", "Hanna"), ("Anna", "A Hannának szeretném", "Hanna"), ("Bence", "Bencét hívd így", "Bence"), ("Bence", "Az unokám Bencének hívják", "Bence"),
    ("Anna", "Nem Anna vagyok, hanem Hanna!", ""), ("Anna", "Én nem vagyok Anna!", ""), ("Hanna", "Nem Anna, Hanna!", "Hanna"), ("Hanna", "Nem, Hanna!", "Hanna"),
    ("Zoli", "Kezdjük végre!", ""), ("", "Lili", ""), (None, "Lili", ""), ("Kovács Lili", "Mondtam, Lili!", "Lili")])
def test_the_name_is_the_word_the_child_said(said, sentence, name):
    assert passed_on.name(said, sentence) == name


def test_a_name_the_model_writes_like_a_known_one_is_asked_about(conn):
    family(conn, Anna=12)
    ask(conn, RIDDLE)
    assert is_line(through_the_model(conn, "Már mondtam, hogy Hanna!", who="Anna").move.text, "who.confirm", name="Anna")
    plan = through_the_model(conn, "Nem én vagyok Anna, te butus!", who="Anna")
    assert is_line(plan.move.text, "who.name.again")


@pytest.mark.parametrize("text, age", [
    ("A tesóm neve Bence, öt éves.", None), ("Van egy kutyám, hét éves.", None), ("Nem vagyok hat, hanem hét!", 7), ("Hét, vagy nyolc.", None), ("Hét, nyolc.", None),
    ("Hat, de a húgom négy.", 6), ("A tesóm öt, én hét.", 7), ("Másodikba járok, és tudok olvasni!", 8), ("Van egy hörcsögöm, két éves.", None),
    ("A tesóm neve Bence, de én hét éves vagyok.", 7), ("Nem vagyok hat!", None)])
def test_the_age_that_the_model_leaves_out(conn, text, age):
    ask(conn, RIDDLE)
    assert through_the_model(conn, text).listener.age == age


@pytest.mark.parametrize("text", ["Másodikba járok.", "Második osztályba járok.", "Másodikos vagyok.", "2. osztályos vagyok."])
def test_a_grade_is_an_answer(conn, text):
    ask(conn, RIDDLE)
    assert ask(conn, text).listener.age == 8


@pytest.mark.parametrize("told", [{}, dict(who="Robi")])
def test_an_introduction_that_the_model_leaves_out(conn, told):
    ask(conn, RIDDLE)
    assert is_line(through_the_model(conn, "Lili vagyok, és szeretem a dinókat!", **told).move.text, "who.age", name="Lili")


@pytest.mark.parametrize("reply, key", [("Bence vagyok.", "who.age"), ("Bencének hívnak.", "who.age"), ("Bencének.", "who.age.other"), ("Bence.", "who.age.other")])
def test_the_grandchild_answers_himself(conn, reply, key):
    ask(conn, "Mesélj egy mesét az unokámnak!")
    assert is_line(ask(conn, reply).move.text, key, name="Bence")


@pytest.mark.parametrize("text, asks", [
    ("Mondana egy mesét?", True), ("Kedves Robi, mondana nekünk egy rövid népmesét?", True), ("Az óvó néni mondana egy mesét.", False), ("A nagyi mondana egy népmesét.", False),
    ("Ki mondana egy mesét?", False), ("Mondana egy mesét az óvó néni?", False), ("Olvastunk egy népmesét.", False)])
def test_only_the_robot_is_asked_politely(text, asks):
    assert modes.wants_tale(text) == asks


def test_the_waiting_tale_keeps_its_topic(conn):
    ask(conn, "Mesélj egy mesét az unokámnak a sárkányról!")
    text = "Én Ilona vagyok, hetvenegy éves, a kisunokám pedig Bence, ő hat éves, itt ül mellettem."
    plan = through_the_model(conn, text, "tale", who="Bence", age=6)
    assert plan.story and "sárkányról" in plan.request and (plan.listener.name, plan.listener.age) == ("Bence", 6) and not plan.listener.adult


def test_another_mode_does_not_use_the_answer(conn):
    ask(conn, RIDDLE)
    ask(conn, "Inkább valami kvízeset, a Lili is szereti.")
    assert entry.plan(conn, entry.choice("quiz", who="Lili", age=7), "Inkább valami kvízeset, a Lili is szereti.", None).listener.name == ""


def test_talk_that_was_not_answered_yet_shows_no_note_later(conn):
    ask(conn, RIDDLE)
    ask(conn, "Szép az idő ma.")
    ask(conn, "Kvízezzünk!")
    assert entry.waiting(conn) == "" and conn.kids_question is None


def test_a_third_person_is_asked_about_and_not_addressed(conn):
    plan = ask(conn, "Akkor az unokámnak, Bencének, mondana egy szép népmesét?")
    assert is_line(plan.move.text, "who.age.other", name="Bence")
    plan = ask(conn, "Hat éves.")
    assert plan.story and (plan.listener.name, plan.listener.age) == ("Bence", 6)


@pytest.mark.parametrize("text", ["Mesélj egy mesét, ahol Bencének van egy sárkánya!", "Mesélj egy mesét arról, hogy Annának szárnya nőtt!",
                                  "Mesélj egy mesét, ahol a hős azt mondja: Én Bence vagyok!"])
def test_what_a_tale_is_about_is_nobody_here(conn, text):
    family(conn, Anna=7, Bence=9)
    ask(conn, "Anna vagyok!")
    plan = ask(conn, text)
    assert plan.listener.name == conn.kids_person.name == "Anna" and plan.listener.age == 7


@pytest.mark.parametrize("text", ["Taníts matekot Bencének, hatodikos!", "Tanuljunk matekot a barátomnak, hatodikos!",
                                  "Taníts matekot a szomszéd fiúnak, hatodikos!", "Taníts matekot a hatodikos szomszédnak!", "Taníts matekot a szomszéd fiúnak, tizenkét éves!"])
@pytest.mark.parametrize("running", [False, True])
def test_a_lesson_for_somebody_else_leaves_the_person_alone(conn, text, running):
    family(conn, Anna=7)
    ask(conn, "Anna vagyok!")
    if running:
        assert teach(conn, "Tanuljunk olvasást!").child == "Anna"
    before = conn.kids_person
    assert teach(conn, "Tanuljunk! " + text).grade == 6 and conn.kids_person == before and conn.lesson.child != "Anna"
    conn.lesson = None
    assert ask(conn, RIDDLE).listener.age == 7


@pytest.mark.parametrize("text", [
    "Tanuljunk matekot a szomszéd Petivel, ő hatodikos!", "Tanuljunk matekot a hatodikos bátyámmal!", "Tanuljunk matekot Bencével, hatodikos!",
    "Tanuljunk matekot, hatodikos a tesóm!", "Tanuljunk matekot a szomszéd Petivel, ő tizenkét éves!"])
@pytest.mark.parametrize("running", [False, True])
def test_the_grade_of_the_one_who_learns_along_is_not_the_speakers(conn, text, running):
    family(conn, Anna=7)
    ask(conn, "Anna vagyok!")
    if running:
        assert teach(conn, "Tanuljunk olvasást!").child == "Anna"
    before = conn.kids_person
    assert teach(conn, text).grade == 6 and conn.lesson.child != "Anna" and conn.kids_person == before
    conn.lesson = None
    assert ask(conn, RIDDLE).listener.age == 7


@pytest.mark.parametrize("text", ["Tanuljunk matekot, hatodikos vagyok!", "Tanuljunk matekot a tesómmal, én hatodikos vagyok!", "Tanuljunk matekot, hatodikos!",
                                  "Tanuljunk matekot a szomszéd Petivel, hatodikosok vagyunk!"])
def test_the_own_grade_stays_the_speakers(conn, text):
    family(conn, Anna=None)
    ask(conn, "Anna vagyok!")
    assert teach(conn, text).grade == 6 and conn.lesson.child == "Anna" and conn.kids_person.grade == 6


def test_the_material_is_nobodys_mother(conn):
    family(conn, Anna=None)
    ask(conn, "Anna vagyok!")
    assert teach(conn, "Tanuljunk matekot a hatodikos anyagból!").grade == 6 and conn.lesson.child == "Anna"


def test_a_pet_name_of_somebody_else(conn):
    family(conn, András=41)
    plan = ask(conn, "Andi vagyok, hét éves. Mondj egy találós kérdést!")
    assert (plan.listener.name, plan.listener.age) == ("Andi", 7) and conn.services.family.members(HOME)[0]["age"] == 41


def test_an_aborted_turn_keeps_the_question(live):  # noqa: F811
    real, _ = live
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(RIDDLE)
    play(real)
    for text in ("Lili.", "Kvízezzünk!"):
        real.chat(text)
        real.client_abort = True
        assert real.kids_question.step == who.NAME
        real.client_abort = False
    real.chat("Lili, hét.")
    play(real)
    assert real.kids_question is None and real.active_riddle


def test_a_late_close_leaves_the_new_connections_title(live):  # noqa: F811
    real, b = live
    b.subscribe()
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(RIDDLE)
    play(real)
    b.reset("new")
    b.publish(1, [{"op": "text", "id": "title", "text": "Kivel játszom?"}], owner="new")
    assert boards.publish(real, boards.unask(real) or boards.CLEAR) == "stale" and "Kivel játszom?" in shown(b)


# --- A misheard name ---------------------------------------------------------------------------------------------------

def test_a_similar_real_name_is_confirmed(conn):
    family(conn, Anna=9)
    ask(conn, RIDDLE)
    plan = ask(conn, "Hanna.")
    assert is_line(plan.move.text, "who.confirm", name="Anna")
    plan = ask(conn, "Igen!")
    assert plan.move.action == "get_riddle" and (plan.listener.name, plan.listener.age) == ("Anna", 9)


@pytest.mark.parametrize("reply", ["Az vagyok.", "Persze, hogy én vagyok!", "Igen, kezdjük!", "Igen, Anna.", "Anna vagyok."])
def test_yes_in_other_words(conn, reply):
    family(conn, Anna=9)
    ask(conn, RIDDLE)
    ask(conn, "Hanna.")
    assert ask(conn, reply).listener.name == "Anna"


@pytest.mark.parametrize("reply", ["Nem, Hanna vagyok!", "Nem Anna, hanem Hanna.", "Hanna.", "Nem, Hanna.", "Nem Anna, Hanna!"])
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


def test_a_second_child_with_a_question_beside_the_answer_keeps_the_point(talk):  # noqa: F811
    real, _, say = talk
    family(real, Zsombor=5)
    real.active_riddle = _quiz(real, asked=4, right=3, streak=3)
    say("Nyolc! Zsombor vagyok. Miért kék az ég?", "Eltaláltad! A fény miatt.")
    game = real.active_riddle
    assert real.llm.response_with_functions.call_count == 1 and real.kids_judged[0] == real.sentence_id and not real.said
    assert game.solved and game.right == game.streak == game.asked == 1 and real.kids_person.name == "Zsombor"


@pytest.mark.parametrize("text", ["Nyolc! Zsombor vagyok.", "Zsombor vagyok! Nyolc!", "Nyolc! Zsombor vagyok, öt éves.", "Nyolc! Zsombor vagyok. Köszönöm!",
                                  "Zsombor vagyok. Nem tudom, talán a nyolc."])
def test_an_introduction_beside_the_answer_needs_no_model(talk, text):  # noqa: F811
    real, _, say = talk
    family(real, Zsombor=5)
    real.active_riddle = _quiz(real, asked=4, right=3, streak=3)
    say(text)
    game = real.active_riddle
    assert not real.llm.response_with_functions.called and real.said and real.kids_person.name == "Zsombor"
    assert game.solved and game.right == game.streak == game.asked == 1


@pytest.mark.parametrize("text", ["Nyolc! Zsombor vagyok. Fáj a hasam!", "Zsombor vagyok. Nyolc! Nem, várj, mégse!", "Nyolc! Dehogy, vicceltem! Zsombor vagyok.", "Nyolc, mert sok lába van! Zsombor vagyok."])
def test_what_the_game_does_not_understand_beside_an_introduction_is_for_the_model(talk, text):  # noqa: F811
    real, _, say = talk
    family(real, Zsombor=5)
    real.active_riddle = _quiz(real, asked=4, right=3, streak=3)
    say(text, "Figyelek rád.")
    game = real.active_riddle
    assert real.llm.response_with_functions.call_count == 1 and not real.said and not game.solved and game.right == 0 and real.kids_person.name == "Zsombor"


# --- How hard, and for whom ----------------------------------------------------------------------------------------------

def test_harder_belongs_to_the_one_who_wished_it(conn):
    family(conn, Lili=8, Zsombor=8)
    ask(conn, "Lili vagyok, mondj egy találós kérdést!")
    conn.last_humor = "get_riddle"
    assert ask(conn, "Nehezebbet!").listener.level == 1
    assert ask(conn, "Mondj egy találós kérdést!").listener.level == 1
    plan = ask(conn, "Zsombor vagyok, mondj egy találós kérdést!")
    assert plan.listener.level == 0 and conn.kids_level is None
    assert ask(conn, "Mondj egy találós kérdést!").listener.level == 0


def test_harder_stays_after_the_question_about_the_age(conn):
    ask(conn, "Lili vagyok.")
    conn.kids_level = ("7-9", 1)
    ask(conn, RIDDLE)
    plan = ask(conn, "Nyolc.")
    assert plan.move.action == "get_riddle" and plan.listener.level == 1


@pytest.mark.parametrize("request_, action, step", [
    ("Mondj egy nehéz találós kérdést!", "get_riddle", 1), ("Mondj egy könnyű találós kérdést!", "get_riddle", -1), ("Mondj egy találós kérdést!", "get_riddle", 0)])
@pytest.mark.parametrize("replies", [("Lili.",), ("Panni.", "Nyolc.")])
def test_a_wish_in_the_request_survives_our_questions(conn, request_, action, step, replies):
    family(conn, Lili=8)
    ask(conn, request_)
    for reply in replies:
        plan = ask(conn, reply)
    assert plan.move.action == action and plan.listener.level == step
    assert is_line(plan.note, "level.up.asks", "level.down.asks") if step else not plan.note
    assert ask(conn, "Mondj egy találós kérdést!").listener.level == step


def test_a_wish_for_a_harder_game_survives_the_question(conn):
    family(conn, Lili=8)
    plan = enter(conn, "Szókitalálózzunk, de valami nehezebbet kérek!", kind="word_guessing")
    modes.settle(conn, plan), modes.when_heard(conn, plan)()
    plan = ask(conn, "Lili.")
    assert plan.move.game.band["id"] == "10-13" and is_line(plan.note, "level.up")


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


# --- Through the whole turn, with a model that is played ---------------------------------------------------------------

def _asked(talk, request=RIDDLE):  # noqa: F811
    real, b, say = talk
    real.func_handler.get_functions = lambda: [{"function": {"name": name}} for name in ("family_memory", "start_mode")]
    say(request)
    play(real)
    note = lambda: "<waiting>" in json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)  # noqa: E731
    return real, say, note


def test_yes_to_the_model_starts_no_riddle(talk):  # noqa: F811
    real, say, note = _asked(talk)
    say("Fáj a hasam.", "Szóljak anyának?")
    play(real)
    say("Igen.", "Jó, szólok neki.")
    assert note() and not real.active_riddle and not real._pending_riddle and real.kids_question


def test_a_number_for_the_model_is_no_age(talk):  # noqa: F811
    real, say, note = _asked(talk)
    family(real, Lili=None)
    say("Lili.")
    play(real)
    say("Szerinted hány foga van?", "Tippelj!")
    say("Tíz.", "Annál több!")
    assert note() and not real.kids_person.told and not real.services.family.members(HOME)[0].get("age")


def test_the_model_starts_what_waits_and_stores_nothing(talk):  # noqa: F811
    real, say, note = _asked(talk)
    family(real, Lili=None)
    say("Lili.")
    play(real)
    say("Hét, de a húgom négy.", [("start_mode", dict(kind="riddle", who="Lili"))])
    play_inside(real)
    assert real.active_riddle and real.kids_person.age == 7 and real.kids_question is None and not real.services.family.members(HOME)[0].get("age")


def test_the_name_in_the_sentence_wins_over_the_models(talk):  # noqa: F811
    real, say, note = _asked(talk)
    family(real, Anna=12)
    say("Már mondtam, hogy Hanna!", [("start_mode", dict(kind="riddle", who="Anna"))])
    play_inside(real)
    assert not real.active_riddle and real.kids_question.step == who.CONFIRM


def test_the_time_keeps_the_request_and_no_wish_to_play_drops_it(talk):  # noqa: F811
    real, say, note = _asked(talk)
    say("Hány óra van?", "Három.")
    play(real)
    assert note() and real.kids_question
    say("Hagyjuk!", "Rendben.")
    play(real)
    assert not note() and real.kids_question is None


def test_no_note_without_the_tool(talk):  # noqa: F811
    real, say, note = _asked(talk)
    real.func_handler.get_functions = lambda: [{"function": {"name": "family_memory"}}]
    say("Fáj a hasam.", "Szólj egy felnőttnek!")
    assert not note() and real.kids_question


def test_the_button_drops_the_request(live):  # noqa: F811
    from core.handle.textHandler import abortMessageHandler as handler

    real, _ = live
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(RIDDLE)
    play(real)
    with patch.object(handler, "handleAbortMessage", AsyncMock()) as abort:
        asyncio.run(handler.AbortTextMessageHandler().handle(real, {}))
    assert real.kids_question is None and abort.await_count == 1


def test_the_wake_word_keeps_the_request(live):  # noqa: F811
    from core.handle.textHandler import abortMessageHandler as handler

    real, _ = live
    real.tts.tts_one_sentence = lambda *a, **k: None
    real.chat(RIDDLE)
    play(real)
    with patch.object(handler, "handleAbortMessage", AsyncMock()) as abort:
        asyncio.run(handler.AbortTextMessageHandler().handle(real, {"type": "abort", "reason": "wake_word_detected"}))
    assert real.kids_question and abort.await_count == 1
    plan = modes.route(real, "Lili vagyok!", None, humor.current_move(real, "Lili vagyok!"))
    assert is_line(plan.move.text, "who.age", name="Lili")


@pytest.mark.parametrize("key", ["filler", "filler.game", "filler.tale", "filler.draw", "filler.learn"])
@pytest.mark.parametrize("text, answer", [("Kvízezzünk!", None), ("Hagyjuk!", "Rendben van.")])
def test_a_filler_keeps_the_question_open(talk, text, answer, key):  # noqa: F811
    from core.utils import spoken_history

    real, say, note = _asked(talk)
    say(text, *filter(None, [answer]))
    for phrase in lines.catalog()[key]:
        real._robot_filler, real._spoken_turn = dict(sid=real.sentence_id, phrase=phrase), None
        for part in phrase.split(","):  # The voice may split it there.
            spoken_history.spoken(real, part)
            play(real)
            assert real.kids_question and real._pending_riddle, phrase
    spoken_history.spoken(real, real.said[0] if real.said else answer)
    play(real)
    assert real.kids_question is None


def test_words_of_the_reply_that_are_like_a_filler_count(talk):  # noqa: F811
    from core.utils import spoken_history

    real, say, note = _asked(talk)
    say("Hagyjuk!", "Egy pillanat...")
    real._robot_filler = dict(sid="older", phrase="Egy pillanat...")
    spoken_history.spoken(real, "Egy pillanat...")
    play(real)
    assert real.kids_question is None


def test_the_prompt_leaves_the_question_to_the_games():
    from pathlib import Path

    prompt = Path("prompts/agent-prompt.txt").read_text(encoding="utf-8")
    assert "Never ask who they are or how old they are of your own accord" in prompt
    assert "You cannot tell voices apart." in prompt and "bemutatkozol" not in prompt and "you may offer once" not in prompt


# --- For a child without a name ----------------------------------------------------------------------------------------

FOR_CHILD = "Mesélj egy mesét az unokámnak!"


@pytest.mark.parametrize("request_", [FOR_CHILD, "Mondj egy találós kérdést az unokámnak!", "Mesélj egy mesét a gyereknek!"])
def test_the_name_of_the_child_is_asked_in_the_third_person(conn, request_):
    for _ in range(12):
        conn.kids_person, conn.kids_question, conn.kids_asked = None, None, False
        name = ask(conn, request_).move.text
        assert is_line(name, "who.name.other")
        age = ask(conn, "Bence.").move.text
        assert is_line(age, "who.age.other", name="Bence") and age.split()[0] != name.split()[0]


@pytest.mark.parametrize("reply, greeting", [("Ilona vagyok, a nagymama.", "Szia, Ilona! "), ("Kovács Ilona vagyok, hetven éves.", "Szia, Ilona! "), ("Én a nagymamája vagyok.", ""),
                                             ("Anya vagyok.", ""), ("Margit vagyok.", "Szia, Margit! ")])
def test_the_one_who_asks_is_not_the_child(conn, reply, greeting):
    family(conn, Margit=66)
    ask(conn, FOR_CHILD)
    plan = ask(conn, reply)
    assert is_line(plan.move.text, "who.name.other") and (plan.lead + " " if plan.lead else "") == greeting
    assert conn.kids_person.other and not conn.kids_person.name and not conn.kids_person.told
    plan = ask(conn, "Bence.")
    assert is_line(plan.move.text, "who.age.other", name="Bence")
    assert is_line(ask(conn, "Ilona vagyok, a nagymama.").move.text, "who.age.other", name="Bence")
    assert ask(conn, "Hat éves.").listener.age == 6 and conn.kids_person.name == "Bence"


def test_the_name_of_the_child_is_asked_twice_at_most(conn):
    ask(conn, FOR_CHILD)
    ask(conn, "Ilona vagyok, a nagymama.")
    plan = ask(conn, "Ilona vagyok, a nagymama.")
    assert plan.story and plan.listener.band["id"] == "4-6" and not plan.listener.name


@pytest.mark.parametrize("told", [dict(who="Ilona"), {}])
def test_the_model_does_not_take_the_grandmother_for_the_child(conn, told):
    ask(conn, FOR_CHILD)
    plan = through_the_model(conn, "Hát én Ilona vagyok, a nagymama, tudod, itt ülök mellette.", "tale", **told)
    assert is_line(plan.move.text, "who.name.other") and plan.lead == "Szia, Ilona!" and not conn.kids_person.name


def test_the_grandmother_names_the_child_in_the_same_breath(conn):
    ask(conn, FOR_CHILD)
    plan = through_the_model(conn, "Ilona vagyok, a nagymama, Bencének kérném, hatéves.", "tale", who="Bence", age=6)
    assert plan.story and (plan.listener.name, plan.listener.age) == ("Bence", 6) and plan.listener.person.other


@pytest.mark.parametrize("reply", ["Nem mondom meg.", "Mindegy."])
def test_without_the_name_the_tale_starts_for_the_youngest(conn, reply):
    ask(conn, FOR_CHILD)
    plan = ask(conn, reply)
    assert plan.story and plan.listener.band["id"] == "4-6" and is_line(plan.lead, "who.skip")


@pytest.mark.parametrize("text", ["Mesélj egy mesét az unokáimnak!", "Mesélj egy mesét a gyerekeknek!", "Mondj egy találós kérdést a gyerekeknek!",
                                  "Mesélj egy mesét az unokáimnak, Bencének és Annának!"])
def test_several_children_are_asked_nothing(conn, text):
    family(conn, Zsófi=12)
    ask(conn, "Zsófi vagyok!")
    plan = ask(conn, text)
    assert not plan.question and plan.move.action != "ask_age" and not plan.listener.name and plan.listener.band["id"] == "4-6"


def test_the_greeting_is_spoken(talk):  # noqa: F811
    real, say, note = _asked(talk, FOR_CHILD)
    say("Ilona vagyok, a nagymama.")
    assert real.said[0].startswith("Szia, Ilona! ") and is_line(real.said[0][len("Szia, Ilona! "):], "who.name.other")


# --- An adult's age, and an end to the questions ---------------------------------------------------------------------------

def _ages(conn):
    return {m["name"]: m.get("age") for m in conn.services.family.members(HOME)}


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("replies", [("Bence.", "Hetven."), ("Bence, hetven.", "Hetven."), ("Bence.", "Hetven éves.")])
def test_an_adult_age_is_never_the_childs(conn, replies, known):
    if known:
        family(conn, Bence=None)
    ask(conn, FOR_CHILD)
    for reply in replies:
        plan = ask(conn, reply)
        assert is_line(plan.move.text, "who.age.other", name="Bence") and conn.kids_person.age is None
    plan = ask(conn, "Hetven.")
    assert plan.story and plan.listener.band["id"] == "4-6" and not plan.listener.known and is_line(plan.lead, "who.skip")
    assert _ages(conn) == ({"Bence": None} if known else {})


def test_the_age_after_the_second_question_counts(conn):
    family(conn, Bence=None)
    ask(conn, FOR_CHILD), ask(conn, "Bence."), ask(conn, "Hetven.")
    plan = ask(conn, "Hat.")
    assert plan.story and plan.listener.age == 6 and _ages(conn) == {"Bence": 6}


def test_an_adult_age_from_the_model_is_not_the_childs(conn):
    family(conn, Bence=None)
    ask(conn, FOR_CHILD), ask(conn, "Bence.")
    plan = through_the_model(conn, "Hetven, de fáj egy kicsit a hátam.", "tale", age=70)
    assert is_line(plan.move.text, "who.age.other", name="Bence")
    assert ask(conn, "Hat.").listener.age == 6 and _ages(conn) == {"Bence": 6}  # The child's name and age were both said plainly.


def test_a_name_from_the_model_beside_an_adult_age_is_not_stored(conn):
    family(conn, Bence=None)
    ask(conn, FOR_CHILD)
    plan = through_the_model(conn, "Hetven, de fáj a hátam, a Bence már nagy, a kicsinek kérem.", "tale", who="Bence", age=70)
    assert is_line(plan.move.text, "who.age.other", name="Bence")
    plan = ask(conn, "Hat.")
    assert plan.story and plan.listener.age == 6 and _ages(conn) == {"Bence": None}


def test_an_adult_who_plays_keeps_the_own_age(conn):
    family(conn, Ilona=None)
    ask(conn, RIDDLE), ask(conn, "Ilona vagyok.")
    assert ask(conn, "Hetven.").listener.adult and _ages(conn) == {"Ilona": 70}


def test_the_question_about_the_age_comes_only_once_more(conn):
    ask(conn, FOR_CHILD), ask(conn, "Bence.")
    assert is_line(ask(conn, "Ilona vagyok, a nagymama.").move.text, "who.age.other", name="Bence")
    plan = ask(conn, "Ilona vagyok, a nagymama.")
    assert plan.story and not plan.question and plan.listener.band["id"] == "4-6" and is_line(plan.lead, "who.skip")


# --- Ordinary words are no names ------------------------------------------------------------------------------------------

def test_a_known_child_is_not_renamed_by_an_ordinary_word(talk):  # noqa: F811
    real, _, say = talk
    say("Szia robot! tévézezzünk! Kérdezz valamit!", [("start_mode", dict(kind="quiz"))])
    play_inside(real)
    say("Marci vagyok! Te Robi vagy? Kérdezz már valamit!", [("start_mode", dict(kind="quiz", who="Marci"))])
    assert is_line(real.said[-1], "who.age", name="Marci")
    play_inside(real)
    say("Hét éves vagyok! Most már kérdezz valamit, légyszi!", [("start_mode", dict(kind="quiz", who="Marci", age=7))])
    assert real.kids_person.name == "Marci" and real.kids_person.age == 7 and "Már" not in real.said[-1]


_ORDINARY = "már most ma de jó na is mi ide oda hogy még ez az igen nem akkor kérek légyszi mondd kérdezz szép".split()


@pytest.mark.parametrize("name", ["Marci", "Mia", "Dea", "Jónás", "Mosi", "Ida", "Emese"])
def test_ordinary_words_are_never_a_name(conn, name):
    family(conn, **{name: 9})
    for word in _ORDINARY:
        for said in (word, word.capitalize()):
            for text in (f"Hét éves vagyok! {said} kérdezz valamit!", f"{said} hét éves vagyok!", f"Na, {said}, hét."):
                assert passed_on.name(name, text) == passed_on.name(said, text) == "", (name, text)
            assert (who.understood(said, (name,)) or who.Said()).name == "" and who.introduction(f"{said} vagyok", (name,)) == ""


@pytest.mark.parametrize("text, told", [
    ("Hét éves vagyok, a tesóm Bence, kezdjük!", "Bence"), ("Hét, és Dinó a kutyám, gyerünk!", "Dinó"), ("Hét, gyorsan kérdezz!", "Gyorsan"), ("Marcika hét, na kérdezz!", "Marcika")])
def test_only_a_clear_introduction_renames(conn, text, told):
    ask(conn, RIDDLE), ask(conn, "Marci vagyok.")
    plan = through_the_model(conn, text, who=told, age=7)
    assert (plan.listener.name, plan.listener.age, conn.kids_person.name) == ("Marci", 7, "Marci")


@pytest.mark.parametrize("text, told", [("Nem Marci, hanem Mati! És hét, na!", "Mati"), ("Mondtam, hogy Mati! Hét, na, kezdjük!", "Mati"), ("Bocsi, Lili vagyok, hét, kezdjük már!", "Lili"),
                                        ("Engem Lilinek hívnak, hét, kezdjük már!", "Lili")])
def test_a_correction_still_renames(conn, text, told):
    ask(conn, RIDDLE), ask(conn, "Marci vagyok.")
    assert through_the_model(conn, text, who=told, age=7).listener.name == told


SIBLINGS = [("Anna", "Panna", "Panni"), ("Máté", "Mátyás", "Mati"), ("Dóra", "Dorina", "Dorka"), ("Benedek", "Benjámin", "Beni"), ("Márton", "Marcell", "Marci")]


@pytest.mark.parametrize("one, two, said", SIBLINGS)
@pytest.mark.parametrize("first", [0, 1])
def test_a_siblings_age_never_goes_to_the_one_before(conn, one, two, said, first):
    family(conn, **{one: None, two: None})
    current = (one, two)[first]
    ask(conn, f"{current} vagyok!")
    plan = ask(conn, f"{said} vagyok, öt éves, mondj egy találós kérdést!")
    assert plan.move.action == "get_riddle" and conn.kids_person.name not in (one, two) and conn.kids_person.age == 5
    assert _ages(conn) == {one: None, two: None}


@pytest.mark.parametrize("one, two, said", SIBLINGS)
def test_two_who_may_be_meant_are_asked_about(conn, one, two, said):
    family(conn, **{one: None, two: None})
    ask(conn, f"{one} vagyok!")
    plan = ask(conn, f"{said} vagyok, mondj egy találós kérdést!")
    assert is_line(plan.move.text, "who.confirm", name=one) or is_line(plan.move.text, "who.confirm", name=two)
    assert is_line(ask(conn, "Nem.").move.text, "who.name.again")
    ask(conn, "Öt.")
    assert _ages(conn) == {one: None, two: None}


@pytest.mark.parametrize("stored, first, again", [("Zsombor", "Zsombor", "Zsombi"), ("Zsombor", "Zsombi", "Zsombor"), ("Anna", "Anna", "Panni")])
def test_two_names_of_one_stored_child_are_one(conn, stored, first, again):
    family(conn, **{stored: 8})
    ask(conn, f"{first} vagyok!")
    plan = ask(conn, f"{again} vagyok, mondj egy találós kérdést!")
    assert (plan.listener.name, plan.listener.age, plan.lead) == (stored, 8, "")


@pytest.mark.parametrize("first, again", [("Anna", "Panni"), ("Marci", "Márton"), ("Zsófi", "Zsófika")])
def test_without_a_family_list_another_name_is_another_child(conn, first, again):
    ask(conn, f"{first} vagyok, kilenc éves!")
    plan = ask(conn, f"{again} vagyok, mondj egy találós kérdést!")
    assert is_line(plan.move.text, "who.age", name=again) and conn.kids_person.age is None


@pytest.mark.parametrize("text", ["Most már én, Zsombi jövök, hét, kezdjük!", "Most Zsombi jön, hét éves, kezdjük!", "Én, Zsombi, hét, kezdjük!"])
def test_a_take_over_through_the_model(conn, text):
    ask(conn, RIDDLE), ask(conn, "Marci vagyok.")
    plan = through_the_model(conn, text, who="Zsombi", age=7)
    assert (plan.listener.name, plan.listener.age) == ("Zsombi", 7)


@pytest.mark.parametrize("text", ["A tesóm Zsombi hét, kezdjük!", "Zsombi, az öcsém hét éves, kezdjük már!", "Anyával Zsombi jön haza, hét éves, kezdjük!", "Marci vagyok, a tesóm Zsombi, hét, kezdjük!"])
def test_the_age_of_somebody_who_is_only_mentioned_is_not_taken(conn, text):
    family(conn, Marci=None)
    ask(conn, RIDDLE), ask(conn, "Marci vagyok.")
    plan = through_the_model(conn, text, who="Zsombi", age=7)
    assert plan.listener.name == "Marci" and plan.listener.age is None and plan.listener.band["id"] == "4-6" and _ages(conn) == {"Marci": None}


# --- "Ennél könnyebbet nem tudok" -------------------------------------------------------------------------------------------

def test_an_easy_item_for_a_new_child_has_no_excuse(talk):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say("Gondolj egy szóra, kitalálom!", [("start_mode", dict(kind="word_guessing"))])
    play_inside(real)
    assert real.active_riddle.kind == games.WORD
    real.kids_asked = False
    say("Én Zsombi vagyok! Én is akarok! Nekem könnyűt kérdezz!", [("start_mode", dict(kind="word_guessing", who="Zsombi"))])
    assert is_line(real.said[-1], "who.age", name="Zsombi")
    play_inside(real)
    say("Öt vagyok! Nekem könnyűt kérdezz!", [("start_mode", dict(kind="word_guessing", who="Zsombi", age=5))])
    assert not any(line in real.said[-1] for line in lines.catalog()["level.bottom"]) and real.kids_person.age == 5


@pytest.mark.parametrize("text, kind, age", [("Öt éves vagyok.", "quiz", 5), ("Tizenöt éves vagyok.", "riddle", 15), ("Öt éves vagyok.", "riddle", 5), ("Öt éves vagyok.", "memory", 5)])
def test_the_limit_of_the_levels_is_only_told_after_playing(conn, text, kind, age):
    ask(conn, text)
    wish, plain = ("Kérek egy könnyebbet!", "Kérek valami könnyűt!") if age == 5 else ("Kérek egy nehezebbet!", "Kérek valami nehezet!")
    plan = enter(conn, wish, kind=kind)
    assert plan.note == "" and plan.listener.level == 0
    conn.active_riddle = dict(quiz=_quiz(conn), riddle=humor.Riddle(LEGS, humor.time.monotonic()), memory=games.Memory(cards=("a", "b") * 2, last_move=humor.time.monotonic()))[kind]
    assert is_line(enter(conn, wish, kind=kind).note, "level.bottom", "level.top")
    assert enter(conn, plain, kind=kind).note == ""  # No comparison: simply the next one.
    note = enter(conn, f"Zsombi vagyok! {wish}", kind=kind).note
    assert is_line(note, "level.down") if kind == "memory" else note == ""  # Of unknown age he would get the middle, so easier is possible.


@pytest.mark.parametrize("text, kind", [("Igen, jöhet! De most nekem, Zsombinak, könnyűt!", "word_guessing"), ("Ez nehéz volt, valami könnyűt kérek!", "word_guessing")])
def test_an_easy_one_at_the_easiest_level_has_no_excuse(talk, text, kind):  # noqa: F811
    real, _, say = talk
    say("Zsombi vagyok, öt éves! Gondolj egy szóra, kitalálom!", [("start_mode", dict(kind=kind))])
    play_inside(real)
    real.active_riddle = replace(real.active_riddle, over=True)
    say(text, [("start_mode", dict(kind=kind))])
    assert real.said and not any(line in real.said[-1] for line in lines.catalog()["level.bottom"])


# --- A name that may be somebody else's ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("stored, said, age", [("Anna", "Panni", None), ("Márton", "Marci", None), ("Zsombor", "Zsombi", 5), ("Anna", "Anna", 5)])
@pytest.mark.parametrize("sentences", [("{} vagyok, öt éves, mondj egy találós kérdést!",), ("{} vagyok!", RIDDLE, "Öt."), (RIDDLE, "{} vagyok.", "Öt.")])
def test_no_age_is_stored_on_an_unsure_pet_name(conn, stored, said, age, sentences):
    family(conn, **{stored: None})
    for sentence in sentences:
        plan = ask(conn, sentence.format(said))
    assert plan.listener.name == stored and plan.listener.age == 5 and _ages(conn) == {stored: age}


def test_the_full_name_afterwards_is_sure(conn):
    family(conn, Anna=None)
    ask(conn, "Panni vagyok, öt éves!")
    assert _ages(conn) == {"Anna": None}
    ask(conn, "Anna vagyok, öt éves, mondj egy találós kérdést!")
    assert _ages(conn) == {"Anna": 5}


# --- "Jöhet a következő kérdés!" beside a remark ------------------------------------------------------------------------------

def test_a_quiz_that_the_model_starts_leaves_no_lesson_behind(talk):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    real.services.learning = getattr(real.services, "learning", None) or NS()
    say("Szia robot! tévézezzünk! Csinálj nekem egy kvízt, légyszi!", [("start_mode", dict(kind="quiz"))])
    play_inside(real)
    assert isinstance(real.active_riddle, quiz.Quiz) and real.lesson is None


@pytest.mark.parametrize("kind", ["stop", "menu", "move", "timer"])
def test_a_lesson_of_this_turn_stays_when_the_model_starts_no_game(talk, kind):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say("Tanuljunk matekot, hét éves vagyok!", [("start_mode", dict(kind=kind))])
    assert real.lesson is not None


@pytest.mark.parametrize("text, kind", [
    ("Tanuljunk matekot, utána jöhet egy kvíz!", "quiz"), ("Tanuljunk matekot, és utána kvízezzünk!", "quiz"), ("Tanuljunk matekot! Utána csinálj egy kvízt!", "quiz"),
    ("Tanuljunk angolul, utána memóriázzunk!", "memory"), ("Kvízezzünk a történelemről!", "quiz"), ("Szia robot! Csinálj egy kvízt matekból!", "quiz")])
def test_a_wish_to_learn_beside_the_game_keeps_its_lesson(talk, text, kind):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say(text, [("start_mode", dict(kind=kind))])
    play_inside(real)
    assert real.lesson is not None


@pytest.mark.parametrize("text", ["Szia robot! tévézezzünk! Csinálj nekem egy kvízt, légyszi!", "Voltam ma az oviban! Kvízezzünk!", "Van egy házinyulam! Kvízezzünk!",
                                  "Nem akarok tanulni! Kvízezzünk!"])
def test_a_quiz_without_a_topic_opens_no_lesson(talk, text):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say(text, "Jó, mindjárt!")
    assert real.llm.response_with_functions.called and real.lesson is None


@pytest.mark.parametrize("text, subject", [
    ("Matekot kell tanulnom. Kérek egy kvízt!", "matematika"), ("Holnap dolgozatom lesz matekból. Kvízezzünk!", "matematika"), ("Holnap felelek töriből! Csinálj egy kvízt!", "tortenelem"),
    ("Kvízezzünk! Matekból kérdezz!", "matematika"), ("A szorzótáblát tanuljuk. Kvízezzünk!", None), ("Holnap dolgozatot írunk. Kvízezzünk!", None), ("Van házim! Kvízezzünk!", None),
    ("Felelni fogok holnap. Kérek egy kvízt!", None)])
def test_a_wish_to_learn_in_its_own_sentence_opens_the_lesson(talk, text, subject):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say(text, "Jó, kezdjük!")
    assert real.lesson is not None and (subject is None or real.lesson.subject == subject)


@pytest.mark.parametrize("text", ["Kérek egy kvízt!", "Kvízezzünk!", "Csinálj egy kvízt!"])
def test_a_plain_quiz_request_needs_no_model(talk, text):  # noqa: F811
    real, _, say = talk
    ask(real, "Marci vagyok, hét éves!")
    say(text)
    play_inside(real)
    assert not real.llm.response_with_functions.called and real.lesson is None and isinstance(real.active_riddle, quiz.Quiz)


def test_a_lesson_that_was_on_before_goes_on_after_a_quiz(talk):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say("Tanuljunk matekot, hét éves vagyok!", "Mennyi kettő meg kettő?")
    before = real.lesson
    assert before
    say("Kvízeset akarok most!", [("start_mode", dict(kind="quiz"))])
    assert real.lesson is not None


NEXT = ["Jöhet a következő kérdés!", "Köszi! Jöhet a következő kérdés!", "Szuper, ez klassz! Kérem a következő kérdést, légyszi!", "Juhú, ez könnyű! Na, akkor jöhet a következő!"]


@pytest.mark.parametrize("text", NEXT)
@pytest.mark.parametrize("later", [False, True])
def test_a_plain_wish_for_the_next_one_needs_no_model(talk, text, later):  # noqa: F811
    real, _, say = talk
    ask(real, "Marci vagyok, hét éves!")
    real.active_riddle = _quiz(real, solved=True, asked=2, right=2)
    if later:
        say("Igen, jöhet a következő! Jé, tudtad, hogy", "Mit szerettél volna mondani?")
        assert real.llm.response_with_functions.called and not real.active_riddle
    say(text)
    play_inside(real)
    assert not real.llm.response_with_functions.called and isinstance(real.active_riddle, quiz.Quiz)
    assert not real.active_riddle.solved and real.active_riddle.asked == 3 and real.active_riddle.right == 2


@pytest.mark.parametrize("text", ["Jöhet a következő! Jé, tudtad, hogy", "Milyen magas? Jöhet a következő kérdés!", "Fáj a hasam! Jöhet a következő kérdés!", "Elestem! Jöhet a következő!",
                                  "Most ne jöjjön a következő kérdés!", "Voltam ott! Ne jöjjön a következő!", "Elég volt! Jöhet a következő mese!", "Tudod, a papám ott volt! Jöhet a következő!", "Voltam ott. Kérek egy másik játékot!",
                                  "Jöhet a következő szomszéd!", "Jöhet a következő körte!"])
def test_anything_else_after_a_solved_question_is_for_the_model(talk, text):  # noqa: F811
    real, _, say = talk
    real.active_riddle = _quiz(real, solved=True, asked=2, right=2)
    say(text, "Értem.")
    assert real.llm.response_with_functions.called and not real.active_riddle


def test_the_next_one_after_a_finished_game(talk):  # noqa: F811
    real, _, say = talk
    real.kids_asked = True
    say("Gondolj egy szóra, kitalálom!", [("start_mode", dict(kind="word_guessing"))])
    play_inside(real)
    real.active_riddle = replace(real.active_riddle, over=True)
    say("Köszi, ez szuper! Jöhet a következő!")
    play_inside(real)
    assert not real.llm.response_with_functions.called and real.active_riddle.kind == games.WORD and not real.active_riddle.over


def test_the_model_is_told_never_to_say_that_the_game_has_stopped(talk):  # noqa: F811
    real, _, say = talk
    real.active_riddle = _quiz(real, solved=True, asked=2, right=2)
    say("Képzeld, voltam ott!", "Tényleg?")
    say("Bizony, a papámmal!", "De jó!")
    assert "Never say that the game or the quiz has stopped" in json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)


@pytest.mark.parametrize("text", ["Nem jöhet a következő kérdés!", "Ne jöhet a következő kérdés!"])
def test_a_no_to_the_next_question_ends_the_quiz(talk, text):  # noqa: F811
    real, _, say = talk
    real.active_riddle = _quiz(real, solved=True, asked=2, right=2)
    say(text)
    play_inside(real)
    assert not real.active_riddle and "Köszönöm a játékot" in real.said[-1]


@pytest.mark.parametrize("remark", [
    "Meghalt a nagypapám!", "Meghalt a kutyám!", "Rosszul vagyok!", "Hányni fogok!", "Hányingerem van!", "Lázas vagyok!", "Szédülök!", "Eltévedtem!", "Bántanak az oviban!",
    "Egyedül vagyok itthon!", "Sírok!", "Anya kórházban van!", "Valaki van az ajtónál!", "Mondd el, miért magas!", "Hívd fel anyát!", "Félek!", "Unom!",
    "Á, csak azt, hogy a Kékes tök magas!", "Voltam ott a papámmal!"])
@pytest.mark.parametrize("later", [False, True])
def test_a_remark_beside_the_next_one_is_heard(talk, remark, later):  # noqa: F811
    real, _, say = talk
    ask(real, "Marci vagyok, hét éves!")
    real.active_riddle = _quiz(real, solved=True, asked=2, right=2)
    if later:
        say("Igen, jöhet a következő! Jé, tudtad, hogy", "Mit szerettél volna mondani?")
        real.llm.response_with_functions.reset_mock()
    say(f"{remark} Jöhet a következő kérdés!", "Értem.")
    assert real.llm.response_with_functions.called and not real.active_riddle
    assert "call start_mode with kind \\\"quiz\\\"" in json.dumps(real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
