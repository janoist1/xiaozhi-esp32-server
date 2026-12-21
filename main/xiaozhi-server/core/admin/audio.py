"""Remote audio tuning through the robot's device MCP tools (only while it is connected).

The robot keeps a WebSocket only during a conversation, so the panel can read or change the tuning only then.
Firmware (r28+): self.audio.get_tuning (no args) and self.audio.set_tuning {micpga, miclevel, wwecho, aeclead, post_gain_playback_db}.
Both are user-only tools: the robot leaves them out of its tools/list (so the LLM never gets them), but
tools/call works. That is why this module sends tools/call itself instead of upstream call_mcp_tool, which
only calls tools seen in tools/list.
"""
import asyncio
import json
import logging
import re

from core.utils import turn_record
from core.utils.log_redact import SENSITIVE, safe_text

log = logging.getLogger(__name__)
GET_TOOL = "self.audio.get_tuning"
SET_TOOL = "self.audio.set_tuning"
# name -> (min, max); validated here too, never trust the browser. micpga: 3 dB steps; wwecho -1 = default; aeclead
# in 24 kHz samples, + = echo reference ahead, - = delayed, one-time (not saved).
FIELDS = {"micpga": (0, 24), "miclevel": (1, 5), "wwecho": (-1, 99), "aeclead": (-2400, 4800),
          "post_gain_playback_db": (0, 24)}
# Mic uplink (firmware r33+; aec_listen dropped in r34): -1 = back to the firmware default. enc_bitrate_kbps: 0 = auto or 6-64.
UPLINK = {"enc_complexity": (0, 10), "enc_bitrate_kbps": (0, 64), "enc_dtx": (0, 1), "enc_vbr": (0, 1),
          "afe_gain_x10": (1, 100), "ns": (0, 1), "agc": (0, 1), "agc_gain_db": (0, 90),
          "agc_target_dbfs": (0, 31), "vad_mode": (0, 4)}
TIMEOUT = 8


class Unsupported(Exception):
    """The robot answered with an MCP error: this firmware has no such tool."""


# snake_case field names (e.g. uplink_pending_reboot) look like opaque tokens to safe_text; keep them.
_FIELD = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")


def _text(value, limit):
    text = str(value)
    if len(text) <= 40 and _FIELD.fullmatch(text) and not SENSITIVE.search(text):
        return text
    return safe_text(text)[:limit]


def _clean(value, depth=0):
    """Only plain JSON values from the robot, as short safe text."""
    if isinstance(value, dict) and depth < 3:
        return {_text(k, 60): _clean(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list) and depth < 3:
        return [_clean(v, depth + 1) for v in value[:40]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _text(value, 200)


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
            if name == "micpga" and value % 3:
                raise ValueError("micpga: 3 dB steps")
            changes[name] = value
    for name, (low, high) in UPLINK.items():
        if name in body and body[name] is not None:
            value = body[name]
            if type(value) is not int or not (value == -1 or low <= value <= high):
                raise ValueError(f"Invalid {name}")
            if name == "enc_bitrate_kbps" and 0 < value < 6:
                raise ValueError("enc_bitrate_kbps: 0 or 6-64")
            changes[name] = value
    if not changes:
        raise ValueError("Nothing to change")
    return changes


async def _send(conn, payload):
    from core.providers.tools.device_mcp.mcp_handler import send_mcp_message

    await send_mcp_message(conn, payload)


async def _call(conn, tool, args):
    """tools/call on the robot; returns content[0].text. Raises TimeoutError, Unsupported."""
    client = conn.mcp_client
    call_id = await client.get_next_id()
    future = asyncio.get_running_loop().create_future()
    await client.register_call_result_future(call_id, future)
    try:
        await _send(conn, {"jsonrpc": "2.0", "id": call_id, "method": "tools/call",
                                      "params": {"name": tool, "arguments": args}})
        try:
            raw = await asyncio.wait_for(future, timeout=TIMEOUT)
        except asyncio.TimeoutError:
            raise TimeoutError("robot did not answer") from None
        except Exception as exc:  # JSON-RPC error from the robot (rejected future)
            raise Unsupported(str(exc)) from None
    finally:
        await client.cleanup_call_result(call_id)
    if isinstance(raw, dict):
        if raw.get("isError"):
            raise Unsupported("tool error")
        content = raw.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict) and "text" in content[0]:
            return content[0]["text"]
    return json.dumps(raw) if isinstance(raw, dict) else str(raw)


async def _target(device, scope=None, session_id=None):
    """(conn, status) for a live connection of this device whose MCP session is up."""
    conn = await asyncio.to_thread(turn_record.live_connection, device, scope, session_id)
    if conn is None:
        return None, {"connected": False}
    if scope and not scope.policy.allows("device_mcp", GET_TOOL):
        return None, {"connected": True, "supported": False}
    client = getattr(conn, "mcp_client", None)
    if client is None or not await client.is_ready():
        return None, {"connected": True, "supported": False}
    return conn, {"connected": True, "supported": True}


async def read(device, scope=None, session_id=None):
    conn, status = await _target(device, scope, session_id)
    if conn is not None:
        try:
            status["tuning"] = _parse(await _call(conn, GET_TOOL, {}))
        except Unsupported:
            return dict(status, supported=False)
    return status


async def write(device, body, scope=None, session_id=None):
    changes = validate(body)
    conn, status = await _target(device, scope, session_id)
    if conn is None:
        return status
    log.info("Audio tuning change: %s", ", ".join(f"{k}={v}" for k, v in changes.items()))
    try:
        result = _parse(await _call(conn, SET_TOOL, changes))
    except Unsupported:
        return dict(status, supported=False)
    if "error" in result:  # the robot validated and changed nothing
        return dict(status, error=result["error"])
    status["tuning"] = result  # set_tuning answers with the new state (get_tuning format)
    return status


async def set_volume(device, volume, scope=None):
    """Live speaker level, independent of the playback gain tuning."""
    if type(volume) is not int or not 0 <= volume <= 100:
        raise ValueError("Invalid volume")
    conn, status = await _target(device, scope)
    if not status["connected"]:
        raise ConnectionError("Robot is offline")
    tool = "self.audio_speaker.set_volume"
    if conn is None or scope and not scope.policy.allows("device_mcp", tool):
        raise Unsupported()
    if await _call(conn, tool, {"volume": volume}) not in ("true", "True"):
        raise Unsupported()
