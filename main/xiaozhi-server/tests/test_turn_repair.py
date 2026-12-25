"""The child goes on while the robot thinks. The recogniser's turns, startToChat() and the sending of sound are the real ones; clock, Azure and model are not."""
import asyncio
import json
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core import turn_stats
from tests.test_azure_stream_turns import load_stream
from tests.test_tts_multi import _import

_dialogue = _import("core.utils.dialogue")
Dialogue, Message = _dialogue.Dialogue, _dialogue.Message
_before = set(sys.modules)
with patch.dict(sys.modules):
    repair = _import("core.turn_repair")
    receive = _import("core.handle.receiveAudioHandle")
    send = _import("core.handle.sendAudioHandle")
    abort = _import("core.handle.abortHandle")
    early_start = _import("core.early_start")
    HANDLERS = {name: module for name, module in sys.modules.items() if name not in _before}

TICK, FRAME, real_sleep = 0.04, bytes(1280), asyncio.sleep


class Talk:
    """speech: (start, end, text or ""). reply: seconds from the question to the first sound."""

    def __init__(self, *speech, reply=2.0, tool=None, plain=True, on=True, at=None, noting=False):
        self.speech, self.reply, self.tool, self.at = speech, reply, tool, sorted((at or {}).items())
        self.now, self.asked, self.sent, self.ran, self.sounded, self.late = 0.0, [], [], [], [], set()
        self.stream = load_stream()
        self.stream.time.monotonic.side_effect = lambda: self.now
        self.stream.turn_repair = repair
        self.noted = []
        self.notes = NS(listens=lambda: True, overheard=lambda conn, text: self.noted.append(text))
        self.asr = self.stream.ASRProvider({"turn_end": {"repair": on, "overhear": noting}}, True)
        self.asr._start = lambda turn: setattr(turn, "stream", Mock())
        self.asr.handle_voice_stop = self.hand_over
        self.conn = conn = NS(
            session_id="test", asr=self.asr, asr_audio=[], client_listen_mode="auto", client_voice_stop=False, turn_t={}, stop_event=asyncio.Event(), config={}, headers={},
            websocket=NS(send=self.receive), logger=Mock(), active_riddle=None, sentence_id="s0", client_is_speaking=False, client_abort=False, client_aec=False, need_bind=False,
            max_output_size=0, close_after_chat=False, calling=False, conn_from_mqtt_gateway=False, dialogue=Dialogue(), executor=NS(submit=self.submit), chat=None,
            features={"emoji": False, "barge_in": True}, tts=NS(tts_audio_first_sentence=True), clear_queues=Mock(), last_activity_time=0, scope=None, device_id="d", turn_count=0)
        conn.reset_audio_states = conn.asr_audio.clear
        conn.clearSpeakStatus = lambda: setattr(conn, "client_is_speaking", False)
        self.plain = plain
        self.speaking = False  # Whether the check of a plain turn looks at the robot's own speech, as the real one does.
        self.tasks = []

    async def receive(self, message):
        if isinstance(message, str):
            message = json.loads(message)
            self.sent.append((round(self.now, 2), message["type"], message.get("state") or message.get("text")))
        else:
            self.sent.append((round(self.now, 2), "sound", self.conn.sentence_id))

    async def hand_over(self, conn, frames):
        await receive.startToChat(conn, self.asr._turn.fixed_text, spoken=True)

    def submit(self, chat, text, *, depth, speaker, current_sentence_id):
        self.tasks.append(asyncio.ensure_future(self.answer(text, current_sentence_id)))
        return Mock()

    async def answer(self, text, sid):
        conn, message = self.conn, Message(role="user", content=text)
        self.asked.append((round(self.now, 2), text))
        if not repair.starts(conn, sid):
            return
        repair.publish(conn, sid, message)
        if self.tool:
            await self.sleep(0.4)
            if sid != conn.sentence_id:
                return
            if not await repair.may_run(conn, sid, self.tool):
                return
            self.ran.append(self.tool)
        await self.sleep(self.reply - (0.4 if self.tool else 0))
        if sid != conn.sentence_id:
            return
        await send.sendAudioMessage(conn, send.SentenceType.FIRST, b"x", "Hű!", sid)
        if sid == conn.sentence_id and any(kind == "sound" and which == sid for _, kind, which in self.sent):
            conn.dialogue.put(Message(role="assistant", content="Hű!"))
            self.sounded.append((round(self.now, 2), text))

    async def sleep(self, seconds=0):
        end = self.now + seconds - 1e-6
        while self.now < end:
            await real_sleep(0)

    async def play(self, until):
        left = [part for part in self.speech if part[2]]
        while self.now < until:
            self.now = round(self.now + TICK, 2)
            while self.at and self.now >= self.at[0][0]:
                done = self.at.pop(0)[1](self)
                if asyncio.iscoroutine(done):
                    await done
            if not self.conn.stop_event.is_set():
                await receive.handleAudioMessage(self.conn, FRAME)
            while left and self.now >= left[0][0] + 0.3 and self.asr._turn:  # Azure hears the first word 0.3 s after it began.
                start, end, text = left[0]
                final = self.now >= end
                event = NS(result=NS(text=text if final else text.split()[0], reason="Success", offset=0, duration=1e10, no_match_details=None))
                self.asr._turn.result.update(event, final)
                if not final:
                    break
                left.pop(0)
            for _ in range(30):
                await real_sleep(0)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.asr.close()

    def run(self, until=12):
        self.conn.vad = NS(is_vad=lambda conn, frame: any(start <= self.now <= end for start, end, _ in self.speech))
        nothing = AsyncMock()
        clock = NS(monotonic=lambda: self.now, time=lambda: self.now)
        loop = Mock(wraps=asyncio, sleep=self.sleep)
        loop.TimeoutError, loop.create_task, loop.Event = asyncio.TimeoutError, asyncio.ensure_future, asyncio.Event
        with patch.dict(sys.modules, HANDLERS), patch.object(repair, "time", clock), patch.object(repair, "thread_adapter", self.notes), patch.object(repair, "asyncio", loop), patch.object(self.stream, "asyncio", loop), \
                patch.object(receive, "handle_user_intent", AsyncMock(return_value=False)), patch.object(receive.follow_up, "check", nothing), \
                patch.object(receive.routines, "check", nothing), patch.object(receive.board_offer, "check", nothing), patch.object(receive.portal_voice, "check", nothing), \
                patch.object(receive, "no_voice_close_connect", nothing), patch.object(send, "sendAudio", lambda conn, audios: conn.websocket.send(audios)), \
                patch.object(early_start, "plain", lambda conn, text: "speaking" if self.speaking and conn.client_is_speaking and not repair.waiting(conn) else "" if self.plain is True or text not in self.plain else self.plain[text] if isinstance(self.plain, dict) else "routed"):
            asyncio.run(self.play(until))
        return self

    @property
    def history(self):
        return [(m.role, m.content) for m in self.conn.dialogue.dialogue]

    def times(self, kind, what=None):
        return [at for at, k, w in self.sent if k == kind and what in (None, w)]


FIRST = (0.2, 1.0, "Képzeld tegnap.")
SECOND = "Elestem a biciklivel."
BOTH = f"{FIRST[2]} {SECOND}"


def test_a_quiet_wait_only_moves_the_start_to_the_first_sound():
    talk = Talk(FIRST).run()
    assert [text for _, text in talk.asked] == [FIRST[2]] and len(talk.sounded) == 1
    assert talk.times("tts", "start") == talk.times("sound") and talk.times("sound")[0] - talk.asked[0][0] < 2.1
    assert talk.times("stt")[0] < talk.times("tts", "start")[0] - 1.9


@pytest.mark.parametrize("reply", (0.0, 0.3, 0.9, 2.0, 4.5))
def test_without_a_voice_the_first_sound_is_not_later(reply):
    on, off = (Talk(FIRST, reply=reply, on=on).run() for on in (True, False))
    assert on.times("sound") == off.times("sound") != []


def test_both_halves_are_one_turn():
    talk = Talk(FIRST, (3.6, 4.6, SECOND)).run()
    assert [text for _, text in talk.sounded] == [BOTH]
    assert talk.history == [("user", BOTH), ("assistant", "Hű!")]
    assert talk.times("tts", "start") == talk.times("sound")


def test_two_continuations():
    talk = Talk(FIRST, (3.6, 4.6, SECOND), (7.0, 7.6, "És sírtam.")).run(until=16)
    assert talk.history == [("user", f"{BOTH} És sírtam."), ("assistant", "Hű!")]
    assert len(talk.sounded) == 1


@pytest.mark.parametrize("noise", [(3.6, 3.7), (4.6, 4.8), (3.8, 9.0)])
def test_noise_holds_the_reply_for_a_moment_only(noise):
    free, held = Talk(FIRST).run(), Talk(FIRST, (*noise, "")).run()
    assert held.history == free.history and len(held.asked) == 1
    assert 0 <= held.times("sound")[0] - free.times("sound")[0] <= 1.3


def test_the_child_begins_when_the_sound_begins():
    sound = Talk(FIRST).run().times("sound")[0]
    for shift in (-0.08, -0.04, 0, 0.04, 0.08):
        talk = Talk(FIRST, (round(sound + shift, 2), sound + 1, SECOND)).run()
        if shift <= 0:
            assert talk.history == [("user", BOTH), ("assistant", "Hű!")], shift
        else:  # The microphone is closed: as before.
            assert talk.history == [("user", FIRST[2]), ("assistant", "Hű!")], shift


def test_words_that_vanish_bring_the_first_half_back():
    def lose(talk):
        talk.asr._turn.result.partial = ""
        talk.speech = (FIRST,)
        talk.asr._turn.result.update = Mock()
    talk = Talk(FIRST, (3.6, 6.6, SECOND), at={4.4: lose}).run(until=16)
    assert talk.history == [("user", FIRST[2]), ("assistant", "Hű!")]
    assert [text for _, text in talk.asked] == [FIRST[2], FIRST[2]]


def test_a_tool_that_acts_closes_the_microphone_and_is_never_cut_off():
    talk, off = (Talk(FIRST, (3.6, 4.6, SECOND), tool="board_show", reply=4, on=on).run() for on in (True, False))
    assert talk.ran == ["board_show"] and talk.history == off.history == [("user", FIRST[2]), ("assistant", "Hű!")]
    assert talk.times("sound") == off.times("sound") and talk.times("tts", "start")[0] < 3.6


def test_two_tools_that_wait_for_the_same_silence_close_the_microphone_once():
    talk = Talk(FIRST, (3.0, 3.1, ""), tool="home_control", reply=4)
    real = repair.may_run

    async def two(conn, sid, name):
        return all(await asyncio.gather(real(conn, sid, name), real(conn, sid, "board_show")))
    with patch.object(repair, "may_run", two):
        talk.run()
    assert len(talk.times("tts", "start")) == 1 and talk.ran == ["home_control"] and len(talk.sounded) == 1


def test_a_television_does_not_silence_the_robot():
    talk = Talk(FIRST, *((3.0 + 3 * i, 4.0 + 3 * i, f"Most a hírek {i}.") for i in range(6))).run(until=22)
    assert talk.asked[2][1] == f"{FIRST[2]} Most a hírek 0. Most a hírek 1." and talk.sounded[0][1] == talk.asked[2][1]


def test_a_tool_that_only_reads_may_be_asked_again():
    talk = Talk(FIRST, (3.6, 4.6, SECOND), tool="get_weather").run()
    assert talk.history == [("user", BOTH), ("assistant", "Hű!")]


def test_a_tool_that_has_not_begun_never_runs():
    talk = Talk(FIRST, (2.8, 4.6, SECOND), tool="home_control").run()
    assert talk.ran == ["home_control"] and talk.history == [("user", BOTH), ("assistant", "Hű!")]  # Once, for the whole request.


def test_a_second_half_that_stands_by_itself():
    talk = Talk(FIRST, (3.6, 4.6, "Játsszunk kvízt!"), plain=("Játsszunk kvízt!",)).run()
    assert [text for _, text in talk.sounded] == ["Játsszunk kvízt!"]


def test_a_routed_turn_is_not_held():
    talk = Talk(FIRST, (3.6, 4.6, SECOND), plain=(FIRST[2],)).run()
    assert talk.times("tts", "start")[0] == talk.times("stt")[0] and [text for _, text in talk.sounded] == [FIRST[2]]


def test_switched_off_everything_is_as_before():
    talk = Talk(FIRST, (3.6, 4.6, SECOND), on=False).run()
    assert talk.times("tts", "start")[0] == talk.times("stt")[0] and talk.history == [("user", FIRST[2]), ("assistant", "Hű!")]


def test_the_robot_leaves_while_the_reply_is_held():
    talk = Talk(FIRST, (4.4, 6.0, SECOND), at={4.6: lambda talk: talk.conn.stop_event.set()}).run()
    assert not talk.times("sound") and not talk.sounded and all(task.done() for task in talk.tasks)


def test_an_abort_while_the_child_goes_on_forgets_both():
    async def stop(talk):
        await abort.handleAbortMessage(talk.conn)
        talk.conn.asr_audio.clear()
    talk = Talk(FIRST, (3.6, 4.6, SECOND), at={4.2: stop}).run()
    assert [text for _, text in talk.asked] == [FIRST[2], SECOND]  # What is said after the abort is a turn of its own.


@pytest.mark.parametrize("text", ["Hahó!", "Hahó, ott vagy?", "Robi?", "Nem hallasz?", "Halló, Robi, ott vagy?"])
def test_a_child_that_only_waits_does_not_hold_up_the_reply(text):
    talk, free = Talk(FIRST, (3.4, 4.4, text)).run(), Talk(FIRST).run()
    assert talk.history == [("user", FIRST[2]), ("assistant", "Hű!")]
    assert talk.times("sound")[0] - free.times("sound")[0] <= (3.2 if text.startswith("Nem") else 0.3)  # "Nem ..." may be the start of anything.


def test_waiting_words_while_the_model_is_slow_are_no_turn():
    talk = Talk(FIRST, (3.4, 4.0, "Hahó, ott vagy?"), reply=6).run(until=16)
    assert [text for _, text in talk.asked] == [FIRST[2]] and len(talk.sounded) == 1


def test_waiting_words_are_not_the_story():
    assert not any(map(repair.impatient, ("", "Ott voltunk.", "Hallod, elestem!", "Hahó, elestem!", "Robi, mesélj!")))


# --- Nothing is lost on the way (found in the review) ---------------------------------------------------------------------

def with_rest(text, seconds=0.0):
    async def rest(turn, frames):
        for _ in range(round(seconds / TICK)):
            await real_sleep(0)
        return ("Success", text, text, 0, 0) if text else ("NoMatch", "", "", 0, 0)
    return rest


def test_words_that_come_only_from_rest_are_joined():
    def fail(talk):
        talk.asr._rest_recognize = with_rest(SECOND)
        talk.asr._turn.result.failed = True
        talk.conn.client_voice_stop = True
    talk = Talk(FIRST, (3.6, 4.6, ""), at={4.8: fail}, reply=8).run(until=20)
    assert talk.history == [("user", BOTH), ("assistant", "Hű!")]


def test_words_that_come_only_when_the_stream_closes_are_joined():
    talk = Talk(FIRST, (3.6, 4.2, ""), reply=8)
    close = talk.asr._close_input

    def closed(turn):
        close(turn)
        if talk.now > 4:
            turn.result.update(NS(result=NS(text=SECOND, reason="Success", offset=0, duration=1e10, no_match_details=None)), True)
    talk.asr._close_input = closed
    assert talk.run(until=20).history == [("user", BOTH), ("assistant", "Hű!")]


def lost_on_the_way(talk):
    async def hand_over(conn, frames, real=talk.asr.handle_voice_stop):
        if not talk.asked:
            await real(conn, frames)
    talk.asr.handle_voice_stop = hand_over


def dropped(talk):
    talk.at.append((4.4, lambda talk: (talk.conn.asr_audio.clear(), talk.asr.stop_ws_connection(), setattr(talk, "speech", (FIRST,)))))


def broken(talk):
    talk.conn.clear_queues = Mock(side_effect=[RuntimeError, *[None] * 9])
    talk.speech = (FIRST, (3.6, 4.6, SECOND))


@pytest.mark.parametrize("fault, answered", [(lost_on_the_way, FIRST[2]), (dropped, FIRST[2]), (broken, BOTH)])
def test_a_cancelled_first_half_is_always_answered(fault, answered):
    talk = Talk(FIRST, (3.6, 5.0, SECOND))
    fault(talk)
    talk.run(until=20)
    assert talk.history == [("user", answered), ("assistant", "Hű!")] and len(talk.sounded) == 1


def test_a_robot_that_seems_to_speak_loses_no_first_half():
    talk = Talk(FIRST)
    broken(talk)
    talk.speaking = True
    assert talk.run(until=20).history == [("user", BOTH), ("assistant", "Hű!")]


def test_a_reply_that_never_comes_does_not_swallow_the_question_about_it():
    talk = Talk(FIRST, (25, 25.8, "Hahó, ott vagy?"))
    real = talk.answer

    async def answer(text, sid):
        if text == FIRST[2]:  # Its worker has died.
            talk.asked.append((talk.now, text))
        else:
            await real(text, sid)
    talk.answer = answer
    assert [text for _, text in talk.run(until=32).sounded] == ["Hahó, ott vagy?"]


def test_a_question_that_comes_too_late_does_not_stop_the_reply():
    async def rest(turn, frames):
        for _ in range(125):  # Nothing else moves the clock meanwhile.
            talk.now = round(talk.now + TICK, 2)
            for _ in range(30):
                await real_sleep(0)
        return "Success", "Hahó, ott vagy?", "Hahó, ott vagy?", 0, 0

    def fail(talk):
        talk.asr._rest_recognize = rest
        talk.asr._turn.result.failed = True
        talk.conn.client_voice_stop = True
    talk = Talk(FIRST, (3.0, 3.8, ""), at={4.0: fail}, reply=4)
    talk.run(until=20)
    assert talk.history == [("user", FIRST[2]), ("assistant", "Hű!")] and not talk.times("tts", "stop")


def test_an_abort_before_the_question_is_asked_still_closes_the_microphone():
    talk = Talk(FIRST)
    send_on = talk.conn.websocket.send

    async def sending(message):
        await send_on(message)
        if isinstance(message, str) and '"stt"' in message:
            await abort.handleAbortMessage(talk.conn)
    talk.conn.websocket.send = sending
    talk.run()
    assert len(talk.times("tts", "start")) == 1 and talk.times("tts", "start")[0] <= talk.times("sound")[0]


def test_words_wrapped_with_a_speaker_are_joined():
    conn = NS(_held_turn=repair.Held("A", None, sid="1", cancelled=True, expects="B"), logger=Mock())
    with patch.object(repair, "_alone", return_value=False):
        assert json.loads(repair.take(conn, '{"speaker": "X", "content": "B"}')) == dict(speaker="X", content="A B")


def test_a_check_that_fails_loses_no_words():
    conn = NS(_held_turn=repair.Held("A", None, sid="1", cancelled=True, expects="B"), logger=Mock())
    with patch.dict(sys.modules, HANDLERS), patch.object(early_start, "plain", side_effect=RuntimeError):
        assert repair.take(conn, "B") == "A B"


def test_a_lesson_or_game_that_has_begun_is_not_joined():
    for why in ("lesson", "game", "question"):
        talk = Talk(FIRST, (3.6, 4.6, SECOND), at={3.0: lambda talk: setattr(talk, "plain", {FIRST[2]: why})}).run()
        assert [text for _, text in talk.asked] == [FIRST[2], SECOND], why


# --- More time for somebody who was cut off, and the numbers ---------------------------------------------------------------

def test_the_waits_grow_after_a_cut_off_and_come_back():
    talk = Talk()
    asr, said = talk.asr, lambda cut, text="Elestem.": asr._learn(NS(conn=talk.conn, situation="talk", kind="telling", last_voice=0, started=1.7), text, cut)
    asr.adapt, asr.isolated = True, True
    wait = lambda text: asr._judge(NS(conn=talk.conn, judged=(), situation="", aside=False), text)[0]
    usual = {text: wait(text) for text in ("Tegnap elestem.", "Mennyi az idő?", "Állj!", "Várj!")}
    seen = []
    for cut in (True, True, True, True) + (False,) * 9:
        said(cut)
        seen.append(round(asr.patience, 2))
    assert seen == [1.3, 1.69, 1.8, 1.8, 1.8, 1.8, 1.38, 1.38, 1.38, 1.07, 1.07, 1.07, 1.0]
    said(True)
    assert wait("Tegnap elestem.") == round(usual["Tegnap elestem."] * 1.3) and wait("Mennyi az idő?") == round(usual["Mennyi az idő?"] * 1.3)
    assert wait("Állj!") == usual["Állj!"] and wait("Várj!") == usual["Várj!"]
    asr.adapt = False
    assert wait("Tegnap elestem.") == usual["Tegnap elestem."]


@pytest.fixture
def stats(tmp_path, monkeypatch):
    stats = turn_stats
    monkeypatch.setattr(stats, "PATH", str(tmp_path / "turn_stats.json"))
    stats.reset_cache()
    yield stats
    stats.reset_cache()


def test_the_numbers(stats, tmp_path):
    for talk in (Talk(FIRST, (3.6, 4.6, SECOND)), Talk(FIRST, (3.4, 4.4, "Hahó, ott vagy?")), Talk(FIRST, (3.6, 4.6, SECOND), tool="board_show")):
        talk.stream.turn_stats = stats
        talk.conn.scope = NS(household="home", legacy=True)
        talk.run()
    row = json.loads((tmp_path / "turn_stats.json").read_text())["home"]["counts"]
    assert {field: sum(r[field] for r in row.values()) for field in ("turns", "cut", "joined")} == dict(turns=4, cut=1, joined=1)
    assert sum(map(sum, (r["pauses"] for r in row.values()))) == 1
    assert "Képzeld" not in (tmp_path / "turn_stats.json").read_text()
    stats.reset_cache()
    assert stats.read("home")["counts"] == row and stats.read("other")["counts"] == {}
    stats.reset("home")
    stats.reset_cache()
    assert stats.read("home")["counts"] == {}


def test_waiting_words_stand_between_no_two_halves(stats):
    talk = Talk(FIRST, (3.4, 4.0, "Hahó, ott vagy?"), (7.4, 8.2, SECOND), reply=9)
    talk.stream.turn_stats, talk.conn.scope = stats, NS(household="home", legacy=True)
    talk.run(until=22)
    rows = stats.read("home")["counts"]
    assert sum(r["cut"] for r in rows.values()) == 1 and sum(r["turns"] for r in rows.values()) == 2
    (cut,) = (r for r in rows.values() if r["cut"])
    assert cut["pauses"] == [0, 0, 0, 0, 1]  # 6.4 s after the first half, not 3.4 s after the waiting words.


def test_a_damaged_file_costs_nothing(stats, tmp_path):
    for content in ("", "[]", '{"home": 3}', '{"home": {"counts": {"talk/telling": {"turns": "x"}}}}'):
        (tmp_path / "turn_stats.json").write_text(content)
        stats.reset_cache()
        stats.add("home", "talk", "telling", "turns", pause=1.2)
        assert stats.read("home")["counts"]["talk/telling"] == dict(turns=1, cut=0, joined=0, slow=0, pauses=[0, 1, 0, 0, 0])


def test_a_demo_user_is_not_counted(stats):
    talk = Talk(FIRST)
    talk.stream.turn_stats, talk.asr.isolated = stats, True
    talk.asr._learn(NS(conn=talk.conn, situation="talk", kind="telling", last_voice=0, started=1), "Elestem.", False)
    assert stats._data in (None, {})


# --- `overhear`: the words are only noted ------------------------------------------------------------------------------

def test_what_the_child_adds_is_noted_and_the_reply_goes_on():
    talk = Talk(FIRST, (3.0, 3.6, SECOND), reply=4, noting=True).run()
    assert [text for _, text in talk.asked] == [FIRST[2]] and talk.noted == [SECOND]  # `repair` is on too, and does not count.
    assert len(talk.sounded) == 1 and talk.history == [("user", FIRST[2]), ("assistant", "Hű!")]
    assert len(talk.times("tts", "start")) == 1 and talk.times("tts", "start")[0] >= 5


def test_a_reply_that_is_ready_waits_a_second_at_most_and_the_words_so_far_are_noted():
    quiet = Talk(FIRST, noting=True).run().sounded[0][0]
    talk = Talk(FIRST, (quiet - 0.6, quiet + 4, SECOND), noting=True).run()
    assert quiet + 0.8 <= talk.sounded[0][0] <= quiet + 1.2
    assert talk.noted == [SECOND.split()[0]] and len(talk.asked) == 1


def test_noise_and_waiting_words_are_not_noted():
    for words in ("", "Hahó, ott vagy?"):
        talk = Talk(FIRST, (3.0, 3.6, words), reply=4, noting=True).run()
        assert not talk.noted and len(talk.asked) == len(talk.sounded) == 1


def test_a_tool_goes_on_while_the_child_speaks():
    alone = Talk(FIRST, tool="self_bag_magic", reply=4, noting=True).run()
    talk = Talk(FIRST, (3.0, 3.6, SECOND), tool="self_bag_magic", reply=4, noting=True).run()
    assert talk.ran == alone.ran == ["self_bag_magic"] and talk.noted == [SECOND] and len(talk.sounded) == 1


def test_after_the_reply_the_child_is_a_turn_again():
    talk = Talk(FIRST, (6.0, 6.8, SECOND), noting=True)
    talk.at = [(5.5, lambda t: t.conn.clearSpeakStatus())]
    talk.run()
    assert [text for _, text in talk.asked] == [FIRST[2], SECOND] and not talk.noted


def test_words_beside_a_reply_that_was_dropped_or_never_comes_are_a_turn():
    async def button(talk):
        await abort.handleAbortMessage(talk.conn)

    assert [text for _, text in Talk(FIRST, (3.0, 4.0, SECOND), reply=9, noting=True, at={3.5: button}).run().asked] == [FIRST[2], SECOND]
    talk = Talk(FIRST, (24.0, 25.0, SECOND), reply=90, noting=True).run(28)
    assert [text for _, text in talk.asked] == [FIRST[2], SECOND] and not talk.noted


def test_without_the_thread_nothing_is_held():
    talk = Talk(FIRST, on=False, noting=True)
    talk.notes.listens = lambda: False
    talk.run()
    assert talk.times("tts", "start")[0] < talk.sounded[0][0] - 1 and not talk.noted
