"""Speech/board integration with no providers, robot or network."""
import asyncio
import importlib
import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from core import board
from core.board.routes import send
from tests.test_llm_guard import make_connection
from tools.board_demo import FRAMES


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.setattr(board.hub, "boards", {})
    stubs = {"config.logger": Mock(), "plugins_func.loadplugins": Mock(), "core.handle.sendAudioHandle": Mock()}
    for module in ("server_mcp", "device_iot", "device_mcp", "mcp_endpoint"):
        stubs["core.providers.tools." + module] = Mock()
    with patch.dict(sys.modules, stubs):
        plugin = importlib.import_module("plugins_func.functions.board_show")
        from core.providers.tools.unified_tool_handler import UnifiedToolHandler
        from plugins_func.register import all_function_registry
        assert all_function_registry["board_show"].type == plugin.ToolType.SYSTEM_CTL
        yield plugin, UnifiedToolHandler


def test_stalled_socket_and_tool_results(tool):
    plugin, _ = tool

    async def check():
        conn = SimpleNamespace(device_id="a", sentence_id="one", turn_count=7)
        b = board.hub.board("a")
        ops = FRAMES[0]["ops"]
        result = await plugin.board_show(conn, ops=ops)
        assert result.action == plugin.Action.REQLLM and "no_viewer" in result.result
        started = asyncio.Event()

        async def stuck(message):
            started.set()
            await asyncio.Future()

        viewer = b.subscribe()
        writer = asyncio.create_task(send(SimpleNamespace(send_str=stuck), viewer, b))
        try:
            result = await plugin.board_show(conn, ops=ops)
            assert result.action == plugin.Action.REQLLM and "queued" in result.result
            await asyncio.wait_for(started.wait(), 1)
            assert b.turn == 7
            conn.board_spoken_sid = "one"
            start = time.monotonic()
            result = await asyncio.wait_for(plugin.board_show(conn, ops=ops), .1)
            assert time.monotonic() - start < .1 and not writer.done()
            assert result.action == plugin.Action.RECORD and b.seq == 2
            conn.sentence_id = "two"
            for bad in ({"ops": ops, "device": "b"}, {"ops":[{"op":"clear", "extra":True}]}):
                result = await plugin.board_show(conn, **bad)
                assert result.action == plugin.Action.REQLLM and "invalid" in result.result
            assert b.seq == 2
            for _ in range(2):
                result = await plugin.board_show(conn, ops=ops)
                assert result.action == plugin.Action.REQLLM and "queued" in result.result
            result = await plugin.board_show(conn, ops=ops)
            assert result.action == plugin.Action.REQLLM and "busy" in result.result
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)

    asyncio.run(check())


@pytest.mark.parametrize("speech, envelope", [
    ("Egy szelet a négyből.", None), ("", None), ("   ", None), ("🙂", None),
    ("Look here. ", "tag"), ("Look here. ", "json"), ("Look here. ", "fence"), ("Look here. ", "raw"),
])
def test_real_chat_dispatch(tool, speech, envelope):
    plugin, handler = tool
    module, conn = make_connection()
    module.board, module.Action, module.Message = board, plugin.Action, SimpleNamespace
    conn.tts.store_tts_text = Mock()
    conn.device_id = "robot"
    conn.features = {"emoji": False}
    conn.system_introduced_speakers = set()
    conn.intent_type = "function_call"
    conn.config.update(selected_module={"Intent":"function_call"}, Intent={"function_call":{"functions":[]}})
    conn.func_handler = handler(conn)
    from core.providers.tools.base import ToolType
    conn.func_handler.tool_manager.executors = {ToolType.SERVER_PLUGIN: conn.func_handler.server_plugin_executor}
    conn.dialogue.get_llm_dialogue_with_memory.side_effect = lambda *a: [
        {"role":"system", "content":"static"}, {"role":"system", "content":"dynamic"}]
    b = board.hub.board(conn.device_id)
    b.reset(conn.session_id)
    viewer = b.subscribe()
    call = SimpleNamespace(id="abc", index=0, function=SimpleNamespace(
        name="board_show", arguments=json.dumps({"ops":FRAMES[0]["ops"]})))
    chunks = [(speech, None), (None, [call])]
    if envelope:
        module.redact = lambda value: value
        body = {"name":"board_show", "arguments":json.loads(call.function.arguments)}
        text = {
            "raw": json.dumps(body),
            "tag": "<tool_call>" + json.dumps(body) + "</tool_call>",
            "json": json.dumps({"type":"function", "function":body}, indent=2),
            "fence": "```json\n" + json.dumps(body) + "\n```",
        }[envelope]
        # The first chunk straddles the boundary. Split every subsequent marker and body.
        chunks = [(speech + text[0], None)] + [(c, None) for c in text[1:]]
    conn.llm.response_with_functions.side_effect = [iter(chunks), iter([("Egy negyed.", None)])]

    async def check():
        conn.loop = asyncio.get_running_loop()
        await asyncio.to_thread(conn.chat, "Mi az egy negyed?")
        requests = conn.llm.response_with_functions.call_args_list
        assert len(requests) == (1 if any(c.isalnum() for c in speech) else 2)
        assert requests[0].args[1][0]["content"] == "static"
        assert requests[0].args[1][1]["content"].endswith(board.INSTRUCTION)
        assert plugin.DESC in requests[0].kwargs["functions"]
        assert conn.turn_count == b.turn == 1
        assert json.loads(viewer.queue.get_nowait())["seq"] == 1
        assert any(c.args[0].role == "tool" for c in conn.dialogue.put.call_args_list)
        assert board.call_id.get() is None
        if envelope:
            assert "".join(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue) == speech
            conn.tts.store_tts_text.assert_called_once_with(conn.sentence_id, speech)
            assert conn.dialogue.put.call_args_list[1].args[0].content == speech
        # Both RECORD and REQLLM must keep the original scene out of all observers.
        expected = {"ops":3, "types":["clear", "text", "svg"]}
        reports = module.enqueue_tool_report.call_args_list
        assert reports[0].args[2] == reports[1].args[2] == expected
        assert reports[1].args[3] == "queued"
        assert module.turn_record.tool_start.call_args.args[-1] == expected
        assert module.turn_record.tool_end.call_args.args[3] == "queued"
        for calls in (reports, module.turn_record.mock_calls, conn.dialogue.put.call_args_list, conn.logger.mock_calls,
                      conn.func_handler.tool_manager.logger.mock_calls):
            assert "pizza4" not in str(calls)
        call_id = module.turn_record.tool_start.call_args.args[2]["id"]
        for args in (call.function.arguments, '{"ops":[],"ops":[{"op":"clear"}]}'):
            result = await conn.func_handler.handle_llm_function_call(
                conn, {"id":call_id, "name":"board_show", "arguments":args})
            assert ("invalid" if args.startswith('{"ops":[]') else "queued") in result.result
            assert b.seq == 1

        b.disconnect(viewer)
        conn.llm.response_with_functions.side_effect = [iter([("Egy negyed.", None)])]
        await asyncio.to_thread(conn.chat, "Mi az egy negyed?")
        last = conn.llm.response_with_functions.call_args
        assert last.args[1] == [{"role":"system", "content":"static"}, {"role":"system", "content":"dynamic"}]
        assert last.kwargs["functions"] == [f for f in requests[0].kwargs["functions"] if f != plugin.DESC]
    asyncio.run(check())


@pytest.mark.parametrize("granted", [True, False])
def test_isolated_prompt_and_cached_tools_follow_viewers(tool, tmp_path, granted):
    from core.device_scope import ScopeRegistry, project_config
    from tests.ai_robot_paths import ROOT

    plugin, handler = tool
    data = {"devices":{"owner":{}}, "households":{"other":{}}, "profiles":{}}
    config = {"_households":data}
    scopes = ScopeRegistry(config, tmp_path / "data", tmp_path / "tmp")
    data["devices"]["b"] = {"household":"other", "grants":["board_show"] if granted else []}
    module, conn = make_connection()
    module.board, module.Message = board, SimpleNamespace
    conn.scope = scopes.resolve_robot("b")
    assert conn.scope.policy.allows("server_plugin", "board_show") == granted
    conn.device_id = "b"
    conn.intent_type = "function_call"
    conn.features = {"emoji": False}
    conn.system_introduced_speakers = set()
    conn.config = project_config(config, conn.scope)
    conn.func_handler = handler(conn)
    conn.tts.store_tts_text = Mock()
    prompt = conn.config["prompt"]
    assert "board_show" not in (ROOT / "prompts/agent-prompt.txt").read_text()
    assert "board_show" not in prompt
    conn.dialogue.get_llm_dialogue_with_memory.side_effect = lambda *a: [{"role":"system", "content":prompt}]
    conn.llm.response_with_functions.side_effect = lambda *a, **k: iter([("Rendben.", None)])
    target = board.hub.board("b", board.assignment(conn.scope))
    original = [f for f in conn.func_handler.tool_manager.get_function_descriptions() if f != plugin.DESC]
    for connected in (False, True, False):
        viewer = target.subscribe() if connected else None
        conn.chat("Mutasd meg!")
        call = conn.llm.response_with_functions.call_args
        enabled = connected and granted
        expected = prompt + ("\n" + board.INSTRUCTION if enabled else "")
        assert call.args[1] == [{"role":"system", "content":expected}]
        assert call.kwargs["functions"] == original + ([plugin.DESC] if enabled else [])
        if viewer:
            target.disconnect(viewer)


def test_report_queue_and_persisted_history_contain_only_metadata(tmp_path):
    from queue import Queue
    from core.utils import turn_record
    from core.utils.history_store import HistoryStore
    with patch.dict(sys.modules, {"config.manage_api_client": Mock()}):
        from core.handle.reportHandle import enqueue_tool_report

    args = {"ops":[{"op":"clear"}, {"op":"text", "id":"a", "text":"private-content"},
                   {"op":"private-content"}]}
    history = HistoryStore({"history":{"dir":str(tmp_path)}})
    conn = SimpleNamespace(services=SimpleNamespace(history=history), sentence_id="sid", session_id="session",
                           device_id="robot", config={}, read_config_from_api=True, need_bind=False,
                           chat_history_conf=1, report_queue=Queue())
    try:
        enqueue_tool_report(conn, "board_show", args, "invalid: private-content")
        reports = list(conn.report_queue.queue)
        assert len(reports) == 2 and "private-content" not in str(reports)
        assert "clear" in reports[0][1] and "invalid" in reports[1][1]
        turn_record.begin(conn, "sid", "Kérdés")
        call = turn_record.tool_start(conn, "sid", {"name":"board_show"}, args)
        turn_record.tool_end(conn, "sid", call, "invalid: private-content")
        turn_record.finish(conn)
    finally:
        history.close()
    line = next(tmp_path.glob("*.jsonl")).read_text()
    assert "private-content" not in line
    item, = json.loads(line)["tools"]
    assert item["arguments"] == {"ops":3, "types":["clear", "text"]}
    assert item["result"] == "invalid"
