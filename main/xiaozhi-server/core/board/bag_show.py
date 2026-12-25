"""The board and the conversation of the LED bags' chooser: what its pages (bag_view.py) need of the server. The state belongs to one conversation
(conn.bag_chooser), and so does the open question whether a picture may be taken off (conn.bag_to_remove)."""
import asyncio
import secrets
import time
from dataclasses import replace

from core import board
from core.agent_policy import allowed

from . import bag_api, bag_view as view
from .links import links

AGAIN = 0.3  # s until the board is asked again when it takes no more pictures in this second
PICTURES = 48  # that one board may load
SPOKEN_WITHIN = 15  # s between the child's last word and its turn. An older mark is of another turn, this one was not spoken.
NEEDS = ("self_bag_show_anim", "self_bag_list_anims", "self_bag_play", "self_bag_remove_anim")  # tools of the robot


def available(conn):
    return (bag_api.api(getattr(conn, "config", None)) is not None and allowed(conn, "server_plugin", board.BAGS)
            and allowed(conn, "device_mcp", NEEDS[0]))


def offered(conn, tools):
    """Whether this conversation has the tool: also with a closed board, but only where somebody can open one."""
    return board.BAGS in tools and all(need in tools for need in NEEDS) and links.works(getattr(conn, "device_id", None), getattr(conn, "scope", None))


def chooser(conn):
    found = getattr(conn, "bag_chooser", None)
    if found is None:
        found = conn.bag_chooser = view.Chooser(bag_api.api(conn.config))
    return found


def _target(conn):
    return board.hub.watched(getattr(conn, "device_id", None), board.assignment(getattr(conn, "scope", None)))


def visible(conn):
    """Whether the board shows the chooser now, not a drawing or a game."""
    target = _target(conn)
    return bool(target and view.ID in target.scene.items)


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
    return dict(op="tiles", id=view.ID, view=page.view, title=page.title, bag=view.called(page.bag) if page.bag else "", page=page.number, pages=page.pages,
                round=bool(page.bag and page.bag.round),
                items=[dict(n=n, name=tile.name, pic=_key(target, tile.picture), state=ch.look(tile)) for n, tile in enumerate(page.tiles, 1)])


async def show(conn, ch, page):
    """Bring a page to the board, and remember what its numbers mean. "queued" when it is there."""
    result = "busy"
    for _ in range(5):
        target = _target(conn)
        if target is None:
            return "no_viewer"
        if target.ready():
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
                page = await view.turned(ch, page.number)
                if not page.tiles:  # The last picture is gone.
                    page = await view.topics(ch)
            except bag_api.Away:
                pass
        if page.tiles and visible(conn):
            await show(conn, ch, page)


def seen(conn, ch):
    """The page that was there when the child spoke, or None."""
    marks = getattr(conn, "turn_t", None) or {}
    spoken, began = marks.get("speech_end"), marks.get("llm_start")
    if not (isinstance(spoken, float) and isinstance(began, float) and 0 <= began - spoken < SPOKEN_WITHIN):
        spoken = None
    return view.seen(ch, getattr(conn, "turn_count", 0), spoken) if visible(conn) else None


def asked_back(conn):
    """The server's question whether a picture may be taken off a bag, while the next sentence can answer it, or None."""
    asked = getattr(conn, "bag_to_remove", None)
    return asked if asked and asked.turn >= getattr(conn, "turn_count", 0) - 1 else None


def note(conn):
    """For the changing part of the prompt."""
    ch, asked = getattr(conn, "bag_chooser", None), asked_back(conn)
    return view.note(ch if ch and visible(conn) else None, asked.title if asked and asked.turn == getattr(conn, "turn_count", 0) - 1 else None)
