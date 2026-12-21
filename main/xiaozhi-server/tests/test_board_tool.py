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
        assert board.with_status([{"role":"system", "content":""}], "a")[0]["content"].endswith("connected: no")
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


@pytest.mark.parametrize("speech", ["Egy szelet a négyből.", "", "   ", "🙂"])
def test_real_chat_dispatch(tool, speech):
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
    conn.llm.response_with_functions.side_effect = [
        iter([(speech, None), (None, [call])]), iter([("Egy negyed.", None)])]

    async def check():
        conn.loop = asyncio.get_running_loop()
        await asyncio.to_thread(conn.chat, "Mi az egy negyed?")
        requests = conn.llm.response_with_functions.call_args_list
        assert len(requests) == (1 if any(c.isalnum() for c in speech) else 2)
        assert requests[0].args[1][0]["content"] == "static"
        assert requests[0].args[1][1]["content"].endswith("board viewer connected: yes")
        assert plugin.DESC in requests[0].kwargs["functions"]
        assert conn.turn_count == b.turn == 1
        assert json.loads(viewer.queue.get_nowait())["seq"] == 1
        assert any(c.args[0].role == "tool" for c in conn.dialogue.put.call_args_list)
        assert board.call_id.get() is None
        for args in (call.function.arguments, '{"ops":[],"ops":[{"op":"clear"}]}'):
            result = await conn.func_handler.handle_llm_function_call(
                conn, {"id":"abc", "name":"board_show", "arguments":args})
            assert ("invalid" if args.startswith('{"ops":[]') else "queued") in result.result
            assert b.seq == 1
    asyncio.run(check())
