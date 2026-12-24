"""ai-robot: a failed tool of the robot never speaks its inner error, and the slow bag tool gets its time."""
import asyncio
import sys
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
