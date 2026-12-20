"""Best-effort observation of the active sentence, from text input through playback."""
import json
import logging
import threading
import time
from functools import wraps

from core.utils.history_store import local_ts
from core.voiceid import output

log = logging.getLogger(__name__)
_lock = threading.RLock()
services = None  # Installed once at startup, never copied into per-connection config.


def observe(func):
    @wraps(func)
    def guarded(*args, **kwargs):
        if services is None:
            return
        try:
            with _lock:
                return func(*args, **kwargs)
        except Exception as exc:
            log.warning("Turn observation failed (%s)", type(exc).__name__)
    return guarded


def _active(conn, sid):
    turn = getattr(conn, "_history_turn", None)
    if turn and turn["sid"] == sid:
        return turn


@observe
def begin(conn, sid, user, wake=False, speaker=None):
    if sid != conn.sentence_id or _active(conn, sid):
        return
    finish(conn, aborted=True)
    if isinstance(user, str) and user.lstrip().startswith("{"):
        try:
            user = json.loads(user).get("content", user)
        except (AttributeError, ValueError):
            pass
    conn._history_turn = dict(sid=sid, session_id=conn.session_id, ts=local_ts(),
                              device_id=conn.device_id or "", user=user or "", assistant="", tools=[],
                              flags=dict(wake=wake, aborted=False, filler=False, error=False),
                              latency={})
    if hasattr(conn, "voice_household"):
        conn._history_turn["household"] = conn.voice_household or "unknown"
    from core.voiceid import VoiceTurn
    if isinstance(speaker, VoiceTurn):
        conn._history_turn.update(speaker.history())


@observe
def spoken(conn, sid, text):
    turn = _active(conn, sid)
    if turn and text:
        turn["assistant"] = (turn["assistant"] + " " + output(conn, text).strip()).strip()


@observe
def timing(conn, sid, latency, filler):
    turn = _active(conn, sid)
    if turn:
        turn["latency"] = latency
        turn["flags"]["filler"] |= filler


@observe
def flag(conn, sid, name):
    turn = _active(conn, sid)
    if turn:
        turn["flags"][name] = True


@observe
def tool_start(conn, sid, data, arguments):
    turn = _active(conn, sid)
    if turn:
        call = dict(name=data["name"], arguments=arguments, start=time.monotonic())
        turn["tools"].append(call)
        return call


@observe
def tool_end(conn, sid, call, result, failed=False):
    turn = _active(conn, sid)
    if turn and call:
        call["duration_ms"] = round((time.monotonic() - call.pop("start")) * 1000)
        call["error" if failed else "result"] = output(conn, result)
        turn["flags"]["error"] |= failed


@observe
def finish(conn, sid=None, aborted=False):
    turn = getattr(conn, "_history_turn", None)
    if not turn or (sid is not None and turn["sid"] != sid):
        return
    conn._history_turn = None
    turn["flags"]["aborted"] = aborted
    for call in turn["tools"]:
        if call.pop("start", None) is not None:
            call["error"] = "Megszakítva"
    if not turn["latency"]:
        from core.utils import turn_timing
        turn["latency"] = turn_timing.snapshot(conn, turn["sid"])
    services.history.append(turn)


# ai-robot: live connections by device, for the admin panel's device MCP calls (audio tuning).
_live = {}


def connected(conn):
    device = getattr(conn, "device_id", None)
    if device:
        _live[str(device).lower()] = conn


def live_connection(device):
    conn = _live.get(str(device or "").lower())
    websocket = getattr(conn, "websocket", None)
    if conn is None or getattr(getattr(websocket, "state", None), "name", "OPEN") != "OPEN":
        return None
    return conn


def disconnected(conn, ws):
    device = str(getattr(conn, "device_id", None) or "").lower()
    if _live.get(device) is conn:
        del _live[device]
    from core.voiceid import disconnect
    disconnect(conn)
    finish(conn, aborted=True)
    if services:
        protocol = getattr(ws, "protocol", None)
        order = getattr(protocol, "close_rcvd_then_sent", None)
        side = {True: "client", False: "server"}.get(order)
        if side is None:
            if getattr(protocol, "close_rcvd", None):
                side = "client"
            elif getattr(protocol, "close_sent", None):
                side = "server"
        services.devices.disconnect(getattr(conn, "device_id", None), getattr(ws, "close_code", None), side)


def memories(conn):
    if services:
        try:
            from core.utils.history_store import household_of
            if hasattr(conn, "voice_household"):
                return services.memories.prompt(conn.voice_household) if conn.voice_household else ""
            return services.memories.prompt(household_of(conn.common_config, conn.device_id))
        except Exception:
            log.warning("Memory block unavailable")
    return ""
