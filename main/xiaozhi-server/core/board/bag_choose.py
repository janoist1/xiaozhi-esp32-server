"""Which bag, topic or picture the child means, and the page that comes next. Whatever is to be shown is returned as Show; the tool brings it to the board."""
import json
import re
from dataclasses import dataclass

from core.utils.stop_phrases import fold

from . import bag_api, bag_view as view, kept

BRIEF = "Say one short sentence; the child sees the tiles, so read out no titles."


class Told(Exception):
    """What the model is told instead of a result."""


@dataclass(frozen=True)
class Show:
    """This page comes to the board. more: what the model is told beside it."""
    page: view.Page
    more: str = BRIEF


def reply(ch, more):
    return f"on the board (data): {view.about(ch)} {more}"


# --- Which one -----------------------------------------------------------------------------------------------------------

def _numbers(value):
    values = value if isinstance(value, list) else [] if value in (None, "") else [value]
    try:
        return list(dict.fromkeys(int(n) for n in values))
    except (TypeError, ValueError):
        raise Told("invalid: numbers are integers. Retry once.") from None


def picked(page, value):
    """The page and the tiles the child means. Never a guess. page: what it saw when it spoke."""
    numbers = _numbers(value)
    if not numbers:
        return None, []
    if page is None:
        raise Told("unknown number: no such page was on the board when the child spoke. Give the title in text, or ask which picture is meant.")
    if not all(1 <= n <= len(page.tiles) for n in numbers):
        raise Told(f"unknown number: the child saw the numbers 1-{len(page.tiles)}. Ask which one is meant.")
    return page, [page.tiles[n - 1] for n in numbers]


def fitting(tiles, title):
    """The tiles with this title, else those whose title has these words."""
    exact = [tile for tile in tiles if fold(tile.name) == fold(title)]
    return exact or [tile for tile in tiles if kept.words(title) and kept.matches(title, tile.name)]


async def take(ch, bag):
    if bag != ch.bag or ch.page is None:
        ch.state = await bag_api.state(ch.api, bag)
    ch.bag = bag


async def which_bag(ch, action, text, whose):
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
        await take(ch, found[0])
        return None
    ch.then = (action, text)
    return Show(view.bags(rows), f"{'Which bag is not clear' if found else 'No bag has that name'}. Ask in one short sentence which bag it "
                                "should be. After the answer call bag_board with that number or bag.")


# --- Pages ---------------------------------------------------------------------------------------------------------------

async def bag_page(ch):
    page = await view.bag_page(ch)
    if not page.tiles:
        raise Told("the bag is empty, as far as is known. Say so and offer to choose a picture together.")
    return page


async def look(ch, action, tiles, text):
    """The actions that only show something."""
    if tiles and tiles[0].kind == "topic":
        return Show(await view.gallery(ch, tiles[0].name, view.of_topic(tiles[0].value)))
    if action in ("open", "on_bag"):
        ch.state = await bag_api.state(ch.api, ch.bag)
    if action == "on_bag":
        more = "Whether something plays is not known. " if ch.state.playing is None else "Its display is switched off. " if ch.state.dark else ""
        return Show(await bag_page(ch), more + BRIEF)
    if action == "open" or not text:
        page = await view.topics(ch)
        if not page.tiles:
            raise Told("failed: the pictures cannot be reached now. Say so.")
        return Show(page)
    if action == "topic":
        order, _, _ = await view.topic_list(ch)
        topic = next(((key, title) for key, title in order if kept.matches(text, title) or fold(text) == key), None)
        if topic:
            return Show(await view.gallery(ch, topic[1], view.of_topic(topic[0])))
    page = await view.gallery(ch, bag_api.name(text, "Keresés"), {"q": text})
    if not page.tiles:
        return f"nothing in the gallery fits {json.dumps(text, ensure_ascii=False)}. The board stays as it was. Say so and offer to make it by magic."
    return Show(page)


async def turn(ch, step, visible):
    """Forwards (1) or back (-1). visible: whether the board shows the chooser now."""
    page = ch.page
    if page is None:
        return await look(ch, "open", [], "")
    if not visible:  # Something else came over it: first the same page again.
        return Show(page)
    if step > 0 and page.number >= page.pages:
        return reply(ch, "This is the last page, nothing was turned. Say so.")
    if step < 0 and page.number == 1:
        if page.view == "topics" and ch.several:
            return Show(view.bags(await bag_api.bags(ch.api)), "Ask which bag it should be.")
        if page.view in ("topics", "bags"):
            return reply(ch, "This is the first page, nothing was turned. Say so.")
        return Show(await view.topics(ch))
    page = await view.turned(ch, page.number + step)
    if not page.tiles:
        return reply(ch, "There is no further page. Say so.")
    return Show(page)
