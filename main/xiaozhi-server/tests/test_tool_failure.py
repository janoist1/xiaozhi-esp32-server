"""ai-robot: a failed tool of the robot never speaks its inner error, and the slow bag tool gets its time."""
import asyncio
import re
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

with patch.dict(sys.modules, {"config.logger": Mock()}):
    from core.providers.tools import tool_failure
    from core.providers.tools.device_mcp import mcp_executor
    from plugins_func.register import Action


def run(tool, **call):
    conn = NS(mcp_client=NS(is_ready=AsyncMock(return_value=True)), logger=Mock())
    with patch.object(mcp_executor, "call_mcp_tool", AsyncMock(**call)) as called:
        return asyncio.run(mcp_executor.DeviceMCPExecutor(conn).execute(conn, tool, {})), called


@pytest.mark.parametrize("error, action", [(TimeoutError("工具调用请求超时"), Action.ERROR), (RuntimeError("ble_gap_connect 13"), Action.ERROR),
                                           (ValueError("工具 x 不存在"), Action.NOTFOUND)])
def test_the_child_hears_no_inner_error(error, action):
    result, _ = run("self_bag_light", side_effect=error)
    assert (result.action, result.response) == (action, tool_failure.FAILED)


def test_putting_a_picture_on_the_bag_may_take_longer():
    for tool, seconds in (("self_bag_show_anim", 60), ("self_bag_light", 30)):
        result, called = run(tool, return_value="Kész.")
        assert result.result == "Kész." and called.call_args.kwargs["timeout"] == seconds
    assert tool_failure.time_limit("self_bag_show_anim", 90) == 90


def test_no_tool_hands_an_inner_error_to_the_child():
    """What a tool answers with ERROR or NOTFOUND is spoken as it is."""
    root = Path(__file__).resolve().parents[1]
    files = [*(root / "core/providers/tools").rglob("*.py"), *(root / "plugins_func").rglob("*.py"), root / "core/connection.py", root / "core/handle/intentHandler.py"]
    raw = re.compile(r"Action\.(?:ERROR|NOTFOUND),\s*(?:(?:result|response)=)?(?:f?\"[^\"]*[\u4e00-\u9fff]|str\(|error_msg)")
    assert [(p.name, m[0]) for p in files for m in raw.finditer(p.read_text(encoding="utf-8"))] == []


def test_a_plugin_that_breaks_says_one_kind_sentence_and_logs_only_the_type():
    with patch.dict(sys.modules, {"config.logger": Mock()}):
        from core.providers.tools.server_plugins import plugin_executor
    conn = NS(config={}, logger=Mock())
    broken = NS(type=None, func=Mock(side_effect=RuntimeError("private words")))
    with patch.object(plugin_executor, "allowed", return_value=True), patch.dict(plugin_executor.all_function_registry, {"broken": broken}):
        result = asyncio.run(plugin_executor.ServerPluginExecutor(conn).execute(conn, "broken", {}))
    assert (result.action.name, result.response) == ("ERROR", tool_failure.FAILED)
    assert "RuntimeError" in str(conn.logger.mock_calls) and "private" not in str(conn.logger.mock_calls)
