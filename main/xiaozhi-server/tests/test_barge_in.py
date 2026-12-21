"""Offline turn ownership tests using the real chat and tool dispatch paths."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from tests.test_llm_guard import load_patch, make_connection


@pytest.fixture
def turn():
    module, conn = make_connection()
    module.Message = SimpleNamespace
    conn.intent_type = "function_call"
    conn.features = {"emoji": False}
    conn.system_introduced_speakers = set()
    conn.tts.store_tts_text = Mock()
    conn.tts.tts_one_sentence = Mock()
    conn.func_handler = Mock()
    conn.func_handler.get_functions.return_value = []
    conn.func_handler.handle_llm_function_call = AsyncMock(return_value=SimpleNamespace(
        action=module.Action.RESPONSE, response=None, result="done",
    ))
    return module, conn


def tool(name="move", arguments="{}", index=0):
    return SimpleNamespace(index=index, id=str(index),
                           function=SimpleNamespace(name=name, arguments=arguments))


def queued(conn):
    return [(m.sentence_id, m.sentence_type) for m in conn.tts.tts_text_queue.queue]


def history(conn):
    return [call.args[0].role for call in conn.dialogue.put.call_args_list]


async def chat(conn, speaker=None):
    conn.loop = asyncio.get_running_loop()
    await asyncio.to_thread(conn.chat, "hello", speaker=speaker, current_sentence_id="parent")


def test_tool_runs_once_and_finishes(turn):
    module, conn = turn
    speaker = SimpleNamespace(name="Sam")
    conn.llm.response_with_functions.return_value = iter([("OK", None), (None, [tool()])])
    asyncio.run(chat(conn, speaker))
    invoke = conn.func_handler.handle_llm_function_call
    invoke.assert_awaited_once()
    assert invoke.await_args.kwargs["speaker"] is speaker
    conn.tts.tts_one_sentence.assert_called_once_with(
        conn, "text", content_detail="done", sentence_id="parent"
    )
    assert history(conn) == ["user", "assistant", "assistant"]
    assert queued(conn) == [("parent", kind) for kind in ("first", "middle", "last")]
    module.turn_timing.begin_reply.assert_called_once_with(conn, "parent")


@pytest.mark.parametrize("interrupt", ["abort", "replace"])
def test_interrupt_mid_tool_stream(turn, interrupt):
    _, conn = turn
    closed = Mock()

    def stream():
        try:
            yield "OK", None
            yield None, [tool(arguments="")]
            conn.client_abort = True
            if interrupt == "replace":
                conn.sentence_id = "next"
                conn.client_abort = False
            yield None, [tool()]
            pytest.fail("read past interruption")
        finally:
            closed()

    # Retain the generator so garbage collection cannot mask a missing close().
    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    closed.assert_called_once()
    conn.func_handler.handle_llm_function_call.assert_not_called()
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", "first"), ("parent", "middle")]


def test_recursive_turn_keeps_id_and_speaker(turn):
    module, conn = turn
    speaker = SimpleNamespace(name="Sam")
    conn.func_handler.handle_llm_function_call.return_value.action = module.Action.REQLLM
    conn.llm.response_with_functions.side_effect = [
        iter([(None, [tool()])]), iter([("finished", None)])
    ]
    conn.chat = Mock(wraps=conn.chat)
    asyncio.run(chat(conn, speaker))
    conn.chat.assert_called_with(None, depth=1, speaker=speaker, current_sentence_id="parent")
    assert history(conn) == ["user", "assistant", "tool", "assistant"]
    assert queued(conn) == [("parent", kind) for kind in ("first", "middle", "last")]


def test_delayed_worker_cannot_reclaim_turn(turn):
    _, conn = turn
    with patch.dict(sys.modules, {
        "core.utils.util": Mock(), "core.utils.output_counter": Mock(),
        "core.handle.abortHandle": Mock(),
        "core.handle.intentHandler": SimpleNamespace(handle_user_intent=AsyncMock(return_value=False)),
        "core.handle.sendAudioHandle": Mock(send_stt_message=AsyncMock()),
    }):
        receive = load_patch("receiveAudioHandle")

    conn.need_bind = conn.client_is_speaking = False
    conn.max_output_size = 0
    conn.client_abort = True
    conn.executor = Mock()
    jobs = []

    def submit(worker, query, **kwargs):
        assert not conn.client_abort
        assert conn.sentence_id == kwargs["current_sentence_id"]
        jobs.append(lambda: worker(query, **kwargs))

    conn.executor.submit.side_effect = submit
    asyncio.run(receive.startToChat(conn, "old"))
    old_id = conn.sentence_id
    asyncio.run(receive.startToChat(conn, "new"))
    new_id = conn.sentence_id
    assert old_id != new_id
    jobs[0]()
    assert conn.sentence_id == new_id
    assert not queued(conn) and not history(conn)
    conn.llm.response_with_functions.assert_not_called()


def test_replacement_before_event_loop_runs_tool(turn):
    module, conn = turn
    conn.llm.response_with_functions.return_value = iter([(None, [tool()])])

    def submit(coro, loop):
        conn.sentence_id = "next"
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        future.result(timeout=2)  # Exercise the coroutine before worker-side cancellation.
        return future

    module.asyncio = SimpleNamespace(run_coroutine_threadsafe=submit)
    asyncio.run(chat(conn))
    conn.func_handler.handle_llm_function_call.assert_not_called()
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", "first")]


def test_replacement_during_tool_wait_cancels_pending_calls(turn):
    _, conn = turn
    conn.llm.response_with_functions.return_value = iter([
        ("OK", None), (None, [tool(), tool("photo", index=1)])
    ])

    async def run():
        started = asyncio.Event()
        stopped = []

        async def wait_for_device(conn, data, speaker):
            if data["name"] == "photo":
                started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.append(data["name"])

        conn.func_handler.handle_llm_function_call.side_effect = wait_for_device
        worker = asyncio.create_task(chat(conn))
        await asyncio.wait_for(started.wait(), timeout=2)
        conn.sentence_id = "next"
        await asyncio.wait_for(worker, timeout=2)
        assert sorted(stopped) == ["move", "photo"]

    asyncio.run(run())
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", "first"), ("parent", "middle")]


@pytest.mark.parametrize("fail", [False, True])
def test_abort_at_end_of_direct_answer(turn, fail):
    _, conn = turn

    def stream():
        yield None, [tool("direct_answer", '{"response": "hello world"}')]
        conn.client_abort = True
        if fail:
            raise TimeoutError

    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", "first"), ("parent", "middle")]


def test_literal_braces_release_in_order_without_delaying_speech(turn):
    _, conn = turn

    def spoken():
        return "".join(getattr(msg, "content_detail", "") for msg in conn.tts.tts_text_queue.queue)

    def chunks():
        yield "Use {", None
        assert spoken() == "Use "
        yield 'x, y} and { "na', None
        assert spoken() == "Use {x, y} and "
        yield 'ture": 1}. ```js', None
        yield 'on\n{"x": 1}\n``` End with {', None

    conn.llm.response_with_functions.return_value = chunks()
    asyncio.run(chat(conn))
    expected = 'Use {x, y} and { "nature": 1}. ```json\n{"x": 1}\n``` End with {'
    assert spoken() == expected
    assert conn.dialogue.put.call_args.args[0].content == expected
    conn.tts.store_tts_text.assert_called_once_with("parent", expected)
    conn.func_handler.handle_llm_function_call.assert_not_called()


@pytest.mark.parametrize("raw", [
    '<tool_call>{"name":"move","arguments":{"value":"private-data"',
    '{"name":"move","arguments":"private-data"}',
    '```json\n{"name":"board_show","arguments":{"ops":"private-data"}\n```',
])
def test_malformed_text_call_is_only_a_spoken_error(turn, raw):
    from core import board
    module, conn = turn
    module.board = board
    conn.llm.response_with_functions.return_value = ((c, None) for c in raw)
    asyncio.run(chat(conn))
    conn.func_handler.handle_llm_function_call.assert_not_called()
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", kind) for kind in ("first", "middle", "last")]
    assert conn.tts.tts_text_queue.queue[1].content_detail == conn.config["system_error_response"]
    conn.tts.store_tts_text.assert_not_called()
    assert "private-data" not in str(conn.logger.mock_calls)
