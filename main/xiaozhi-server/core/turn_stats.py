"""How well the end of a turn is found in real use: numbers only, per household, situation and kind. No text, no sound, no names.

data/admin/turn_stats.json: {household: {"since": ts, "counts": {"talk/telling": {"turns": 12, "cut": 2, "joined": 1, "slow": 0, "pauses": [0, 1, 1, 0, 0]}}}}
turns: ended by the rules. cut: the child went on. joined: of these, answered as one turn. slow: "Hahó, ott vagy?" while waiting for the reply.
early (beside counts): {"drafts": 9, "used": 7, "on": [2.8, ...], "off": [4.1, ...]}: answers begun early and taken; seconds from the last word to the first
sound of the reply, for turns that such a start can serve, with the switch on and off; the last KEPT of each.
pauses: how long the child had been silent before it went on, see PAUSES."""
import json
import threading
import time
from pathlib import Path

from core.utils.history_store import atomic_json

PATH = "data/admin/turn_stats.json"
PAUSES = (1.0, 1.5, 2.0, 3.0)  # s; the last bucket holds everything longer
NO_HOUSEHOLD = "default"  # as core/device_scope.py calls it without a household list
SAVE_EVERY = 60  # s; a crash loses no more than this
KEPT = 300
_FIELDS = ("turns", "cut", "joined", "slow")

_lock = threading.Lock()
_write_lock = threading.Lock()
_data = None
_saved = _dirty = 0


def _clean(raw):
    """What of the file can be used. A damaged part is left out."""
    data = {}
    for house, item in raw.items() if isinstance(raw, dict) else ():
        counts = {}
        for key, row in (item.get("counts") or {}).items() if isinstance(item, dict) else ():
            try:
                pauses = [int(n) for n in row["pauses"]]
                if len(pauses) == len(PAUSES) + 1:
                    counts[str(key)] = {**{field: int(row[field]) for field in _FIELDS}, "pauses": pauses}
            except (KeyError, TypeError, ValueError):
                pass
        data[str(house)] = {"since": item.get("since") if isinstance(item, dict) else None, "counts": counts}
        early = item.get("early") if isinstance(item, dict) else None
        if isinstance(early, dict):
            data[str(house)]["early"] = {**{name: early[name] for name in ("drafts", "used") if type(early.get(name)) is int},
                                         **{name: [s for s in early[name] if type(s) in (int, float)][-KEPT:] for name in ("on", "off") if isinstance(early.get(name), list)}}
    return data


def _load():
    global _data
    if _data is None:
        try:
            _data = _clean(json.loads(Path(PATH).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _data = {}
    return _data


def add(household, situation, kind, *fields, pause=None):
    """Count. Only memory, so it may run on the event loop (the file is read once)."""
    global _dirty
    with _lock:
        house = _load().setdefault(str(household), {"since": int(time.time()), "counts": {}})
        row = house["counts"].setdefault(f"{situation or 'talk'}/{kind or 'complete'}", {**dict.fromkeys(_FIELDS, 0), "pauses": [0] * (len(PAUSES) + 1)})
        for field in fields:
            row[field] += 1
        if pause is not None:
            row["pauses"][sum(pause >= edge for edge in PAUSES)] += 1
        _dirty += 1


def early(household, what, seconds=None):
    """what: "drafts" or "used" counts one; "on" or "off" notes the seconds of one turn. Only memory, as add()."""
    global _dirty
    with _lock:
        row = _load().setdefault(str(household), {"since": int(time.time()), "counts": {}}).setdefault("early", {})
        if seconds is None:
            row[what] = row.get(what, 0) + 1
        else:
            row[what] = [*row.get(what, ()), round(seconds, 2)][-KEPT:]
        _dirty += 1


def due():
    with _lock:
        return bool(_dirty) and time.monotonic() - _saved >= SAVE_EVERY


def save():
    """Writes to the disk: never on the event loop."""
    global _saved, _dirty
    with _write_lock:
        with _lock:
            if not _dirty:
                return
            snapshot, _dirty, _saved = json.loads(json.dumps(_data)), 0, time.monotonic()
        atomic_json(Path(PATH), snapshot)


def read(household):
    """{"since": ts or None, "counts": {...}} of one household."""
    with _lock:
        return json.loads(json.dumps(_load().get(str(household)) or {"since": None, "counts": {}}))


def reset(household):
    global _dirty
    with _lock:
        _load().pop(str(household), None)
        _dirty += 1
    save()


def reset_cache():
    """Tests / file edited by hand: read again on next access."""
    global _data, _saved, _dirty
    with _lock:
        _data, _saved, _dirty = None, 0, 0
