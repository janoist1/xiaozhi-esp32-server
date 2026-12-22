"""Age flow, age bands and the optional board of the children's modes. No provider, robot or network."""
import asyncio
import json
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import board, kids
from core.admin import kids as admin
from core.kids import boards, listener as who, modes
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
              dialogue=NS(dialogue=[]), lesson=None, story_active=False, _turn_cancelled=lambda sid: False)


def ask(conn, text, speaker=None):
    story_mode.on_user_turn(conn, text)
    plan = modes.route(conn, text, speaker, humor.current_move(conn, text))
    if plan.story:
        conn.story_active = True
    modes.settle(conn, plan)
    modes.finish(conn, plan)
    return plan


# --- Bands -------------------------------------------------------------------------------------------------------------

def test_bands_cover_four_to_sixteen():
    assert [kids.band_for(age)["id"] for age in (None, 2, 4, 6, 7, 9, 10, 13, 14, 16, 40)] == [
        "4-6", "4-6", "4-6", "4-6", "7-9", "7-9", "10-13", "10-13", "14-16", "14-16", "14-16"]
    for band in kids.data()["bands"]:
        chosen = [r for r in RIDDLES if kids.fits(band, r)]
        assert len(chosen) >= 50 and max(r["min_age"] for r in chosen) <= band["from"]
        assert all(SUBJECTS[s]["topics"] for s in SUBJECTS) and admin._topics(band)
    assert [grade_for_age(a) for a in (4, 6, 14, 15, 16)] == [0, 1, 8, 9, 10]


def test_riddle_pictures_match_the_catalog():
    assert set(kids.pictures()) <= {r["id"] for r in RIDDLES}


# --- Age in speech -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, age", [
    ("Hét éves vagyok.", 7), ("7 éves vagyok", 7), ("Tizenöt éves vagyok", 15), ("Már tíz éves vagyok!", 10), ("Öt és fél éves vagyok", 5),
    ("A tesóm öt éves, én hét éves vagyok.", 7), ("A tesóm öt éves.", None), ("Huszonhárom éves vagyok", 23), ("Ovis vagyok", 5),
    ("Nagycsoportos vagyok", 6), ("A húgom ovis, óvodába jár.", None), ("Száz éves háború", None), ("Mesélj egy hét éves kislányról!", None),
    ("Hét nap múlva megyünk", None),
])
def test_find_age(text, age):
    assert who.find_age(text) == age


@pytest.mark.parametrize("text, name, age", [
    ("Bence vagyok, hét éves.", "Bence", 7), ("Hét.", "", 7), ("Hát hét.", "", 7), ("Hat.", "", 6), ("Bence, hét.", "Bence", 7),
    ("Bencének hívnak és nyolc éves vagyok.", "Bence", 8), ("Annának hívnak.", "Anna", None), ("A nevem Lili, és tizenhárom vagyok.", "Lili", 13),
    ("Kislány vagyok, öt éves.", "", 5), ("Harmadikos vagyok.", "", None), ("Nem mondom meg.", "", None), ("12", "", 12),
])
def test_answers(text, name, age):
    assert who.answered_name(text) == name and who.answered_age(text, name) == age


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
    assert conn.kids_said.key == "" and conn.services.family.members(HOME)[0]["age"] == 11
    conn.kids_said = None
    assert not who.resolve(conn, conn.services, "", heard("Kinga", "probable")).known
    assert who.resolve(conn, conn.services, "", heard("Kinga")).adult


def test_age_inside_the_request(conn):
    plan = ask(conn, "Mondj egy találós kérdést, tizenegy éves vagyok!")
    assert plan.move.action == "get_riddle" and plan.listener.age == 11 == conn.kids_said.age


def test_statement_stays_with_the_speaker(conn):
    conn.services.family.remember(HOME, "Anna", age=11, source="introduced")
    conn.kids_said = who.Said("bence", 7)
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
    plan = ask(conn, "Mondj egy találós kérdést!")
    assert plan.move.action == "ask_age" and "hány éves vagy" in plan.move.text
    plan = ask(conn, "Bence vagyok, nyolc éves.")
    assert plan.move.action == "get_riddle" and plan.listener.age == 8 and plan.listener.band["id"] == "7-9"
    member, = conn.services.family.members(HOME)
    assert member["name"] == "Bence" and family_core.current_age(member) == 8
    assert ask(conn, "Kérek egy találós kérdést!").listener.source == who.EARLIER
    later = NS(**{**vars(conn), "kids_said": None, "kids_asked": False})
    assert ask(later, "Mondj egy találós kérdést!", heard("Bence")).listener.age == 8


@pytest.mark.parametrize("reply", ["Nem mondom meg.", "Titok!", "Nem tudom", "Anna vagyok", "Blabla"])
def test_no_answer_never_blocks(conn, reply):
    ask(conn, "Mondj egy találós kérdést!")
    plan = ask(conn, reply)
    assert plan.move.action == "get_riddle" and plan.listener.band["id"] == "4-6"
    assert ask(conn, "Mondj egy találós kérdést!").move.action == "get_riddle"
    assert conn.services.family.members(HOME) == []


@pytest.mark.parametrize("reply", ["Hány óra van?", "Kapcsold fel a lámpát!", "Mondj inkább egy viccet!", "Tanuljunk matekot!", "Szia",
                                   "Tegnap voltunk az állatkertben, és láttunk egy zsiráfot"])
def test_another_request_is_simply_answered(conn, reply):
    ask(conn, "Mondj egy találós kérdést!")
    plan = ask(conn, reply)
    assert plan.move.action not in ("get_riddle", "ask_age") and not plan.story
    assert conn.kids_question is None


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
    conn.lesson = conn.kids_said = None
    ask(conn, "Mondj egy találós kérdést!")
    ask(conn, "Tizenöt.")
    assert say(conn, "Tanuljunk!").grade == 9


def test_preschool_lesson(conn):
    conn.services.family.remember(HOME, "Anna", age=4, source="introduced")
    from core.learning import lesson
    say(conn, "Tanuljunk matekot!", heard("Anna"))
    text = lesson.instruction(conn.lesson)
    assert "about 4 years old" in text and "számolás tízig tárgyakkal" in text and "Ask once which grade" not in text


# --- Stories -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, tale", [("Mesélj egy mesét!", True), ("Mesélj!", True), ("Mondj egy mesét a sárkányról!", True),
                                        ("Mesélj a Holdról!", False), ("Mesélj magadról!", False), ("Mesélj nekem valamit!", True)])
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
    real.story_active, real.turn_count = False, 0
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
            assert (getattr(real, "_pending_board", None) is not None) == (viewer and text in ("Hét", "Segíts!"))
            play(real)
            assert "csiga" not in shown(b).lower() and "🐌" not in shown(b)
        assert (item["question"] in shown(b) and item["hints"][0] in shown(b)) == viewer
        assert item["hints"][1] not in shown(b)
        real.chat("Csiga!")
        assert "🐌" not in shown(b)  # Not before the voice.
        play(real)
    assert ("🐌" in shown(b)) == viewer
    assert replies[1:3] == [item["question"], item["hints"][0]] and "hány éves" in replies[0]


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
    without, tale, chat = [c.args[1][1]["content"] for c in real.llm.response_with_functions.call_args_list]
    assert "board" not in without and "<story>" in without
    assert boards.STORY_INSTRUCTION in tale and board.INSTRUCTION not in tale
    assert chat == "dynamic\n" + board.INSTRUCTION


def test_scenes_follow_the_playback(live):
    real, b = live
    b.subscribe()
    real.sentence_id, real.story_active, real.turn_count = "tale", True, 3
    real.board_spoken_text = ("tale", "x" * 900)
    scenes = [{"op": "text", "id": f"scene{i}", "text": f"🐻 Jelenet {i}"} for i in (1, 2, 3)]
    status, told = boards.story_call(real, [*scenes, {"op": "quiz"}])
    assert told and status.startswith("queued")
    seen = []
    with patch.object(boards, "publish", lambda conn, ops: seen.append(ops[-1]["text"])):
        real.storyboard.shown = 0
        for _ in range(9):
            boards.sentence(real, "y" * 100)
    assert seen == ["🐻 Jelenet 1", "🐻 Jelenet 2", "🐻 Jelenet 3"]
    assert "Jelenet 1" in shown(b)
    real.sentence_id = "next"
    boards.show_scene(real)
    assert real.storyboard is None


@pytest.mark.parametrize("spoken, action", [("x" * 900, "RECORD"), ("Jó, mesélek!", "REQLLM")])
def test_a_told_tale_gets_no_second_model_round(tool, live, spoken, action):  # noqa: F811
    show, _ = tool
    real, b = live
    b.subscribe()
    real.sentence_id, real.story_active = "tale", True
    real.board_spoken_text = ("tale", spoken)
    result = asyncio.run(show.board_show(real, ops=[{"op": "text", "id": "scene1", "text": "🐻 Maci"}]))
    assert result.action == show.Action[action]
    broken = {"name": "board_show", "id": "1", "arguments": "{}", "board_error": "bad"}
    result = asyncio.run(real.func_handler.handle_llm_function_call(real, broken, advertised_tools={"board_show"}))
    assert result.action == show.Action[action]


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
        for mode, key in (("riddle", "riddles"), ("learning", "topics")):
            assert len(admin.items(services, {"mode": mode, "band": band["id"]})) == band[key]
    with pytest.raises(ValueError):
        admin.items(services, {"mode": "story", "band": "4-6"})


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
        turn("4", "Mesélj!", lambda: who.note(conn, "4", "story", who.Listener(HOME)))
    assert "secret" not in str(services.history.read(date.today().isoformat()))  # Also waits for the writer.
    rows = {s["mode"]: s for s in admin.sessions(services, {})}
    assert rows["riddle"]["ages"][0]["age"] == 11 and "nem biztos" in rows["riddle"]["ages"][0]["source"]
    assert rows["riddle"]["items"][0].startswith("r0251: Minél") and "eltalálta" in rows["riddle"]["items"][1]
    assert "Mesélj!" in rows["story"]["items"][0] and "legkisebb" in rows["story"]["ages"][0]["source"]
