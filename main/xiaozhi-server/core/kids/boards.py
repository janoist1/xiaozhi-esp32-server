"""Optional board pictures for riddles and stories. Everything is tied to playback: never before the voice, never in its way."""
import logging
import re
from dataclasses import dataclass, field

from core import board, kids
from core.kids import games, lines
from core.agent_policy import allowed
from core.board import faces
from core.board.validation import PART
from core.utils import story_mode
from core.utils.stop_phrases import fold

log = logging.getLogger(__name__)
MAX_SCENES = 6
MAX_MARK = 300       # characters; a longer "marker" is the tale itself after a stray bracket
MAX_CAPTION = 60     # characters; more than that without "]]" is tale text
PICTURE = re.compile(r"[\u200d\ufe0f\u2190-\u2bff\U0001f000-\U0001faff]")
MIN_TALE = 300       # characters; less is only an opening line
STORY_INSTRUCTION = (
    "A picture board is connected. Tell the whole story exactly as without a board, and never mention the board. "
    "Put 3 to 5 picture markers into the text, evenly from beginning to end: the first right after the first sentence, "
    "every other one on a line of its own, before the part of the story it shows. The listener does not hear them. "
    "A marker stands in double square brackets, with | between its fields: the back, the parts, and a caption of at most five Hungarian words. "
    f"Example: [[forest | 🐻 35 70 45 | 🍯 60 80 20 | Maci az erdőben]]. {board.DRAWING} "
    "Use no other brackets, and do not call board_show."
)


def _allowed(conn):
    return allowed(conn, "server_plugin", "board_show") and kids.enabled(conn)


def connected(conn):
    """Whether the board is open, so that the child can see it: for what the robot says and begins."""
    return board.hub.connected(getattr(conn, "device_id", None), getattr(conn, "scope", None)) and _allowed(conn)


def attached(conn):
    """Whether a page gets pictures, perhaps out of sight: for what is drawn."""
    return board.hub.attached(getattr(conn, "device_id", None), getattr(conn, "scope", None)) and _allowed(conn)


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


def cover(name, alt):
    """A ready picture beside the question. It belongs to the category and never shows an answer."""
    return [{"op": "image", "id": "cover", "asset": name, "alt": alt}] if name in board.PICTURES else []


def riddle_ops(item, hints_given=0, solved=False):
    """The whole riddle scene. The answer and its picture exist only in the solved one."""
    ops = [{"op": "clear"}, {"op": "text", "id": "title", "text": "Megfejtés" if solved else "Találós kérdés"},
           {"op": "markdown", "id": "question", "text": item["question"]}]
    if not solved:
        ops += cover("riddle-" + item.get("category", ""), "Rejtély")
        return ops + [{"op": "markdown", "id": f"hint{i}", "text": f"**{i}. tipp:** {hint}"}
                      for i, hint in enumerate(item["hints"][:hints_given], 1)]
    answer = item["answer"][:1].upper() + item["answer"][1:]
    return ops + [{"op": "text", "id": "answer", "text": " ".join(filter(None, (kids.pictures().get(item["id"]), answer)))},
                  {"op": "markdown", "id": "why", "text": item["explanation"]}]


def quiz_ops(item, options, solved=False):
    picture = cover(kids.quiz_covers().get(item["id"], ""), "Kvíz")
    if not solved:
        return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Kvíz"}, *picture,
                {"op": "quiz", "id": "question", "question": item["question"], "choices": list(options)}]
    answer = item["answer"][:1].upper() + item["answer"][1:]
    return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Megfejtés"}, *picture,
            {"op": "markdown", "id": "question", "text": item["question"]}, {"op": "text", "id": "answer", "text": answer}, {"op": "markdown", "id": "why", "text": item["explanation"]}]


def riddle_step(previous, move, item=None):
    """Board operations for a riddle or quiz reply, or None when the picture stays."""
    if move.action == "ask_age":
        return [{"op": "clear"}, {"op": "text", "id": "title", "text": _asking()}]
    if move.action.startswith("game"):
        return games.ops(move.game) if move.game and move.game.kind not in ("", "chess") and move.action != "game_wait" else None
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


def _asking():
    return lines.catalog()["board.wait"][0]


CLEAR = [{"op": "clear"}]


def unask(conn):
    """The operations that take "Kivel játszom?" off again when nothing else replaces it, or None."""
    title = board.hub.board(conn.device_id).scene.items.get("title") if attached(conn) else None
    return CLEAR if title and title.get("text") == _asking() else None


def hold(conn, target, ops):
    """Before the first sound of a reply, keep its valid pictures for heard(). False: publish now, or let publish say why not."""
    lock = getattr(conn, "_turn_lock", None)
    if lock is None or not target.viewers or target.revoked or not isinstance(ops, list):
        return False
    if target.owner not in (None, getattr(conn, "session_id", None)):
        return False
    board.require(ops, "ops: require 1-12 operations")
    with lock:
        sid, pending = conn.sentence_id, getattr(conn, "_pending_board", None)
        if getattr(conn, "voiced_sid", None) == sid:
            return False
        call = (conn.turn_count, board.call_id.get())
        if call in target.calls:
            return True
        if pending and pending[0] == sid and isinstance(pending[1], list):
            ops = ops if ops and ops[0] == {"op": "clear"} else pending[1] + ops
        target.scene.apply(ops)
        board.wire(target.frame(target.seq + 1, max(1, conn.turn_count), ops))
        conn._pending_board = (sid, ops)
        if call[1]:
            target.calls.add(call)
    return True


def held(conn):
    """The valid operations of this reply that still wait for its first sound."""
    pending = getattr(conn, "_pending_board", None)
    return pending[1] if pending and pending[0] == conn.sentence_id and isinstance(pending[1], list) else None


_WANTS_DRAWING = re.compile(r"\b(?:le|meg|fel)?(?:rajzol|fess)|\brajz(?:ot|ok|ocska)")


def keeps(conn):
    """A hint picture in a lesson or a game must not wipe the open question. A drawing the child asks for may."""
    lesson = getattr(conn, "lesson", None)
    if not (lesson and lesson.teaching and not lesson.ending or getattr(conn, "active_riddle", None)):
        return False
    messages = getattr(getattr(conn, "dialogue", None), "dialogue", ())
    said = next((m.content for m in reversed(messages) if m.role == "user" and isinstance(m.content, str)), "")
    return not _WANTS_DRAWING.search(fold(said))


def heard(conn, sid):
    """An audio packet of a reply was sent: show what waited for its first one. A late packet of an older reply changes nothing."""
    if getattr(conn, "voiced_sid", None) != sid:
        conn.voiced_sid = sid
        if getattr(conn, "_pending_board", None) == (sid, CLEAR):  # The first picture of a tale comes after it.
            _show_pending(conn, sid)
        show_scene(conn)
    _show_pending(conn, sid)


def _show_pending(conn, sid):
    if not getattr(conn, "_pending_board", None):
        return
    opening_heard = getattr(conn, "opening_heard", None)
    with conn._turn_lock:
        pending = conn._pending_board
        if not pending or not pending[0] == sid == conn.sentence_id or opening_heard and not opening_heard(sid):
            return
        conn._pending_board = None
    publish(conn, pending[1]() if callable(pending[1]) else pending[1])


def take_judged(conn):
    """Under the turn lock: the waiting picture of a move whose result the model speaks, or None. The move counts, whatever is heard of the reply."""
    pending, judged = getattr(conn, "_pending_board", None), getattr(conn, "kids_judged", None)
    if not (pending and judged and pending[0] == judged[0]):
        return None
    conn._pending_board = None
    return pending[1]() if callable(pending[1]) else pending[1]


def settle(conn, sid):
    """On the robot's event loop, when a turn is over: the model failed or said nothing after a judged move."""
    with conn._turn_lock:
        ops = take_judged(conn) if conn.sentence_id == sid else None
    if ops:
        publish(conn, ops)


@dataclass
class Storyboard:
    sid: str
    scenes: list = field(default_factory=list)  # (letters of the tale before it, board operation)
    letters: int = 0
    shown: int = 0


def _letters(text):
    """What the text and its spoken sentences have in common: the voice gets them without punctuation and emojis."""
    return sum(map(str.isalnum, text))


def _scene(mark):
    """One marker as a board operation, or None: "forest | 🐻 35 70 45 | Maci az erdőben". A bad field costs only itself."""
    back, *parts = (" ".join(field.split()) for field in mark.split("|"))
    alt = parts.pop() if parts else back
    drawn = faces.arranged([part for part in map(faces.tidy, parts) if PART.fullmatch(part)], back)
    emojis = " ".join(part.split()[0] for part in drawn[:3])
    for op in ({"op": "draw", "id": "scene", "back": back, "parts": drawn, "alt": alt},
               {"op": "text", "id": "scene", "text": f"{emojis} {alt}".strip()[:160]}):
        try:
            board.Scene().apply([op])
            return op
        except board.Invalid:
            continue


class Marks:
    """Takes the picture markers out of a streamed tale. A marker is a picture only if it holds no sentence:
    whatever the model forgets, the tale never loses its text."""

    def __init__(self, story, conn=None):
        self.story, self.conn, self.mark, self.double = story, conn, None, False

    def push(self, text):
        """The part of the text that is spoken. A space stands for a marker."""
        said = []
        for ch in text or "":
            if self.mark is None:
                if ch == "[":
                    self.mark, self.double = "", False
                elif ch != "]":
                    said.append(ch)
                    self.story.letters += ch.isalnum()
            elif ch == "]":  # A caption may be a call, "Segítség!", but a full stop shows a stray bracket.
                said.append(self.finish(r"[.…]|[!?]\s*\S") + " ")
            elif ch == "\n" or ch == "[" and self.mark:
                said.append(self.finish() + " ")
                self.mark, self.double = "" if ch == "[" else None, False
            elif ch == "[":
                self.double = True
            else:
                self.mark += ch
                if len(self.mark) > MAX_MARK:
                    said.append(self.finish())
        return "".join(said)

    def finish(self, sentence=r"[.!?…]"):
        """The marker is over, with its end or without. The text of the tale that was held back with it."""
        if self.mark is None:
            return ""
        text = self.mark.rpartition("|")[2]
        meant = self.double or PICTURE.search(self.mark)  # A single bracket around plain words is no marker.
        if meant and not re.search(sentence, text) and len(text) <= MAX_CAPTION:
            self._add()
            return " "
        self.mark = None
        text = "".join(ch for ch in text if not PICTURE.match(ch))
        self.story.letters += _letters(text)
        return " " + text  # The next piece may go on in the middle of a word.

    def _add(self):
        op, scenes, self.mark = _scene(self.mark), self.story.scenes, None
        if op and len(scenes) < MAX_SCENES:
            scenes.append((self.story.letters if scenes else 0, op))
            loop = getattr(self.conn, "loop", None)
            if loop and loop.is_running():
                loop.call_soon_threadsafe(show_scene, self.conn)  # The voice may be there already.


def marks(conn, sid):
    """The reader for this reply, or None when it is no tale."""
    if not telling(conn):
        return None
    story = getattr(conn, "storyboard", None)
    if not story or story.sid != sid:
        story = Storyboard(sid)
        if conn.sentence_id == sid:  # A late worker of an older reply keeps its scenes to itself.
            conn.storyboard = story
    return Marks(story, conn)


def without_marks(text):
    reader = Marks(Storyboard(""))
    return reader.push(text) + reader.finish()


def tale_told(conn):
    sid, spoken = getattr(conn, "board_spoken_text", None) or (None, "")
    return telling(conn) and sid == conn.sentence_id and len(spoken) >= MIN_TALE


def telling(conn):
    """A tale, not any other answer to "mesélj a Holdról"."""
    return story_mode.active(conn) and getattr(conn, "kids_tale", False)


def sentence(conn, text):
    """A sentence of the reply starts playing."""
    if not story_mode.active(conn) or not text:
        return
    sid, before, last = getattr(conn, "story_heard", None) or (None, 0, 0)
    conn.story_heard = (conn.sentence_id, before + last if sid == conn.sentence_id else 0, _letters(text))
    show_scene(conn)


def show_scene(conn):
    """On the robot's event loop. A scene is due with the sentence behind its marker."""
    story = getattr(conn, "storyboard", None)
    if not story:
        return
    if story.sid != conn.sentence_id or conn.client_abort:
        return
    if getattr(conn, "voiced_sid", None) != story.sid:
        return  # Nothing was heard of this tale yet.
    sid, before, now = getattr(conn, "story_heard", None) or (None, 0, 0)
    heard = before + now // 2 if sid == story.sid else 0  # Half a sentence of tolerance: a filler or a corrected word shifts the count.
    due = sum(letters <= heard for letters, _ in story.scenes)
    if due > story.shown:
        story.shown = due
        scene = story.scenes[due - 1][1]  # The caption of a drawn scene is its heading.
        title = [] if scene["op"] == "draw" else [{"op": "text", "id": "title", "text": "Mese"}]
        publish(conn, [{"op": "clear"}, *title, scene])
