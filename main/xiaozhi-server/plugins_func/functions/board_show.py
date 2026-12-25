"""Publish a typed board batch on the robot's event loop."""
from core import board
from core.board import faces
from core.board.validation import ALONE
from core.kids import boards as kids_boards, chess_board
from plugins_func.register import Action, ActionResponse, ToolType, register_function


DESC = {
    "type": "function",
    "function": {
        "name": "board_show",
        "description": (
            "Show visuals to a connected viewer. Speak a short self-contained explanation first. "
            "Send 1-12 ops (8 KiB), each with op and exactly the listed fields. "
            "clear() first only. Other than clear and highlight, include id (1-32 ASCII letters, "
            "digits, _ or -, reuse to update same type). text(text) heading/label <=160, "
            "markdown(text) explanation <=600 with **bold** and line breaks only, "
            r"math(tex,alt) <=120, arithmetic, variables, ^, \frac{a}{b}, \times, \div, \cdot. "
            "draw(back,parts,alt) for every picture: up to 16 parts on a backdrop, built from any emojis; alt is its short Hungarian title, "
            f"so add no text. A new drawing replaces the old one; an addition to it repeats its id with all parts. {board.DRAWING} "
            'Example: {"op":"draw","id":"pic","back":"meadow","parts":["🏠 60 50 55","🐕 25 70 25"],"alt":"Kutya a ház előtt"}. '
            "shape(kind,x,y,w,h,tone,alt) only for geometry, rect/ellipse, integer bounds within 1000x1000, positive size, "
            "mint/amber/ink. svg(asset,alt) pizza4 (clockwise from upper right), halves (right then left), "
            "tenframe (10 cells in reading order), line10 (0-10). image(asset,alt) ready pictures: "
            f"{', '.join(name for name in board.PICTURES if name.startswith(('learn-', 'quiz-')))}; one opens a topic or stands beside a quiz. "
            "diagram(nodes,edges,alt) up to 8 unique {id,label} nodes (label <=40), 12 {from,to} arrows by id. "
            "quiz(question,choices) question <=180, three distinct strings <=48 for A/B/C, answered by voice. "
            "highlight(target,part) select one part of an existing asset by item ID, starting at 1. "
            f"Alt text 1-180 chars. No URLs or markup. Max 32 items, 64 KiB, 4 batches/sec, {board.FRAMES}/session."
        ),
        "parameters": {
            "type": "object",
            "properties": {"ops": {"type": "array", "minItems": 1, "maxItems": 12,
                                    "items": {"type": "object"}}},
            "required": ["ops"],
            "additionalProperties": False,
        },
    },
}


def put(conn, target, ops):
    """Bring tidy operations to the board with the first sound of this reply. A new drawing takes the place of the old one.
    Returns the status and what the board gets."""
    turn = getattr(conn, "turn_count", 1)
    ops = target.redraw(turn, ops, held=kids_boards.held(conn), keep=kids_boards.keeps(conn))
    if kids_boards.hold(conn, target, ops):
        result = "queued"
    else:
        result = target.publish(turn, ops, owner=getattr(conn, "session_id", None), call_id=board.call_id.get())
    if result == "queued":
        target.showed()
    return result, ops


@register_function("board_show", DESC, ToolType.SYSTEM_CTL)
async def board_show(conn, /, ops=None, **extra):
    if kids_boards.telling(conn):
        if kids_boards.tale_told(conn):  # Another model round would talk into the end of the tale.
            return ActionResponse(Action.RECORD, "not needed")
        return ActionResponse(Action.REQLLM, "not needed. Tell the whole story now, with the picture markers in its text.")
    try:
        board.require(not extra, "arguments: require exactly ops")
        target = board.hub.board(conn.device_id)
        if target.binding != board.assignment(getattr(conn, "scope", None)):
            result = "stale"
        else:
            board.require(isinstance(ops, list) and 1 <= len(ops) <= 12, "ops: require 1-12 operations")
            board.require(all(not isinstance(op, dict) or op.get("op") not in ALONE for op in ops), "op: unknown operation")
            if chess_board.shown(conn) and kids_boards.keeps(conn):
                return ActionResponse(Action.REQLLM, "not shown: the chess board stays there until they ask for a drawing. Answer aloud, without another call.")
            undrawn = faces.undrawn(ops)
            result, ops = put(conn, target, faces.tidied(ops))
    except board.Invalid as exc:
        return ActionResponse(Action.REQLLM, f"invalid: {exc}. Retry once or explain verbally.")
    if result == "queued":
        plain = faces.faceless(ops)
        note = f" {' '.join(plain)} cannot show a feeling and looks as usual: do not claim one." if plain else ""
        if undrawn:
            note += f" The picture does not show: {', '.join(undrawn)}. Do not claim it."
        spoken = getattr(conn, "board_spoken_sid", None)
        if spoken and spoken == conn.sentence_id:
            return ActionResponse(Action.RECORD, "queued: on the board." + note)
        return ActionResponse(Action.REQLLM, "queued: on the board." + note + " Explain it aloud now without another call.")
    return ActionResponse(Action.REQLLM, f"{result}: explain everything verbally. Do not mention the board or retry.")
