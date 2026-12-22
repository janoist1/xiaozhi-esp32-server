"""Optional board pictures for riddles and stories. Everything is tied to playback: never before the voice, never in its way."""
import logging
import re
from dataclasses import dataclass

from core import board, kids
from core.kids import games
from core.agent_policy import allowed
from core.utils import story_mode

log = logging.getLogger(__name__)
_SCENE = re.compile(r"scene[1-9]")
MAX_SCENES = 6
MIN_TALE = 300       # characters; less is only an opening line
TYPICAL_TALE = 1800  # when the model sends the scenes before the tale
STORY_INSTRUCTION = (
    "A picture board is connected. Tell the whole story first, exactly as without a board, and never mention the board. "
    "Then, as the very last thing in the same response, call board_show exactly once with 3 to 5 ops in story order: "
    '{"op":"text","id":"scene1","text":"🐻🌲 Maci az erdőben"}, then scene2 and so on. Each text is one to three emojis and a caption '
    "of at most five Hungarian words, without quotation marks. No other ops. The server shows each scene when the story gets there. Say nothing after the call."
)


def connected(conn):
    return (board.hub.connected(getattr(conn, "device_id", None), getattr(conn, "scope", None))
            and allowed(conn, "server_plugin", "board_show") and kids.enabled(conn))


def publish(conn, ops):
    """On the robot's event loop. A board problem must never reach the reply."""
    try:
        target = board.hub.board(conn.device_id)
        if target.binding != board.assignment(getattr(conn, "scope", None)):
            return "stale"
        return target.publish(max(1, getattr(conn, "turn_count", 1)), ops, owner=getattr(conn, "session_id", None))
    except Exception as exc:
        log.warning("Board picture skipped (%s)", type(exc).__name__)
        return "invalid"


def riddle_ops(item, hints_given=0, solved=False):
    """The whole riddle scene. The answer and its picture exist only in the solved one."""
    ops = [{"op": "clear"}, {"op": "text", "id": "title", "text": "Megfejtés" if solved else "Találós kérdés"},
           {"op": "markdown", "id": "question", "text": item["question"]}]
    if not solved:
        return ops + [{"op": "markdown", "id": f"hint{i}", "text": f"**{i}. tipp:** {hint}"}
                      for i, hint in enumerate(item["hints"][:hints_given], 1)]
    answer = item["answer"][:1].upper() + item["answer"][1:]
    return ops + [{"op": "text", "id": "answer", "text": " ".join(filter(None, (kids.pictures().get(item["id"]), answer)))},
                  {"op": "markdown", "id": "why", "text": item["explanation"]}]


def quiz_ops(item, options, solved=False):
    if not solved:
        return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Kvíz"},
                {"op": "quiz", "id": "question", "question": item["question"], "choices": list(options)}]
    answer = item["answer"][:1].upper() + item["answer"][1:]
    return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Megfejtés"}, {"op": "markdown", "id": "question", "text": item["question"]},
            {"op": "text", "id": "answer", "text": answer}, {"op": "markdown", "id": "why", "text": item["explanation"]}]


def riddle_step(previous, move, item=None):
    """Board operations for a riddle or quiz reply, or None when the picture stays."""
    if move.action.startswith("game"):
        return games.ops(move.game) if move.game and move.game.kind and move.action != "game_wait" else None
    if move.action.startswith("quiz"):
        if item:
            return quiz_ops(item, item["options"])
        if move.action in ("quiz_right", "quiz_reveal"):
            return quiz_ops(move.game.item, move.game.options, solved=True)
        return quiz_ops(move.game.item, move.game.options) if move.action == "quiz_repeat" else None
    if item:
        return riddle_ops(item)
    if move.action in ("correct", "reveal") and previous:
        return riddle_ops(previous.item, solved=True)
    if move.action in ("hint", "repeat") and move.game:
        return riddle_ops(move.game.item, move.game.hints_given)
    return None


def heard(conn, sid):
    """An audio packet of a reply was sent: show what waited for its first one. A late packet of an older reply changes nothing."""
    if getattr(conn, "voiced_sid", None) != sid:
        conn.voiced_sid = sid
        show_scene(conn)
    if not getattr(conn, "_pending_board", None):
        return
    with conn._turn_lock:
        pending = conn._pending_board
        if not pending or not pending[0] == sid == conn.sentence_id:
            return
        conn._pending_board = None
    publish(conn, pending[1]() if callable(pending[1]) else pending[1])


@dataclass
class Storyboard:
    sid: str
    scenes: list
    length: int     # characters of the whole tale
    shown: int = 0


def tale_told(conn):
    sid, spoken = getattr(conn, "board_spoken_text", None) or (None, "")
    return telling(conn) and sid == conn.sentence_id and len(spoken) >= MIN_TALE


def telling(conn):
    """A tale, not any other answer to "mesélj a Holdról"."""
    return story_mode.active(conn) and getattr(conn, "kids_tale", False)


def story_call(conn, ops):
    """board_show during a tale. Returns (status, told): only an untold tale needs another model round."""
    told = tale_told(conn)
    scenes = [op for op in ops if isinstance(op, dict) and op.get("op") == "text" and isinstance(op.get("text"), str)
              and isinstance(op.get("id"), str) and _SCENE.fullmatch(op["id"])] if isinstance(ops, list) else []
    texts = [scene["text"].strip()[:160] for scene in scenes[:MAX_SCENES] if scene["text"].strip()]
    if not texts:
        return "invalid: no scenes", told
    conn.storyboard = Storyboard(conn.sentence_id, texts, len(conn.board_spoken_text[1]) if told else TYPICAL_TALE)
    show_scene(conn)
    return "queued: scenes", told


def sentence(conn, text):
    """A sentence of the reply starts playing. Counts even before the scenes arrive."""
    if not story_mode.active(conn) or not text:
        return
    sid, before = getattr(conn, "story_heard", (None, 0))
    before = before if sid == conn.sentence_id else 0
    conn.story_heard = (conn.sentence_id, before + len(text))
    show_scene(conn, before)


def show_scene(conn, before=None):
    story = getattr(conn, "storyboard", None)
    if not story:
        return
    if story.sid != conn.sentence_id or conn.client_abort:
        conn.storyboard = None
        return
    if getattr(conn, "voiced_sid", None) != story.sid:
        return  # Nothing was heard of this tale yet.
    if before is None:
        sid, before = getattr(conn, "story_heard", (None, 0))
        before = before if sid == conn.sentence_id else 0
    due = min(len(story.scenes), 1 + int(before / story.length * len(story.scenes)))
    if due > story.shown:
        story.shown = due
        publish(conn, [{"op": "clear"}, {"op": "text", "id": "title", "text": "Mese"},
                       {"op": "text", "id": "scene", "text": story.scenes[due - 1]}])
