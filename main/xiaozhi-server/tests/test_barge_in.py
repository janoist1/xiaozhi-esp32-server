"""Offline turn ownership tests using the real chat and tool dispatch paths."""
import asyncio
import json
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
        return Mock()  # the turn's Future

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
        assert spoken() == "Use {"
        yield 'x, y} and { "na', None
        assert spoken() == 'Use {x, y} and { "na'
        yield 'ture": 1}. ```js', None
        yield 'on\n{"x": 1}\n``` End with {', None

    conn.llm.response_with_functions.return_value = chunks()
    asyncio.run(chat(conn))
    expected = 'Use {x, y} and { "nature": 1}. ```json\n{"x": 1}\n``` End with {'
    assert spoken() == expected
    assert conn.dialogue.put.call_args.args[0].content == expected
    conn.tts.store_tts_text.assert_called_once_with("parent", expected)
    conn.func_handler.handle_llm_function_call.assert_not_called()


@pytest.fixture
def board_turn(turn):
    from core import board
    module, conn = turn
    module.board = board
    module.redact = lambda value: value
    conn.device_id = "robot"
    conn.func_handler.get_functions.return_value = [{"function":{"name":"board_show"}}]
    conn.dialogue.get_llm_dialogue_with_memory.return_value = []
    return module, conn


@pytest.mark.parametrize("raw", [
    '<tool_call>{"name":"move","arguments":{"value":"private-data"',
    '<tool_call>{"name":"move","arguments":"private-data"}</tool_call>',
    '<tool_call>{"name":"board_show","arguments":{"ops":"private-data"}}',
    '<tool_call>{"name":"board_show","arguments":{"ops":"private-data"}}extra</tool_call>',
    '<tool_call>{"name":"move","arguments":{"value":' + '[' * 9 + '"private-data"' + ']' * 9 + '}}</tool_call>',
    '<tool_call>{"name":"move","arguments":{},"extra":true}</tool_call>',
    '<tool_call>{"function":{"name":"move","arguments":{},"extra":true}}</tool_call>',
    '<tool_call>{"name":"move","arguments":{},"extra":' + '[' * 9 + '0' + ']' * 9 + '}</tool_call>',
    # Seven arrays fit under the old arguments-only limit, but exceed eight with the envelope.
    '<tool_call>{"name":"move","arguments":{"value":' + '[' * 7 + '0' + ']' * 7 + '}}</tool_call>',
    '<tool_call>{"name":"move","arguments":"{\\"value\\":' + '[' * 7 + '0' + ']' * 7 + '}"}</tool_call>',
])
def test_malformed_text_call_is_only_a_spoken_error(board_turn, raw):
    module, conn = board_turn
    conn.config["voiceprint_local"] = {"enabled":True}
    conn.llm.response_with_functions.return_value = ((c, None) for c in raw)
    asyncio.run(chat(conn))
    conn.func_handler.handle_llm_function_call.assert_not_called()
    assert history(conn) == ["user"]
    assert queued(conn) == [("parent", kind) for kind in ("first", "middle", "last")]
    assert conn.tts.tts_text_queue.queue[1].content_detail == conn.config["system_error_response"]
    conn.tts.store_tts_text.assert_not_called()
    assert "private-data" not in str(conn.logger.mock_calls)
    module.enqueue_tool_report.assert_not_called()


def segments(conn):
    return [(m.sentence_type, getattr(m, "content_detail", None)) for m in conn.tts.tts_text_queue.queue]


@pytest.mark.parametrize("reply", [
    "Hé, Anna! How are you?",
    'Example: {"name":"Anna"} and more.',
    "End with {",
    '```json\n{"name":"Anna"}\n```',
])
@pytest.mark.parametrize("width", [1, 4, 13, 100])
def test_no_viewer_speech_matches_upstream(turn, reply, width):
    module, conn = turn
    chunks = [reply[i:i + width] for i in range(0, len(reply), width)]
    # 22d3cc4a queues each chunk verbatim before asking for the next one.
    expected = [("first", None)] + [("middle", c) for c in chunks] + [("last", None)]

    def spoken():
        return "".join(text or "" for _, text in segments(conn))

    def stream():
        for i, chunk in enumerate(chunks):
            yield chunk, None
            if width > 1:
                assert segments(conn) == expected[:i + 2]
            else:  # core/utils/self_talk.py may wait for the second or third letter of a sentence.
                assert len("".join(chunks[:i + 1])) - len(spoken()) <= 2

    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    assert segments(conn) == expected if width > 1 else spoken() == reply
    assert [(m.args[0].role, m.args[0].content) for m in conn.dialogue.put.call_args_list] == [
        ("user", "hello"), ("assistant", reply)
    ]
    conn.tts.store_tts_text.assert_called_once_with("parent", reply)
    module.extract_json_from_string.assert_not_called()


def test_no_viewer_abort_keeps_spoken_json(turn):
    _, conn = turn
    chunks = ["Here is ", '{"name":"Anna"}']

    def stream():
        for chunk in chunks:
            yield chunk, None
        conn.client_abort = True
        yield "unsaid", None

    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    assert segments(conn) == [("first", None), ("middle", chunks[0]), ("middle", chunks[1])]
    assert history(conn) == ["user", "assistant"]
    assert conn.dialogue.put.call_args.args[0].content == "".join(chunks)
    conn.tts.store_tts_text.assert_called_once_with("parent", "".join(chunks))


@pytest.mark.parametrize("fixture", ["turn", "board_turn"])
@pytest.mark.parametrize("during", ["timing", "emotion"])
def test_abort_processing_chunk_closes_without_advancing(request, fixture, during):
    module, conn = request.getfixturevalue(fixture)
    closed = Mock()

    def abort(*args, **kwargs):
        conn.client_abort = True

    if during == "timing":
        module.turn_timing.mark.side_effect = abort
    else:
        conn.features["emoji"] = True
        module.asyncio = SimpleNamespace(run_coroutine_threadsafe=abort)

    def stream():
        try:
            yield "unsaid", None
            pytest.fail("requested another provider chunk after abort")
        finally:
            closed()

    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    closed.assert_called_once()
    assert segments(conn) == [("first", None)]
    assert history(conn) == ["user"]


@pytest.mark.parametrize("fixture", ["turn", "board_turn"])
def test_first_text_with_native_call_sends_emotion(request, fixture):
    from core.utils import textUtils
    module, conn = request.getfixturevalue(fixture)
    module.textUtils = textUtils
    conn.features["emoji"] = True
    conn.websocket = SimpleNamespace(send=AsyncMock())
    conn.llm.response_with_functions.return_value = iter([("  ", None), ("😂", [tool()]), ("🙂", None)])
    asyncio.run(chat(conn))
    assert [json.loads(call.args[0]) for call in conn.websocket.send.await_args_list] == [
        {"type": "llm", "text": emoji, "emotion": emotion, "session_id": conn.session_id}
        for emoji, emotion in (("🤔", "thinking"), ("😂", "funny"))]  # The wait, then the reply.


def test_no_viewer_deep_legacy_call_dispatches(turn):
    module, conn = turn
    args = {"value": json.loads("[" * 16 + "0" + "]" * 16)}
    body = json.dumps({"name": "move", "arguments": args})
    raw = "<tool_call>" + body
    module.extract_json_from_string.return_value = body
    conn.llm.response_with_functions.return_value = iter([(raw, None)])
    asyncio.run(chat(conn))
    module.extract_json_from_string.assert_called_once_with(raw)
    invoke = conn.func_handler.handle_llm_function_call
    invoke.assert_awaited_once()
    assert json.loads(invoke.await_args.args[1]["arguments"]) == args


@pytest.mark.parametrize("valid", [False, True])
def test_no_viewer_start_of_response_fallback(turn, valid):
    module, conn = turn
    body = '{"name":"move","arguments":{}}' if valid else '{"name":"move","private-data":true}'
    raw = "<tool_call>" + body
    module.extract_json_from_string.return_value = body
    conn.llm.response_with_functions.return_value = iter([(raw, None)])
    asyncio.run(chat(conn))
    module.extract_json_from_string.assert_called_once_with(raw)
    if valid:
        conn.func_handler.handle_llm_function_call.assert_awaited_once()
    else:
        # The legacy fallback retains malformed non-board text without speaking it.
        assert segments(conn) == [("first", None), ("last", None)]
        assert history(conn) == ["user", "assistant"]
        assert conn.dialogue.put.call_args.args[0].content == body


@pytest.mark.parametrize("reply", [
    '{"name":"board_show","arguments":{"ops":[]}}',
    '{"type":"function","function":{"name":"move","arguments":{}}}',
    '```json\n{"name":"board_show","arguments":{"ops":[]}}\n```',
    "a <toolbox <tool",
])
def test_board_unframed_text_is_speech(board_turn, reply):
    _, conn = board_turn
    conn.llm.response_with_functions.return_value = ((c, None) for c in reply)
    asyncio.run(chat(conn))
    assert "".join(text or "" for _, text in segments(conn)) == reply
    assert conn.dialogue.put.call_args.args[0].content == reply
    conn.func_handler.handle_llm_function_call.assert_not_called()


@pytest.mark.parametrize("ending", ["native", "error", "cancel"])
def test_pending_literal_precedes_native_audio_or_stream_error(board_turn, ending):
    _, conn = board_turn

    def stream():
        yield "Use <", None
        if ending == "native":
            yield None, [tool("direct_answer", '{"response":"abcdefghij"}')]
        else:
            conn.client_abort = ending == "cancel"
            raise TimeoutError

    conn.llm.response_with_functions.return_value = stream()
    asyncio.run(chat(conn))
    expected = [("first", None), ("middle", "Use ")]
    if ending != "cancel":
        tail = ["abcde", "fghij"] if ending == "native" else [conn.config["system_error_response"]]
        expected += [("middle", c) for c in ["<", *tail]] + [("last", None)]
    assert segments(conn) == expected


@pytest.mark.parametrize("failure", ["prepare", "start", "end"])
def test_tool_reporting_failure_finishes_turn(board_turn, failure):
    module, conn = board_turn
    error = RuntimeError("private-data")
    if failure == "prepare":
        module.turn_record.tool_start.side_effect = error
    else:
        module.enqueue_tool_report.side_effect = [error] if failure == "start" else [None, error]
    body = json.dumps({"name":"board_show", "arguments":{"ops":[]}})
    conn.llm.response_with_functions.return_value = iter([("<tool_call>" + body + "</tool_call>", None)])
    asyncio.run(chat(conn))
    assert segments(conn) == [("first", None), ("middle", conn.config["system_error_response"]), ("last", None)]
    assert history(conn) == ["user"]
    assert "private-data" not in str(conn.logger.mock_calls)


@pytest.mark.parametrize("parts, said", [([], True), ([("🙂", None)], True), ([("Szia!", None)], False), ([(None, [tool()])], False)])
def test_an_answer_without_a_word_is_not_silence(turn, parts, said):
    module, conn = turn
    conn.tts.get_tts_text = Mock(return_value=None)
    conn.llm.response_with_functions.return_value = iter(parts)
    asyncio.run(chat(conn))
    spoken = [getattr(m, "content_detail", None) for m in conn.tts.tts_text_queue.queue]
    assert (module.FALLBACK in spoken) is said
    assert queued(conn)[-1] == ("parent", "last")
