"""Keep, find, show again and delete drawings, only when somebody asks. Files are never touched on the event loop."""
import asyncio
import json
import logging
import re
from datetime import date

from core import board, voiceid
from core.board import kept
from core.kids import boards as kids_boards, listener
from core.utils import turn_record
from core.utils.stop_phrases import fold
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from .board_show import put
from .family_memory import household_of

log = logging.getLogger(__name__)
NAMED = 3  # drawings the robot names in one reply

DESC = {
    "type": "function",
    "function": {
        "name": "board_keep",
        "description": (
            "Kept drawings of this home, only when the user asks. keep: the drawing on the board now (\"Tedd el a rajzot!\", \"Őrizd meg!\", "
            "\"Mentsd el!\"). show: put a kept one on the board again. list: what is kept. delete: one of them. "
            "Call it before you speak, and claim only what the result says."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["keep", "list", "show", "delete"]},
                "title": {"type": "string", "description": "What is on it, nouns in base form: cica"},
                "child": {"type": "string", "description": "Whose drawing, if said"},
                "day": {"type": "string", "description": "today, yesterday or YYYY-MM-DD, if said"},
                "id": {"type": "string", "description": "From an earlier result"},
            },
            "required": ["action"],
        },
    },
}

_YES = frozenset("igen igenis persze hogyne jo oke ok okes rendben mehet biztos biztosan aha ja uhum".split())
_DELETE = frozenset("torold toroljed toroljuk torolheted torolhetjuk kitorold kitoroljuk kitorolheted letorolheted kidobhatod dobd".split())
_POLITE = frozenset("nyugodtan kerlek kerem koszonom legyszi legyszives robi mikrobi hat na".split())
_ARTICLES = frozenset("a az azt ezt".split())
_DRAWING = frozenset("rajz rajzot rajzom rajzomat kepet".split())
_BESIDE_DELETE = _ARTICLES | _DRAWING | frozenset("ki le akkor most mar".split())
_NO = frozenset("nem ne se sem nehogy dehogy dehogyis megse megsem hagyd".split())
_DOUBT = _NO | {"inkabb", "vagy", "de"}
_ASKS_TO_DELETE = re.compile(r"\b(?:(?:ki|le)?torol(?:jem|juk|hetem|hetjuk|ni)|kidob(?:jam|juk|hatom|hatjuk|ni)|dob(?:jam|juk|hatom|hatjuk) ki)\b")
_ASKS_ELSE = re.compile(r"\b(?:nem?|vagy|inkabb|melyik\w*|masik\w*|meg egy\w*"
                        r"|tabla\w*|osszes\w*|mind(?:et|en|ent|egyik\w*|ketto\w*)?|vissza\w*)\b")
_MONTHS = "januar februar marcius aprilis majus junius julius augusztus szeptember oktober november december".split()
_ALL = frozenset("osszes osszeset mind mindet minden mindent mindegyik mindegyiket".split())


def _household(conn):
    """The same people as in the family memory."""
    home = conn.voice_household if hasattr(conn, "voice_household") else household_of(_config(conn), conn.device_id)
    if not home:
        raise ValueError("Unresolved household")
    return home


def _config(conn):
    return getattr(conn, "common_config", None) or conn.config


def _child(conn, text, speaker):
    """Who is asking, only if their voice is sure or they have just said it."""
    try:
        who = listener.resolve(conn, turn_record.bound(conn), text, speaker)
        return who.name if who.named and who.certain else ""
    except Exception as exc:
        log.warning("Kept drawing without a name (%s)", type(exc).__name__)
        return ""


def _exchange(conn):
    """(what the user has just said, the robot's reply before it)."""
    messages = [m for m in conn.dialogue.dialogue if not getattr(m, "is_temporary", False)]
    users = [index for index, m in enumerate(messages) if m.role == "user"]
    if not users:
        return "", ""
    # An interrupted reply holds only what was heard of it.
    before = messages[users[-2] + 1 if len(users) > 1 else 0:users[-1]]
    reply = " ".join(m.content or "" for m in before if m.role == "assistant" and not getattr(m, "tool_calls", None))
    return voiceid.clean(messages[users[-1]].content or ""), reply


def _twins(entry, others):
    return [row for row in others if fold(row["title"]) == fold(entry["title"])]


def _differs(entry, twin):
    """Whether words can tell a drawing from another one with the same title. "A március 9-i" is said without the year."""
    recent = (date.today() - date.fromisoformat(entry["date"])).days in (0, 1)
    return (entry["date"] != twin["date"] and (recent or entry["date"][5:] != twin["date"][5:])
            or bool(entry["child"]) and fold(entry["child"]) != fold(twin["child"]))


def _says_day(reply, day):
    """"a mai", "a tegnapi", "a december 20-i", "a december huszadikai"."""
    words = fold(reply).split()
    if (near := {0: ("ma", "mai", "mait"), 1: ("tegnap", "tegnapi", "tegnapit")}.get((date.today() - day).days)) and set(near) & set(words):
        return True
    return any(word.startswith(_MONTHS[day.month - 1]) and listener.numeral(re.sub("dik[ae]i$", "dik", after)) == day.day
               for word, after in zip(words, words[1:]))


def _names_other(text, title, other):
    """Whether the text names the other drawing, wholly or by a word that is not in this title. Of two whole titles the longer counts:
    "Cica a kertben" holds "Cica" too."""
    size = len(kept.words(title)) if kept.matches(title, text, strict=True) else 0
    if len(kept.words(other)) >= max(size, 1) and kept.matches(other, text, strict=True):
        return True
    return any(fold(word) not in _YES | _POLITE | _BESIDE_DELETE and kept.matches(word, other, strict=True) and not kept.matches(word, title, strict=True)
               for word in kept.words(text))


def _tells_apart(question, entry, twin):
    """Whether the day or the child in the question is that of this drawing, and nothing in it fits the other one with the same title."""
    def said(row, other):
        return (row["date"] != other["date"] and _says_day(question, date.fromisoformat(row["date"]))
                or bool(row["child"]) and fold(row["child"]) != fold(other["child"]) and kept.matches(row["child"], question))
    return said(entry, twin) and not said(twin, entry)


def _asked(reply, entry, others):
    """Whether the last question was plainly whether to delete this drawing. "Ne töröljem?" and "Töröljek egy másikat?" are none."""
    title = re.sub(r"[.!?…]", " ", entry["title"])  # It may hold an exclamation mark of its own.
    reply = re.sub(re.escape(entry["title"]), lambda _: title, reply, flags=re.I)
    reply = re.sub(r"[?,\s]*\bigen,? vagy nem\s*\?", "?", reply, flags=re.I)  # "Biztosan töröljem? Igen vagy nem?"
    question = (re.findall(r"[^.!?…]*\?", reply) or [""])[-1]
    rest = re.sub(re.escape(title), " ", question, flags=re.I)  # A title may also hold a "ne", a day or a name.
    plain = re.sub(r"\bbiztos vagy\b", "", fold(rest))
    if not _ASKS_TO_DELETE.search(plain) or _ASKS_ELSE.search(plain):
        return False
    twins = _twins(entry, others)
    # "Van egy Cica. Töröljem?": a question without a name is about what was said before it.
    named = any(kept.matches(word, title, strict=True) for word in kept.words(question))
    return (not any(_names_other(question if named else reply, title, row["title"]) for row in others if row not in twins)
            and all(_tells_apart(rest, entry, twin) for twin in twins))


def _agrees(text, title, others):
    """Whether the whole sentence is a yes: "Igen!", "Jó, törölheted.", "Igen, a cicásat!". With any doubt it is none, and the robot asks again."""
    said = [word for word in re.findall(r"[^\W_]+", text) if fold(word) not in _POLITE]
    known = {fold(word) for word in said}
    if "?" in text or known & _DOUBT or not known & (_YES | _DELETE):  # First: a title may hold these words too.
        return False
    if known <= _YES:
        return True
    names = [word for word in said if fold(word) not in _YES | _DELETE | _BESIDE_DELETE]
    if not known & _DELETE:  # "Igen, a cicásat!", "Igen, azt a rajzot!", but not "Jó az a cica!", "Igen, akkor...", "Igen, a..."
        rest = known - {fold(word) for word in names}
        if (not rest <= _ARTICLES | _DRAWING | {"igen", "igenis"} or not rest & (_ARTICLES if names else {"azt", "ezt"})
                or fold(said[-1]) in ("a", "az")):
            return False
    # The drawing it names is this one, and could be no other.
    return all(kept.words(word) and kept.matches(word, title, strict=True)
               and not any(kept.matches(word, other, compounds=True) for other in others) for word in names)


def _named(rows):
    return json.dumps([dict(id=row["id"], title=row["title"], date=row["date"], **({"child": row["child"]} if row["child"] else {}))
                       for row in rows], ensure_ascii=False)


def _drawing(conn, target):
    """(the newest drawing on the board or in this reply, whether there is only a picture of another kind)."""
    held = kids_boards.held(conn)
    scene = target.scene.apply(held) if held else target.scene
    pictures = [op for op in scene.items.values() if op["op"] == "draw"]
    drawings = [op for op in pictures if op["id"] in target.drawings]
    return drawings[-1] if drawings else None, bool(pictures)


async def _keep(conn, target, store, home, said, speaker):
    drawing, other = _drawing(conn, target)
    if not drawing:
        return ("not kept: this picture belongs to a tale, and only drawings can be kept. Say so." if other
                else "not kept: there is no drawing on the board. Say so.")

    def write():
        return store.keep(home, drawing, _child(conn, said, speaker))

    status, entry = await asyncio.to_thread(write)
    if status == "full":
        return (f"not kept: all {kept.LIMIT} places are taken. The oldest ones: {_named(entry[:NAMED])} Name them and ask which kept drawing may go. "
                "After it is deleted, keep this one.")
    return f"{'kept' if status == 'kept' else 'it was kept already'}: {_named([entry])} Say so in a few words."


def _which(found, rows, near):
    if not rows:
        return "nothing is kept yet. Say so."
    if not found:
        return (f"no kept drawing fits. {len(rows)} are kept, perhaps meant: {_named(near[:NAMED])} "
                "Name these by their titles and ask whether it is one of them.")
    return f"{len(found)} fit, the newest ones: {_named(found[:NAMED])} Name these and ask which one."


async def _show(conn, target, found, rows, near, sid):
    if len(found) != 1:
        return _which(found, rows, near)
    if conn.sentence_id != sid:
        return "stale: the user has moved on."
    result, _ = put(conn, target, [found[0]["op"]])
    if result != "queued":
        return f"{result}: it cannot be shown now. Say so."
    return f"queued: on the board: {_named(found)} Say so in a few words."


async def _delete(conn, store, home, found, rows, near, said, reply, chosen):
    """The first call only makes the robot ask. The drawing goes when the very next sentence is a yes to that question."""
    turn, key = getattr(conn, "drawing_to_delete", None) or (0, "")
    if turn == conn.turn_count:
        return "not deleted: only one drawing at a time. Ask about the first one now."
    conn.drawing_to_delete = None
    entry = next((row for row in rows if row["id"] == key), None)
    others = [row for row in rows if row is not entry]
    if entry and turn == conn.turn_count - 1 and (not chosen or entry in found) and _asked(reply, entry, others):
        if _agrees(said, entry["title"], [row["title"] for row in others]):
            gone = await asyncio.to_thread(store.delete, home, key)
            return f"{'deleted' if gone else 'it was gone already'}: {_named([entry])} Say so in a few words."
        if _NO & set(fold(said).split()):
            return "not deleted: the user said no. The drawing stays."
    if len(found) != 1:
        return _which(found, rows, near)
    twins = _twins(found[0], [row for row in rows if row is not found[0]])
    if not all(_differs(found[0], twin) for twin in twins):
        return (f"not deleted: another drawing has the same title and day, so nobody can say which one is meant: {_named([found[0], *twins][:NAMED])} "
                "Say that the parents can delete it on their own page, where they see both.")
    conn.drawing_to_delete = (conn.turn_count, found[0]["id"])
    apart = "There is another one with the same title: the question must say the day (a mai, a tegnapi, a március 9-i) or the child of this one. " if twins else ""
    return (f'not deleted yet: {_named(found)} Ask one short question with "töröljem" and the whole title in it, and nothing else. {apart}'
            "Call delete again only when the answer is yes.")


async def _do(conn, action, title, child, day, key, speaker):
    target = board.hub.board(conn.device_id)
    if target.binding != board.assignment(getattr(conn, "scope", None)):
        return "stale: not possible now. Say so."
    said, reply = _exchange(conn)
    if action == "delete" and _ALL & set(fold(said).split()):
        conn.drawing_to_delete = None
        return ("not deleted: by voice only one drawing at a time. Say kindly that the parents can delete all of them on their own page, "
                "and offer to delete a single one.")
    try:
        day = kept.day_of(day, date.today()) if day.strip() else None
    except ValueError:
        return "invalid: day is today, yesterday or YYYY-MM-DD. Retry once."
    store, home, sid = kept.DrawingStore(_config(conn)), _household(conn), conn.sentence_id
    if action == "keep":
        return await _keep(conn, target, store, home, said, speaker)
    rows = await asyncio.to_thread(store.list, home)
    found = kept.find(rows, key=key.strip(), title=title, child=child, day=day, compounds=action != "delete")
    near = [] if found else kept.nearest(rows, child=child, day=day)
    if action == "show":
        result = await _show(conn, target, found, rows, near, sid)
    elif action == "delete":
        result = await _delete(conn, store, home, found, rows, near, said, reply, bool(key.strip() or title.strip() or child.strip() or day))
    elif not found:
        result = _which(found, rows, near)
    else:
        result = f"{len(found)} kept, the newest ones: {_named(found[:NAMED])} Name at most these {NAMED}."
    if child.strip() and (found or near) and not (found or near)[0]["child"]:
        result += " Nobody noted whose drawing this is: say that you do not know it, and do not call it this child's."
    return result


@register_function("board_keep", DESC, ToolType.SYSTEM_CTL)
async def board_keep(conn, /, action="", title="", child="", day="", id="", _voice=None, **extra):
    if action not in ("keep", "list", "show", "delete"):
        return ActionResponse(Action.REQLLM, "invalid: action is keep, list, show or delete. Retry once.")
    try:
        result = await _do(conn, action, *(str(value or "") for value in (title, child, day, id)), _voice)
    except kept.Unreadable:
        log.warning("Kept drawings: %s failed, the file cannot be opened", action)
        result = ("unreadable: the kept drawings cannot be opened now, so nothing was kept, shown or deleted. "
                  "Say in one sentence that it does not work now. Do not say that there are none.")
    except Exception as exc:
        log.warning("Kept drawings: %s failed (%s)", action, type(exc).__name__)
        result = "failed: nothing was changed. Say that it did not work now."
    return ActionResponse(Action.REQLLM, result)
