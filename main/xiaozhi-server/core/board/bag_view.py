"""The chooser of the LED bags' pictures on the board: numbered tiles that a child picks by voice. This module knows what is shown and what each number
means; plugins_func/functions/bag_board.py is the tool that the model calls. The state belongs to one conversation (conn.bag_chooser)."""
import asyncio
import json
import secrets
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date

from core import board
from core.agent_policy import allowed
from core.households import normalize
from core.utils.stop_phrases import fold

from . import bag_api

NAME = "Varázstáska"  # What the child says and what is shown. Nothing else depends on it.
ID = "bags"  # of the operation on the board
SIZE = 6  # tiles of a page
FRAMES = 60  # of the 120 frames of a board's session; then a new one begins, so that the rest stays for the conversation
AGAIN = 0.3  # s until the board is asked again when it takes no more pictures in this second
PICTURES = 48  # that one board may load
SPOKEN_WITHIN = 15  # s between the child's last word and its turn. An older mark is of another turn, this one was not spoken.
NEEDS = ("self_bag_show_anim", "self_bag_list_anims", "self_bag_play", "self_bag_remove_anim")  # tools of the robot

# The topics in their order, each with the picture that stands for it. Their titles come from the catalog.
TOPICS = {"csalad": "family_pan", "kicsi": "bear", "lany": "unicorn", "fiu": "rocket", "mokas": "jumpcat", "karacsony": "santa", "utazos": "hotair",
          "iskola": "drawing", "magyar": "puli", "3d": "globe3d", "kerek": "smile"}
OWN, OWN_TITLE = "own", "Varázslataink"  # what the family has made by magic
FACTORY_TITLE = "Gyári animációk"

INSTRUCTION = (
    f'"{NAME}" on this board is the chooser of the LED bags\' pictures: bag_board. While a board is connected use it instead of self_bag_contents, '
    "self_bag_list_anims, self_bag_show_anim, self_bag_play and self_bag_remove_anim: to open or show it "
    f'("{NAME}", with any ending), "milyen képek vannak?", "kérem a hármast", "mutasd a karácsonyiakat", "mi van Lili táskáján?", "vedd le a kettest". '
    'Something else: "varázsolj ..." is always self_bag_magic, and switching the bag or its light on or off ("kapcsold be ...") is always self_bag_light. '
    "The child sees the tiles: say one short sentence, never read out the titles."
)


@dataclass(frozen=True)
class Tile:
    name: str
    kind: str  # bag, topic, picture or factory
    value: object = None  # the Bag, or the id of the topic
    picture: bag_api.Picture | None = None
    slot: int | None = None  # on the bag of its page


@dataclass
class Page:
    view: str
    title: str
    tiles: list
    number: int = 1
    pages: int = 1
    bag: bag_api.Bag | None = None
    wanted: dict = field(default_factory=dict)  # what the catalog was asked for
    turn: int = 0
    at: float = 0.0


@dataclass
class Chooser:
    api: bag_api.Api
    bag: bag_api.Bag | None = None
    several: bool = False
    state: bag_api.State = bag_api.State()
    page: Page | None = None
    shown: deque = field(default_factory=lambda: deque(maxlen=8))  # pages as the child saw them, the newest last
    then: tuple | None = None  # (action, text) that waits for the choice of a bag
    busy: tuple | None = None  # (Bag, Tile) the robot works on
    work: asyncio.Task | None = None  # The robot goes on with it when the turn is cut off.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def slots(self, tile):
        """Where the picture of a tile is on the bag."""
        if tile.kind == "factory":
            return list(bag_api.FACTORY)
        if tile.slot is not None:
            return [tile.slot]
        return [s.slot for s in self.state.slots if tile.picture and s.id and (s.id, s.own) == (tile.picture.id, tile.picture.own)]

    def look(self, tile):
        if tile.kind not in ("picture", "factory"):
            return ""
        if self.busy and self.busy[0] == self.bag:
            its = self.busy[1]
            if tile == its or tile.slot is not None and tile.slot == its.slot or tile.picture and its.picture and tile.picture.mark == its.picture.mark:
                return "busy"
        slots = self.slots(tile)
        return "playing" if not self.state.dark and set(slots) & (self.state.playing or set()) else "on" if slots else ""


def available(conn):
    return (bag_api.api(getattr(conn, "config", None)) is not None and allowed(conn, "server_plugin", board.BAGS)
            and allowed(conn, "device_mcp", NEEDS[0]))


def chooser(conn):
    found = getattr(conn, "bag_chooser", None)
    if found is None:
        found = conn.bag_chooser = Chooser(bag_api.api(conn.config))
    return found


def called(bag):
    """The bag in words: "Lili táskája"."""
    return "Névtelen táska" if not bag.nick else bag.nick if "taska" in fold(bag.nick) else f"{bag.nick} táskája"


# --- Pages ---------------------------------------------------------------------------------------------------------------

def _cut(tiles, number):
    pages = max(1, -(-len(tiles) // SIZE))
    number = min(max(1, number), pages)
    return dict(tiles=tiles[(number - 1) * SIZE:number * SIZE], number=number, pages=pages)


def bags(rows, number=1):
    return Page("bags", "Melyik táska?", **_cut([Tile(called(bag), "bag", bag) for bag in rows], number))


async def topic_list(ch):
    """([(id, title), ...], the covers by id, the newest of the family's own pictures)"""
    covers, own = await asyncio.gather(
        bag_api.catalog(ch.api, size=ch.bag.size, ids=tuple(TOPICS.values()), limit=50), bag_api.catalog(ch.api, size=ch.bag.size, source="gen", limit=1))
    titles = dict(covers.packs)
    order = [*(key for key in TOPICS if key in titles), *(key for key in titles if key not in TOPICS)]
    for first in [key for key, now in (("kerek", ch.bag.round), ("karacsony", date.today().month == 12)) if now and key in titles]:
        order.remove(first)
        order.insert(0, first)
    return ([(key, titles[key]) for key in order] + ([(OWN, OWN_TITLE)] if own.pictures else []),
            {picture.id: picture for picture in covers.pictures}, own.pictures[:1])


async def topics(ch, number=1):
    order, covers, own = await topic_list(ch)
    cut = _cut([Tile(title, "topic", key) for key, title in order], number)

    async def covered(tile):
        cover = own[0] if tile.value == OWN else covers.get(TOPICS.get(tile.value))
        if cover is None:
            cover = next(iter((await bag_api.catalog(ch.api, size=ch.bag.size, pack=tile.value, limit=1)).pictures), None)
        return replace(tile, picture=cover)
    cut["tiles"] = list(await asyncio.gather(*map(covered, cut["tiles"])))
    return Page("topics", "Mi legyen a táskán?", bag=ch.bag, **cut)


def of_topic(key):
    return {"source": "gen"} if key == OWN else {"pack": key}


async def gallery(ch, title, wanted, number=1):
    """wanted: pack, q or source. A page without tiles when there is nothing."""
    found = await bag_api.catalog(ch.api, size=ch.bag.size, limit=SIZE, offset=(number - 1) * SIZE, **wanted)
    tiles = [Tile(picture.title, "picture", picture=picture) for picture in found.pictures[:SIZE]]
    pages = min(999, max(number, -(-found.total // SIZE), 1))
    return Page("gallery", title, tiles, number, pages, ch.bag, wanted)


async def on_bag(ch):
    """All that is on the bag, as tiles. The titles are those of the catalog: the family may have changed them."""
    known = {}
    if ids := tuple(sorted({s.id for s in ch.state.slots if s.id})):
        found = await bag_api.catalog(ch.api, size=ch.bag.size, ids=ids, limit=50)
        known = {(picture.id, picture.own): picture for picture in found.pictures}
    tiles = []
    for s in sorted(ch.state.slots, key=lambda s: s.slot):
        picture = known.get((s.id, s.own))
        tiles.append(Tile(picture.title if picture else s.label, "picture", picture=picture, slot=s.slot))
    return tiles + ([Tile(FACTORY_TITLE, "factory")] if ch.state.factory else [])


async def bag_page(ch, number=1):
    return Page("bag", "Ez van rajta", bag=ch.bag, **_cut(await on_bag(ch), number))


async def turned(ch, number):
    """Another page of the same view, or the same one again after a change of the bag."""
    page = ch.page
    if page.view == "bags":
        return bags(await bag_api.bags(ch.api), number)
    if page.view == "topics":
        return await topics(ch, number)
    if page.view == "bag":
        return await bag_page(ch, number)
    return await gallery(ch, page.title, page.wanted, number)


# --- The board -----------------------------------------------------------------------------------------------------------

def _target(conn):
    found = board.hub.boards.get(normalize(getattr(conn, "device_id", None)))
    return found if found and found.binding == board.assignment(getattr(conn, "scope", None)) and not found.revoked and found.viewers else None


def visible(conn):
    """Whether the board shows the chooser now, not a drawing or a game."""
    target = _target(conn)
    return bool(target and ID in target.scene.items)


def _key(target, picture):
    """The same key for the same picture, so that the page need not load it again when only a mark changes."""
    if picture is None or not picture.url:
        return ""
    key = next((key for key, known in target.pictures.items() if known.mark == picture.mark), None) or secrets.token_hex(16)
    target.pictures.pop(key, None)
    target.pictures[key] = picture
    while len(target.pictures) > PICTURES:
        del target.pictures[next(iter(target.pictures))]
    return key


def operation(target, ch, page):
    return dict(op="tiles", id=ID, view=page.view, title=page.title, bag=called(page.bag) if page.bag else "", page=page.number, pages=page.pages,
                round=bool(page.bag and page.bag.round),
                items=[dict(n=n, name=tile.name, pic=_key(target, tile.picture), state=ch.look(tile)) for n, tile in enumerate(page.tiles, 1)])


async def show(conn, ch, page):
    """Bring a page to the board, and remember what its numbers mean. "queued" when it is there."""
    result = "busy"
    for _ in range(5):
        target = _target(conn)
        if target is None:
            return "no_viewer"
        if not target.hurried():
            if target.seq >= FRAMES:
                target.renew()
            turn = max(1, target.turn, getattr(conn, "turn_count", 0))
            result = target.publish(turn, [{"op": "clear"}, operation(target, ch, page)], owner=getattr(conn, "session_id", None))
            if result != "busy":
                break
        await asyncio.sleep(AGAIN)
    if result == "queued":
        ch.page = page
        ch.shown.append(replace(page, turn=getattr(conn, "turn_count", 0), at=time.monotonic()))
    return result


async def refresh(conn, ch):
    """The marks of the page, after the robot has begun or finished something. Only where the chooser is still shown."""
    async with ch.lock:
        if ch.page is None or not visible(conn):
            return
        page = ch.page
        if page.view == "bag" and not ch.busy:
            try:
                page = await turned(ch, page.number)
                if not page.tiles:  # The last picture is gone.
                    page = await topics(ch)
            except bag_api.Away:
                pass
        if page.tiles and visible(conn):
            await show(conn, ch, page)


def seen(conn, ch):
    """The page that was there when the child spoke, or None. What has come in this turn was not: the child cannot mean its numbers."""
    marks = getattr(conn, "turn_t", None) or {}
    spoken, began = marks.get("speech_end"), marks.get("llm_start")
    if not (isinstance(spoken, float) and isinstance(began, float) and 0 <= began - spoken < SPOKEN_WITHIN):
        spoken = None
    if not visible(conn):
        return None
    return next((page for page in reversed(ch.shown) if page.turn < getattr(conn, "turn_count", 0) and (spoken is None or page.at <= spoken)), None)


# --- For the model -------------------------------------------------------------------------------------------------------

_LOOKS = {"on": " (on the bag)", "playing": " (playing on the bag now)", "busy": " (the robot is working on it)"}


def about(ch):
    """The screen as data."""
    page = ch.page
    marks = _LOOKS if page.view != "bag" else {**_LOOKS, "on": ""}
    return json.dumps({"shows": page.view, "title": page.title, **({"bag": called(page.bag)} if page.bag else {}), "page": f"{page.number}/{page.pages}",
                       "tiles": {n: tile.name + marks.get(ch.look(tile), "") for n, tile in enumerate(page.tiles, 1)}}, ensure_ascii=False)


def note(conn):
    """For the changing part of the prompt: what the numbers on the board mean, and the question that waits for a yes."""
    ch, text = getattr(conn, "bag_chooser", None), ""
    if ch and ch.page and visible(conn):
        text = (f"On the board now, the chooser of the bags (data): {about(ch)} A number the child says is one of these tiles: call bag_board with it. "
                "The child sees the titles, so do not list them.")
    if (asked := board.asked_back(conn)) and asked.turn == getattr(conn, "turn_count", 0) - 1:
        text += (f" You have just asked whether {json.dumps(asked.title, ensure_ascii=False)} may be taken off the bag. After a yes call bag_board with "
                 "remove and no number at once; it is not off yet. After a no just accept it.")
    return text.strip()
