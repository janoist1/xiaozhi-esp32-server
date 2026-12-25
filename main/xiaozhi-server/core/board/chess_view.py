"""The page that draws the chess board. It belongs to the chess service, a program of its own with another licence: the server passes its files on, so that
a tablet never reaches the service, and no file of it is in this repository. Only the names below, from the configured address."""
import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import requests

log = logging.getLogger(__name__)

NAMES = {"index.html": "text/html; charset=utf-8", "view.css": "text/css; charset=utf-8", "view.js": "text/javascript; charset=utf-8",
         **{f"pieces/{colour}{piece}.svg": "image/svg+xml" for colour in "wb" for piece in "KQRBNP"}}
MAX_BYTES = 2 * 1024 * 1024  # of one file
SECONDS = 5  # for one file
FRESH = 600  # s a file is kept before the service is asked again; without an answer the old one stays
AWAY = 3  # s without another question after a failure

_workers = ThreadPoolExecutor(2, thread_name_prefix="chess-view")
_files = {}  # (url, name) -> (time of the last question, body or None)
_asking = {}  # (url, name) -> task


def _fetch(url, name):
    until, body = time.monotonic() + SECONDS, bytearray()
    with requests.Session() as http:
        http.trust_env = False
        with http.get(f"{url.rstrip('/')}/view/{'' if name == 'index.html' else name}", timeout=(1, 2), allow_redirects=False, stream=True,
                      headers={"Accept-Encoding": "identity"}) as reply:
            if reply.status_code != 200 or reply.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError(f"HTTP {reply.status_code}")
            while chunk := reply.raw.read(16384):
                body += chunk
                if len(body) > MAX_BYTES or time.monotonic() > until:
                    raise ValueError("too large or too slow")
    return bytes(body)


async def _ask(url, name):
    old = _files.get((url, name), (0, None))[1]
    try:
        body = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_workers, _fetch, url, name), SECONDS + 1)
    except Exception as exc:
        log.warning("Chess view: %s not loaded (%s)", name, type(exc).__name__)
        body = old
    _files[url, name] = (time.monotonic(), body)
    return body


async def file(url, name):
    """The body of a file of NAMES, or None while the service is away."""
    asked, body = _files.get((url, name), (None, None))
    if asked is not None and time.monotonic() - asked < (FRESH if body else AWAY):
        return body
    task = _asking.get((url, name))
    if task is None:
        task = _asking[url, name] = asyncio.create_task(_ask(url, name))
        task.add_done_callback(lambda _: _asking.pop((url, name), None))
    return await asyncio.shield(task)
