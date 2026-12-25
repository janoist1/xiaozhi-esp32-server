"""ai-robot: when a turn ends, as the owner has set it on the admin page. One setting for the whole server.

data/admin/turn_end.json: {"waits": {"talk": 1100}, "filler": 5000, "repair": true, "overhear": false, "adapt": false, "ts": 1766300000}, waits in ms.
Only what differs is kept there. What counts, first to last: this file, turn_end in the configuration of the recogniser, the code.
A change applies from the next turn and survives a restart. A missing or damaged file, or a value outside the limits, changes nothing."""
import json
import threading
import time
from pathlib import Path

from core.providers.asr.turn_end import WAITS, tuned
from core.utils.history_store import atomic_json

PATH = "data/admin/turn_end.json"
LIMITS = (400, 8000)  # ms: below, everybody is cut off; above, the robot seems to be deaf
FILLER = 4500  # ms without a sound since the last word: "Hm, gondolkodom..." (core/thinking_filler.py)
FILLER_LIMITS = (2500, 15000)
SWITCHES = ("overhear", "repair", "adapt", "early", "words", "doze")  # overhear counts before repair; early: core/early_start.py, whose configuration is `early_start` and not here
ON = ("words", "doze")  # unless the configuration or the page says no

_lock = threading.Lock()
_write_lock = threading.Lock()  # not _lock: a slow disk must not hold up a turn
_chosen = None


def limits(name):
    return FILLER_LIMITS if name == "filler" else LIMITS


def _allowed(name, ms):
    low, high = limits(name)
    return type(ms) in (int, float) and low <= ms <= high  # A bool is no number here, and nan is in no range.


def _clean(raw):
    """What of the file can be used."""
    raw = raw if isinstance(raw, dict) else {}
    waits = raw.get("waits") if isinstance(raw.get("waits"), dict) else {}
    found = {"waits": {name: round(ms) for name, ms in waits.items() if name in WAITS and _allowed(name, ms)}}
    if _allowed("filler", raw.get("filler")):
        found["filler"] = round(raw["filler"])
    return {**found, **{name: raw[name] for name in SWITCHES if isinstance(raw.get(name), bool)}}


def chosen():
    """What is set on the page: {"waits": {...}} and, if set, filler and the SWITCHES. Do not change it."""
    global _chosen
    with _lock:
        if _chosen is None:
            try:
                _chosen = _clean(json.loads(Path(PATH).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                _chosen = _clean(None)
        return _chosen


def store(change):
    """change: {"waits": {name: ms or None}, "filler": ms or None, "repair": bool or None, "adapt": ...}. None goes back to the default.
    Nothing is kept if one value is wrong."""
    global _chosen
    waits = change.get("waits", {})
    if not isinstance(waits, dict) or set(waits) - set(WAITS) or set(change) - {"waits", "filler", *SWITCHES}:
        raise ValueError("Unknown setting")
    if any(ms is not None and not _allowed(name, ms) for name, ms in (*waits.items(), ("filler", change.get("filler")))):
        raise ValueError("Outside the limits")
    if any(change.get(name) not in (None, True, False) or type(change.get(name)) in (int, float) for name in SWITCHES):
        raise ValueError("Not a switch")
    with _write_lock:
        now = chosen()
        merged = {**now, **change, "waits": {**now["waits"], **waits}}
        merged["waits"] = {name: round(ms) for name, ms in merged["waits"].items() if ms is not None}
        _write({name: value for name, value in merged.items() if value is not None})


def reset():
    """Everything back to the default."""
    with _write_lock:
        _write({"waits": {}})


def _write(data):
    global _chosen
    atomic_json(Path(PATH), {**data, "ts": int(time.time())})
    with _lock:
        _chosen = _clean(data)


def reset_cache():
    """Tests / file edited by hand: read again on next access."""
    global _chosen
    with _lock:
        _chosen = None


def defaults(params):
    """({"waits": all of them, "filler", and the SWITCHES} without the page, what was wrong in the configuration)."""
    params = params if isinstance(params, dict) else {}
    waits, wrong = tuned(params.get("waits"))
    return {"waits": waits, "filler": FILLER, **{name: params.get(name, name in ON) is True for name in SWITCHES}}, wrong


def effective(params):
    """What counts now. params: turn_end of the recogniser's configuration."""
    base, page = defaults(params)[0], chosen()
    return {**base, **page, "waits": {**base["waits"], **page["waits"]}}


def dozes():
    """Not a matter of the recogniser, so only the page counts."""
    return chosen().get("doze", True)


def filler_s():
    return chosen().get("filler", FILLER) / 1000
