"""The thread of a conversation in this server (core/thread_adapter.py): nothing changes without the switch, and what the hooks do with it."""
import asyncio
import json
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import early_start, thread_adapter, thread_settings, usage_machine
from core.admin.server import create_app
from core.thread_note import Thread, note as notes
from core.utils import llm_request, turn_record
from core.utils.history_store import HistoryStore
from tests.test_admin_api import GUARD, Client
from tests.test_barge_in import turn  # noqa: F401  a fixture
from tests.test_early_draft import Model, chat, conn  # noqa: F401  conn is a fixture
from tests.test_thread_core import ASKED, QUEEN, kept, row


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    thread_settings.reset_cache()
    thread_adapter._left.clear()
    yield
    thread_settings.reset_cache()
    thread_adapter._left.clear()


class Keeping(Model):
    """Answers the child as Model does, and the keeper with a note. gate: the keeper's words wait for it."""
    can_mark = True

    def __init__(self, note=None, gate=None):
        super().__init__()
        self.answer, self.wait, self.kept, self.asked = json.dumps(note or kept()), gate, [], threading.Event()

    def response_with_functions(self, session_id, messages, functions=None, purpose=None):
        return super().response_with_functions(session_id, messages, functions)

    def response(self, session_id, messages, purpose=None):
        assert purpose == "thread"
        self.kept.append(messages)
        self.asked.set()
        if self.wait:
            assert self.wait.wait(5)
        yield self.answer


def settle(conn):  # noqa: F811
    for thread in [t for t in threading.enumerate() if t.name == "thread-note"]:
        thread.join(5)
    return conn.thread_note.note if conn.thread_note else None


def play(conn, text, model=None):  # noqa: F811
    """One turn as startToChat() does it."""
    conn.llm = model or conn.llm
    chat(conn, text)
    thread_adapter.after(conn, "parent")


def holding(note):
    thread = Thread()
    thread._note = note
    return thread


@pytest.fixture
def talk(conn):  # noqa: F811
    conn.device_id, conn.scope, conn.stop_event = "02:00:00:00:00:01", None, threading.Event()
    conn.close_after_chat = conn.lesson = conn.story_active = conn.kids_question = False
    conn.thread_note = conn.thread_late = conn.active_riddle = None
    conn.dialogue.dialogue = conn.dialogue.dialogue[:1]
    return conn


def last_request(conn):  # noqa: F811
    return conn.llm.calls[-1][0]["content"]


OPEN = notes.Note(wishes=(ASKED,), words=("Panni táskája",), question="Melyik táskára?", unclear=1, thought="Még vár.")


def test_off_is_the_same_request_letter_by_letter(talk):
    """Also with a note from before the switch went off, only watching, and with a broken module."""
    first = talk.dialogue.dialogue[:1]

    def requests():
        talk.dialogue.dialogue, talk.llm = first[:], Keeping()
        for text in ("Tegyél fel egy képet!", "A királynőt."):
            talk.thread_note = holding(OPEN)
            play(talk, text)
            settle(talk)
        return [json.dumps(call, ensure_ascii=False) for call in talk.llm.calls]

    with patch.object(llm_request, "thread_adapter", NS(block=lambda *_: "", may_be_quiet=lambda *_: False)):  # as if there were no such module
        before = requests()
    assert len(before) == 2
    for mode in ("off", "watch"):
        thread_settings.store(mode)
        assert requests() == before, mode
        assert bool(talk.llm.kept) is (mode == "watch")
        talk.thread_note = holding(OPEN)
        assert thread_adapter.phrases(talk) == () and thread_adapter.heard(talk, "Panni táskájára.") == ""
    thread_settings.store("on")
    assert requests() != before
    with patch.object(notes, "block", side_effect=RuntimeError):
        assert requests() == before


def test_the_next_answer_reads_what_the_keeper_wrote(talk):
    thread_settings.store("on")
    play(talk, "Tegyél fel egy alvó királynőt!", Keeping(kept("yes", dict(want="alvó királynő", missing="melyik táskára", kind="bag", asked="Tegyél fel egy"), words=["Panni táskája"])))
    assert "<thread>" not in last_request(talk)
    assert settle(talk).wishes[0].missing == "melyik táskára" and thread_adapter.phrases(talk) == ("Panni táskája",)
    asked = talk.llm.kept[0][-1]["content"]
    assert "Child: Tegyél fel egy alvó királynőt!" in asked and "Robi: Szia, itt vagyok." in asked and len(talk.llm.kept[0]) == 2
    play(talk, "Panniéra.")
    assert "Still missing: melyik táskára" in last_request(talk)


def test_the_early_start_and_chat_send_the_same_note(talk):
    """The keeper ends between the two: this turn keeps the note it began with, the next one has the new."""
    thread_settings.store("on")
    talk.llm = Keeping()
    talk.thread_note = holding(notes.Note(wishes=(ASKED,)))
    thread_adapter.heard(talk, "Tegnap elestem.")
    early_start.start(talk, "Tegnap elestem.")
    talk.thread_note._note = notes.Note(wishes=(QUEEN,))
    play(talk, "Tegnap elestem.")
    assert len(talk.llm.calls) == 1 and "melyik táskára" in last_request(talk)
    settle(talk)
    talk.thread_note._note = notes.Note(wishes=(QUEEN,))
    play(talk, "És fáj.")
    assert QUEEN.want in last_request(talk)


def test_the_loop_never_waits_for_the_keeper(talk):
    thread_settings.store("on")
    gate = threading.Event()
    began = time.monotonic()
    play(talk, "Tegyél fel egy képet!", Keeping(kept("yes", dict(want="kép", asked="Tegyél fel")), gate))
    assert talk.llm.asked.wait(5)
    thread_adapter.heard(talk, "Egy")
    assert time.monotonic() - began < 2  # the gate is still closed
    gate.set()
    assert settle(talk).wishes == ()
    play(talk, "Egy kutyásat!", Keeping(kept("yes", dict(want="kutyás kép", asked="Egy kutyásat"))))
    assert settle(talk).wishes[0].want == "kutyás kép" and "Tegyél fel egy képet!" in talk.llm.kept[0][-1]["content"]


def test_the_result_of_a_tool_reaches_the_note(talk):
    thread_settings.store("on")
    talk.thread_note, talk.sentence_id = holding(notes.Note(wishes=(QUEEN,))), "parent"
    result = (NS(result="true", response=None, action=NS(name="REQLLM")), dict(name="self_bag_show_anim", arguments='{"anim": "alvó királynő"}'))
    thread_adapter.tools(talk, "another turn", [result])
    assert talk.thread_note.note.wishes == (QUEEN,)
    thread_adapter.tools(talk, "parent", [result])
    assert talk.thread_note.note.wishes[0].state == "done"


def test_near_the_limit_nobody_is_asked(talk):
    thread_settings.store("on")
    talk.llm = Keeping()
    talk.llm.spare = lambda calls: False
    play(talk, "Tegyél fel egy képet!")
    settle(talk)
    assert not talk.llm.kept and len(talk.llm.calls) == 1


@pytest.mark.parametrize("text", ["Szia!", "Halkabban!", "Köszi szépen."])
def test_nothing_to_keep_asks_nobody(talk, text):
    thread_settings.store("on")
    play(talk, text, Keeping())
    settle(talk)
    assert not talk.llm.kept


@pytest.mark.parametrize("where", [dict(lesson=object()), dict(story_active=True), dict(kids_question="q")])
def test_games_lessons_and_tales_are_left_alone(talk, where):
    thread_settings.store("on")
    talk.llm, talk.thread_note = Keeping(), holding(OPEN)
    for name, value in where.items():
        setattr(talk, name, value)
    assert thread_adapter.block(talk, "") == "" and thread_adapter.phrases(talk) == () and thread_adapter.heard(talk, "Panni táskájára.") == ""
    talk.dialogue.put(NS(role="user", content="a kettő", is_temporary=False, tool_calls=None))
    talk.dialogue.put(NS(role="assistant", content="Jó!", is_temporary=False, tool_calls=None))
    talk.sentence_id = "parent"
    thread_adapter.after(talk, "parent")
    settle(talk)
    assert not talk.llm.kept


def test_the_note_waits_for_the_same_robot_only(talk):
    thread_settings.store("on")
    talk.thread_note = holding(notes.Note(wishes=(QUEEN,)))
    thread_adapter.leave(talk)

    def robot(device, home=None):
        return NS(device_id=device, scope=NS(key=home, legacy=True) if home else None, lesson=None, story_active=False, kids_question=None, active_riddle=None)
    assert thread_adapter.block(robot("02:00:00:00:00:02"), "") == ""
    assert thread_adapter.block(robot(talk.device_id, "other-home"), "") == ""
    back = robot(talk.device_id)
    assert QUEEN.want in thread_adapter.block(back, "") and back.thread_note is not talk.thread_note
    assert thread_adapter.block(robot(talk.device_id), "") == ""  # Two at once: only one goes on.


def test_an_isolated_robot_has_none():
    thread_settings.store("on")
    conn = NS(scope=NS(legacy=False), device_id="x")  # noqa: F811
    assert thread_adapter.block(conn, "s") == "" and thread_adapter.phrases(conn) == () and not hasattr(conn, "thread_note")


def test_a_cut_closes_the_socket_of_this_call():
    sock, stops = Mock(), []

    class Cuttable:
        can_cut = True

        def response_with_functions(self, session_id, messages, functions=None, opened=None):
            opened(sock)
            yield "{}", None
    assert list(thread_adapter._ask(Cuttable())([], stops.append)) == ["{}"]
    stops[0]()
    assert sock.shutdown.called


def test_the_note_lies_with_the_requests_and_goes_with_the_turn(talk, tmp_path):
    thread_settings.store("on")
    store = HistoryStore({"history": {"dir": str(tmp_path / "history")}})
    talk.services, talk.session_id, talk.sentence_id = NS(history=store), "s", "parent"
    talk.thread_note, talk.thread_late, talk.llm = holding(notes.Note(wishes=(ASKED,))), [900], Keeping()
    turn_record.begin(talk, "parent", "Panniéra.")
    play(talk, "Panniéra.")
    settle(talk)
    turn_record.asked(talk, "parent", talk.llm.calls[-1], [])  # The connection of this fixture has a silent recorder of its own.
    turn_record.finish(talk, "parent")
    day = date.today().isoformat()
    found, = store.read(day)
    assert found["thread"]["mode"] == "on" and found["thread"]["ms"][0] == 900 and len(found["thread"]["ms"]) == 2
    assert "királynő" not in json.dumps(found["thread"], ensure_ascii=False)
    noted = store.thread(day, found["id"])
    assert noted["note"]["wishes"][0]["missing"] == "melyik táskára" and "<thread>" in noted["text"]
    store.delete_turn(day, found["id"])
    assert store.thread(day, found["id"]) is None


def test_the_switch_on_the_page():
    history = NS(dates=lambda: ["2027-03-09"], read=lambda _: [row("Szia!", "Szia!")])
    services = NS(config={}, scope=NS(household="home", legacy=True, device_id="02:00:00:00:00:0a"), history=history)

    async def check(client):
        assert (await client.json("/api/thread"))["mode"] == "off"
        assert (await client.put("/api/thread", json={"mode": "on"})).status == 403
        for wrong in ({}, {"mode": "x"}, {"mode": True}, {"mode": ["on"]}):
            assert (await client.put("/api/thread", headers=GUARD, json=wrong)).status == 400
        assert (await client.put("/api/thread", headers=GUARD, json={"mode": "watch"})).status == 200
        assert thread_settings.mode() == "watch" and json.loads(Path(thread_settings.PATH).read_text())["mode"] == "watch"
        with patch.object(usage_machine, "gateway", lambda *_: ("ok", {"days": {"2027-03-09": {"purposes": {"thread": {"usd": 0.02, "calls": 4}}}}})):
            day, = (await client.json("/api/thread-days"))["days"]
        assert day["date"] == "2027-03-09" and day["turns"] == 1 and day["usd"] == 0.02
    asyncio.run(check(Client(create_app(services))))


def test_a_damaged_file_means_off():
    Path(thread_settings.PATH).parent.mkdir(parents=True)
    for text in ("", "{", "[]", '{"mode": "loud"}', '{"mode": {}}'):
        Path(thread_settings.PATH).write_text(text)
        thread_settings.reset_cache()
        assert thread_settings.mode() == "off"


# --- Others talk to each other -------------------------------------------------------------------------------------------

OTHERS = notes.Note(aside=True, others=2)
TALK = "És akkor mondtam neki, hogy ezt így nem lehet, vigye el szombaton."


@pytest.mark.parametrize("text, mode, quiet", [(TALK, "on", True), (TALK, "watch", False), (TALK, "off", False), ("Aha. Robi, hány lába van egy póknak? Jó, hagyd.", "on", False),
                                               ("Mik Robi, hogy áll a varázslás?", "on", False), ("Mikrobival beszélgetek.", "on", True)])
def test_he_may_be_quiet_only_when_nobody_says_his_name(talk, text, mode, quiet):
    thread_settings.store(mode)
    talk.thread_note = holding(OTHERS)
    play(talk, text)
    assert thread_adapter.may_be_quiet(talk, "parent") is quiet and not thread_adapter.may_be_quiet(talk, "other") and not thread_adapter.may_be_quiet(talk, "")
    assert (f"reply with {notes.QUIET_MARK} alone" in last_request(talk)) is quiet
    settle(talk)


def test_in_a_game_he_always_answers(talk):
    thread_settings.store("on")
    talk.thread_note = holding(OTHERS)
    assert "reply with" in thread_adapter.block(talk, "parent", TALK) and thread_adapter.may_be_quiet(talk, "parent")
    talk.story_active = True
    assert thread_adapter.block(talk, "parent", TALK) == "" and not thread_adapter.may_be_quiet(talk, "parent")


@pytest.mark.parametrize("before, said_since, page, sleeps", [(True, "", {}, True), (False, "", {}, False), (True, "Vigye el holnap.", {}, True), (True, "Mik Robi, várj!", {}, False),
                                                              (True, "", {"doze": False}, False)])
def test_he_goes_to_sleep_after_two_sentences_of_others(talk, before, said_since, page, sleeps):
    thread_settings.store("on")
    talk.thread_note = holding(notes.Note(aside=before, others=2 if before else 1))
    thread_adapter.block(talk, "parent", TALK)
    if said_since:
        thread_adapter.overheard(talk, said_since)
    with patch.object(thread_adapter.turn_settings, "chosen", lambda: {"waits": {}, **page}):
        assert thread_adapter.may_be_quiet(talk, "parent") and thread_adapter.may_doze(talk, "parent") is sleeps
        assert not thread_adapter.may_doze(talk, "other")


def test_somebody_who_wakes_him_is_answered(talk):
    thread_settings.store("on")
    talk.thread_note = holding(notes.Note(aside=True, others=2, about="kazán"))
    thread_adapter.leave(talk)
    talk.thread_note = None
    assert "reply with" not in thread_adapter.block(talk, "parent", "Mondj egy viccet!") and not thread_adapter.may_be_quiet(talk, "parent")
    assert talk.thread_note.note.about == "kazán"
