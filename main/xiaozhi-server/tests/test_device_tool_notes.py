"""ai-robot: words the server adds to the tool descriptions of the robot."""
import asyncio
import sys
from unittest.mock import Mock, patch

with patch.dict(sys.modules, {"config.logger": Mock()}):
    from core.providers.tools.device_mcp.mcp_client import MCPClient


def descriptions(*names):
    client = MCPClient()
    for name in names:
        asyncio.run(client.add_tool({"name": name, "description": "Own words.", "inputSchema": {}}))
    return {tool["function"]["name"]: tool["function"]["description"] for tool in client.get_available_tools()}


def test_the_camera_is_not_for_the_bag():
    said = descriptions("self.camera.take_photo", "self.bag.scan")
    assert "self_bag_scan" in said["self_camera_take_photo"] and said["self_bag_scan"] == "Own words."


def test_a_robot_without_a_bag_hears_nothing_of_it():
    assert descriptions("self.camera.take_photo") == {"self_camera_take_photo": "Own words."}
