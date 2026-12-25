"""Best-effort observation of the active sentence, from text input through playback."""
import json
import logging
import threading
import time
from functools import wraps

from core import board, households
from core.utils.history_store import local_ts
from core.voiceid import output

log = logging.getLogger(__name__)
_lock = threading.RLock()
services = None  # Compatibility fallback for standalone callers without a bound service.


def bound(conn):
    return getattr(conn, "services", services)


def observe(func):
    @wraps(func)
    def guarded(*args, **kwargs):
        if bound(args[0]) is None:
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
    elif getattr(conn, "scope", None):
        # The legacy store survives a household change while this turn is pending.
        conn._history_turn["household"] = conn.scope.household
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
def kids(conn, sid, info):
    """The age and the prepared items a children's mode used. HistoryStore keeps known fields only."""
    turn = _active(conn, sid)
    if turn:
        turn["kids"] = {**turn.get("kids", {}), **info}


@observe
def asked(conn, sid, messages, functions):
    """The request that goes to the model now. A tool call or a remark makes more of them in one turn."""
    turn = _active(conn, sid)
    if turn:
        turn.setdefault("prompts", []).append(dict(at=local_ts(), messages=list(messages), tools=list(functions or ())))


@observe
def thread(conn, sid, info):
    """The thread note as this turn's first request had it, see core/thread_adapter.py."""
    turn = _active(conn, sid)
    if turn:
        turn["thread"] = {**info, **turn.get("thread", {})}


@observe
def thread_kept(conn, sid, ms):
    """The keeper has worked after this turn. True: noted, the turn is not written down yet."""
    turn = _active(conn, sid)
    if turn:
        turn.setdefault("thread", {}).setdefault("ms", []).append(ms)
        return True


@observe
def tool_start(conn, sid, data, arguments):
    turn = _active(conn, sid)
    if turn:
        if data["name"] == "board_show":
            arguments = board.summary(arguments)
        call = dict(name=data["name"], arguments=arguments, start=time.monotonic())
        turn["tools"].append(call)
        return call


@observe
def tool_end(conn, sid, call, result, failed=False):
    turn = _active(conn, sid)
    if turn and call:
        call["duration_ms"] = round((time.monotonic() - call.pop("start")) * 1000)
        if call["name"] == "board_show":
            result = board.outcome(result)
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
    bound(conn).history.append(turn)


# Key by scope, normalized device and socket session for ingress audio tuning.
_live = {}
_connections = 0  # robots that have connected since the start


class AmbiguousTarget(ValueError):
    pass


def _key(conn):
    return (getattr(getattr(conn, "scope", None), "key", "legacy"),
            households.normalize(getattr(conn, "device_id", None)), getattr(conn, "session_id", None))


def connected(conn):
    global _connections
    key = _key(conn)
    if key[1]:
        with _lock:
            _live[key] = conn
            _connections += 1


def activity():
    """(how many robots have connected since the start, is one connected now)"""
    with _lock:
        return _connections, bool(_live)


def live_sessions(device, scope=None):
    target = (scope.key if scope else "legacy", households.normalize(device))
    with _lock:
        matches = [(key[2], c) for key, c in _live.items() if key[:2] == target]
    return {sid: c for sid, c in matches
            if getattr(getattr(getattr(c, "websocket", None), "state", None), "name", "OPEN") == "OPEN"
            and (not getattr(c, "scope", None) or c.scope.current())}


def live_connection(device, scope=None, session_id=None):
    matches = live_sessions(device, scope)
    if session_id is not None:
        if session_id not in matches:
            raise ValueError("Not a live session")
        return matches[session_id]
    if len(matches) > 1:
        raise AmbiguousTarget()
    return next(iter(matches.values()), None)


def disconnected(conn, ws):
    with _lock:
        key = _key(conn)
        if _live.get(key) is conn:
            del _live[key]
    conn._phrase_turns = {}
    from core.voiceid import disconnect
    disconnect(conn)
    finish(conn, aborted=True)
    services = bound(conn)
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
    services = bound(conn)
    if services:
        try:
            from core.utils.history_store import household_of
            if hasattr(conn, "voice_household"):
                return services.memories.prompt(conn.voice_household) if conn.voice_household else ""
            return services.memories.prompt(household_of(conn.common_config, conn.device_id))
        except Exception:
            log.warning("Memory block unavailable")
    return ""
