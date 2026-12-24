"""How many tries one visitor gets. In memory, and the first thing a try meets."""
import time
from collections import OrderedDict, deque
from ipaddress import ip_address, ip_network

WINDOW = 600
PER_SOURCE = 10
PER_SITE = 60
SIZE = 4096


class Limiter:
    def __init__(self):
        self.tries = OrderedDict()  # source -> when, the longest unused first

    def _wait(self, key, most, now):
        tries = self.tries.get(key, ())
        while tries and tries[0] <= now - WINDOW:
            tries.popleft()
        return tries[0] + WINDOW - now if len(tries) >= most else 0

    def wait(self, address, count=True):
        """0 and the try counts, or the seconds until the next one. count=False only looks."""
        now, address = time.monotonic(), ip_address(address or "::")
        limits = [(address, PER_SOURCE)]
        if address.version == 6:  # One customer has a /64 or more. The /48 goes first, so that a refused one adds no row.
            limits = [(ip_network((address, 48), strict=False), PER_SITE), (ip_network((address, 64), strict=False), PER_SOURCE)]
        for key, most in limits:
            if wait := self._wait(key, most, now):
                return wait
        if not count:
            return 0
        for key, _ in limits:
            self.tries.setdefault(key, deque()).append(now)
            self.tries.move_to_end(key)
        while len(self.tries) > SIZE:
            self.tries.popitem(last=False)
        return 0
