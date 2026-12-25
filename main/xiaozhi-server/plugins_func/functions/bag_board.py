"""Choose, put on, play and take off the pictures of the LED bags by voice, with numbered tiles on the board. Here is the tool: what core/board/bag_choose.py
and bag_change.py decide is carried out on this connection."""
import asyncio
import json
import logging
from dataclasses import dataclass
from functools import partial

from core import board
from core.board import bag_api, bag_change as change, bag_choose as choose, bag_show, bag_view as view, confirm
from core.kids import board_offer, boards, lines
from plugins_func.register import Action, ActionResponse, ToolType, register_function

log = logging.getLogger(__name__)
ACTIONS = ("open", "topic", "search", "next", "back", "on_bag", "add", "remove", "play")
CHANGES = ("add", "remove", "play")
LOOKS = ("open", "topic", "search", "on_bag")  # These ask for a closed board.

DESC = {
    "type": "function",
    "function": {
        "name": board.BAGS,
        "description": (
            "The LED bags' pictures as numbered tiles on the board, to look at and choose from. open: the topics. topic, search: only to look, at one topic or for words (text). on_bag: what is on the bag. "
            "next, back: pages. add: put one picture on the bag (up to a minute), also when they ask for it by its title (\"a pillangót kérem\": text). play: only these of the bag, text all or factory for those. "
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
class OnBoard(board_offer.View):
    """A page that is ready and waits for the board."""
    chooser: view.Chooser
    page: view.Page

    mode = "bag"

    def begin(self, conn):
        def heard():
            asyncio.run_coroutine_threadsafe(self.opened(conn), conn.loop)
        return lines.of(conn).say("bag.which" if self.page.view == "bags" else "bag.pick"), heard, None

    async def opened(self, conn):
        await bag_show.show(conn, self.chooser, self.page)
        if self.chooser.bag:  # Much may have happened to the bag since.
            try:
                self.chooser.state = await bag_api.state(self.chooser.api, self.chooser.bag)
            except bag_api.Away:
                return
            await bag_show.refresh(conn, self.chooser)


async def _show(conn, ch, wanted):
    if not boards.connected(conn):
        step = board_offer.view_needs(conn, OnBoard(ch, wanted.page))
        step.apply()  # Now and not with the first sound: a wish for the chooser is no game that must not begin unheard.
        return ActionResponse(Action.RESPONSE, "asked for the board", step.text)
    board_offer.seen(conn, OnBoard.mode)
    result = await bag_show.show(conn, ch, wanted.page)
    if result != "queued":
        return f"{result}: the board cannot show it now. Go on without the board, with the self_bag tools."
    return choose.reply(ch, wanted.more)


async def _robot(conn, tool, **arguments):
    """(whether it answered, its words)"""
    result = await conn.func_handler.tool_manager.execute_tool(tool, arguments)
    return result.action not in (Action.ERROR, Action.NOTFOUND), " ".join(str(result.result or "").split())


async def _decide(conn, ch, action, numbers, text, whose):
    """A text for the model, or what comes next: choose.Show, change.Work or change.Asked."""
    asked, conn.bag_to_remove = bag_show.asked_back(conn), None
    if asked and asked.sid == conn.sentence_id:
        conn.bag_to_remove = asked
        return "not done: the user is being asked about the first picture now, one thing at a time."
    if asked and asked.turn != conn.turn_count - 1:
        asked = None
    then, ch.then = ch.then, None
    page, tiles = choose.picked(bag_show.seen(conn, ch), numbers)
    if tiles and tiles[0].kind == "bag":
        await choose.take(ch, tiles[0].value)
        (action, text), page, tiles = then or ("open", ""), None, []
    elif (more := await choose.which_bag(ch, action, text, whose)) is not None:
        return more
    if tiles and page.bag != ch.bag and any(tile.slot is not None or tile.kind == "factory" for tile in tiles):
        return "unknown number: the tiles belong to another bag. Show this bag with on_bag first."
    # What the connection says is asked for only now: the turn may have been cut off meanwhile.
    if action in ("next", "back"):
        return await choose.turn(ch, 1 if action == "next" else -1, bag_show.visible(conn))
    if tiles and tiles[0].kind == "topic" or action not in CHANGES and not (tiles and action != "on_bag"):
        return await choose.look(ch, action, tiles, text)
    if ch.work and not ch.work.done():
        return "busy: the robot is still working on the bag. Nothing new was begun. Say that it needs a moment."
    robot = partial(_robot, conn)
    if action == "remove":
        return await change.remove(robot, ch, tiles, text, turn=conn.turn_count, sid=conn.sentence_id, said=confirm.said(conn), asked=asked,
                                   heard=bool(asked and asked.heard(conn)))
    return change.start(robot, ch, tiles, text) if action == "play" else await change.add(robot, ch, tiles, text, bag_show.visible(conn))


@register_function(board.BAGS, DESC, ToolType.SYSTEM_CTL)
async def bag_board(conn, /, action="", numbers=None, text="", bag="", **extra):
    if action not in ACTIONS:
        return ActionResponse(Action.REQLLM, f"invalid: action is one of {', '.join(ACTIONS)}. Retry once.")
    if not bag_show.available(conn) or not boards.connected(conn) and (action not in LOOKS or numbers):
        return ActionResponse(Action.REQLLM, "no_viewer: no board is open, and this needs none. Use the self_bag tools and do not mention the board.")
    ch = bag_show.chooser(conn)
    try:
        async with ch.lock:
            result = await _decide(conn, ch, action, numbers, " ".join(str(text or "").split())[:80], str(bag or ""))
            if isinstance(result, choose.Show):
                result = await _show(conn, ch, result)
            elif isinstance(result, change.Asked):
                conn.bag_to_remove = result
                result = ActionResponse(Action.RESPONSE, f"not removed yet, the user is asked (data): {json.dumps(result.title, ensure_ascii=False)}", result.question)
            elif isinstance(result, change.Work):
                ch.work = asyncio.create_task(change.work(ch, result, partial(bag_show.refresh, conn, ch)))
        if isinstance(result, change.Work):
            result = await asyncio.shield(ch.work)
    except choose.Told as told:
        result = str(told)
    except bag_api.Away:
        result = "failed: the list of pictures cannot be reached now. The board stays as it was. Say so; a picture can still be put on by its title with self_bag_show_anim."
    except Exception as exc:
        log.warning("Bag chooser: %s failed (%s)", action, type(exc).__name__)
        result = "failed: nothing was changed. Say that it did not work now."
    return result if isinstance(result, ActionResponse) else ActionResponse(Action.REQLLM, result)
