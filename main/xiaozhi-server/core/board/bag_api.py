"""What the cloud of the LED bags knows, for the chooser on the board: the bags, what is on one of them, and the pictures. Only reads; the robot does
the Bluetooth work and reports it there itself. Nothing here is asked on a timer, because every question also costs that service a write.

The address and the token stay in this process. Neither they nor a signed link may reach a log, a page or the model, so an error only has a type."""
import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlsplit

import requests

from .validation import UNSAFE

log = logging.getLogger(__name__)

GALLERY = "varazstaska.istvan.io"  # the public pictures
LOCAL = "127.0.0.1"  # a pretend service of the scenarios, the only one without https
SECONDS = 5  # for one answer
MAX_JSON, MAX_GIF, MAX_GIFS = 1024 * 1024, 512 * 1024, 16 * 1024 * 1024  # bytes: an answer, a picture, all kept pictures
FRESH = {"bags": 60, "catalog": 600, "gif": 86400}  # s an answer is kept
AWAY = 3  # s without another question about a picture that did not come
ANSWERS = 64  # kept at most
FACTORY = range(50, 62)
NO_PICTURE = (84, 85)  # an image message and a text

_readers = ThreadPoolExecutor(4, thread_name_prefix="bag-api")
_painters = ThreadPoolExecutor(4, thread_name_prefix="bag-gif")  # Pictures of a slow page must not hold up the next answer.
_answers = OrderedDict()  # (api, path) -> (time, answer)
_gifs = OrderedDict()  # mark of a picture -> (time, body or None)
_asking = {}  # mark of a picture -> task


class Away(Exception):
    """No usable answer now."""


@dataclass(frozen=True)
class Api:
    url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Bag:
    name: str  # an access code: it goes nowhere but to the service
    nick: str
    size: str
    round: bool = False


@dataclass(frozen=True)
class Slot:
    slot: int
    id: str
    own: bool
    label: str


@dataclass(frozen=True)
class State:
    slots: tuple = ()
    playing: frozenset | None = None  # None: not known
    dark: bool = False
    factory: bool = False  # the built-in programs are still there


@dataclass(frozen=True)
class Picture:
    id: str
    title: str
    own: bool  # of the household, else of the public gallery
    size: str
    url: str = field(default="", repr=False)
    packs: tuple = ()
    match: int = 0

    @property
    def mark(self):
        """The link of an own picture is signed anew each time. The one of the gallery changes with its version."""
        return (self.id, self.size) if self.own else self.url


@dataclass(frozen=True)
class Found:
    total: int
    packs: tuple  # ((id, title), ...)
    pictures: tuple


def api(config):
    """The configured service, or None: then the chooser is nowhere."""
    section = (config or {}).get("bag_board")
    url, token = (section.get(key) for key in ("url", "token")) if isinstance(section, dict) else (None, None)
    if not (isinstance(url, str) and isinstance(token, str) and url.strip() and token.strip()):
        return None
    try:
        parts = urlsplit(url.strip())
        fine = parts.hostname and (parts.scheme == "https" or parts.scheme == "http" and parts.hostname == LOCAL)
    except ValueError:
        return None
    if not fine or "@" in parts.netloc or parts.query or parts.fragment:
        return None
    return Api(url.strip().rstrip("/"), token.strip())


def _link(service, url):
    """The address of a picture, or "" when it is not one of the two places where pictures may come from."""
    try:
        parts, home = urlsplit(url), urlsplit(service.url)
    except (TypeError, ValueError, AttributeError):
        return ""
    known = (parts.scheme, parts.netloc) in (("https", GALLERY), (home.scheme, home.netloc))
    return url if known else ""


def name(value, otherwise):
    """A title of the family as it can be shown: one short line without markup."""
    return " ".join(UNSAFE.sub(" ", " ".join(str(value or "").split())).split())[:60].strip() or otherwise


def _fetch(url, most, headers):
    until, body = time.monotonic() + SECONDS, bytearray()
    with requests.Session() as http:
        http.trust_env = False
        with http.get(url, timeout=(1, 3), allow_redirects=False, stream=True, headers={"Accept-Encoding": "identity", **headers}) as reply:
            if reply.status_code != 200:
                raise ValueError("not found")
            for chunk in reply.iter_content(4096):
                body += chunk
                if len(body) > most or time.monotonic() > until:
                    raise ValueError("too large or too slow")
    return bytes(body)


async def _in(pool, *work):
    return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(pool, *work), SECONDS + 1)


def _json(service, path):
    return json.loads(_fetch(service.url + path, MAX_JSON, {"Authorization": f"Bearer {service.token}"}))


async def _ask(service, path, kind=None):
    """The answer to a GET. kind: how long it may be kept, else it is asked anew."""
    key = service, path
    asked, old = _answers.get(key, (None, None))
    if asked is not None and time.monotonic() - asked < FRESH[kind]:
        _answers.move_to_end(key)
        return old
    try:
        answer = await _in(_readers, _json, service, path)
        if isinstance(answer, dict) and answer.get("gallery_error"):  # Only a part of it.
            return answer if old is None else old
    except Exception as exc:
        log.warning("Bag service: no answer (%s)", type(exc).__name__)
        if old is None:
            raise Away from None
        return old
    if kind:
        _answers[key] = time.monotonic(), answer
        _answers.move_to_end(key)
        while len(_answers) > ANSWERS:
            _answers.popitem(last=False)
    return answer


def _read(build):
    """Whatever else the service sends is no answer."""
    try:
        return build()
    except (KeyError, TypeError, ValueError, AttributeError):
        log.warning("Bag service: an answer that nobody understands")
        raise Away from None


async def bags(service):
    rows = await _ask(service, "/v1/bags", "bags")
    if not isinstance(rows, list):  # An empty object would read like a family without a bag.
        rows = None
    return _read(lambda: [Bag(str(row["ble_name"]), name(row.get("nick"), ""), f"{int(row.get('w') or 64)}x{int(row.get('h') or 64)}", bool(row.get("round")))
                          for row in rows])


async def state(service, bag):
    """The last known state of a bag, never an old answer."""
    row = await _ask(service, "/v1/bags/" + quote(bag.name, safe=""))

    def build():
        slots = tuple(Slot(int(s["slot"]), str(s.get("gallery_id") or s.get("library_id") or ""), not s.get("gallery_id"), name(s.get("label"), "Kép"))
                      for s in row["slots"] if int(s["slot"]) not in NO_PICTURE)
        playlist = row.get("playlist")
        return State(slots, frozenset(map(int, playlist["slots"])) if playlist else None, row.get("power") is False,
                     row.get("factory_deleted") is False and not any(s.slot in FACTORY for s in slots))
    return _read(build)


async def catalog(service, *, size, ids=(), limit=6, offset=0, **wanted):
    """wanted: pack, q or source."""
    asked = {**wanted, **({"ids": ",".join(ids)} if ids else {}), "size": size, "limit": limit, "offset": offset}
    answer = await _ask(service, "/v1/catalog?" + urlencode(asked), "catalog")

    def picture(item):
        return Picture(str(item["id"]), name(item.get("title"), "Kép"), item.get("source") != "gallery", str(item.get("size") or size),
                       _link(service, item.get("url")), tuple(map(str, item.get("packs") or ())), int(item.get("match") or 0))
    return _read(lambda: Found(int(answer["total"]), tuple((str(p["id"]), name(p.get("title"), str(p["id"]))) for p in answer.get("packs") or ()),
                               tuple(map(picture, answer["items"]))))


def _paint(url):
    body = _fetch(url, MAX_GIF, {})  # Without the token: the link is enough.
    if not re.match(rb"GIF8[79]a", body):
        raise ValueError("not a GIF")
    return body


async def _load(picture):
    try:
        body = await _in(_painters, _paint, picture.url)
    except Exception as exc:
        log.warning("Bag picture not loaded (%s)", type(exc).__name__)
        body = None
    keep(picture, body)
    return body


def keep(picture, body):
    _gifs[picture.mark] = time.monotonic(), body
    _gifs.move_to_end(picture.mark)
    size = sum(len(kept or b"") for _, kept in _gifs.values())
    while size > MAX_GIFS or len(_gifs) > 1000:
        size -= len(_gifs.popitem(last=False)[1][1] or b"")


async def gif(picture):
    """The body of a picture, or None."""
    asked, body = _gifs.get(picture.mark, (None, None))
    if asked is not None and time.monotonic() - asked < (FRESH["gif"] if body else AWAY):
        _gifs.move_to_end(picture.mark)
        return body
    if not picture.url:
        return None
    task = _asking.get(picture.mark)
    if task is None:
        task = _asking[picture.mark] = asyncio.create_task(_load(picture))
        task.add_done_callback(lambda _: _asking.pop(picture.mark, None))
    return await asyncio.shield(task)
