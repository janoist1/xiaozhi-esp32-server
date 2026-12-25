"""The switch of the thread (core/thread_adapter.py) on the admin page, one for the whole server. data/admin/thread_note.json: {"mode": "watch", "ts": 1766300000}
A change applies from the next turn. A missing or damaged file means off."""
import json
import threading
import time
from pathlib import Path

from core.utils.history_store import atomic_json

PATH = "data/admin/thread_note.json"
MODES = ("off", "watch", "on")  # watch: the note is kept and shown on the history page, and changes nothing

_lock = threading.Lock()
_mode = None


def mode():
    global _mode
    with _lock:
        if _mode is None:
            try:
                found = json.loads(Path(PATH).read_text(encoding="utf-8"))["mode"]
            except (OSError, ValueError, KeyError, TypeError):
                found = None
            _mode = found if found in MODES else "off"
        return _mode


def store(wanted):
    global _mode
    if wanted not in MODES:
        raise ValueError("Unknown mode")
    atomic_json(Path(PATH), {"mode": wanted, "ts": int(time.time())})
    with _lock:
        _mode = wanted


def reset_cache():
    """Tests / file edited by hand: read again on next access."""
    global _mode
    with _lock:
        _mode = None
