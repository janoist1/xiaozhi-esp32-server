"""What the server says by itself, in many wordings: nothing twice in a row, and a rule only until it is known."""
import json
import random
import threading
from functools import lru_cache

from core import kids


@lru_cache(maxsize=1)
def catalog():
    """Situation -> lines. Shipped with the server and covered by tests, so a damaged file is a deployment error."""
    return json.loads((kids.ASSETS / "lines_hu.json").read_text(encoding="utf-8"))["lines"]


class Lines:
    """The lines of one conversation. A turn that is dropped later may use some up; that does no harm."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bags, self._last, self._taught = {}, {}, {}

    def say(self, key, **slots):
        return self.draw(key, catalog()[key]).format(**slots)

    def draw(self, key, options):
        """One of the options, like from a shuffled bag: none comes back before all were used, and never twice in a row."""
        with self._lock:
            bag = self._bags.setdefault(key, [])
            if not bag:
                bag += random.sample(options, len(options))
                if len(bag) > 1 and bag[-1] == self._last.get(key):
                    bag.insert(0, bag.pop())
            self._last[key] = bag.pop()
            return self._last[key]

    def last(self, key):
        return self._last.get(key, "")

    def once(self, key):
        """A line that this conversation has not heard yet, or None when all were said."""
        with self._lock:
            if key not in self._bags:
                self._bags[key] = random.sample(catalog()[key], len(catalog()[key]))
            return self._bags[key].pop() if self._bags[key] else None

    def teach(self, key, times=2):
        """Whether to explain it (again): True for the first calls of a conversation."""
        with self._lock:
            self._taught[key] = self._taught.get(key, 0) + 1
            return self._taught[key] <= times


def of(conn):
    found = getattr(conn, "kids_lines", None)
    if not isinstance(found, Lines):
        found = conn.kids_lines = Lines()
    return found
