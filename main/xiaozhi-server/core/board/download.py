"""Files of other services for the board: only so large, only so long, and once for all who ask at the same time."""
import asyncio
import time

import requests

SECONDS = 5  # for one file


def fetch(url, most, *, headers=None, wait=3, plain=False):
    """In a worker. The body, or an exception. most: bytes. wait: s without a byte. plain: a packed body is refused."""
    until, body = time.monotonic() + SECONDS, bytearray()
    with requests.Session() as http:
        http.trust_env = False
        with http.get(url, timeout=(1, wait), allow_redirects=False, stream=True, headers={"Accept-Encoding": "identity", **(headers or {})}) as reply:
            if reply.status_code != 200 or plain and reply.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError(f"HTTP {reply.status_code}")
            for chunk in reply.iter_content(4096):
                body += chunk
                if len(body) > most or time.monotonic() > until:
                    raise ValueError("too large or too slow")
    return bytes(body)


async def within(pool, work, *args):
    """fetch() or what uses it, in a pool of its own. Nobody waits longer, even when the worker does."""
    return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(pool, work, *args), SECONDS + 1)


async def once(asking, key, work, *args):
    """What work(*args) returns, a coroutine function that runs once for all who ask meanwhile. It goes on when one of them gives up.
    asking: the running tasks by key, kept by the caller."""
    task = asking.get(key)
    if task is None:
        task = asking[key] = asyncio.create_task(work(*args))
        task.add_done_callback(lambda _: asking.pop(key, None))
    return await asyncio.shield(task)
