"""Put a picture on a bag, let some play or take one off. The robot does it with its own tools, and what it says about it is passed on as it is.

robot(tool, **arguments) calls such a tool: (whether it answered, its words). Nothing is sent before work() runs."""
import json
import logging
import re
from collections.abc import Coroutine
from dataclasses import dataclass, replace

from core.utils.stop_phrases import fold

from . import bag_api, bag_choose as choose, bag_view as view, confirm, kept

log = logging.getLogger(__name__)
_TAKE_OFF = frozenset("vedd vegyed veheted le leveheted levehetjuk vegyuk".split())
RULE = "Claim only what it says. If it asks something, ask that. If it failed, say so kindly."


@dataclass(frozen=True)
class Asked(confirm.Asked):
    """The server's open question before something is taken off. See bag_show.asked_back()."""
    bag: bag_api.Bag
    slot: bag_api.Slot
    title: str

    @property
    def end(self):
        return self.question.rpartition(". ")[2]


@dataclass(frozen=True)
class Work:
    """What the robot has to do now."""
    bag: bag_api.Bag
    tile: view.Tile
    job: Coroutine  # returns what the model is told


# --- What the robot does -------------------------------------------------------------------------------------------------

def _whose(bag):
    return bag.nick or "névtelen"


async def _exact(robot, ch, bag, picture):
    """The words that make the robot take this picture and no other, or None. It knows an ID only from its own last search."""
    found = await bag_api.catalog(ch.api, size=bag.size, q=picture.title, limit=20)
    same = {(p.id, p.own) for p in found.pictures if p.match == 2 or fold(p.title) == fold(picture.title)}
    if same == {(picture.id, picture.own)}:
        return picture.title
    for pack in ("", *picture.packs[:1]):
        fine, said = await robot("self_bag_list_anims", query=picture.title, pack=pack)
        if fine and re.search(rf"(?<![\w-]){re.escape(picture.id)}(?![\w-])", said):
            return picture.id
    return None


async def _put_on(robot, ch, bag, picture):
    anim = await _exact(robot, ch, bag, picture)
    if anim is None:
        return "not put on: the robot cannot tell this picture from others with the same title. Say so kindly and offer another one."
    return _passed_on(*await robot("self_bag_show_anim", anim=anim, bag=_whose(bag)))


async def _take_off(robot, ch, asked):
    """The number of a slot may stand for something else by now."""
    now = next((s for s in (await bag_api.state(ch.api, asked.bag)).slots if s.slot == asked.slot.slot), None)
    if now is None or (now.id, now.own) != (asked.slot.id, asked.slot.own) or not now.id and now.label != asked.slot.label:
        return "not removed: the bag has changed meanwhile. Say so and look at the board together."
    return _passed_on(*await robot("self_bag_remove_anim", anim=str(asked.slot.slot), bag=_whose(asked.bag)))


async def _play(robot, bag, anims):
    return _passed_on(*await robot("self_bag_play", anims=anims, bag=_whose(bag)))


def _passed_on(fine, said):
    if not fine:
        return "failed: the robot gave no answer, so nobody knows whether it has worked. Claim nothing, and say so in one short sentence."
    return f"The robot says about it (data): {json.dumps(said, ensure_ascii=False)} {RULE}"


async def work(ch, todo, refresh):
    """Carried out to its end also when the child cuts the turn off: the robot does not stop either, and the board tells how it went.
    refresh() shows the marks of the page anew."""
    try:
        ch.busy = todo.bag, todo.tile
        await refresh()
        try:
            told = await todo.job
        except bag_api.Away:
            told = "failed: the list of pictures cannot be reached now, so nothing was changed. Say so."
        ch.busy = None
        try:
            state = await bag_api.state(ch.api, todo.bag)
            if ch.bag == todo.bag:  # The child may look at another one by now.
                ch.state = state
        except bag_api.Away:
            pass  # The old marks stay.
        await refresh()
        return told
    except Exception as exc:
        log.warning("Bag chooser: the work failed (%s)", type(exc).__name__)
        return _passed_on(False, "")
    finally:
        ch.busy = None
        todo.job.close()


# --- The actions ---------------------------------------------------------------------------------------------------------

async def add(robot, ch, tiles, text, visible):
    """visible: whether the board shows the chooser now."""
    if len(tiles) > 1:
        return "one picture at a time: ask which one comes first."
    if not tiles and not text:
        return "invalid: add needs a number or a title in text. Ask which picture."
    if not tiles and ch.page and ch.page.view in ("gallery", "bag") and visible:
        tiles = choose.fitting(ch.page.tiles, text)
    if len(tiles) != 1:
        found = await bag_api.catalog(ch.api, size=ch.bag.size, q=text, limit=view.SIZE)
        if not found.total:
            return f"nothing in the gallery fits {json.dumps(text, ensure_ascii=False)}. Say so and offer to make it by magic."
        best = [p for p in found.pictures if p.match == 2]
        if len(best) != 1 and found.total != 1:
            return choose.Show(await view.gallery(ch, text[:60], {"q": text}), "Several fit, none was put on. Ask which number.")
        picture = (best or found.pictures)[0]
        tiles = [view.Tile(picture.title, "picture", picture=picture)]
    tile = tiles[0]
    if tile.kind == "factory":
        return Work(ch.bag, tile, _play(robot, ch.bag, "factory"))
    if tile.picture is None:  # Only the bag has it.
        return Work(ch.bag, tile, _play(robot, ch.bag, str(tile.slot)))
    return Work(ch.bag, tile, _put_on(robot, ch, ch.bag, tile.picture))


def start(robot, ch, tiles, text):
    if text and not tiles:
        return Work(ch.bag, view.Tile(text, "text"), _play(robot, ch.bag, text))
    if not tiles:
        return "invalid: play needs numbers, or text: titles, all or factory. Ask what should play."
    if any(tile.kind == "factory" for tile in tiles):
        return Work(ch.bag, tiles[0], _play(robot, ch.bag, "factory")) if len(tiles) == 1 else "the built-in ones play only by themselves. Ask which they want."
    slots = [ch.slots(tile)[:1] for tile in tiles]
    if missing := [tile.name for tile, slot in zip(tiles, slots) if not slot]:
        return f"not on the bag yet (data): {json.dumps(missing, ensure_ascii=False)} Offer to put it on with add."
    return Work(ch.bag, tiles[0], _play(robot, ch.bag, ",".join(str(slot[0]) for slot in slots)))


def _question(ch, title, elsewhere):
    whose = f"{ch.bag.nick} táskájáról" if ch.bag.nick and "taska" not in fold(ch.bag.nick) else "a táskáról"
    first = title.lstrip("„\"'( ")[:1]
    article = "Az" if fold(first)[:1] in tuple("aeiou") else "A"
    stays = "a galériában megmarad" if elsewhere else "képből ez az egy van, a galériában nincs meg"
    return f"{article} {title} {stays}. Biztosan levegyem {whose}?"


def _agrees(text, title):
    """Whether the whole sentence is a yes. With any doubt it is none, and the server asks again."""
    said = confirm.words(text, _TAKE_OFF - {"le"})
    names = [word for word in said if fold(word) not in confirm.YES | _TAKE_OFF | confirm.ARTICLES | confirm.PICTURE]
    return bool(said) and all(kept.words(word) and kept.matches(word, title, strict=True) for word in names)


async def remove(robot, ch, tiles, text, *, turn, sid, said, asked, heard):
    """Asked, when the user has to say yes first. said: the words of this turn (turn, sid). asked: the open question. heard: whether it was heard to its end."""
    if len(tiles) > 1:
        return "one picture at a time: ask which one comes first."
    tile = tiles[0] if tiles else None
    if asked and asked.bag == ch.bag and (tile is None or asked.slot.slot in ch.slots(tile)) and (not text or kept.matches(text, asked.title)):
        if confirm.refused(said):
            return "not removed: the user said no. It stays on the bag."
        if heard and _agrees(said, asked.title):
            return Work(ch.bag, view.Tile(asked.title, "picture", slot=asked.slot.slot), _take_off(robot, ch, asked))
        return replace(asked, turn=turn, sid=sid)  # No clear yes: ask again.
    if tile is None:
        if not text:
            return choose.Show(await choose.bag_page(ch), "Nothing was removed. Ask which number should come off.")
        fitting = choose.fitting(await view.on_bag(ch), text)
        if len(fitting) != 1:
            return choose.Show(await choose.bag_page(ch), f"{'Several fit' if fitting else 'Nothing on the bag has that title'}, so nothing was removed. "
                                                          "Ask which number is meant.")
        tile = fitting[0]
    if tile.kind != "picture":
        return "not possible: the built-in animations cannot be taken off. Say so."
    slot = next((s for s in ch.state.slots if s.slot in ch.slots(tile)), None)
    if slot is None:
        return "not removed: this picture is not on the bag. Say so."
    return Asked(turn, sid, _question(ch, tile.name, bool(slot.id)), ch.bag, slot, tile.name)
