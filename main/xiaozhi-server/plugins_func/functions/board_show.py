"""Publish a typed board batch on the robot's event loop."""
from core import board
from core.kids import boards as kids_boards
from core.utils import story_mode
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
            "shape(kind,x,y,w,h,tone,alt) rect/ellipse, integer bounds within 1000x1000, positive size, "
            "mint/amber/ink. svg(asset,alt) pizza4 (clockwise from upper right), halves (right then left), "
            "tenframe (10 cells in reading order), line10 (0-10). image(asset,alt) local photos, none available. "
            "diagram(nodes,edges,alt) up to 8 unique {id,label} nodes (label <=40), 12 {from,to} arrows by id. "
            "quiz(question,choices) question <=180, three distinct strings <=48 for A/B/C, answered by voice. "
            "highlight(target,part) select one part of an existing asset by item ID, starting at 1. "
            "Alt text 1-180 chars. No URLs or markup. Max 32 items, 64 KiB, 4 batches/sec, 120/session."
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


@register_function("board_show", DESC, ToolType.SYSTEM_CTL)
async def board_show(conn, /, ops=None, **extra):
    if story_mode.active(conn):
        status, told = kids_boards.story_call(conn, ops)
        if told:  # Another model round would talk into the end of the tale.
            return ActionResponse(Action.RECORD, status)
        return ActionResponse(Action.REQLLM, status + ". Now tell the whole story. Do not call board_show again.")
    try:
        board.require(not extra, "arguments: require exactly ops")
        target = board.hub.board(conn.device_id)
        if target.binding != board.assignment(getattr(conn, "scope", None)):
            result = "stale"
        else:
            result = target.publish(
                getattr(conn, "turn_count", 1), ops,
                owner=getattr(conn, "session_id", None), call_id=board.call_id.get(),
            )
    except board.Invalid as exc:
        return ActionResponse(Action.REQLLM, f"invalid: {exc}. Retry once or explain verbally.")
    if result == "queued":
        spoken = getattr(conn, "board_spoken_sid", None)
        if spoken and spoken == conn.sentence_id:
            return ActionResponse(Action.RECORD, "queued: on the board.")
        return ActionResponse(Action.REQLLM, "queued: on the board. Explain it aloud now without another call.")
    return ActionResponse(Action.REQLLM, f"{result}: explain everything verbally. Do not mention the board or retry.")
