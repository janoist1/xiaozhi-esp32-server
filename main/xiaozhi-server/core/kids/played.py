"""Which prepared quiz questions and tales a robot had recently, so they do not come back too soon."""
import random
import threading

from core.utils import humor

_lock = threading.Lock()


def draw(conn, kind, pool, *, rng=random):
    """(item, remember) or (None, None). remember() writes the history and must run outside the turn lock."""
    if not pool:
        return None, None
    try:
        device, path = humor._identity(conn)
        path = path and path.with_name("kids_played.json")
    except (OSError, ValueError, RuntimeError):
        device, path = "", None
    with _lock:  # Without a device history (demo) at least this connection remembers.
        recent = humor._history(path).get(device, {}).get(kind, []) if path else list(getattr(conn, "kids_drawn", ()))
    fresh = [item for item in pool if item["id"] not in recent]
    by_id = {item["id"]: item for item in pool}
    item = rng.choice(fresh) if fresh else by_id[next(key for key in recent if key in by_id)]

    def remember():
        if not path:
            conn.kids_drawn = [key for key in getattr(conn, "kids_drawn", ()) if key != item["id"]] + [item["id"]]
        else:
            with _lock:
                humor._remember(path, device, kind, item["id"], 150)
    return item, remember
