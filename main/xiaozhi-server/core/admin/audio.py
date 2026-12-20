"""Remote audio tuning through the robot's device MCP tools (only while it is connected).

The robot keeps a WebSocket only during a conversation, so the panel can read or change the tuning only then.
The firmware tools: self.audio.get_tuning (no args) and self.audio.set_tuning {micpga, miclevel, wwecho, aeclead}.
"""
import json
import logging

from core.utils import turn_record
from core.utils.log_redact import safe_text
from core.utils.util import sanitize_tool_name

log = logging.getLogger(__name__)
GET_TOOL = "self.audio.get_tuning"
SET_TOOL = "self.audio.set_tuning"
# name -> (min, max); validated here too, never trust the browser
FIELDS = {"micpga": (0, 24), "miclevel": (1, 5), "wwecho": (-1, 99), "aeclead": (0, 4800)}
TIMEOUT = 8


def _clean(value, depth=0):
    """Only plain JSON values from the robot, as short safe text."""
    if isinstance(value, dict) and depth < 3:
        return {safe_text(k)[:60]: _clean(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list) and depth < 3:
        return [_clean(v, depth + 1) for v in value[:40]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return safe_text(str(value))[:200]


def _parse(text):
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {"raw": safe_text(str(text))[:500]}
    return _clean(data) if isinstance(data, dict) else {"raw": safe_text(str(text))[:500]}


def validate(body):
    changes = {}
    for name, (low, high) in FIELDS.items():
        if name in body and body[name] is not None:
            value = body[name]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Invalid {name}")
            changes[name] = value
    if not changes:
        raise ValueError("Nothing to change")
    return changes


async def _call(conn, tool, args):
    from core.providers.tools.device_mcp.mcp_handler import call_mcp_tool

    return await call_mcp_tool(conn, conn.mcp_client, sanitize_tool_name(tool), json.dumps(args), timeout=TIMEOUT)


async def _target(device):
    """(conn, status) for a live, tool-capable connection of this device."""
    conn = turn_record.live_connection(device)
    if conn is None:
        return None, {"connected": False}
    client = getattr(conn, "mcp_client", None)
    if client is None or not await client.is_ready() or not client.has_tool(sanitize_tool_name(GET_TOOL)):
        return None, {"connected": True, "supported": False}
    return conn, {"connected": True, "supported": True}


async def read(device):
    conn, status = await _target(device)
    if conn is not None:
        status["tuning"] = _parse(await _call(conn, GET_TOOL, {}))
    return status


async def write(device, body):
    changes = validate(body)
    conn, status = await _target(device)
    if conn is None:
        return status
    if not conn.mcp_client.has_tool(sanitize_tool_name(SET_TOOL)):
        return dict(status, supported=False)
    log.info("Audio tuning change: %s", ", ".join(f"{k}={v}" for k, v in changes.items()))
    status["result"] = _parse(await _call(conn, SET_TOOL, changes))
    status["tuning"] = _parse(await _call(conn, GET_TOOL, {}))
    return status
