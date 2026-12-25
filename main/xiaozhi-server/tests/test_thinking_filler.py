"""The wait for the model: thinking eyes from the start, one fitting phrase after 4 s, and nothing of it left behind."""
import asyncio
import json
import sys
import threading
import time
from dataclasses import replace
from queue import Queue
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.kids import lines
from core.utils import humor, textUtils, thinking_look
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import play, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import LEGS, conn, live  # noqa: F401 (fixtures)
from tests.test_learning_lesson import scope  # noqa: F401 (fixture)


def forget(loaded):
    """After patch.dict(sys.modules): the packages forget the modules that are gone, too. Otherwise the next test file gets two copies of one module."""
    for name, module in loaded.items():
        package, _, leaf = name.rpartition(".")
        if name not in sys.modules and vars(loaded.get(package, sys)).get(leaf) is module:
            delattr(loaded[package], leaf)


with patch.dict(sys.modules), patch("config.logger.setup_logging"):  # The log needs a configuration file.
    from core import thinking_filler
    from core.handle import abortHandle, sendAudioHandle
    from core.providers.tts import azure  # noqa: F401 (installs the emotion of a sentence)
    _loaded = dict(sys.modules)
forget(_loaded)


def player(**known):
    return NS(**{**dict(config={}, features={}, sentence_id="s", session_id="x", client_abort=False, turn_count=1, story_active=False,
                        active_riddle=None, lesson=None, logger=Mock(), websocket=NS(send=AsyncMock()), tts=NS(tts_text_queue=Queue()),
                        clearSpeakStatus=Mock(), clear_queues=Mock(), close_after_chat=False), **known})


def emotions(here):
    sent = [json.loads(call.args[0]) for call in here.websocket.send.await_args_list]
    return [m["emotion"] for m in sent if m["type"] == "llm"]


def armed(here, query=""):
    """What runs when the 4 seconds are over."""
    with patch.object(thinking_filler.threading, "Timer") as timer:
        thinking_filler.arm(here, here.sentence_id, query, thinking_filler.tale_goes_on(here, query))
    assert timer.call_args.args[0] == 4
    return lambda: timer.call_args.args[1](*timer.call_args.kwargs["args"])


def fire(here, query=""):
    armed(here, query)()
    queue = here.tts.tts_text_queue
    return queue.get_nowait().content_detail.strip() if not queue.empty() else None


async def sent():
    for _ in range(5):  # conftest makes every sleep one step of the loop.
        await asyncio.sleep(0)


async def waiting(here):
    here.loop = asyncio.get_running_loop()
    thinking_look.start(here, here.sentence_id)
    await sent()


@pytest.mark.parametrize("since, delay", [(1.0, 3.5), (0.7, 3.8), (2.6, 2.5), (4.6, 2.5), (60, 4.0), (None, 4.0)])
def test_the_silence_since_the_last_word_counts(since, delay):
    here = player(turn_t={} if since is None else dict(speech_end=time.monotonic() - since))
    with patch.object(thinking_filler.threading, "Timer") as timer:
        thinking_filler.arm(here, "s", "Miért kék az ég?")
    assert timer.call_args.args[0] == pytest.approx(delay, abs=0.05)


# --- The phrase ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("known, query, key", [
    (dict(), "Miért kék az ég?", "filler"), (dict(), None, "filler"),
    (dict(active_riddle=humor.Riddle(LEGS, time.monotonic())), "Rajzolj egy kutyát!", "filler.game"),
    (dict(story_active=True, tale_turn=0), "Folytasd!", "filler.tale"), (dict(story_active=True, tale_turn=0), "Folytasd a mesét!", "filler.tale"),
    (dict(story_active=True), "Folytasd!", "filler"), (dict(story_active=True, tale_turn=0), "Mesélek még valamit: meghalt a kutyám.", "filler"),
    (dict(story_active=True, tale_turn=0), "Ne folytasd a mesét!", "filler"),
    (dict(), "Mesélj a Holdról!", "filler"), (dict(), "Mesélj magadról!", "filler"), (dict(), "Mesélj!", "filler.tale"),
    (dict(story_active=True, tale_turn=0), "Mesélj még!", "filler.tale"), (dict(), "Mondj egy mesét!", "filler.tale"), (dict(), "Mesélnél nekem?", "filler.tale"),
    (dict(), "Rajzolnál egy házat?", "filler.draw"), (dict(), "Kérek egy szép rajzot!", "filler.draw"),
    (dict(), "Rajzolj egy kutyát!", "filler.draw"), (dict(lesson=NS(teaching=True, ending=False)), "Kész vagyok", "filler.learn"),
    (dict(lesson=NS(teaching=True, ending=False)), "Rajzold le!", "filler.draw"), (dict(lesson=NS(teaching=True, ending=True)), "Kész vagyok", "filler")])
def test_the_phrase_fits_the_moment(known, query, key):
    if riddle := known.get("active_riddle"):  # Made when the tests were collected: in a long run it has expired by now.
        known = {**known, "active_riddle": replace(riddle, started=time.monotonic())}
    assert fire(player(**known), query) in lines.catalog()[key]


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("query", [
    "Nem kérek mesét!", "Nem szeretem a meséket.", "Elég a meséből!", "Mesélek neked valamit: meghalt a kutyám.", "Ne rajzolj többet!",
    "Nem akarok rajzolni.", "Rajzoltam egy kutyát, de elszakadt.", "Mesélj, miért halt meg a nagypapa?", "Rajzold le, hogy meghalt a cicám!",
    "Mesélj egy mesét, mert szomorú vagyok!", "Rajzolj egy beteg nagymamát!", "Mesélj egy mesét a nagypapáról, aki meghalt!"])
def test_only_a_clear_request_is_playful(query, active):
    assert fire(player(story_active=active), query) in lines.catalog()["filler"]


def test_no_phrase_while_others_talk_to_each_other():
    assert fire(player(thread_quiet="s"), "Vigye el szombaton.") is None and fire(player(thread_quiet="older"), "Miért kék az ég?")


def test_no_phrase_twice_then_silence():
    here = player()
    said = [fire(here) for _ in range(6)]
    assert sorted(said[:4]) == sorted(lines.catalog()["filler"]) and said[4:] == [None, None]
    assert fire(here, "Rajzolj!") in lines.catalog()["filler.draw"]  # Another set has its own.
    assert fire(player())  # So has another conversation.


@pytest.mark.parametrize("change", [dict(client_abort=True), dict(sentence_id="newer"), dict(_humor_closed=True)])
def test_a_phrase_nobody_hears_is_not_used_up(change):
    here = player()
    for _ in range(5):
        late = armed(here)
        before = {key: getattr(here, key, False) for key in change}
        vars(here).update(change)
        late()
        vars(here).update(before)
    assert here.tts.tts_text_queue.empty() and all(fire(here) for _ in range(4))


def test_a_reply_that_came_first_keeps_the_phrase():
    here = player()
    late = armed(here)
    here._robot_filler["done"] = True
    late()
    assert here.tts.tts_text_queue.empty() and not hasattr(here, "kids_lines")


def test_closing_cancels_the_timer(talk):  # noqa: F811
    real, timer = talk[0], Mock()
    real.stop_event = None
    real._robot_filler = dict(sid=real.sentence_id, done=False, timer=timer)
    asyncio.run(real.close())
    timer.cancel.assert_called_once()
    assert real._robot_filler["done"]


@pytest.mark.parametrize("judged, shown", [("s", 1), (None, 0)])
def test_the_end_of_a_turn_shows_the_picture_of_a_judged_move(judged, shown):
    """The model said nothing after the filler, so no sentence of its own can bring the picture."""
    async def run():
        here = player(_turn_lock=threading.Lock(), kids_judged=(judged, "Eltaláltad!"), _pending_board=("s", [{"op": "clear"}]))
        phrase = textUtils.get_string_no_punctuation_or_emoji(fire(here))
        with patch.object(sendAudioHandle.kids_boards, "publish") as publish, patch.object(sendAudioHandle, "_wait_for_audio_completion", AsyncMock()):
            await sendAudioHandle.send_tts_message(here, "sentence_start", phrase)
            assert thinking_filler.only(here, "s") and not thinking_filler.only(here, "other")
            await sendAudioHandle.send_tts_message(here, "stop")
        assert publish.call_count == shown
    asyncio.run(run())


# --- A bag that does not answer ---------------------------------------------------------------------------------------------

def slow_bag(here, name, before=lambda: None, **change):
    """What is said when both timers ring while the tool still runs, and then when they ring too late."""
    timers = []

    def timer(delay, run, args):
        timers.append((delay, Mock(ring=lambda: run(*args))))
        return timers[-1][1]

    async def work():
        before()
        vars(here).update(change)
        for _, one in timers[1:]:
            one.ring()
        return None

    with patch.object(thinking_filler.threading, "Timer", timer):
        thinking_filler.arm(here, "s", "Tedd fel az autót!")
        asyncio.run(thinking_filler.during(here, "s", dict(name=name, arguments="{}"), work()))
        queue, said = here.tts.tts_text_queue, []
        while not queue.empty():
            said.append(queue.get_nowait().content_detail.strip())
        for _, one in timers[1:]:
            one.ring()
    assert queue.empty() and all(one.cancel.called for _, one in timers[1:])
    return [delay for delay, _ in timers[1:]], said


def test_a_bag_that_does_not_answer_is_not_met_with_silence():
    here = player()
    delays, said = slow_bag(here, "self_bag_show_anim", lambda: fire_now(here))
    assert delays == [15.0, 35.0] and len(set(said)) == 3 and set(said[1:]) <= set(lines.catalog()["filler.slow"])
    assert here._robot_filler["phrase"] == " ".join(said) and here._robot_filler["filler_end"] == len(" ".join(said))


def fire_now(here):
    running = here._robot_filler["running"]
    entry, running[0] = running[0], (time.monotonic() - 3, True)
    thinking_filler._fire(here, here._robot_filler)
    running[0] = entry


def test_it_is_said_after_a_sentence_of_the_model_too():
    here = player()
    dto = thinking_filler.TTSMessageDTO(sentence_id="s", sentence_type=thinking_filler.SentenceType.MIDDLE,
                                        content_type=thinking_filler.ContentType.TEXT, content_detail="Jön az autó!")
    _, said = slow_bag(here, "self_bag_magic", lambda: here.tts.tts_text_queue.put(dto))
    assert said[0] == "Jön az autó!" and len(said) == 3


@pytest.mark.parametrize("name, change", [("self_bag_magic", dict(client_abort=True)), ("self_bag_magic", dict(sentence_id="newer")), ("home_control", {})])
def test_no_word_about_a_slow_bag(name, change):
    assert slow_bag(player(), name, **change)[1] == []


# --- The eyes ------------------------------------------------------------------------------------------------------------

def test_the_look_lasts_through_the_filler_and_ends_with_the_first_real_sentence():
    async def run():
        here = player()
        await waiting(here)
        phrase = textUtils.get_string_no_punctuation_or_emoji(fire(here))
        for part in phrase.split(", "):  # The voice may split it there.
            await sendAudioHandle.send_tts_message(here, "sentence_start", part)
        assert emotions(here) == ["thinking"]
        await sendAudioHandle.send_tts_message(here, "sentence_start", "Kezdjük a kvízt")
        await sendAudioHandle.send_tts_message(here, "sentence_start", "Hány lába van")
        assert emotions(here) == ["thinking", "neutral"]
    for _ in range(4):
        asyncio.run(run())


@pytest.mark.parametrize("own", ["reply", "sentence"])
def test_the_reply_s_own_emotion_is_the_end(own):
    async def run():
        here = player()
        await waiting(here)
        if own == "reply":
            await textUtils.get_emotion(here, "Szia!")
        else:
            here._robot_emotions = {"Szia": "😂"}
        await sendAudioHandle.send_tts_message(here, "sentence_start", "Szia")
        assert emotions(here) == ["thinking", "happy" if own == "reply" else "funny"]
    asyncio.run(run())


@pytest.mark.parametrize("end", ["silent", "aborted"])
def test_a_turn_without_a_sentence_ends_the_look(end):
    async def run():
        here = player()
        await waiting(here)
        if end == "silent":
            await sendAudioHandle.send_tts_message(here, "stop")
        else:
            await abortHandle.handleAbortMessage(here)
        assert emotions(here) == ["thinking", "neutral"]
    with patch.object(abortHandle, "voiceid"), patch.object(abortHandle.board.hub, "interrupt"):
        asyncio.run(run())


@pytest.mark.parametrize("known", [dict(features={"emoji": False}), dict(client_abort=True)])
def test_no_look(known):
    async def run():
        here = player(**known)
        await waiting(here)
        assert emotions(here) == []
    asyncio.run(run())


def test_a_late_look_of_an_older_turn_is_dropped():
    async def run():
        here = player(loop=asyncio.get_running_loop())
        thinking_look.start(here, "s")
        here.sentence_id = "newer"
        await sent()
        assert emotions(here) == []
    asyncio.run(run())


def test_in_real_turns(talk, monkeypatch):  # noqa: F811
    real, b, say = talk
    b.subscribe()
    monkeypatch.setitem(type(real).chat.__globals__, "textUtils", textUtils)
    real.features, real.websocket, real.kids_asked = {}, NS(send=AsyncMock()), True
    say("Miért kék az ég?", "A fény miatt.")
    assert emotions(real) == ["thinking", "happy"]
    real.websocket.send.reset_mock()
    say("Három egy sorbant!", [("start_mode", dict(kind="tic_tac_toe"))])
    assert emotions(real) == ["thinking"] and real.thinking_look
    asyncio.run(sendAudioHandle.send_tts_message(real, "sentence_start", real.said[0]))
    assert emotions(real) == ["thinking", "neutral"]
    play(real)
    real.websocket.send.reset_mock()
    say("B2")  # Answered by the server.
    assert emotions(real) == []
    say("Valami királyfisat!", [("start_mode", dict(kind="tale"))], "Egyszer volt.")
    for text, looks in (("Folytasd!", []), ("Folytasd a mesét!", []), ("Mondj egy másik mesét!", ["thinking"]), ("És aztán?", []),
                        ("Mesélek neked valamit.", ["thinking"]), ("Mesélek még valamit.", ["thinking"])):
        real.websocket.send.reset_mock()
        say(text, "Jó.")
        assert emotions(real) == [*looks, "happy"], text
