"""Keep, find, show again and delete drawings, only when somebody asks. Files are never touched on the event loop."""
import asyncio
import json
import logging
import re
from datetime import date

from core import board, voiceid
from core.board import kept
from core.kids import boards as kids_boards, listener
from core.utils import hu_normalize, spoken_history, turn_record
from core.utils.stop_phrases import fold
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from .board_show import put
from .family_memory import household_of

log = logging.getLogger(__name__)
NAMED = 3  # drawings the robot names in one reply
WAIT = 60  # seconds a yes may take
DONE = {"deleted": "Kész, kitöröltem a rajzot.", "it was gone already": "Ez a rajz már nem volt meg."}
FAILED = "Most nem sikerült kitörölni a rajzot. Próbáljuk meg később!"

DESC = {
    "type": "function",
    "function": {
        "name": "board_keep",
        "description": (
            "Kept drawings of this home, only when the user asks. keep: the drawing on the board now (\"Tedd el a rajzot!\", \"Őrizd meg!\", "
            "\"Mentsd el!\"). show: put a kept one on the board again. list: what is kept. delete: one of them, the server asks the user back itself. "
            "When the user answers \"Biztosan töröljem ...?\", call delete again without a title. "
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
_DRAWING = frozenset("rajz rajzot rajzat rajzom rajzomat kepet".split())
_BESIDE_DELETE = _ARTICLES | _DRAWING | frozenset("ki le akkor most mar".split())
_NO = frozenset("nem ne se sem nehogy dehogy dehogyis megse megsem hagyd".split())
_DOUBT = _NO | {"inkabb", "vagy", "de"}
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


def _said(conn):
    """What the user has just said."""
    return next((voiceid.clean(m.content or "") for m in reversed(conn.dialogue.dialogue) if m.role == "user" and not getattr(m, "is_temporary", False)), "")


def _when(row, year=False):
    """"mai", "tegnapi", "április kilencedikei", in words because it is spoken."""
    day = date.fromisoformat(row["date"])
    near = {0: "mai", 1: "tegnapi"}.get((date.today() - day).days)
    return near or f"{hu_normalize.number_words(day.year) + ' ' if year else ''}{hu_normalize._MONTHS[day.month - 1]} {hu_normalize.day_words(day.day)}i"


def _question(row, year=False, nobodys=False):
    """The server asks in its own words: first which drawing, then whether it may go. nobodys: say that no child is noted."""
    when = _when(row, year)
    whose = row["child"] or ("az" if when[0] in "aáo" else "a")
    title = " ".join(re.sub(r"[^\w\s,.!?'’-]|_", " ", row["title"]).split()).strip(" ,.-")
    if nobodys and not re.search(r"\w", title):
        return f"Nem jegyeztem fel, kié {whose} {when} rajz. Biztosan töröljem?"
    if not re.search(r"\w", title):
        return f"Biztosan töröljem {whose} {when} {'rajzát' if row['child'] else 'rajzot'}?"
    return (f"{whose[0].upper()}{whose[1:]} {when} {'rajzának' if row['child'] else 'rajznak'} ez a címe: "
            f"{title}{'' if title[-1] in '!?' else '.'}{' Nem jegyeztem fel, kié.' if nobodys else ''} Biztosan töröljem?")


def _agrees(text, entry, others):
    """Whether the whole sentence is a yes: "Igen!", "Jó, törölheted.", "Igen, a cicásat!", "Igen, a tegnapit!", "Igen, Bencéét!". With any doubt it is none, and the robot asks again."""
    said = [word for word in re.findall(r"[^\W_]+", text) if fold(word) not in _POLITE]
    known = {fold(word) for word in said}
    if "?" in text or known & _DOUBT or not known & (_YES | _DELETE):  # First: a title may hold these words too.
        return False
    if known <= _YES:
        return True
    *month, day = fold(_when(entry)).split()
    children = {row["child"] for row in others} - {entry["child"], ""}
    own = known & {day + "t", *([day] if known & _DRAWING else [])} | {
        fold(word) for word in said if entry["child"] and kept.words(word) and kept.matches(word, entry["child"], strict=True)
        and not any(kept.matches(word, child) for child in children)}
    if own and known - own - {*month} <= _ARTICLES | _DRAWING | _DELETE | {"igen", "igenis", "ki"}:
        return True
    names = [word for word in said if fold(word) not in _YES | _DELETE | _BESIDE_DELETE]
    if not known & _DELETE:  # "Igen, a cicásat!", "Igen, azt a rajzot!", but not "Jó az a cica!", "Igen, akkor...", "Igen, a..."
        rest = known - {fold(word) for word in names}
        if (not rest <= _ARTICLES | _DRAWING | {"igen", "igenis"} or not rest & (_ARTICLES if names else {"azt", "ezt"})
                or fold(said[-1]) in ("a", "az")):
            return False
    # The drawing it names is this one, and could be no other.
    return all(kept.words(word) and kept.matches(word, entry["title"], strict=True)
               and not any(kept.matches(word, row["title"], compounds=True) for row in others) for word in names)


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


def _confirmed(conn, said, rows):
    """Whether said is a clear yes to the question that was heard just before."""
    _, asked, entry, question, _ = conn.drawing_to_delete
    return spoken_history.heard_last(conn, asked, question, WAIT) and _agrees(said, entry, [row for row in rows if row["id"] != entry["id"]])


def agreed(conn, text):
    """For the server, before it counts the turn: whether to call delete itself. Reads a file. _delete checks it all again."""
    if conn.drawing_to_delete[0] != conn.turn_count:
        return False
    try:
        rows = kept.DrawingStore(_config(conn)).list(_household(conn))
    except (OSError, ValueError):
        rows = []  # The deletion fails too, and that is said.
    return _confirmed(conn, voiceid.clean(text), rows)


def outcome(result):
    """What the server says after a delete call of its own: only what really happened."""
    if result and result.action == Action.RESPONSE:
        return result.response  # Asked again.
    return DONE.get(str(result and result.result).split(":")[0], FAILED)


async def _delete(conn, store, home, found, rows, near, said, chosen, sid):
    """The first call makes the server ask. The drawing goes when the very next sentence is a yes to that question, and it was heard."""
    if conn.sentence_id != sid or conn.client_abort:
        return "stale: the user has moved on."
    pending = getattr(conn, "drawing_to_delete", None)
    turn, asked, entry = pending[:3] if pending else (0, None, None)
    if asked == sid:
        return ActionResponse(Action.NONE, "not deleted: only one drawing at a time, and the user is asked about the first one now.")
    if entry and turn == conn.turn_count - 1 and (not chosen or entry in found):
        yes, conn.drawing_to_delete = _confirmed(conn, said, rows), None
        if _NO & set(fold(said).split()):
            return "not deleted: the user said no. The drawing stays."
        if yes:
            gone = await asyncio.to_thread(store.delete, home, entry["id"])
            return f"{'deleted' if gone else 'it was gone already'}: {_named([entry])} Say so in a few words."
        if entry in rows:
            found = [entry]  # No clear yes: ask again.
    conn.drawing_to_delete = None
    if len(found) != 1:
        return _which(found, rows, near)
    for year in (False, True):  # The year only if two would sound the same.
        question = _question(found[0], year)
        same = [row for row in rows if fold(_question(row, year)) == fold(question)]
        if len(same) == 1:
            break
    else:
        return (f"not deleted: these have the same title, day and child, so nobody can say which one is meant: {_named(same[:NAMED])} "
                "Say that the parents can delete it on their own page, where they see both.")
    if not found[0]["child"] and any(row["child"] and row["date"] == found[0]["date"] and fold(row["title"]) == fold(found[0]["title"]) for row in rows):
        question = _question(found[0], year, nobodys=True)  # A named one is just like it.
    conn.drawing_to_delete = (conn.turn_count, sid, found[0], question, getattr(conn, "story_active", False))
    return ActionResponse(Action.RESPONSE, f"not deleted yet, the user is asked: {_named(found)}", question)


async def _do(conn, action, title, child, day, key, speaker):
    target = board.hub.board(conn.device_id)
    if target.binding != board.assignment(getattr(conn, "scope", None)):
        return "stale: not possible now. Say so."
    said = _said(conn)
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
        result = await _delete(conn, store, home, found, rows, near, said, bool(key.strip() or title.strip() or child.strip() or day), sid)
    elif not found:
        result = _which(found, rows, near)
    else:
        result = f"{len(found)} kept, the newest ones: {_named(found[:NAMED])} Name at most these {NAMED}."
    if isinstance(result, str) and child.strip() and (found or near) and not (found or near)[0]["child"]:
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
    return result if isinstance(result, ActionResponse) else ActionResponse(Action.REQLLM, result)
