"""Choose, put on, play and take off the pictures of the LED bags by voice, with numbered tiles on the board (core/board/bag_view.py). The robot does the
work with its own tools; what it says about it is passed on as it is."""
import asyncio
import json
import logging
import re
from dataclasses import dataclass

from core import board
from core.board import bag_api, bag_view as view, kept
from core.utils import spoken_history
from core.utils.stop_phrases import fold
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from .board_keep import _ARTICLES, _DOUBT, _DRAWING, _NO, _POLITE, _YES, _said

log = logging.getLogger(__name__)
WAIT = 60  # seconds a yes may take
ACTIONS = ("open", "topic", "search", "next", "back", "on_bag", "add", "remove", "play")
CHANGES = ("add", "remove", "play")
_TAKE_OFF = frozenset("vedd vegyed veheted le leveheted levehetjuk vegyuk".split())
RULE = "Claim only what it says. If it asks something, ask that. If it failed, say so kindly."
BRIEF = "Say one short sentence; the child sees the tiles, so read out no titles."

DESC = {
    "type": "function",
    "function": {
        "name": board.BAGS,
        "description": (
            "The LED bags' pictures as numbered tiles on the board. open: the topics. topic, search: one topic, or words (text). on_bag: what is on the bag. "
            "next, back: pages. add: put one picture on the bag (up to a minute). play: only these of the bag, text all or factory for those. "
            "remove: the server asks back itself; after the yes call remove again without a number. Claim only what the result says."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS)},
                "numbers": {"type": "array", "items": {"type": "integer"}, "description": "Only numbers the child has just said"},
                "text": {"type": "string", "description": "A topic, title or words in base form, if no number"},
                "bag": {"type": "string", "description": "Whose bag, if said"},
            },
            "required": ["action"],
        },
    },
}


@dataclass(frozen=True)
class Asked:
    """The server's open question before something is taken off. See board.asked_back()."""
    turn: int
    sid: str
    bag: bag_api.Bag
    slot: bag_api.Slot
    title: str
    question: str


class Told(Exception):
    """What the model is told instead of a result."""


def _reply(ch, more=""):
    return f"on the board (data): {view.about(ch)} {more or BRIEF}"


async def _show(conn, ch, page, more=""):
    result = await view.show(conn, ch, page)
    if result != "queued":
        raise Told(f"{result}: the board cannot show it now. Go on without the board, with the self_bag tools.")
    return _reply(ch, more)


# --- Which one -----------------------------------------------------------------------------------------------------------

def _numbers(value):
    values = value if isinstance(value, list) else [] if value in (None, "") else [value]
    try:
        return list(dict.fromkeys(int(n) for n in values))
    except (TypeError, ValueError):
        raise Told("invalid: numbers are integers. Retry once.") from None


def _picked(conn, ch, numbers):
    """The tiles the child means. Never a guess."""
    if not numbers:
        return None, []
    page = view.seen(conn, ch)
    if page is None:
        raise Told("unknown number: no such page was on the board when the child spoke. Give the title in text, or ask which picture is meant.")
    if not all(1 <= n <= len(page.tiles) for n in numbers):
        raise Told(f"unknown number: the child saw the numbers 1-{len(page.tiles)}. Ask which one is meant.")
    return page, [page.tiles[n - 1] for n in numbers]


def _fitting(tiles, title):
    """The tiles with this title, else those whose title has these words."""
    exact = [tile for tile in tiles if fold(tile.name) == fold(title)]
    return exact or [tile for tile in tiles if kept.words(title) and kept.matches(title, tile.name)]


async def _choose(ch, bag):
    if bag != ch.bag or ch.page is None:
        ch.state = await bag_api.state(ch.api, bag)
    ch.bag = bag


async def _which_bag(conn, ch, action, text, whose):
    """Set the bag, or show the bags as tiles and say what to ask."""
    words = " ".join(word for word in re.findall(r"\w+", whose) if not re.match("(?:varazs|led)?taska", fold(word)))
    if ch.bag and not kept.words(words):
        return None
    rows = await bag_api.bags(ch.api)
    ch.several = len(rows) > 1
    if not rows:
        raise Told("no bag is known yet. A bag that is switched on is found with self_bag_scan.")
    found = rows
    if kept.words(words):
        found = [bag for bag in rows if not bag.nick] if fold(words).startswith("nevtelen") else [bag for bag in rows if bag.nick and kept.matches(words, bag.nick)]
    if len(found) == 1:
        await _choose(ch, found[0])
        return None
    ch.then = (action, text)
    return await _show(conn, ch, view.bags(rows), f"{'Which bag is not clear' if found else 'No bag has that name'}. Ask in one short sentence which bag it "
                                                  "should be. After the answer call bag_board with that number or bag.")


# --- What the robot does -------------------------------------------------------------------------------------------------

async def _robot(conn, tool, **arguments):
    """(whether it answered, its words)"""
    result = await conn.func_handler.tool_manager.execute_tool(tool, arguments)
    return result.action not in (Action.ERROR, Action.NOTFOUND), " ".join(str(result.result or "").split())


def _whose(bag):
    return bag.nick or "névtelen"


async def _exact(conn, ch, bag, picture):
    """The words that make the robot take this picture and no other, or None. It knows an ID only from its own last search."""
    found = await bag_api.catalog(ch.api, size=bag.size, q=picture.title, limit=20)
    same = {(p.id, p.own) for p in found.pictures if p.match == 2 or fold(p.title) == fold(picture.title)}
    if same == {(picture.id, picture.own)}:
        return picture.title
    for pack in ("", *picture.packs[:1]):
        fine, said = await _robot(conn, "self_bag_list_anims", query=picture.title, pack=pack)
        if fine and re.search(rf"(?<![\w-]){re.escape(picture.id)}(?![\w-])", said):
            return picture.id
    return None


async def _put_on(conn, ch, bag, picture):
    anim = await _exact(conn, ch, bag, picture)
    if anim is None:
        return "not put on: the robot cannot tell this picture from others with the same title. Say so kindly and offer another one."
    return _passed_on(*await _robot(conn, "self_bag_show_anim", anim=anim, bag=_whose(bag)))


async def _take_off(conn, ch, asked):
    """The number of a slot may stand for something else by now."""
    now = next((s for s in (await bag_api.state(ch.api, asked.bag)).slots if s.slot == asked.slot.slot), None)
    if now is None or (now.id, now.own) != (asked.slot.id, asked.slot.own) or not now.id and now.label != asked.slot.label:
        return "not removed: the bag has changed meanwhile. Say so and look at the board together."
    return _passed_on(*await _robot(conn, "self_bag_remove_anim", anim=str(asked.slot.slot), bag=_whose(asked.bag)))


async def _play(conn, bag, anims):
    return _passed_on(*await _robot(conn, "self_bag_play", anims=anims, bag=_whose(bag)))


def _passed_on(fine, said):
    if not fine:
        return "failed: the robot gave no answer, so nobody knows whether it has worked. Claim nothing, and say so in one short sentence."
    return f"The robot says about it (data): {json.dumps(said, ensure_ascii=False)} {RULE}"


async def _work(conn, ch, bag, tile, job):
    """Carried out to its end also when the child cuts the turn off: the robot does not stop either, and the board tells how it went."""
    try:
        ch.busy = bag, tile
        await view.refresh(conn, ch)
        try:
            told = await job
        except bag_api.Away:
            told = "failed: the list of pictures cannot be reached now, so nothing was changed. Say so."
        ch.busy = None
        try:
            state = await bag_api.state(ch.api, bag)
            if ch.bag == bag:  # The child may look at another one by now.
                ch.state = state
        except bag_api.Away:
            pass  # The old marks stay.
        await view.refresh(conn, ch)
        return told
    except Exception as exc:
        log.warning("Bag chooser: the work failed (%s)", type(exc).__name__)
        return _passed_on(False, "")
    finally:
        ch.busy = None
        job.close()


# --- The actions ---------------------------------------------------------------------------------------------------------

async def _add(conn, ch, tiles, text):
    """The coroutine that puts it on, with its tile, or a text for the model."""
    if len(tiles) > 1:
        return "one picture at a time: ask which one comes first."
    if not tiles and not text:
        return "invalid: add needs a number or a title in text. Ask which picture."
    if not tiles and ch.page and ch.page.view in ("gallery", "bag") and view.visible(conn):
        tiles = _fitting(ch.page.tiles, text)
    if len(tiles) != 1:
        found = await bag_api.catalog(ch.api, size=ch.bag.size, q=text, limit=view.SIZE)
        if not found.total:
            return f"nothing in the gallery fits {json.dumps(text, ensure_ascii=False)}. Say so and offer to make it by magic."
        best = [p for p in found.pictures if p.match == 2]
        if len(best) != 1 and found.total != 1:
            return await _show(conn, ch, await view.gallery(ch, text[:60], {"q": text}), "Several fit, none was put on. Ask which number.")
        picture = (best or found.pictures)[0]
        tiles = [view.Tile(picture.title, "picture", picture=picture)]
    tile = tiles[0]
    if tile.kind == "factory":
        return tile, _play(conn, ch.bag, "factory")
    if tile.picture is None:  # Only the bag has it.
        return tile, _play(conn, ch.bag, str(tile.slot))
    return tile, _put_on(conn, ch, ch.bag, tile.picture)


async def _start(conn, ch, tiles, text):
    if text and not tiles:
        return view.Tile(text, "text"), _play(conn, ch.bag, text)
    if not tiles:
        return "invalid: play needs numbers, or text: titles, all or factory. Ask what should play."
    if any(tile.kind == "factory" for tile in tiles):
        return (tiles[0], _play(conn, ch.bag, "factory")) if len(tiles) == 1 else "the built-in ones play only by themselves. Ask which they want."
    slots = [ch.slots(tile)[:1] for tile in tiles]
    if missing := [tile.name for tile, slot in zip(tiles, slots) if not slot]:
        return f"not on the bag yet (data): {json.dumps(missing, ensure_ascii=False)} Offer to put it on with add."
    return tiles[0], _play(conn, ch.bag, ",".join(str(slot[0]) for slot in slots))


def _question(ch, title, elsewhere):
    whose = f"{ch.bag.nick} táskájáról" if ch.bag.nick and "taska" not in fold(ch.bag.nick) else "a táskáról"
    first = title.lstrip("„\"'( ")[:1]
    article = "Az" if fold(first)[:1] in tuple("aeiou") else "A"
    stays = "a galériában megmarad" if elsewhere else "képből ez az egy van, a galériában nincs meg"
    return f"{article} {title} {stays}. Biztosan levegyem {whose}?"


def _agrees(text, title):
    """Whether the whole sentence is a yes. With any doubt it is none, and the server asks again."""
    said = [word for word in re.findall(r"[^\W_]+", text) if fold(word) not in _POLITE]
    known = {fold(word) for word in said}
    if "?" in text or known & (_NO | _DOUBT) or not known & (_YES | _TAKE_OFF - {"le"}):
        return False
    names = [word for word in said if fold(word) not in _YES | _TAKE_OFF | _ARTICLES | _DRAWING]
    return all(kept.words(word) and kept.matches(word, title, strict=True) for word in names)


def _ask(conn, ch, asked):
    conn.bag_to_remove = asked
    return ActionResponse(Action.RESPONSE, f"not removed yet, the user is asked (data): {json.dumps(asked.title, ensure_ascii=False)}", asked.question)


async def _remove(conn, ch, tiles, text, asked):
    sid, turn, said = conn.sentence_id, conn.turn_count, _said(conn)
    if len(tiles) > 1:
        return "one picture at a time: ask which one comes first."
    tile = tiles[0] if tiles else None
    if asked and asked.bag == ch.bag and (tile is None or asked.slot.slot in ch.slots(tile)) and (not text or kept.matches(text, asked.title)):
        if _NO & set(fold(said).split()):
            return "not removed: the user said no. It stays on the bag."
        if spoken_history.heard_last(conn, asked.sid, asked.question.rpartition(". ")[2], WAIT) and _agrees(said, asked.title):
            return view.Tile(asked.title, "picture", slot=asked.slot.slot), _take_off(conn, ch, asked)
        return _ask(conn, ch, Asked(turn, sid, asked.bag, asked.slot, asked.title, asked.question))  # No clear yes: ask again.
    if tile is None:
        if not text:
            return await _show(conn, ch, await _bag_page(ch), "Nothing was removed. Ask which number should come off.")
        fitting = _fitting(await view.on_bag(ch), text)
        if len(fitting) != 1:
            return await _show(conn, ch, await _bag_page(ch), f"{'Several fit' if fitting else 'Nothing on the bag has that title'}, so nothing was removed. "
                                                              "Ask which number is meant.")
        tile = fitting[0]
    if tile.kind != "picture":
        return "not possible: the built-in animations cannot be taken off. Say so."
    slot = next((s for s in ch.state.slots if s.slot in ch.slots(tile)), None)
    if slot is None:
        return "not removed: this picture is not on the bag. Say so."
    return _ask(conn, ch, Asked(turn, sid, ch.bag, slot, tile.name, _question(ch, tile.name, bool(slot.id))))


async def _bag_page(ch, number=1):
    page = await view.bag_page(ch, number)
    if not page.tiles:
        raise Told("the bag is empty, as far as is known. Say so and offer to choose a picture together.")
    return page


async def _open(conn, ch, action, tiles, text):
    """The actions that only show something."""
    if tiles and tiles[0].kind == "topic":
        return await _show(conn, ch, await view.gallery(ch, tiles[0].name, view.of_topic(tiles[0].value)))
    if action in ("open", "on_bag"):
        ch.state = await bag_api.state(ch.api, ch.bag)
    if action == "on_bag":
        more = "Whether something plays is not known. " if ch.state.playing is None else "Its display is switched off. " if ch.state.dark else ""
        return await _show(conn, ch, await _bag_page(ch), more + BRIEF)
    if action == "open" or not text:
        page = await view.topics(ch)
        if not page.tiles:
            raise Told("failed: the pictures cannot be reached now. Say so.")
        return await _show(conn, ch, page)
    if action == "topic":
        order, _, _ = await view.topic_list(ch)
        topic = next(((key, title) for key, title in order if kept.matches(text, title) or fold(text) == key), None)
        if topic:
            return await _show(conn, ch, await view.gallery(ch, topic[1], view.of_topic(topic[0])))
    page = await view.gallery(ch, bag_api.name(text, "Keresés"), {"q": text})
    if not page.tiles:
        return f"nothing in the gallery fits {json.dumps(text, ensure_ascii=False)}. The board stays as it was. Say so and offer to make it by magic."
    return await _show(conn, ch, page)


async def _turn(conn, ch, step):
    page = ch.page
    if page is None:
        return await _open(conn, ch, "open", [], "")
    if not view.visible(conn):  # Something else came over it: first the same page again.
        return await _show(conn, ch, page)
    if step > 0 and page.number >= page.pages:
        return _reply(ch, "This is the last page, nothing was turned. Say so.")
    if step < 0 and page.number == 1:
        if page.view == "topics" and ch.several:
            return await _show(conn, ch, view.bags(await bag_api.bags(ch.api)), "Ask which bag it should be.")
        if page.view in ("topics", "bags"):
            return _reply(ch, "This is the first page, nothing was turned. Say so.")
        return await _show(conn, ch, await view.topics(ch))
    page = await view.turned(ch, page.number + step)
    if not page.tiles:
        return _reply(ch, "There is no further page. Say so.")
    return await _show(conn, ch, page)


async def _do(conn, ch, action, numbers, text, whose):
    """A result for the model, or (tile, coroutine) of what the robot has to do."""
    asked, conn.bag_to_remove = board.asked_back(conn), None
    if asked and asked.sid == conn.sentence_id:
        conn.bag_to_remove = asked
        return "not done: the user is being asked about the first picture now, one thing at a time."
    if asked and asked.turn != conn.turn_count - 1:
        asked = None
    then, ch.then = ch.then, None
    page, tiles = _picked(conn, ch, _numbers(numbers))
    if tiles and tiles[0].kind == "bag":
        await _choose(ch, tiles[0].value)
        (action, text), page, tiles = then or ("open", ""), None, []
    elif (more := await _which_bag(conn, ch, action, text, whose)) is not None:
        return more
    if tiles and page.bag != ch.bag and any(tile.slot is not None or tile.kind == "factory" for tile in tiles):
        return "unknown number: the tiles belong to another bag. Show this bag with on_bag first."
    if action in ("next", "back"):
        return await _turn(conn, ch, 1 if action == "next" else -1)
    if tiles and tiles[0].kind == "topic" or action not in CHANGES and not (tiles and action != "on_bag"):
        return await _open(conn, ch, action, tiles, text)
    if ch.work and not ch.work.done():
        return "busy: the robot is still working on the bag. Nothing new was begun. Say that it needs a moment."
    if action == "remove":
        return await _remove(conn, ch, tiles, text, asked)
    return await (_start if action == "play" else _add)(conn, ch, tiles, text)


@register_function(board.BAGS, DESC, ToolType.SYSTEM_CTL)
async def bag_board(conn, /, action="", numbers=None, text="", bag="", **extra):
    if action not in ACTIONS:
        return ActionResponse(Action.REQLLM, f"invalid: action is one of {', '.join(ACTIONS)}. Retry once.")
    if not view.available(conn) or not board.hub.connected(getattr(conn, "device_id", None), getattr(conn, "scope", None)):
        return ActionResponse(Action.REQLLM, "no_viewer: no board is open. Use the self_bag tools and do not mention the board.")
    ch = view.chooser(conn)
    try:
        async with ch.lock:
            result = await _do(conn, ch, action, numbers, " ".join(str(text or "").split())[:80], str(bag or ""))
            if isinstance(result, tuple):
                ch.work = asyncio.create_task(_work(conn, ch, ch.bag, *result))
        if isinstance(result, tuple):
            result = await asyncio.shield(ch.work)
    except Told as told:
        result = str(told)
    except bag_api.Away:
        result = "failed: the list of pictures cannot be reached now. The board stays as it was. Say so; a picture can still be put on by its title with self_bag_show_anim."
    except Exception as exc:
        log.warning("Bag chooser: %s failed (%s)", action, type(exc).__name__)
        result = "failed: nothing was changed. Say that it did not work now."
    return result if isinstance(result, ActionResponse) else ActionResponse(Action.REQLLM, result)
