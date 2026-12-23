"""The model's way into the prepared modes: start_mode. No provider, robot or network."""
import asyncio
import importlib
import json
import time
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core.kids import boards, entry, games, languages, lines, listener as who, modes, quiz, routines, state
from core.learning import lesson
from core.utils import humor
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from core.utils import spoken_history, textUtils
from tests.test_kids_modes import HOME, ask, conn, live, play as packet, shown  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def desks():
    routines._desks.clear()
    yield
    routines._desks.clear()


def play(real, *before):
    """The reply goes out as the voice sends it: per sentence its text, then its sound."""
    for text in (*before, *real.said):
        spoken_history.spoken(real, textUtils.get_string_no_punctuation_or_emoji(text))
        packet(real)


def enter(conn, text, **wanted):  # noqa: F811
    return entry.plan(conn, entry.choice(**wanted), text, None)


# --- What the model may ask for ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("wrong", [dict(kind="chess"), dict(), dict(kind="timer", minutes=-1), dict(kind="timer", minutes="két"), dict(kind="timer", minutes=True),
                                   dict(kind="language", language="french")])
def test_wrong_arguments(wrong):
    with pytest.raises(ValueError):
        entry.choice(**wrong)


def test_arguments_of_another_kind_do_no_harm():
    assert entry.choice("quiz", minutes=0, language=["english"]) == entry.choice("quiz", language="none") == entry.Choice("quiz")
    assert entry.choice("timer", minutes="2").seconds == 120 and entry.choice("timer", minutes=0).seconds == 0


@pytest.mark.parametrize("kind, wanted", [("tic_tac_toe", "tictactoe"), ("memory", "memory"), ("word_guessing", "word")])
def test_games_ask_the_age_like_a_plain_request(conn, kind, wanted):  # noqa: F811
    plan = enter(conn, "Egy amővelt.", kind=kind)
    if wanted in games.NEEDS_BOARD:  # These start at once.
        assert plan.question is None and plan.move.game.wanted == wanted and plan.move.game.band["id"] == "7-9"
    else:
        assert plan.move.action == "ask_age" and plan.question.request == wanted
    plan = enter(conn, "Nyolc éves vagyok, egy amővelt!", kind=kind)
    assert plan.move.game.wanted == wanted and plan.listener.age == 8


def test_every_kind_starts_something(conn):  # noqa: F811
    conn.tts, conn.kids_asked = NS(speaks_foreign=lambda: True), True
    actions = {}
    for kind in entry.KINDS:
        if kind in (entry.LESSON, entry.MOVE, entry.STOP):
            continue
        with patch.object(boards, "connected", return_value=True):
            actions[kind] = enter(conn, "Azt!", kind=kind, minutes=2 if kind == "timer" else None).move.action
    assert actions == dict(quiz="quiz", riddle="get_riddle", tic_tac_toe="game", memory="game", word_guessing="game", language="game", tale="ordinary",
                           morning_routine="routine", tooth_brushing="routine", evening_routine="routine", tidying_up="routine", school_bag="routine",
                           timer="routine", menu="game_menu")


def test_timer_and_language(conn):  # noqa: F811
    assert "két perc" in enter(conn, "Mérj két percet!", kind="timer", minutes=2).move.text
    assert "Hány perces" in enter(conn, "Időzítőt!", kind="timer").move.text
    conn.kids_asked = True
    assert enter(conn, "Az angol", kind="language", language="english").move.game.wanted == "language:en"
    assert enter(conn, "Nyelvet!", kind="language").move.game.wanted == "language"


def test_a_tale_gets_an_outline_unless_a_topic_was_named(conn):  # noqa: F811
    conn.kids_asked = True
    assert enter(conn, "Kérek egy messét!", kind="tale").outline
    plan = enter(conn, "Egy messét a sárkányról!", kind="tale", topic="sárkány")
    assert plan.tale and plan.outline is None and "sárkány" in entry.tell(plan, "sárkány")


@pytest.mark.parametrize("text, left", [
    ("Kérlek szépen, tanuljunk angolul!", True), ("Szeretnék most németül tanulni veled valamit!", True), ("Tanuljunk angolul!", False),
    ("Segíts az angol háziban!", False), ("Tanuljunk az angol dolgozatra!", False), ("Tanuljunk matekot!", False), ("Hogy van angolul a kutya?", False)])
def test_languages_left_to_the_model(conn, text, left):  # noqa: F811
    conn.tts, conn.intent_type = NS(speaks_foreign=lambda: True), "function_call"
    assert entry.model_decides(conn, text) is left
    conn.tts = NS()
    assert not entry.model_decides(conn, text)  # This voice cannot say it: the ordinary lesson.


# --- In a turn of the model ----------------------------------------------------------------------------------------------

@pytest.fixture
def talk(live, robot):  # noqa: F811
    real, b = live
    robot[0].ActionResponse = importlib.import_module("plugins_func.functions.start_mode").ActionResponse
    importlib.import_module("plugins_func.functions.story_tempo")
    real.func_handler.tool_manager.refresh_tools()
    real.dialogue.put.side_effect = real.dialogue.dialogue.append
    real.said, real.queued, stored = [], [], {}
    real.tts.store_tts_text, real.tts.get_tts_text = stored.__setitem__, stored.get
    real.tts.tts_one_sentence = lambda *a, content_detail=None, **k: real.said.append(content_detail)
    real.tts.tts_text_queue.put = lambda m: real.queued.append(m)

    def say(text, *answers):
        """answers: per model call a text, or a list of (tool, arguments)."""
        def stream(answer):
            if isinstance(answer, str):
                return iter([(answer, None)])
            calls = [NS(index=i, id=str(i), function=NS(name=name, arguments=json.dumps(arguments))) for i, (name, arguments) in enumerate(answer)]
            return iter([(None, calls)])

        async def run():
            real.loop = asyncio.get_running_loop()
            await asyncio.to_thread(real.chat, text)
        real.said.clear(), real.queued.clear(), real.llm.response_with_functions.reset_mock()
        real.llm.response_with_functions.side_effect = [stream(answer) for answer in answers]
        asyncio.run(run())
    return real, b, say


def borders(real):
    return [kind for m in real.queued if (kind := str(m.sentence_type).rpartition(".")[2].upper()) in ("FIRST", "LAST")]


def test_harder_during_a_board_game_with_an_unknown_age(talk):
    real, b, say = talk
    b.subscribe()
    say("Egy memorját!", [("start_mode", dict(kind="memory"))])
    play(real)
    assert "age is not known" in state.block(real) and "4 to 6" not in state.block(real)
    assert len(real.active_riddle.cards) == 8 and real.kids_question is None and "Kivel játszom?" not in shown(b)
    say("Nehezebbet!", [("start_mode", dict(kind="memory"))])
    assert any(real.said[0].startswith(line) for line in lines.catalog()["level.up"])
    play(real)
    assert len(real.active_riddle.cards) == 12
    say("Kvízezzünk!")
    play(real)
    assert real.kids_question.mode == "quiz" and "Kivel játszom?" in shown(b)


def test_the_model_leaves_a_waiting_question_for_a_board_game(talk):
    real, b, say = talk
    b.subscribe()
    say("Kvízezzünk!")
    play(real)
    say("Inkább egy amővelt!", [("start_mode", dict(kind="tic_tac_toe"))])
    play(real)
    assert real.kids_question is None and not entry.waiting(real)
    say("B2")
    assert real.active_riddle.cells[4] == "X" and not real.llm.response_with_functions.called


def test_the_model_starts_a_game_in_its_own_turn(talk):
    real, b, say = talk
    b.subscribe()
    real.kids_asked = True
    say("Egy amővelt.", [("start_mode", dict(kind="tic_tac_toe"))])
    assert real.llm.response_with_functions.call_count == 1 and borders(real) == ["FIRST", "LAST"]
    assert real.said[0] in lines.catalog()["ttt.start"] and real.active_riddle is None and "B2" not in shown(b)
    play(real)
    assert isinstance(real.active_riddle, games.TicTacToe) and "B2" in shown(b)
    kept = json.dumps([vars(m) for m in real.dialogue.dialogue], ensure_ascii=False, default=vars)
    assert real.said[0] not in kept and entry.STARTED in kept
    say("B2")
    assert real.active_riddle.cells[4] == "X" and not real.llm.response_with_functions.called


def test_a_sound_before_the_mode_does_not_open_it(talk):
    real, b, say = talk
    b.subscribe()
    real.kids_asked = True
    say("Egy amővelt.", [("start_mode", dict(kind="tic_tac_toe"))])
    said, real.said[:] = list(real.said), []
    play(real, "Hmm, gondolkodom", "Jó!", "Te")
    assert real._pending_riddle and real.active_riddle is None and "B2" not in shown(b)
    play(real, "Rendben, kezdjük is " + said[0])  # A preamble without punctuation shares the segment.
    assert isinstance(real.active_riddle, games.TicTacToe) and "B2" in shown(b)


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("kind", [k for k in entry.KINDS if k not in (entry.TALE, entry.LESSON, entry.MENU, entry.MOVE, entry.STOP)])
def test_every_mode_opens_with_its_own_words(talk, kind, asked):
    real, b, say = talk
    real.kids_asked = asked
    real.tts.speaks_foreign = lambda: True
    b.subscribe()
    say("Azt!", [("start_mode", dict(kind=kind, minutes=2, language="english"))])
    assert real.said and real._pending_riddle
    play(real)
    assert real._pending_riddle is None


@pytest.mark.parametrize("wanted", [dict(kind="menu"), dict(kind="language")])
def test_an_offer_opens_when_it_is_heard(talk, wanted):
    real, b, say = talk
    real.kids_asked, real.tts.speaks_foreign = True, lambda: True
    say("Azt!", [("start_mode", wanted)])
    assert real.active_riddle is None and real._pending_riddle
    play(real)
    assert real.active_riddle is not None and real._pending_riddle is None


def test_a_short_confirmation_counts_as_heard(talk):
    real, b, say = talk
    say("Kéne az a kétperces izé.", [("start_mode", dict(kind="timer", minutes=2))])
    assert real.said[0].startswith("Rendben, két perc.")
    real.said.clear()
    play(real, "Rendben!")
    assert real._pending_riddle
    play(real, "Rendben, két perc.")
    assert real._pending_riddle is None


@pytest.mark.parametrize("wanted", [dict(kind="menu"), dict(kind="tale")])
def test_a_preamble_like_the_first_short_sentence_opens_nothing(talk, wanted):
    real, b, say = talk
    real.kids_asked = wanted["kind"] == "menu"  # the tale asks who is listening first
    say("Valami ilyesmit kérnék.", [("start_mode", wanted)])
    question = real.said.pop()
    preamble = question[:spoken_history._OPENING - 1]
    play(real, preamble)
    assert real._pending_riddle
    play(real, question)
    assert real._pending_riddle is None


def test_an_interrupted_filler_leaves_nothing_open(talk):
    real, b, say = talk
    real.kids_asked = True
    say("Kvízeset.", [("start_mode", dict(kind="quiz"))])
    real.said.clear()
    play(real, "Hmm, gondolkodom")
    say("Kettő.", "Mi kettő?")
    assert real.llm.response_with_functions.called and real.active_riddle is None and real._mode_opening[0] != real.sentence_id


def test_a_lesson_instead_of_a_tale(talk):
    real, b, say = talk
    real.kids_asked = True
    say("Mesélj egy mesét!", "Egyszer volt.")
    say("Ne mesét, inkább tanulni!", [("start_mode", dict(kind="lesson", topic="matek"))], "Mennyi hétszer nyolc?")
    assert real.lesson.subject and not real.story_active


def test_back_from_a_tale_to_the_open_lesson(talk):
    real, b, say = talk
    say("Harmadikos vagyok, tanuljunk matekot!", "Mennyi hétszer nyolc?")
    say("Mesélj egy mesét!", "Egyszer volt.")
    assert real.lesson and real.story_active
    say("Na most a szorzósat megint.", [("start_mode", dict(kind="lesson", topic="szorzótábla"))], "Mennyi hatszor hét?")
    prompt = real.llm.response_with_functions.call_args.args[1][-1]["content"]
    assert not real.story_active and "<lesson>" in prompt and "<story>" not in prompt and real.lesson.grade == 3


def test_a_tale_that_cannot_be_recorded_is_told(talk):
    real, b, say = talk
    real.kids_asked = True
    prepare = entry.plan
    with patch.object(entry, "plan", lambda *args: replace(prepare(*args), remember=Mock(side_effect=OSError))):
        say("Egy messét.", [("start_mode", dict(kind="tale"))], "Egyszer volt.")
    assert real.story_active and "Story mode is on" in next(m.content for m in real.dialogue.dialogue if m.role == "tool")


def test_the_age_question_then_the_game(talk):
    real, b, say = talk
    say("Kvízeset.", [("start_mode", dict(kind="quiz"))])
    assert real.said[0] in lines.catalog()["who.name.play"]
    assert [m.role for m in real.dialogue.dialogue] == ["user", "assistant", "tool"]
    play(real)
    say("Nyolc.")
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz) and not real.llm.response_with_functions.called


def test_an_open_sentence_becomes_a_tale_through_the_model(talk):
    real, b, say = talk
    say("Mesélj a farkasról, nyolc éves vagyok!", [("start_mode", dict(kind="tale", topic="farkas"))], "Egyszer volt.")
    assert real.story_active and real.kids_tale and real.kids_story.listener.age == 8 and not real.kids_story.outline
    prompt = real.llm.response_with_functions.call_args.args[1][-1]["content"]
    assert "<story>" in prompt
    say("Folytasd!", "Aztán hazament.")
    assert real.story_active and real.kids_tale


def test_an_open_sentence_asks_who_is_there_like_a_direct_request(talk):
    real, b, say = talk
    say("Mesélj a farkasról!", [("start_mode", dict(kind="tale", topic="farkas"))])
    assert real.said[0] in lines.catalog()["who.name.story"] and not real.story_active
    play(real)
    say("Bence vagyok, nyolc éves.", "Egyszer volt.")
    assert real.story_active and "farkas" in real.kids_story.request and real.kids_story.listener.age == 8


def test_another_tale_instead_of_a_name(talk):
    real, b, say = talk
    say("Mesélj egy mesét!")
    play(real)
    say("Mesélj a farkasról!", [("start_mode", dict(kind="tale", topic="farkas"))], "Egyszer volt.")
    assert real.story_active and "farkas" in real.kids_story.request and not real.kids_story.outline


DRAGON = "Mesélj egy mesét a sárkányról!"


@pytest.mark.parametrize("text, name, age", [
    ("Bence vagyok, nyolc éves, mesélj!", "Bence", 8), ("Nyolc éves vagyok, mesélj!", "", 8), ("Nyolc éves vagyok, mesélj egy mesét!", "", 8),
    ("Mesélj!", "", None), ("Jó, mesélj!", "", None), ("Mesélj az unokámnak!", "", None)])
def test_mesélj_beside_the_answer_keeps_the_waiting_tale(talk, text, name, age):
    real, b, say = talk
    say(DRAGON)
    play(real)
    say(text, "Egyszer volt.")
    told = real.kids_story
    assert real.story_active and "sárkányról" in told.request and not told.outline and (told.listener.name, told.listener.age) == (name, age or told.listener.age)
    assert told.listener.known == bool(age)


@pytest.mark.parametrize("text", ["Bence vagyok, mesélj!", "Mesélj Bencének!"])
def test_a_name_beside_mesélj_is_asked_for_the_age(talk, text):
    real, b, say = talk
    say(DRAGON)
    play(real)
    say(text)
    assert any(real.said[0].endswith(line.format(name="Bence")) for key in ("who.age", "who.age.other") for line in lines.catalog()[key])
    play(real)
    say("Nyolc.", "Egyszer volt.")
    assert real.story_active and "sárkányról" in real.kids_story.request and real.kids_story.listener.age == 8


def test_a_named_tale_replaces_the_waiting_one(talk):
    real, b, say = talk
    say(DRAGON)
    play(real)
    say("Nyolc éves vagyok, mesélj inkább a kismalacról!")
    play(real)
    assert not real.kids_story or "sárkányról" not in real.kids_story.request


@pytest.mark.parametrize("topic", ["mese", "esti mese", "mesét"])
def test_a_word_for_a_tale_is_no_new_topic(talk, topic):
    real, b, say = talk
    say(DRAGON)
    play(real)
    say("Nyolc éves vagyok és mesélj már!", [("start_mode", dict(kind="tale", topic=topic, age=8))], "Egyszer volt.")
    assert "sárkányról" in real.kids_story.request and real.kids_story.listener.age == 8


@pytest.mark.parametrize("text", ["Folytasd a mesét!", "Jó, akkor folytasd a mesét", "Folytatnád a mesét?"])
def test_the_same_tale_goes_on_after_a_question(talk, text):
    real, b, say = talk
    say("Nyolc éves vagyok, mesélj egy mesét!", "Egyszer volt egy rengeteg.")
    say("Mi az a rengeteg?", "Nagy erdő.")
    assert not real.story_active
    say(text, "Aztán hazament.")
    assert real.story_active and real.kids_tale and real.kids_story.listener.age == 8 and not real.kids_story.outline
    assert real.llm.response_with_functions.call_count == 1
    say("Folytasd!", "Vége.")
    assert real.story_active and real.kids_tale


def test_the_tale_goes_on_after_a_game_but_only_when_asked(talk):
    real, b, say = talk
    say("Folytasd a mesét!", "Melyiket?")
    assert not real.story_active  # None was told.
    say("Nyolc éves vagyok, mesélj egy mesét!", "Egyszer volt.")
    say("Játsszunk szókitalálót!")
    play(real)
    say("Ne folytasd a mesét!", "Jó.")
    assert not real.story_active
    say("Játsszunk szókitalálót!")
    play(real)
    say("Folytasd a mesét!", "Aztán hazament.")
    assert real.story_active and real.kids_tale and real.active_riddle is None


@pytest.mark.parametrize("text", ["Mesélj valamit, mit tudsz csinálni?", "Mesélj a Holdról!", "Mesélj a farkasról!"])
def test_other_telling_is_ordinary_talk(talk, text):
    real, b, say = talk
    say(text, "Hát, sok mindent.")
    assert not real.story_active and not real.kids_story and not real.kids_question and real.llm.response_with_functions.call_count == 1
    say("És még mit?", "Még ezt is.")
    assert not real.story_active


def test_only_a_clear_tale_ends_a_game(talk):
    real, b, say = talk
    real.kids_asked = True
    say("Játsszunk szókitalálót!")
    play(real)
    game = real.active_riddle
    say("Mesélj magadról!", "Robi vagyok.")
    assert game and real.active_riddle and real.active_riddle.kind == game.kind and not real.story_active
    say("Mesélj a farkasról!", [("start_mode", dict(kind="tale", topic="farkas"))], "Egyszer volt.")
    assert real.active_riddle is None and real.story_active
    say("Játsszunk szókitalálót!")
    play(real)
    say("Mesélj egy mesét!", "Egyszer volt.")
    assert real.active_riddle is None and real.story_active


def test_only_one_mode_and_no_other_reply(talk):
    real, b, say = talk
    real.kids_asked = True
    say("Kvíz, vagy amőba!", [("start_mode", dict(kind="quiz")), ("start_mode", dict(kind="word_guessing")), ("story_tempo", dict(change="slower"))])
    assert len(real.said) == 1 and real.llm.response_with_functions.call_count == 1
    play(real)
    assert isinstance(real.active_riddle, quiz.Quiz)


def test_tale_and_lesson_are_told_by_the_model(talk):
    real, b, say = talk
    say("Nyolc éves vagyok, kérek egy messét!", [("start_mode", dict(kind="tale"))], "Egyszer volt.")
    assert real.story_active and real.kids_tale and real.kids_story.outline and borders(real) == ["FIRST", "LAST"]
    messages = real.llm.response_with_functions.call_args.args[1]
    assert "<story>" in messages[-1]["content"]
    say("Harmadikos vagyok, a szorzótáblát kéne begyakorolni.", [("start_mode", dict(kind="lesson", topic="matek, szorzótábla"))], "Mennyi hétszer nyolc?")
    assert not real.story_active and real.lesson.subject
    assert real.lesson.grade == 3 and "<lesson>" in real.llm.response_with_functions.call_args.args[1][-1]["content"]


def test_an_abort_while_the_mode_is_prepared(talk):
    real, b, say = talk
    real.kids_asked, prepare = True, entry.plan

    def aborted(*args):
        plan = prepare(*args)
        real.client_abort = True
        return plan
    with patch.object(entry, "plan", aborted):
        say("Egy szókitalálósat.", [("start_mode", dict(kind="word_guessing"))])
    assert real.said == [] and real.active_riddle is None and not real._pending_riddle


def test_a_failure_never_costs_the_reply(talk):
    real, b, say = talk
    with patch.object(entry, "plan", side_effect=OSError):
        say("Egy szókitalálósat.", [("start_mode", dict(kind="word_guessing"))], "Most nem megy.")
    assert real.llm.response_with_functions.call_count == 2 and borders(real) == ["FIRST", "LAST"]


def test_without_the_modes_there_is_no_tool(talk):
    real, b, say = talk
    names = lambda: [f["function"]["name"] for f in real.func_handler.get_functions()]  # noqa: E731
    assert "start_mode" in names()
    real.config["kids"] = False
    real.func_handler.tool_manager.refresh_tools()
    assert "start_mode" not in names()


def test_the_fast_path_costs_nothing_new(talk):
    """Plain requests never look at the model's entry."""
    real, b, say = talk
    real.kids_asked = True
    with patch.object(entry, "plan", side_effect=AssertionError), patch.object(entry, "model_decides", side_effect=AssertionError):
        for text in ("Játsszunk szókitalálót!", "Kvízezzünk!", "Mossunk fogat!"):
            say(text)
            assert len(real.said) == 1 and not real.llm.response_with_functions.called


@pytest.mark.parametrize("first, second", [("lesson", "quiz"), ("tale", "lesson")])
def test_a_second_mode_is_refused_when_the_first_is_told_by_the_model(talk, first, second):
    real, b, say = talk
    real.kids_asked = True
    say("Valami jót!", [("start_mode", dict(kind=first)), ("start_mode", dict(kind=second))], "Rendben, kezdjük.")
    assert bool(getattr(real, "lesson", None)) is (first == "lesson") and bool(real.story_active) is (first == "tale")
    assert real.said == [] and not real._pending_riddle and borders(real) == ["FIRST", "LAST"]
    assert [m.role for m in real.dialogue.dialogue] == ["user", "assistant", "tool", "tool", "assistant"]
    assert "Only one mode" in real.dialogue.dialogue[3].content


@pytest.mark.parametrize("topic", ["magyar népmese", "magyar", "monda", "esti mese"])
def test_a_kind_of_tale_finds_a_prepared_one(conn, topic):  # noqa: F811
    conn.kids_asked = True
    assert enter(conn, "Olyat!", kind="tale", topic=topic).outline


@pytest.mark.parametrize("step", ["start", "remember"])
def test_a_broken_store_leaves_a_whole_turn(talk, step):
    real, b, say = talk
    real.kids_asked, start_quiz = True, quiz.start

    def broken(*args, **kwargs):
        if step == "start":
            raise OSError
        text, commit = start_quiz(*args, **kwargs)
        return text, humor.PickCommit(commit.activate, Mock(side_effect=OSError), commit.item)
    with patch.object(quiz, "start", broken):
        say("Kvízeset.", [("start_mode", dict(kind="quiz"))])
    assert len(real.said) == 1 and borders(real) == ["FIRST", "LAST"] and (real.said[0] == entry.FAILED) is (step == "start")


def test_an_aborted_tale_is_not_marked_as_told(talk):
    real, b, say = talk
    real.kids_asked, prepare, told = True, entry.plan, []

    def aborted(*args):
        real.client_abort = True
        return replace(prepare(*args), remember=lambda: told.append(1))
    with patch.object(entry, "plan", aborted):
        say("Egy messét.", [("start_mode", dict(kind="tale"))])
    assert not told and not real.story_active


def test_a_lesson_inside_a_lesson_counts_the_turn_once(talk):
    real, b, say = talk
    say("Harmadikos vagyok, tanuljunk matekot!", "Mennyi hétszer nyolc?")
    turns = real.lesson.turns
    say("Inkább valami mást.", [("start_mode", dict(kind="lesson", topic="környezet"))], "Rendben.")
    assert real.lesson.turns == turns + 1 and "Tanuljunk:" not in str(real.lesson.log)
