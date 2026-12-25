"""The early start with a draft: what the model answers early may only save time, never change anything. Real chat(), real threads, a model made of lists."""
import asyncio
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core import early_start
from tests.test_barge_in import queued, tool, turn  # noqa: F401  turn is a fixture
from tests.test_early_start import talk
from tests.test_patient_listening import listen

with patch.dict(sys.modules, {"config.logger": Mock()}):
    from core.utils.dialogue import Dialogue, Message

ANSWER = [("Szia, ", None), ("itt vagyok.", None)]


class Model:
    """Every call is noted. gate: the parts after the first wait for it."""
    model_name = "test"

    def __init__(self, parts=ANSWER, gate=None, error=None):
        self.parts, self.gate, self.error, self.calls, self.closed = parts, gate, error, [], threading.Event()

    def response_with_functions(self, session_id, messages, functions=None):
        self.calls.append([dict(message) for message in messages])
        for message in messages:
            message.setdefault("content", "")  # as the OpenAI provider does
        return self._stream()

    def _stream(self):
        try:
            for n, part in enumerate(self.parts):
                if n and self.gate:
                    assert self.gate.wait(5)
                yield part
            if self.error:
                raise self.error
        finally:
            self.closed.set()


@pytest.fixture
def conn(turn):  # noqa: F811
    module, conn = turn
    module.Message = Message
    conn.dialogue = Dialogue()
    conn.dialogue.put(Message(role="system", content="You are a robot."))
    conn.dialogue.put(Message(role="assistant", tool_calls=[dict(id="1", type="function", function=dict(name="x", arguments="{}"))]))
    conn.dialogue.put(Message(role="tool", tool_call_id="1", content="done"))
    conn.executor = ThreadPoolExecutor(2)
    conn.memory, conn.early_draft, conn.early_reader, conn.llm = None, None, None, Model()
    yield conn
    conn.executor.shutdown()


def chat(conn, text="Tegnap elestem."):
    async def run():
        conn.loop = asyncio.get_running_loop()
        await asyncio.to_thread(conn.chat, text, current_sentence_id="parent")
    conn.sentence_id = "parent"
    asyncio.run(run())


def spoken(conn):
    return "".join(getattr(m, "content_detail", None) or "" for m in conn.tts.tts_text_queue.queue)


def test_the_same_request_is_asked_once_and_the_answer_is_the_same(conn):
    early_start.start(conn, "Tegnap elestem.")
    chat(conn)
    assert len(conn.llm.calls) == 1 and spoken(conn) == "Szia, itt vagyok." and conn.early_draft is None
    assert [m.role for m in conn.dialogue.dialogue] == ["system", "assistant", "tool", "user", "assistant"]
    with_draft = [vars(m) for m in conn.tts.tts_text_queue.queue]
    conn.tts.tts_text_queue.queue.clear()
    conn.dialogue.dialogue = conn.dialogue.dialogue[:3]
    chat(conn)
    assert len(conn.llm.calls) == 2 and conn.llm.calls[0] == conn.llm.calls[1]
    assert [vars(m) for m in conn.tts.tts_text_queue.queue] == with_draft


def test_the_gateway_learns_what_each_call_is_for(conn):
    """ai-robot/docs/USAGE.md; the purpose is no part of the comparison."""
    purposes = []

    class Marking(Model):
        can_mark = True

        def response_with_functions(self, session_id, messages, functions=None, purpose=None):
            purposes.append(purpose)
            return super().response_with_functions(session_id, messages, functions)

    conn.llm = Marking()
    early_start.start(conn, "Tegnap elestem.")
    chat(conn)
    assert purposes == ["draft"]
    chat(conn, "Ma reggel.")
    assert purposes == ["draft", "answer"]


def test_the_answer_goes_on_after_it_was_adopted(conn):
    conn.llm = Model(gate=threading.Event())
    early_start.start(conn, "Tegnap elestem.")
    threading.Timer(0.1, conn.llm.gate.set).start()
    chat(conn)
    assert len(conn.llm.calls) == 1 and spoken(conn) == "Szia, itt vagyok."


@pytest.mark.parametrize("change", ["text", "history", "model", "tools", "age"])
def test_any_other_request_is_asked_anew(conn, change):
    draft = early_start.start(conn, "Tegnap elestem.")
    first = conn.llm
    if change == "history":
        conn.dialogue.put(Message(role="user", content="Közben."))
    elif change == "model":
        conn.llm = Model()
    elif change == "tools":
        conn.func_handler.get_functions.return_value = [dict(type="function", function=dict(name="new"))]
    elif change == "age":
        draft.began -= early_start.KEPT + 1
    chat(conn, "Ma reggel." if change == "text" else "Tegnap elestem.")
    assert len(first.calls) + (len(conn.llm.calls) if conn.llm is not first else 0) == 2 and spoken(conn) == "Szia, itt vagyok."


def test_a_draft_leaves_no_trace(conn):
    conn.llm = Model([("Szia", None), (None, [tool()])])
    before = {name: repr(value) for name, value in vars(conn).items() if name not in ("early_draft", "early_reader", "llm", "executor")}
    messages = list(conn.dialogue.dialogue)
    draft = early_start.start(conn, "Tegnap elestem.")
    assert conn.llm.closed.wait(5)
    draft.drop()
    assert {name: repr(value) for name, value in vars(conn).items() if name in before} == before and conn.dialogue.dialogue == messages
    assert conn.dialogue.dialogue[1].content is None and not queued(conn)
    conn.func_handler.handle_llm_function_call.assert_not_called()


def test_a_tool_call_runs_once_and_only_in_the_turn(conn):
    conn.llm = Model([("OK", None), (None, [tool()])])
    early_start.start(conn, "Tegnap elestem.")
    assert conn.llm.closed.wait(5)
    conn.func_handler.handle_llm_function_call.assert_not_called()
    chat(conn)
    conn.func_handler.handle_llm_function_call.assert_awaited_once()


def test_a_draft_that_failed_is_asked_again(conn):
    conn.llm = Model([], error=RuntimeError("busy"))
    early_start.start(conn, "Tegnap elestem.")
    assert conn.llm.closed.wait(5)
    time.sleep(0.05)
    conn.llm.parts, conn.llm.error = ANSWER, None
    chat(conn)
    assert len(conn.llm.calls) == 2 and spoken(conn) == "Szia, itt vagyok."


@pytest.mark.parametrize("read", range(4))
def test_a_drop_at_any_part_closes_the_stream(read):
    model = Model([(str(n), None) for n in range(4)], gate=threading.Event())
    draft = early_start.Draft(model, "s", [], None)
    worker = threading.Thread(target=draft.read)
    if read:
        worker.start()
        answer = draft.adopt(draft.key)
        model.gate.set()
        for _ in range(read):
            next(answer)
        answer.close()
    else:
        draft.drop()
        worker.start()
    worker.join(5)
    assert not worker.is_alive() and (model.closed.is_set() if read else not model.calls)
    assert draft.adopt(draft.key) is None


def test_adopt_and_drop_at_the_same_time():
    """Whoever comes first wins: a complete answer or none, never a part of one, and nobody waits for ever."""
    won = 0
    for n in range(300):
        draft = early_start.Draft(Model(), "s", [], None)
        reader, dropper = threading.Thread(target=draft.read), threading.Thread(target=draft.drop)
        threads = (reader, dropper) if n % 2 else (dropper, reader)
        threads[0].start()
        answer = draft.adopt(draft.key) if n % 4 > 1 else None
        threads[1].start()
        answer = answer or draft.adopt(draft.key)
        if answer:
            won += 1
            assert list(answer) == ANSWER
        assert draft.done.wait(5)
    assert won


def test_a_late_drop_does_not_touch_an_adopted_answer(conn):
    """A slow chat() may adopt the draft of the same sentence said again, and then the child goes on."""
    conn.llm = Model(gate=threading.Event())
    draft = early_start.start(conn, "Tegnap elestem.")
    threading.Timer(0.1, lambda: (draft.drop(), conn.llm.gate.set())).start()
    chat(conn)
    assert len(conn.llm.calls) == 1 and spoken(conn) == "Szia, itt vagyok."


def test_an_answer_closed_before_its_first_part_stops_the_reader():
    model = Model([(str(n), None) for n in range(5)], gate=threading.Event())
    draft = early_start.Draft(model, "s", [], None)
    threading.Thread(target=draft.read).start()
    answer = draft.adopt(draft.key)
    answer.close()
    model.gate.set()
    assert draft.done.wait(5) and model.closed.is_set() and list(answer) == []


def test_near_the_daily_limit_the_calls_belong_to_real_questions(conn, tmp_path, monkeypatch):
    from core import households

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    limits = {"llm_calls_per_day": early_start.SPARE - 1}
    config = {"_households": {"profiles": {}, "households": {"h": {"limits": limits}}, "devices": {"aa": {"household": "h"}}}}
    model = Model()
    conn.llm = households.MeteredLLM(model, config, "aa", Mock(), "LIMIT")
    assert early_start.start(conn, "Tegnap elestem.").done.wait(5) and not model.calls
    limits["llm_calls_per_day"] += 1
    assert early_start.start(conn, "Tegnap elestem.").done.wait(5) and len(model.calls) == 1
    chat(conn)
    assert len(model.calls) == 1 and spoken(conn) == "Szia, itt vagyok."


def test_a_hanging_model_holds_one_worker_at_most(conn):
    conn.llm = Model(gate=threading.Event())
    first = early_start.start(conn, "Egy.")
    assert early_start.start(conn, "Kettő.") is None and early_start.start(conn, "Három.") is None
    assert conn.executor.submit(lambda: 1).result(2) == 1
    conn.llm.gate.set()
    assert first.done.wait(5) and early_start.start(conn, "Négy.")


def heard(model, *speech, **known):
    pool = NS(submit=lambda work: work())  # At once: the simulated clock is faster than any thread.
    conn = talk(config=dict(early_start=True), dialogue=Dialogue(), llm=model, executor=pool, early_draft=None, early_reader=None, func_handler=Mock(get_functions=lambda: []), headers={}, **known)
    turn = listen(conn, *speech)
    return conn, turn


def test_the_recogniser_starts_keeps_and_drops():
    conn, _ = heard(Model(), (0.2, 1, "Tegnap elestem."))
    assert len(conn.llm.calls) == 1 and conn.early_draft.adopt(conn.early_draft.key)
    conn, _ = heard(Model(), (0.2, 1, "Tegnap elestem."), (2, 2.6, "Láttam egy sünit."))
    assert [call[-1]["content"] for call in conn.llm.calls] == ["Tegnap elestem.", "Tegnap elestem. Láttam egy sünit."]
    conn, _ = heard(Model(), (0.2, 1, "Tegnap elestem."), (2, 2.6, "Láttam egy sünit."), (3.6, 4.2, "A kertben."))
    assert len(conn.llm.calls) == 2 and conn.early_draft.adopt(conn.early_draft.key) is None


def test_the_log_claims_nothing_for_a_draft_that_was_not_started(conn):
    conn.llm = Model(gate=threading.Event())
    early_start.start(conn, "Egy.")
    watch = early_start.Watch(on=True)
    with patch.object(early_start, "plain", return_value=""):
        watch.tick(conn, "Tegnap elestem.", True, "telling", 0, 1)
    assert watch.line("Tegnap elestem.", 2).endswith("but no draft: the last one still runs")
    conn.llm.gate.set()


def test_no_draft_without_the_switch_or_outside_plain_talk():
    from tests.test_patient_listening import dog
    assert not heard(Model(), (0.2, 1, "van négy lába"), game=dog())[0].llm.calls
    conn = talk(llm=Model())
    listen(conn, (0.2, 1, "Tegnap elestem."))
    assert not conn.llm.calls


def test_a_turn_that_is_given_up_drops_it():
    watch = early_start.Watch(on=True)
    watch.draft = draft = early_start.Draft(Model(), "s", [], None)
    watch.abandon()
    assert draft.adopt(draft.key) is None
    watch.draft, watch.text = early_start.Draft(Model(), "s", [], None), "Tegnap elestem."
    draft = watch.draft
    watch.line("Tegnap elestem.", 0) if watch.starts else setattr(watch, "ended", True)
    watch.abandon()
    assert draft.adopt(draft.key)


@pytest.mark.parametrize("config", [{}, dict(early_start=None), dict(early_start=False), dict(early_start="true"), dict(early_start=1)])
def test_only_a_plain_true_switches_it_on(config):
    conn = talk(llm=Model(), config=config, dialogue=Dialogue(), executor=NS(submit=lambda work: work()), early_draft=None, early_reader=None,
                func_handler=Mock(get_functions=lambda: []), headers={})
    listen(conn, (0.2, 1, "Tegnap elestem."))
    assert not conn.llm.calls and conn.early_draft is None


def test_the_server_comes_with_it_switched_off():
    root = Path(__file__).parents[1]
    assert not [name for name in ("config.yaml", "config_from_api.yaml") if re.search(r"^\s*early_start\s*:", (root / name).read_text(encoding="utf-8"), re.M)]


@pytest.mark.parametrize("config,page,on", [({}, None, False), (dict(early_start=True), None, True), ({}, True, True), (dict(early_start=True), False, False)])
def test_the_settings_page_counts_before_the_configuration(config, page, on):
    with patch.object(early_start.turn_settings, "chosen", lambda: {"waits": {}, **({} if page is None else {"early": page})}):
        assert early_start.switched_on(NS(config=config)) is on


def test_a_dropped_draft_wakes_its_reader_at_once(conn):
    ours, theirs = socket.socketpair()

    class Hanging:
        model_name, can_cut = "test", True

        def response_with_functions(self, session_id, messages, functions=None, opened=None):
            opened(ours)
            if ours.recv(1) == b"":
                raise ConnectionError
            yield "x", None

    conn.llm = Hanging()
    draft = early_start.start(conn, "Tegnap elestem.")
    assert not draft.done.wait(0.2)
    draft.drop()
    assert draft.done.wait(1) and early_start.start(conn, "Tegnap elestem. És fáj.")
    ours.close(), theirs.close()


def test_an_answer_that_was_taken_is_never_cut(conn):
    ours, theirs = socket.socketpair()
    draft = early_start.Draft(Model(), "s", [], None)
    draft._opened(ours)
    assert draft.adopt(draft.key)
    draft.drop()
    theirs.sendall(b"x")
    assert ours.recv(1) == b"x"
    ours.close(), theirs.close()


@pytest.mark.parametrize("on", [True, False])
def test_the_wait_is_noted_for_turns_that_it_can_serve(on):
    noted = []
    with patch.object(early_start.turn_stats, "early", lambda *args: noted.append(args)):
        conn, watch = NS(early_turn=None, scope=None), early_start.Watch(on=on)
        watch.kept = True
        early_start.ended(conn, watch), early_start.heard(conn, 2.5), early_start.heard(conn, 9)
        watch.why = "game"
        early_start.ended(conn, watch), early_start.heard(conn, 2.5)
        watch.kept, watch.why = False, ""
        early_start.ended(conn, watch), early_start.heard(conn, 2.5)
    assert noted == [("default", "on" if on else "off", 2.5)]


def test_a_talk_that_opens_with_a_greeting_takes_its_draft(conn):
    conn.turn_count = 0
    early_start.start(conn, "Szia, tegnap elestem.")
    chat(conn, "Szia, tegnap elestem.")
    assert len(conn.llm.calls) == 1


def test_no_draft_on_a_special_day():
    from core import occasions
    day = occasions.datetime.now().date()
    with patch.dict(occasions.FIXED, {(day.month, day.day): ()}):
        assert not heard(Model(), (0.2, 1, "Tegnap elestem."))[0].llm.calls
    assert not heard(Model(), (0.2, 1, "Tegnap elestem."), occasion_day=day.isoformat())[0].llm.calls
    assert heard(Model(), (0.2, 1, "Tegnap elestem."), occasion_day="2020-01-01")[0].llm.calls
