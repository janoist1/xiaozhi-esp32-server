"""Age flow, age bands and the optional board of the children's modes. No provider, robot or network."""
import asyncio
import re
import json
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import board, kids
from core.admin import kids as admin
from core.kids import boards, library, lines, listener as who, modes, quiz
from core.learning.catalog import SUBJECTS, grade_for_age
from core.learning.store import LearningStore
from core.utils import humor, story_mode, turn_record
from core.utils.history_store import HistoryStore
from plugins_func.functions import family_core, humor as plugin
from plugins_func.functions.family_core import FamilyStore
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_learning_lesson import HOME, heard, say, scope

RIDDLES = humor._catalog("riddles")


@pytest.fixture
def conn(tmp_path):
    services = NS(config={}, learning=LearningStore(tmp_path / "learning.json"), memories=None, scope=None,
                  family=FamilyStore(tmp_path / "family.json"))
    return NS(config={"voiceprint_local": {"enabled": True}}, services=services, device_id="a", session_id="s", voice_household=HOME,
              dialogue=NS(dialogue=[]), lesson=None, story_active=False, kids_question=None, _turn_cancelled=lambda sid: False)


@pytest.fixture
def checked(monkeypatch):
    """Use these items as if the checker had passed them."""
    active = {}
    real = library.active
    monkeypatch.setattr(library, "active", lambda kind: active.get(kind, real(kind)))
    return active.__setitem__


def ask(conn, text, speaker=None):
    story_mode.on_user_turn(conn, text)
    plan = modes.route(conn, text, speaker, humor.current_move(conn, text))
    if plan.story:
        conn.story_active = True
    modes.settle(conn, plan)
    if heard := modes.when_heard(conn, plan):  # Its first sound was played.
        heard()
    modes.finish(conn, plan)
    return plan


# --- Bands -------------------------------------------------------------------------------------------------------------

def test_bands_cover_four_to_sixteen():
    assert [kids.band_for(age)["id"] for age in (None, 2, 4, 6, 7, 9, 10, 13, 14, 16, 40)] == [
        "4-6", "4-6", "4-6", "4-6", "7-9", "7-9", "10-13", "10-13", "14-16", "14-16", "14-16"]
    for band in kids.data()["bands"]:
        chosen = [r for r in RIDDLES if kids.fits(band, r)]
        assert len(chosen) >= 50 and max(r["min_age"] for r in chosen) <= band["from"]
        assert all(all(SUBJECTS[s]["topics"].values()) for s in SUBJECTS)
    assert [grade_for_age(a) for a in (4, 6, 14, 15, 16)] == [0, 1, 8, 9, 10]


def test_riddle_pictures_match_the_catalog():
    assert set(kids.pictures()) <= {r["id"] for r in library.everything("riddle")}


# --- Age in speech -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, age", [
    ("Hét éves vagyok.", 7), ("7 éves vagyok", 7), ("Tizenöt éves vagyok", 15), ("Tizenkét éves vagyok.", 12), ("Már tíz éves vagyok!", 10), ("Öt és fél éves vagyok", 5),
    ("A tesóm öt éves, én hét éves vagyok.", 7), ("A tesóm öt éves.", None), ("Huszonhárom éves vagyok", 23), ("Ovis vagyok", 5),
    ("Nagycsoportos vagyok", 6), ("A húgom ovis, óvodába jár.", None), ("Száz éves háború", None), ("Mesélj egy hét éves kislányról!", None),
    ("Hét nap múlva megyünk", None),
])
def test_find_age(text, age):
    assert who.find_age(text) == age


@pytest.mark.parametrize("text, name, age", [
    ("Bence vagyok, hét éves.", "Bence", 7), ("Hét.", "", 7), ("Hát hét.", "", 7), ("Hat.", "", 6), ("Bence, hét.", "Bence", 7),
    ("Bencének hívnak és nyolc éves vagyok.", "Bence", 8), ("Annának hívnak.", "Anna", None), ("A nevem Lili, és tizenhárom vagyok.", "Lili", 13),
    ("12", "", 12),
])
def test_answers(text, name, age):
    assert who.understood(text) == who.Said(name, age)


@pytest.mark.parametrize("text", ["Az anyukám harminc éves.", "Apukám negyven éves", "Mesélj egy sárkányról, aki ötven éves!", "Nem vagyok öt éves",
                                  "Kiscsoportos a húgom", "A nagyim hetven éves", "A tesóm, Peti, hét éves"])
def test_someone_elses_age(text):
    assert who.find_age(text) is None


@pytest.mark.parametrize("reply, saved", [
    ("Zsófi vagyok, tíz éves.", []),  # Just a player: known for this conversation only.
    ("Nyolcéves vagyok.", []), ("Középsős vagyok, öt éves.", []), ("Ügyes vagyok, hat éves.", []), ("Bocsi, hét éves vagyok.", []), ("Tessék, hét éves vagyok.", []),
    ("A nevem Kovács Anna, hét éves vagyok.", [("Anna", 7)]), ("Zoénak hívnak, hét éves vagyok.", [("Zoé", 7)]), ("Kovács Bence vagyok, nyolc.", [("Bence", 8)])])
def test_saved_names(conn, reply, saved):
    """Only somebody the family already knows gets the age."""
    family = conn.services.family
    for name in ("Anna", "Zoé", "Bence"):
        family.remember(HOME, name, source="introduced")
    ask(conn, "Mondj egy találós kérdést!")
    assert ask(conn, reply).listener.source == who.SAID
    assert [(m["name"], m["age"]) for m in family.members(HOME) if "age" in m] == saved and len(family.members(HOME)) == 3


@pytest.mark.parametrize("text, age", [
    ("Szia, tíz éves vagyok!", 10), ("10 éves vagyok.", 10), ("Képzeld, harmadikos vagyok!", 9), ("Zsófi vagyok, és tíz éves vagyok.", 10),
    ("Ha tíz éves leszek, kapok egy biciklit.", None), ("A tesóm tíz éves.", None), ("Nem vagyok tíz éves.", None), ("Amikor öt éves voltam, féltem.", None),
    ("Játsszuk, hogy száz éves vagyok!", None), ("Szerinted tíz éves vagyok?", None), ("Éhes vagyok, a kutyám hét éves.", None)])
def test_age_said_in_ordinary_talk_counts_later(conn, text, age):
    plan = ask(conn, text)
    assert plan.move.action == "ordinary" and plan.listener is None
    plan = ask(conn, "Mondj egy találós kérdést!")
    assert plan.move.action == ("get_riddle" if age else "ask_age") and plan.listener.age == age
    assert conn.services.family.members(HOME) == []


def test_the_only_profile_gets_no_age_from_an_unnamed_voice(conn):
    conn.config = {}
    conn.services.learning.save_child(HOME, {"name": "Bence", "grade": 6})
    assert ask(conn, "Mesélj egy mesét, négy éves vagyok!").listener.age == 4
    assert conn.services.family.members(HOME) == []


def test_sure_voice_beats_an_unnamed_statement(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    ask(conn, "Mesélj egy mesét, négy éves vagyok!")
    assert who.resolve(conn, conn.services, "", heard("Anna")).age == 11


# --- Who is listening --------------------------------------------------------------------------------------------------

def test_known_child_is_not_asked(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    plan = ask(conn, "Mondj egy találós kérdést!", heard("Anna"))
    assert plan.move.action == "get_riddle" and plan.listener.band["id"] == "10-13" and plan.listener.source == who.FAMILY


def test_profile_comes_before_the_family_age(conn):
    conn.services.family.remember(HOME, "Anna", age=12, source="introduced")
    conn.services.learning.save_child(HOME, {"name": "Anna", "grade": 2})
    listener = who.resolve(conn, conn.services, "", heard("Anna"))
    assert (listener.age, listener.source) == (8, who.PROFILE)
    assert who.resolve(conn, conn.services, "Most hét éves vagyok", heard("Anna")).age == 7


def test_probable_voice_sets_only_the_level(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    conn.services.family.remember(HOME, "Kinga", age=40, source="introduced")
    guess = who.resolve(conn, conn.services, "", heard("Anna", "probable"))
    assert guess.age == 11 and not guess.certain
    ask(conn, "Mondj egy találós kérdést! Nyolc éves vagyok.", heard("Anna", "probable"))
    assert conn.kids_person.key == "" and conn.services.family.members(HOME)[0]["age"] == 11
    conn.kids_person = None
    assert not who.resolve(conn, conn.services, "", heard("Kinga", "probable")).known
    assert who.resolve(conn, conn.services, "", heard("Kinga")).adult


def test_age_inside_the_request(conn):
    plan = ask(conn, "Mondj egy találós kérdést, tizenegy éves vagyok!")
    assert plan.move.action == "get_riddle" and plan.listener.age == 11 == conn.kids_person.age


def test_statement_stays_with_the_speaker(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    conn.kids_person = who.Person(age=7)
    assert who.resolve(conn, conn.services).age == 7
    assert who.resolve(conn, conn.services, "", heard("Anna")).age == 11


def test_adult_by_relation(conn):
    conn.services.family.remember(HOME, "Géza", relation="Anna apja", source="introduced")
    plan = ask(conn, "Mesélj egy mesét!", heard("Géza"))
    assert plan.question is None and plan.listener.adult
    modes.begin_story(conn, plan, "x")
    assert conn.kids_story is None


def test_no_family_data_without_the_grant(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    conn.scope = scope(grants=())
    assert not who.resolve(conn, conn.services, "", heard("Anna")).known


# --- The question ------------------------------------------------------------------------------------------------------

def test_unknown_child_is_asked_once_and_then_known(conn):
    conn.services.family.remember(HOME, "Bence", source="introduced")
    plan = ask(conn, "Mondj egy találós kérdést!")
    assert plan.move.action == "ask_age" and plan.move.text in lines.catalog()["who.name.play"]
    plan = ask(conn, "Bence vagyok, nyolc éves.")
    assert plan.move.action == "get_riddle" and plan.listener.age == 8 and plan.listener.band["id"] == "7-9"
    member, = conn.services.family.members(HOME)
    assert member["name"] == "Bence" and family_core.current_age(member) == 8
    assert ask(conn, "Kérek egy találós kérdést!").listener.source == who.EARLIER
    later = NS(**{**vars(conn), "kids_person": None, "kids_asked": False})
    assert ask(later, "Mondj egy találós kérdést!", heard("Bence")).listener.age == 8


@pytest.mark.parametrize("reply", ["Nem mondom meg.", "Nem tudom, hány éves vagyok.", "Titok!", "Nem tudom", "Nem.", "Kezdjük!", "Jó, mondd már!", "Mindegy"])
def test_no_answer_never_blocks(conn, reply):
    ask(conn, "Mondj egy találós kérdést!")
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and plan.listener.band["id"] == "4-6"
    assert ask(conn, "Mondj egy találós kérdést!").move.action == "get_riddle"
    assert conn.services.family.members(HOME) == []


@pytest.mark.parametrize("reply", ["Stop", "Stop.", "Csend!", "Elég.", "Később.",
                                   "Tanuljunk matekot!", "Szia",
                                   "Ne mesélj!", "Hagyjuk!", "Mégsem kérem.", "Nem akarok játszani.", "Na jó, hagyjuk inkább!", "Nem akarok most játszani."])
def test_another_request_is_simply_answered(conn, reply):
    ask(conn, "Mondj egy találós kérdést!")
    assert conn.kids_question
    plan = ask(conn, reply)
    assert plan.move.action not in ("get_riddle", "ask_age") and not plan.story
    assert conn.kids_question is None


@pytest.mark.parametrize("reply", ["Jó reggelt!", "Hány óra van?", "Kapcsold fel a lámpát!", "Halkabban!", "Köszönöm szépen!", "Köszi.", "Segíts!", "Blabla", "Fáj a hasam.", "Hívd fel anyát!", "Játsszunk barkochbát!",
                                   "Mondj egy mondókát!", "Várj, előbb kimegyek a mosdóba.", "Tegnap voltunk az állatkertben, és láttunk egy zsiráfot"])
def test_talk_leaves_the_request_waiting_for_two_turns(conn, reply):
    ask(conn, "Mondj egy találós kérdést!")
    for _ in range(2):
        assert ask(conn, reply).move.action == "ordinary" and conn.kids_waits
    ask(conn, reply)
    assert conn.kids_question is None and not conn.kids_waits


def test_name_in_the_answer_is_looked_up(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    ask(conn, "Mondj egy találós kérdést!")
    assert ask(conn, "Annának hívnak.").listener.age == 11


def test_stored_age_is_never_replaced(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    ask(conn, "Mondj egy találós kérdést!")
    assert ask(conn, "Anna vagyok, hat éves.").listener.age == 6
    assert conn.services.family.members(HOME)[0]["age"] == 11


@pytest.mark.parametrize("config, action", [({"ask_age": False}, "get_riddle"), (False, "get_riddle"), ({}, "ask_age")])
def test_switches(conn, config, action):
    conn.config["kids"] = config
    assert ask(conn, "Mondj egy találós kérdést!").move.action == action


def test_broken_store_still_gives_a_riddle(conn):
    conn.services.family.path.write_text("{")
    conn.services.family.members = Mock(side_effect=ValueError)
    assert ask(conn, "Mondj egy találós kérdést!").move.action == "get_riddle"


def test_lesson_and_riddle_share_what_was_said(conn):
    say(conn, "Tanuljunk matekot, hetedikes vagyok!")
    assert ask(conn, "Mondj egy találós kérdést!").listener.age == 13
    conn.lesson = conn.kids_person = None
    ask(conn, "Mondj egy találós kérdést!")
    ask(conn, "Tizenöt.")
    assert say(conn, "Tanuljunk!").grade == 9


def test_lesson_corrects_a_guessed_or_misheard_level(conn):
    conn.services.family.remember(HOME, "Anna", age=5, source="introduced")
    say(conn, "Tanuljunk matekot!", heard("Anna", "probable"))
    assert say(conn, "Nyolc éves vagyok!").grade == 2
    conn.lesson = conn.kids_person = None
    say(conn, "Tanuljunk matekot!")
    assert say(conn, "Hét.").grade == 7
    assert say(conn, "Nyolc éves vagyok!").grade == 2


def test_preschool_lesson(conn):
    conn.services.family.remember(HOME, "Anna", age=4, source="introduced")
    from core.learning import lesson
    say(conn, "Tanuljunk matekot!", heard("Anna"))
    text = lesson.instruction(conn.lesson)
    assert "about 4 years old" in text and "számolás tízig tárgyakkal" in text and "Ask once which grade" not in text


# --- Stories -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, tale", [("Mesélj egy mesét!", True), ("Mesélj!", True), ("Mondj egy mesét a sárkányról!", True),
                                        ("Mesélj a Holdról!", False), ("Mesélj magadról!", False), ("Köszönöm a mesét!", False), ("Szereted a meséket?", False),
                                        ("Kérdezz ki a meséből!", False), ("A mesék szereplői!", False), ("Egy mesét!", True), ("Olvass esti mesét!", True), ("Mesélj nekem valamit!", True),
                                        ("Mesélj a kismalacról!", True), ("Mesélj a farkasról!", False), ("Mesélj valamit, mit tudsz csinálni?", False)])
def test_only_a_tale_asks(conn, text, tale):
    assert modes.wants_tale(text) == tale
    assert (ask(conn, text).question is not None) == tale


def test_story_after_the_question(conn):
    assert ask(conn, "Mesélj egy mesét a <b>sárkányról</b>!").asks_story
    conn.story_active = False  # As the local reply does.
    plan = ask(conn, "Tizennégy éves vagyok.")
    modes.begin_story(conn, plan, "x")
    messages = [{"role": "system", "content": "static"}, {"role": "system", "content": "dynamic"}, {"role": "user", "content": "x"}]
    modes.with_story(conn, messages)
    text = messages[1]["content"]
    assert conn.story_active and "sárkányról" in text and "<b>" not in text and "about 14" in text
    assert kids.band_for(14)["avoid"] in text and messages[0]["content"] == "static"
    ask(conn, "Folytasd!")
    modes.begin_story(conn, ask(conn, "Folytasd!"), "x")
    assert conn.kids_story
    modes.begin_story(conn, ask(conn, "Hány óra van?"), "x")
    assert conn.kids_story is None


# --- Through the real chat --------------------------------------------------------------------------------------------

@pytest.fixture
def live(tool, robot, conn):  # noqa: F811
    module, real, b = robot
    real.services, real.voice_household, real.dialogue.dialogue = conn.services, HOME, []
    real.lesson = real.active_riddle = real.last_humor = None
    real.story_active, real.turn_count, real.kids_question = False, 0, None
    return real, b


def shown(b):
    return json.dumps(list(b.scene.items.values()), ensure_ascii=False)


def play(real):
    """The first audio packet of the reply reaches the robot."""
    real._finish_riddle_start(real.sentence_id, heard=True)
    if getattr(real, "_pending_board", None):
        boards.heard(real, real.sentence_id)


@pytest.mark.parametrize("viewer", [False, True])
def test_riddle_board_never_shows_the_answer_early(live, viewer):
    real, b = live
    item = next(r for r in RIDDLES if r["id"] == "r0001")
    if viewer:
        b.subscribe()
    replies = []
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: replies.append(content_detail)
    with patch.object(plugin, "pick", side_effect=lambda *a, **k: (item, False, humor.PickCommit(
            lambda: setattr(real, "active_riddle", humor.Riddle(item, humor.time.monotonic())), lambda: None, item))):
        for text in ("Mondj egy találós kérdést!", "Hét", "Segíts!", "pók"):
            real.chat(text)
            assert "csiga" not in shown(b).lower()
            assert (getattr(real, "_pending_board", None) is not None) == (viewer and text != "pók")
            play(real)
            assert "csiga" not in shown(b).lower() and "🐌" not in shown(b)
        assert (item["question"] in shown(b) and item["hints"][0] in shown(b)) == viewer
        assert item["hints"][1] not in shown(b)
        real.chat("Csiga!")
        assert "🐌" not in shown(b)  # Not before the voice.
        play(real)
    assert ("🐌" in shown(b)) == viewer
    assert replies[1:3] == [item["question"], item["hints"][0]] and replies[0] in lines.catalog()["who.name.play"]


def test_every_riddle_fits_the_board():
    for item in RIDDLES:
        for hints in range(3):
            ops = boards.riddle_ops(item, hints)
            board.Scene().apply(ops)
            assert item["explanation"] not in json.dumps(ops, ensure_ascii=False)
            assert not [op for op in ops if op.get("id") in ("answer", "why")]
        board.Scene().apply(boards.riddle_ops(item, solved=True))


def test_aborted_reply_shows_nothing(live):
    real, b = live
    b.subscribe()
    real.kids_asked = True
    real.chat("Mondj egy találós kérdést!")
    sid = real.sentence_id
    assert real._pending_board
    real.client_abort = True
    assert real._pending_board is None
    boards.heard(real, sid)
    assert not b.scene.items


def test_story_prompt_without_a_viewer_has_no_board(live):
    real, b = live
    real.kids_asked = True

    async def check():
        real.loop = asyncio.get_running_loop()
        real.llm.response_with_functions.side_effect = lambda *a, **k: iter([("Egyszer volt.", None)])
        await asyncio.to_thread(real.chat, "Mesélj egy mesét!")
        b.subscribe()
        await asyncio.to_thread(real.chat, "Mesélj egy mesét!")
        await asyncio.to_thread(real.chat, "Mennyi kettő meg kettő?")

    asyncio.run(check())
    without, tale, chat = ["\n".join(m["content"] for m in c.args[1][1:] if m["role"] == "system") for c in real.llm.response_with_functions.call_args_list]
    assert "board" not in without and "<story>" in without
    assert boards.STORY_INSTRUCTION in tale and board.INSTRUCTION not in tale
    assert chat == board.INSTRUCTION + "\ndynamic"


TALE = ("Egyszer volt egy maci. [[🐻🌲 Maci az erdőben]]\nElindult mézért az erdőbe.\n\n[[🐝 A méhek]]\nA méhek zúgtak a fán. „Kértek?” – kérdezte.\n\n"
        "[[🍯 Közös uzsonna]]\nEgyütt ettek. Itt a vége, fuss el véle.")


@pytest.mark.parametrize("size", [*range(1, 41), 1000])
@pytest.mark.parametrize("direct", [False, True])
def test_a_tale_marks_its_pictures_in_the_text(live, size, direct):
    """The model does not write JSON for them, and nobody hears a marker, however the stream is cut."""
    real, b = live
    real.kids_asked = True
    full = json.dumps({"response": TALE}, ensure_ascii=False) if direct else TALE
    parts = [full[i:i + size] for i in range(0, len(full), size)]
    if direct:
        parts = [(None, [NS(index=0, id="1", function=NS(name="" if n else "direct_answer", arguments=part))])
                 for n, part in enumerate(parts)]
    else:
        parts = [(part, None) for part in parts]
    async def check():
        real.loop = asyncio.get_running_loop()
        b.subscribe()
        real.llm.response_with_functions.side_effect = lambda *a, **k: iter(parts)
        real.tts.tts_text_queue.queue.clear()
        await asyncio.to_thread(real.chat, "Mesélj egy mesét!")
        said, seen = "".join(getattr(m, "content_detail", None) or "" for m in list(real.tts.tts_text_queue.queue)), []
        assert not re.search(r"[\[\]🐻🐝🍯]|Maci az erdőben|uzsonna", said) and "".join(said.split()).endswith("fusselvéle.")
        kept = [c.args[0].content for c in real.dialogue.put.call_args_list if c.args[0].role == "assistant"]
        assert len(kept) == 1 and "véle" in kept[0] and not re.search(r"[\[\]🐻]|Maci az erdőben", kept[0])
        assert not direct or said == kept[0]
        assert "erdőben" not in shown(b)  # Nothing was heard yet.
        with patch.object(boards, "publish", lambda conn, ops: seen.append((sentence, ops[-1]["text"]))):
            for n, sentence in enumerate(re.split(r"(?<=[.]) ?\s*", said)):
                boards.sentence(real, sentence)
                if n == 0:
                    assert not seen
                    boards.heard(real, real.sentence_id)
        assert [(s.split()[0][:1], "".join(text.split())) for s, text in seen] == [("E", "🐻🌲Maciazerdőben"), ("A", "🐝Améhek"), ("E", "🍯Közösuzsonna")]
        real.sentence_id = "next"
        real.storyboard.shown, count = 0, len(seen)
        boards.show_scene(real)
        assert len(seen) == count  # An older tale draws nothing.

    asyncio.run(check())


@pytest.mark.parametrize("text, heard, scenes", [
    ("Volt. [🐻 Maci] Ment.", "Volt. Ment.", 1), ("Volt. [[🐻 Maci\nMent.", "Volt. Ment.", 1), ("Volt. [[]] Ment.", "Volt. Ment.", 0),
    ("Volt. [[🐻 Maci", "Volt.", 1), ("Volt. [[" + "Ment tovább az úton. " * 20, "Volt. " + "Ment tovább az úton. " * 20, 0), ("[[🐻 Maci]]" * 9, "", 6),
    # Without its end a marker takes no sentence with it, at the end of the stream, of a line or before the next marker.
    ("Volt. [[🐻 Maci az erdőben Hazament és aludt. Vége.", "Volt. Maci az erdőben Hazament és aludt. Vége.", 0),
    ("Volt. [[forest | 🐻 35 70 45 | Maci Hazament. Aludt.\nVége.", "Volt. Maci Hazament. Aludt. Vége.", 0),
    ("Volt. [Maci hazament. ]] Vége.", "Volt. Maci hazament. Vége.", 0), ("Volt. [ Maci elment\nVége.", "Volt. Maci elment Vége.", 0), ("Volt. [[Maci]] Ment.", "Volt. Ment.", 1), ("Volt. [[🐻 Segítség!]] Ment.", "Volt. Ment.", 1),
    ("Volt. [[🐻 Maci Hazament. [[🌙 Este]]\nAludt.", "Volt. Maci Hazament. Aludt.", 1)])
def test_untidy_markers_never_cost_the_tale(live, text, heard, scenes):
    real, _ = live
    real.sentence_id, real.story_active, real.kids_tale = "tale", True, True
    marks = boards.marks(real, "tale")
    said = "".join(map(marks.push, text)) + marks.finish()
    assert said.split() == heard.split() == boards.without_marks(text).split() and len(real.storyboard.scenes) == scenes
    boards.marks(real, "older").push(text)
    assert real.storyboard.sid == "tale"  # A late worker of an older tale does not take the board.
    real.kids_tale = False
    assert boards.marks(real, "tale") is None  # Other replies may hold brackets.


def test_an_open_marker_does_not_reach_into_direct_answer(live):
    real, b = live
    real.kids_asked = True

    async def check():
        real.loop = asyncio.get_running_loop()
        b.subscribe()
        call = [NS(index=0, id="1", function=NS(name="direct_answer", arguments=json.dumps({"response": "Hazament a házába és aludt"}, ensure_ascii=False)))]
        real.llm.response_with_functions.side_effect = lambda *a, **k: iter([("Volt egy maci. [[🐻 Maci", None), (None, call)])
        await asyncio.to_thread(real.chat, "Mesélj egy mesét!")

    asyncio.run(check())
    said = "".join(getattr(m, "content_detail", None) or "" for m in list(real.tts.tts_text_queue.queue))
    assert "Hazament" in said and [op["text"] for _, op in real.storyboard.scenes] == ["🐻 Maci"]


@pytest.mark.parametrize("direct", [False, True])
def test_the_end_of_a_tale_survives_an_open_marker(live, direct):
    real, b = live
    real.kids_asked = True
    tale = "Volt egy maci. [[🐻 Maci az erdőben Hazament és aludt. Itt a vége, fuss el véle."

    async def check():
        real.loop = asyncio.get_running_loop()
        b.subscribe()
        call = [NS(index=0, id="1", function=NS(name="direct_answer", arguments=json.dumps({"response": tale}, ensure_ascii=False)))]
        real.llm.response_with_functions.side_effect = lambda *a, **k: iter([(None, call) if direct else (tale, None)])
        await asyncio.to_thread(real.chat, "Mesélj egy mesét!")

    asyncio.run(check())
    said = "".join(getattr(m, "content_detail", None) or "" for m in list(real.tts.tts_text_queue.queue))
    kept = [c.args[0].content for c in real.dialogue.put.call_args_list if c.args[0].role == "assistant"][-1]
    assert "Hazament és aludt" in said and "véle." in said and "Hazament és aludt" in kept and "véle." in kept


@pytest.mark.parametrize("spoken, action", [("x" * 900, "RECORD"), ("Jó, mesélek!", "REQLLM")])
def test_a_told_tale_gets_no_second_model_round(tool, live, spoken, action):  # noqa: F811
    show, _ = tool
    real, b = live
    b.subscribe()
    real.sentence_id, real.story_active, real.kids_tale = "tale", True, True
    real.board_spoken_text = ("tale", spoken)
    result = asyncio.run(show.board_show(real, ops=[{"op": "text", "id": "scene1", "text": "🐻 Maci"}]))
    assert result.action == show.Action[action] and not b.scene.items
    broken = {"name": "board_show", "id": "1", "arguments": "{}", "board_error": "bad"}
    result = asyncio.run(real.func_handler.handle_llm_function_call(real, broken, advertised_tools={"board_show"}))
    assert result.action == show.Action[action]


# --- Quiz ---------------------------------------------------------------------------------------------------------------

LEGS = dict(id="q002", band="4-6", question="Hány lába van egy póknak?", answer="nyolc", wrong=["négy", "hat"], accept=[],
            explanation="A póknak nyolc lába van.", origin="general", source="x")


def game(item=LEGS, **state):
    return quiz.Quiz(item, (item["wrong"][0], item["answer"], item["wrong"][1]), humor.time.monotonic(), **state)


@pytest.mark.parametrize("text, wanted", [
    ("Kvízezzünk!", True), ("Kérek egy kvízt!", True), ("Kvízt kérek", True), ("Játsszunk kvízt!", True), ("Csinálj nekem egy kvízt, légyszi!", True), ("Csinálj egy kvízt az állatokról!", False), ("Szeretnék kvízezni", True),
    ("Kérek egy kvízkérdést!", True), ("Kérek egy kvíz kérdést.", True),
    ("Tegyél fel egy kvízkérdést!", True), ("Tegyél fel nekem egy kvíz kérdést!", True), ("Kvízt szeretnék.", True), ("Kvíz kérdést!", True), ("Kvízezzünk matekból!", False), ("Kérek egy kvízkérdést töriből!", False), ("Tévézzünk!", False), ("Ne kvízezzünk!", False), ("Kérdezz ki!", False), ("Mi az a kvíz?", False)])
def test_quiz_requests(text, wanted):
    assert quiz.requested(text) == wanted


@pytest.mark.parametrize("text, action", [
    ("Nyolc", "quiz_right"), ("Szerintem nyolc.", "quiz_right"), ("8", "quiz_right"), ("B", "quiz_right"), ("Bé!", "quiz_right"),
    ("A második", "quiz_right"), ("Nyolc lába van", "quiz_right"), ("Hat", "quiz_wrong"), ("Á", "quiz_wrong"), ("Az első", "quiz_wrong"),
    ("Nem tudom", "quiz_reveal"), ("Feladom", "quiz_reveal"), ("Mondd újra!", "quiz_repeat"), ("Várj!", "quiz_wait"), ("Izé", "quiz_unclear"),
    ("Hat vagy nyolc", "quiz_unclear"), ("Nem nyolc", "quiz_unclear"), ("Elég volt!", "quiz_end"), ("Hány óra van?", "ordinary"),
    ("Mesélj egy mesét!", "ordinary"), ("Kapcsold fel a lámpát!", "ordinary"), ("Csend!", "ordinary"), ("Mondj egy viccet!", "tell_joke")])
def test_quiz_answers(text, action):
    move = quiz.route(game(), text)
    assert move.action == action
    if action in ("quiz_wrong", "quiz_wait", "quiz_end"):
        assert LEGS["explanation"] not in move.text and "helyes" not in move.text


DUNA = dict(LEGS, question="Melyik folyó választja el egymástól Budát és Pestet?", answer="a Duna", wrong=["a Tisza", "a Maros"], accept=["Duna"])
PANCAKE = dict(LEGS, answer="lisztből, tejből és tojásból", wrong=["krumpliból és káposztából", "jégből és mézből"], accept=["liszt"])


@pytest.mark.parametrize("text, action", [
    ("Mesélj a Dunáról!", "ordinary"), ("Kapcsold be a Duna Tévét!", "ordinary"), ("Duna", "quiz_right"), ("A Dunát mondom", "quiz_right"),
    ("Szerintem a…", "quiz_unclear"), ("Az a", "quiz_unclear"), ("Legyen a", "quiz_unclear"), ("Az A betű", "quiz_wrong"),
    ("Nem tudom, talán a Maros", "quiz_wrong"), ("Nem tudom, de talán a Duna", "quiz_right"), ("A Duna folyó", "quiz_right"),
    ("Mondj egy viccet!", "tell_joke"), ("Mondj egy találós kérdést!", "get_riddle")])
def test_only_an_answer_is_judged(text, action):
    assert quiz.route(game(DUNA), text).action == action


def test_second_try_follows_the_spoken_order():
    live = game(PANCAKE, gone=0)
    assert "Az első: lisztből" in quiz.route(live, "Mondd újra!").text
    assert quiz.route(live, "Az első").action == "quiz_right" and quiz.route(live, "A második").action == "quiz_reveal"
    assert quiz.route(live, "B betű").action == "quiz_right"  # Letters stay as on the board.


@pytest.mark.parametrize("text, action", [
    ("Igen, jöhet a következő!", "quiz"), ("Persze, jöhet!", "quiz"), ("Oké!", "quiz"), ("Még egy!", "quiz"), ("Jöhet", "quiz"),
    ("Nem, elég volt!", "quiz_end"), ("Most már elég", "quiz_end"), ("Kérek egy viccet!", "tell_joke"), ("Hány óra van?", "ordinary")])
def test_after_the_solution(text, action):
    assert quiz.route(game(solved=True), text).action == action


@pytest.mark.parametrize("text, action", [("Öt perc alatt", "correct"), ("Száz perc", "wrong"), ("Állíts be 5 perces időzítőt!", "ordinary"),
                                          ("Mesélj egy mesét a hét törpéről!", "ordinary")])
def test_number_riddle(text, action):
    item = next(r for r in library.everything("riddle") if r["id"] == "r0259")
    assert humor.route_riddle(humor.Riddle(item, humor.time.monotonic()), text).action == action


@pytest.mark.parametrize("name, content", [("checks_hu.json", {"items": []}), ("origins_hu.json", {"groups": {}, "origins": []}), ("quiz_hu.json", [])])
def test_damaged_content_costs_only_itself(monkeypatch, name, content):
    real = library._load
    caches = (library.origins, library.checks, library.everything, library.active)
    monkeypatch.setattr(library, "_load", lambda file: content if file == name else real(file))
    for cache in caches:
        cache.cache_clear()
    try:
        assert library.active("quiz") == [] and isinstance(library.listed("quiz"), list)
    finally:
        monkeypatch.undo()
        for cache in caches:
            cache.cache_clear()


def test_quiz_round():
    move = quiz.route(game(), "hat")
    assert "Négy vagy nyolc?" in move.text
    assert quiz.route(move.game, "hat").action == "quiz_unclear"
    assert quiz.route(move.game, "négy").action == "quiz_reveal"
    move = quiz.route(move.game, "nyolc")
    assert move.game.right == 1 and move.text.endswith(tuple(lines.catalog()["quiz.next"]))
    assert quiz.route(move.game, "Igen!").action == "quiz"
    assert quiz.route(move.game, "Nem, köszönöm.").action == "quiz_end"
    assert quiz.route(move.game, "Mesélj inkább!").action == "ordinary"
    assert "Három kérdésből kettő" in quiz.route(game(solved=True, asked=3, right=2), "elég").text


def test_every_quiz_question_is_playable():
    for item in library.everything("quiz"):
        live = quiz.Quiz(item, (item["wrong"][0], item["answer"], item["wrong"][1]), humor.time.monotonic())
        for said in (item["answer"], *item["accept"]):
            assert quiz.route(live, said).action == "quiz_right", (item["id"], said)
        for said in item["wrong"]:
            assert quiz.route(live, said).action == "quiz_wrong", (item["id"], said)
        board.Scene().apply(boards.quiz_ops(item, live.options))
        solved = boards.quiz_ops(item, live.options, solved=True)
        board.Scene().apply(solved)
        assert item["explanation"] not in json.dumps(boards.quiz_ops(item, live.options), ensure_ascii=False)


@pytest.mark.parametrize("viewer", [False, True])
def test_quiz_through_the_chat(live, viewer, checked):
    real, b = live
    if viewer:
        b.subscribe()
    checked("quiz", [LEGS])
    said = []
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: said.append(content_detail)
    real.chat("Kvízezzünk!")
    assert real.kids_question is None  # Armed by the first sound of the question.
    play(real)
    real.chat("Öt.")
    assert said[0] in lines.catalog()["who.name.play"] and said[1].startswith(LEGS["question"])
    assert real.active_riddle is None and LEGS["question"] not in shown(b)  # Nothing before the voice.
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz) and (LEGS["question"] in shown(b)) == viewer
    assert LEGS["explanation"] not in shown(b)
    real.chat("Nyolc!")
    assert LEGS["explanation"] not in shown(b)
    play(real)
    assert (LEGS["explanation"] in shown(b)) == viewer and LEGS["explanation"] in said[2]
    real.chat("Nem kérek többet")
    assert real.active_riddle is None and said[3] in lines.catalog()["game.end"]
    real.llm.response_with_functions.assert_not_called()


def test_unheard_or_aborted_question_claims_nothing(live):
    real, _ = live
    real.kids_asked = False
    real.chat("Mondj egy találós kérdést!")
    pending = real._pending_riddle
    real.client_abort = True
    assert pending and real._pending_riddle is None and real.kids_question is None and not real.kids_asked
    real.client_abort = False
    real.sentence_id = "next"
    real.chat("Mondj egy találós kérdést!")
    play(real)
    assert real.kids_question and real.kids_asked
    real.client_abort = True
    assert real.kids_question  # It was heard, so the button only cut its end.


def test_late_packet_keeps_the_newer_picture(live):
    real, b = live
    b.subscribe()
    real.sentence_id = "new"
    real._pending_board = ("new", boards.quiz_ops(LEGS, ("négy", "nyolc", "hat")))
    boards.heard(real, "old")
    assert real._pending_board and not b.scene.items
    boards.heard(real, "new")
    assert real._pending_board is None and LEGS["question"] in shown(b)


@pytest.mark.parametrize("text", ["Mesélj a Holdról!", "Mesélj magadról!", "Mesélj, mi volt ma az óvodában!"])
def test_only_a_tale_gets_the_rules(conn, text):
    conn.services.family.remember(HOME, "Anna", age=8, source="introduced")
    for speaker in (heard("Anna"), None):
        plan = ask(conn, text, speaker)
        modes.begin_story(conn, plan, "x")
        assert conn.kids_story is None and not conn.kids_tale


@pytest.mark.parametrize("text, action", [
    ("Mondd meg, hány óra van!", "ordinary"), ("Nem tudom, kérlek kapcsold fel a lámpát!", "ordinary"), ("Nem tudom, mesélj inkább!", "ordinary"),
    ("Mondd meg a választ!", "quiz_reveal"), ("Nem tudom, mondd meg!", "quiz_reveal"), ("Hát, fogalmam sincs.", "quiz_reveal"),
    ("Passz!", "quiz_reveal"), ("Mi a helyes válasz?", "quiz_reveal"), ("Áruld el, kérlek!", "quiz_reveal")])
def test_giving_up_is_a_whole_phrase(text, action):
    assert quiz.route(game(), text).action == action


def test_export_takes_text_and_digest_from_one_reading(tmp_path, monkeypatch):
    from tools import kids_checks

    everything, real = library.everything("quiz"), library._load
    edited = json.loads(json.dumps(real("quiz_hu.json")))
    edited["items"][0]["question"] += " Más."
    monkeypatch.setattr(library, "_load", lambda name: edited if name == "quiz_hu.json" else real(name))
    monkeypatch.setattr(library, "everything", lambda kind: [dict(i, check=dict(i["check"], status=library.UNCHECKED)) for i in everything])
    kids_checks.export(tmp_path / "out", ["quiz"])
    row = json.loads((tmp_path / "out").read_text(encoding="utf-8").splitlines()[0])
    assert row["question"] == everything[0]["question"] and row["digest"] != library.digest(edited["items"][0])


def test_spoken_origin_belongs_to_the_checked_text(monkeypatch):
    tale = library._load("tales_hu.json")["items"][0]
    before = library.digest(tale)
    monkeypatch.setattr(library, "origins", lambda: {tale["origin"]: dict(label="Máshonnan", group="hu")})
    assert library.digest(tale) != before


def test_modes_off_keep_the_first_learning_mode(conn):
    from core.learning import base, lesson
    conn.config = {"kids": {"enabled": False}, "voiceprint_local": {"enabled": True}}
    conn.services.family.remember(HOME, "Anna", age=5, source="introduced")
    current = say(conn, "Tanuljunk matekot!", heard("Anna"))
    assert current.base and current.grade is None
    text = lesson.instruction(current)
    assert "Ask once which grade" in text and "Style for this age" not in text and base.TIPS["answer"] in text
    assert say(conn, "Nyolc éves vagyok!").grade is None
    conn.lesson = None
    say(conn, "Tanuljunk matekot!")
    assert say(conn, "Harmadik.").grade == 3
    assert len(base.topics("magyar", 3)) < len([t for t in SUBJECTS["magyar"]["topics"][(3, 4)]])


def test_demo_keeps_its_riddles():
    ids = {humor.pick_recent("riddles", 4, [], lambda item: True)["id"] for _ in range(400)}
    assert max(ids) <= "r0250"
    item = next(r for r in library.everything("riddle") if r["id"] == "r0259")
    assert humor.route_riddle(humor.Riddle(item, humor.time.monotonic()), "Száz perc", numbers=False).action != "correct"


@pytest.mark.parametrize("content", ["[" * 100, json.dumps({"x" * 500: {}}), json.dumps({"a": {"quiz": ["q" * 500]}}), " " * 8_000_001])
def test_bad_history_file_is_ignored(tmp_path, content):
    path = tmp_path / "kids_played.json"
    path.write_text(content)
    humor._history.cache_clear()
    assert humor._history(path) == {}


def test_quiz_with_a_subject_is_a_lesson(conn, checked):
    checked("quiz", [LEGS])
    assert ask(conn, "Kvízezzünk matekból!").move.action == "ordinary"
    assert say(conn, "Kvízezzünk matekból!").subject == "matematika"
    assert ask(conn, "Kvízezzünk!").move.action == "ordinary"  # Stays in the lesson.


# --- Prepared content ---------------------------------------------------------------------------------------------------

def test_only_checked_content_is_used():
    ledger = library.checks()
    for kind in library.KINDS:
        for item in library.active(kind):
            assert ledger[item["id"]]["digest"] == item["check"]["digest"] and ledger[item["id"]]["score"] >= 7
    item = library.everything("quiz")[0]
    with patch.object(library, "checks", lambda: {item["id"]: dict(digest=library.digest(item), status="pass", date="", score=9)}):
        assert library.check(item)["status"] == "pass"
        assert library.check(dict(item, answer="más"))["status"] == library.UNCHECKED


def test_prepared_tale(conn, checked):
    tales = [t for t in library.everything("tale") if t["band"] == "10-13"]
    checked("tale", tales)
    conn.kids_asked = True
    plan = ask(conn, "Mesélj egy székely mondát, tizenegy éves vagyok!")
    assert plan.outline["origin"] == "szekely"
    modes.begin_story(conn, plan, "x")
    text = modes.instruction(conn.kids_story)
    assert f"If they asked for a short one, at most {conn.kids_story.listener.band['story_words'] // 2}." in text
    assert plan.outline["seed"] in text and "Székelyföld" in text
    assert ask(conn, "Mesélj egy mesét a sárkányról!").outline is None
    seen = {ask(conn, "Mesélj egy mesét!").outline["id"] for _ in tales}
    assert len(seen) >= len(tales) - 1  # No early repeats.
    assert ask(conn, "Folytasd!").outline is None


# --- Admin page --------------------------------------------------------------------------------------------------------

@pytest.fixture
def services(conn, tmp_path):
    from core.admin.services import Services

    svc = conn.services
    svc.history = HistoryStore({"history": {"enabled": True, "dir": str(tmp_path / "history")}})
    svc.families = lambda: {HOME: [dict(m, age=family_core.current_age(m)) for m in svc.family.members(HOME)]}
    svc.turns = lambda query: Services.turns(svc, query)
    yield svc
    svc.history.close()


def test_admin_summary_and_items(services):
    services.family.remember(HOME, "Anna", age=11, source="introduced")
    services.family.remember(HOME, "Géza", age=44, source="introduced")
    data = admin.summary(services)
    assert [(c["name"], c["band"]) for c in data["children"]] == [("Anna", "10-13")]
    for band in data["bands"]:
        for mode in admin.KINDS:
            rows = admin.items(services, {"mode": mode, "band": band["id"]})
            content = band["content"][mode]
            assert rows and sum(r["active"] for r in rows) == content["active"] == sum(content["mix"][g] for g in ("hu", "world", "general"))
            assert all(r["origin"] and r["source"] and r["check"]["text"] for r in rows)
    assert data["curriculum"]["linked"] + data["curriculum"]["extra"] == len(library.active("topic"))
    with pytest.raises(ValueError):
        admin.items(services, {"mode": "joke", "band": "4-6"})


def test_admin_sessions(services, conn):
    def turn(sid, text, used):
        conn.sentence_id, conn._history_turn = sid, None
        turn_record.begin(conn, sid, text)
        used()
        turn_record.finish(conn, sid)

    child = who.Listener(HOME, "Anna", False, 11, None, who.FAMILY)
    with patch.object(turn_record, "services", services), patch("core.utils.turn_timing.snapshot", return_value={}):
        turn("1", "Találóst!", lambda: who.note(conn, "1", "riddle", child, item="r0251", move="get_riddle"))
        turn("2", "Sötétség", lambda: turn_record.kids(conn, "2", dict(mode="riddle", item="r0251", move="correct", secret="x")))
        turn("3", "Szia", lambda: None)
        turn("4", "Mesélj!", lambda: who.note(conn, "4", "story", who.Listener(HOME), item="t001"))
        turn("5", "Mesélj a Holdról!", lambda: who.note(conn, "5", "story", who.Listener(HOME, age=44, source=who.ADULT), rules=False))
        turn("6", "Kvíz!", lambda: who.note(conn, "6", "quiz", child, item="q001", move="quiz"))
    assert "secret" not in str(services.history.read(date.today().isoformat()))  # Also waits for the writer.
    rows = {s["mode"]: s for s in admin.sessions(services, {})}
    assert rows["riddle"]["ages"][0]["age"] == 11 and "nem biztos" in rows["riddle"]["ages"][0]["source"]
    assert rows["riddle"]["items"][0].startswith("r0251: Minél") and "eltalálta" in rows["riddle"]["items"][1]
    many = [dict(id=str(i), session_id=str(i // 200), ts=f"{i:06}", household="", user=f"Mesélj {i}!", kids=dict(mode="story", source="said", age=5))
            for i in range(20000)]
    with patch.object(services, "turns", lambda query: many) as _:
        bounded = admin.sessions(services, {"days": "30"})
    assert len(bounded) == admin.MAX_SESSIONS and all(len(s["items"]) <= admin.MAX_ENTRIES for s in bounded)
    assert "vázlata alapján" in rows["story"]["items"][0] and "Mesélj a Holdról!" in rows["story"]["items"][1]
    assert "legkisebb" in rows["story"]["ages"][0]["source"] and admin.NO_RULES in rows["story"]["ages"][1]["source"]
    assert rows["story"]["ages"][1]["band"] == "" and rows["quiz"]["items"][0].startswith("q001: ")
    damaged = [dict(id="x", session_id="x", ts=None, kids=dict(mode="riddle", item=["r0001"])), dict(id="y", ts="1", household="", user=None, kids=dict(mode="story"))]
    with patch.object(services, "turns", lambda query: damaged):
        assert len(admin.sessions(services, {})) <= 2


# --- Heard a little differently --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, action", [
    ("Adagáj", "correct"), ("A dagáj.", "correct"), ("Dagály!", "correct"), ("Az apály", None), ("Adag", None), ("Adagáj?", None), ("Nem adagáj", None)])
def test_answer_written_as_it_sounds(text, action):
    tide = next(r for r in RIDDLES if r["answer"] == "a dagály")
    live = humor.Riddle(tide, humor.time.monotonic())
    move = humor.route_riddle(live, text)
    assert move.action == action if action else move.action != "correct"
    assert humor.route_riddle(live, "Adagáj", numbers=False).action != "correct"  # The first matcher stays as it was.


def test_no_riddle_accepts_another_riddles_answer_by_sound():
    for item in RIDDLES:
        mine = {humor.fold(v) for v in (item["answer"], *item["accept"])}
        for other in RIDDLES:
            if humor.sounds_like(item["answer"], other["answer"]):
                assert humor._guess_words(other["answer"]) in {humor._guess_words(v) for v in mine}, (item["id"], other["id"])


@pytest.mark.parametrize("options, text, index", [
    (("Duna", "Tisza", "Dráva"), "A 2.", 1), (("Duna", "Tisza", "Dráva"), "Az 1.", 0), (("Duna", "Tisza", "Dráva"), "3.", 2),
    (("Duna", "Tisza", "Dráva"), "Szerintem a 2-es.", 1), (("Duna", "Tisza", "Dráva"), "A 2. válasz.", 1), (("hat", "nyolc", "négy"), "A 3.", 2),
    (("Duna", "Tisza", "Dráva"), "Nem a 2.", None), (("Duna", "Tisza", "Dráva"), "2 perc múlva.", None), (("Duna", "Tisza", "Dráva"), "A 4.", None),
    (("3", "1", "2"), "2.", 2), (("3", "1", "2"), "A 2.", None), (("1", "2", "3"), "A 2.", 1)])
def test_ordinals_as_the_recogniser_writes_them(options, text, index):
    asked = quiz.Quiz(dict(LEGS, question="Melyik?", answer=options[0], accept=[]), options, humor.time.monotonic())
    assert quiz.choice(asked, text) == index


@pytest.mark.parametrize("lead", ["Zsófi vagyok.", "Szia! Én Zsófi vagyok.", "Szia Robi, a nevem Kovács Zsófi.", "Zsófinak hívnak.", "Zsófi vagyok, nyolc éves."])
def test_a_request_after_an_introduction(conn, lead):
    for request, action in (("Kérek egy kvíz kérdést.", "quiz"), ("Mondj egy találós kérdést!", "get_riddle"), ("Játsszunk amőbát!", "game"),
                            ("Tanuljunk angolul!", "game"), ("Állíts be két perces időzítőt!", "routine")):
        conn.kids_asked, conn.kids_question = True, None
        with patch.object(modes.languages, "speakable", return_value=True):
            assert ask(conn, f"{lead} {request}").move.action == action
    assert ask(conn, f"{lead} Hogy vagy?").move.action == "ordinary"


def test_only_an_introduction_is_dropped():
    assert who.request_only("Nem vagyok álmos. Kérek egy kvízt!") == who.request_only("Kérek egy kvízt!") == ""
    assert who.request_only("Zsófi vagyok. Miért kék az ég?") == "Miért kék az ég"


def test_recogniser_expects_requests_and_open_choices_but_no_riddle_answer():
    from core.kids import games

    idle = games.phrase_hints(None)
    assert {"kvíz", "kvízezzünk", "kérek egy kvízkérdést", "találós kérdés", "tippelek", "feladom", "következő", "segítség"} <= set(idle) and len(idle) <= 20
    running = games.phrase_hints(game())
    assert {"nyolc", "négy", "hat", "B betű", "a második"} <= set(running) and "A" not in running and len(running) <= 30
    assert "kész" in games.phrase_hints(None, routine=True) and "kész" not in idle
    assert [quiz.choice(game(), said) for said in ("A betű", "B betű", "C betű", "az első", "a második", "a harmadik")] == [0, 1, 2, 0, 1, 2]
    assert "A1" in games.phrase_hints(games.TicTacToe()) and "A1" not in games.phrase_hints(games.TicTacToe(cells=("X",) + (None,) * 8))
    for item in RIDDLES:  # None of the fixed words is a riddle's answer, and an open riddle adds nothing.
        assert games.phrase_hints(humor.Riddle(item, 0.0)) == idle and not {item["answer"], *item["accept"]} & set(idle)
    for word in library.everything("word"):
        assert not {word["word"], *word["accept"]} & set(idle)


def test_a_tale_that_teaches_is_a_tale():
    assert modes.wants_tale("Mesélj egy mesét, amiben megtanítasz számolni!")
    assert not modes.wants_tale("Ne mesélj, taníts meg számolni!")
