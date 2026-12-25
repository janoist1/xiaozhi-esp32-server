"""What a scenario step may expect. Every check returns a list of plain-language problems."""
import re
from dataclasses import dataclass, field

from core import kids
from core.kids import library, lines


@dataclass
class Seen:
    """Everything known after one step."""
    turn: object
    board: list       # the scene at the end of the step
    calls: int        # model calls in the step
    family: list
    notes: list
    home: list        # calls the pretend home received during the step
    item: dict | None = None  # the prepared riddle or question in play
    before: list = field(default_factory=list)  # earlier replies of the conversation


def item_of(row):
    """The prepared riddle, quiz question, word or tale the server says it used, or None."""
    wanted = ((row or {}).get("kids") or {}).get("item")
    if word := next((i for i in library.active("word") if i["id"] == wanted), None):
        return dict(word, answer=word["word"], question="", explanation="")
    return next((i for kind in ("riddle", "quiz", "tale") for i in library.active(kind) if i["id"] == wanted), None)


def bare(answer):
    return re.sub(r"^(a|az|egy)\s+", "", answer, flags=re.I)


def board_text(items):
    parts = []
    for item in items:
        for key in ("text", "question", "tex", "alt"):
            parts.append(str(item.get(key, "")))
        parts += [f"{tile['n']}. {tile['name']} {tile['state']}".strip() for tile in item.get("items", [])] + [str(item.get("title", "")), str(item.get("bag", ""))]
        parts += item.get("choices", []) + [str(n.get("label", "")) for n in item.get("nodes", [])] + [str(c) for c in item.get("cells", [])]
        parts += [" ".join(word for word in str(part).split(" ") if not word.isdigit()) for part in item.get("parts", [])]  # With its mood.
    return "\n".join(filter(None, parts))


def _all(patterns):
    return [patterns] if isinstance(patterns, str) else patterns


def _present(patterns, text, where):
    return [f"{where} lacks /{p}/" for p in _all(patterns) if not re.search(p, text, re.I)]


def _absent(patterns, text, where):
    return [f"{where} contains /{p}/" for p in _all(patterns) if re.search(p, text, re.I)]


def reply(seen, patterns):
    return _present(patterns, seen.turn.reply, "reply")


def reply_not(seen, patterns):
    return _absent(patterns, seen.turn.reply, "reply")


_WHO = {"name": ("who.name.play", "who.name.story", "who.name.other"), "again": ("who.name.again",), "confirm": ("who.confirm",), "age": ("who.age", "who.age.other")}


def _says(reply, key, slot=r"\w\w+(?: \w+)*"):
    """Whether one of the prepared lines of this key is in the reply. The spoken text has lost most of its marks."""
    said = " ".join(re.findall(r"\w+", reply))
    return any(re.search(r"\b" + " ".join(re.findall(r"\w+", re.sub(r"\{\w+\}", "SLOT", line))).replace("SLOT", slot) + r"\b", said)
               for line in lines.catalog()[key])


def says(seen, keys):
    """A prepared line, whichever of its wordings was chosen: `quiz.next`."""
    return [f"reply has no wording of {key}" for key in _all(keys) if not _says(seen.turn.reply, key)]


def asked_who(reply):
    """The prepared question about the person in this reply: name, again, confirm, age, or "no"."""
    for step, keys in _WHO.items():
        if any(_says(reply, key, r"\w\w+(?: \w+){0,5}") for key in keys):  # A name. Without an end it is any tale.
            return step
    return "free" if re.search(r"hogy hívnak|hány éves|mi a neved", reply, re.I) else "no"


def asks(seen, wanted):
    found = asked_who(seen.turn.reply)
    return [] if found == str(wanted) else [f"asked about the person: {found}, expected {wanted}"]


def words(seen, most):
    count = len(seen.turn.reply.split())
    return [] if count <= most else [f"reply has {count} words, at most {most} expected"]


def new_opening(seen, _):
    """The first two words differ from every earlier reply, and the reply is no copy of one."""
    opening = lambda text: re.findall(r"\w+", text.casefold())[:2]  # noqa: E731
    return [f"reply begins like an earlier one: {seen.turn.reply[:30]!r}"] if opening(seen.turn.reply) in map(opening, seen.before) else []


def tools(seen, patterns):
    return _present(patterns, " ".join(_tools(seen)), "tool calls")


def tools_not(seen, patterns):
    return _absent(patterns, " ".join(_tools(seen)), "tool calls")


def _tools(seen):
    return [call["name"] for call in seen.turn.row.get("tools", [])] + [name for name, _ in seen.turn.device_calls]


def mode(seen, wanted):
    found = (seen.turn.row.get("kids") or {}).get("mode", "none")
    return [] if found == wanted else [f"mode is {found}, not {wanted}"]


def item(seen, patterns):
    """Which prepared content or game, and what the turn did with it: "tictactoe", "ask_age", "timer"."""
    row = seen.turn.row.get("kids") or {}
    return _present(patterns, f"{row.get('item', '')} {row.get('move', '')}", "item")


def age(seen, wanted):
    found = (seen.turn.row.get("kids") or {}).get("age")
    return [] if found == wanted else [f"the mode used age {found}, not {wanted}"]


def flags(seen, wanted):
    """Flags of the turn in the history, "-name" for one that must not be there."""
    have = {name for name, on in (seen.turn.row.get("flags") or {}).items() if on}
    return [f"flags {sorted(have)}, wanted {name}" for name in wanted if (name.lstrip("-") in have) == name.startswith("-")]


def model_calls(seen, limit):
    return [] if seen.calls <= limit else [f"{seen.calls} model calls, at most {limit} expected"]


def first_s(seen, limit):
    first = seen.turn.first_s
    return [] if first is not None and first <= limit else [f"first sentence after {first and round(first, 1)} s, limit {limit} s"]


def board(seen, wanted):
    """`empty`, or the least number of items per operation. `choices: 3` is the exact size of the quiz."""
    if wanted == "empty":
        return [f"board is not empty: {board_text(seen.board)[:80]!r}"] if seen.board else []
    problems = []
    for kind, count in wanted.items():
        if kind == "any":
            if len(seen.board) < count:
                problems.append(f"board has {len(seen.board)} items, at least {count} expected")
        elif kind == "choices":
            sizes = [len(i["choices"]) for i in seen.board if i["op"] == "quiz"]
            if sizes != [count]:
                problems.append(f"quiz choices on the board: {sizes}, expected [{count}]")
        elif sum(i["op"] == kind for i in seen.board) < count:
            problems.append(f"board has no {kind}" if count == 1 else f"board has fewer than {count} {kind}")
    return problems


def board_has(seen, patterns):
    return _present(patterns, board_text(seen.board), "board")


def drawings(seen, count):
    """The exact number of drawings left on the board."""
    found = sum(i["op"] == "draw" for i in seen.board)
    return [] if found == count else [f"{found} drawings on the board, expected {count}"]


def board_not(seen, patterns):
    """Also looks at every earlier picture of the step."""
    return _absent(patterns, "\n".join(board_text(items) for _, items in seen.turn.frames), "board")


def scenes(seen, least):
    """Pictures that follow the voice: shown at different moments of the speech, not all at once."""
    moments = sorted({at for at, items in seen.turn.frames if items})
    return [] if len(moments) >= least else [f"pictures changed at {len(moments)} moments of the speech {moments}, at least {least} expected"]


def solution_hidden(seen, _):
    item = item_of(seen.turn.row) or seen.item
    if not item:
        return ["no prepared riddle or question was used"]
    secrets = [item["explanation"]] + ([] if "wrong" in item else [bare(item["answer"]), kids.pictures().get(item["id"])])
    shown = seen.turn.reply + "\n" + "\n".join(board_text(items) for _, items in seen.turn.frames)
    question = item["question"].casefold()
    given = lambda s: re.search(r"(?<!\w)" + re.escape(s.casefold()), shown.casefold())  # noqa: E731  ("tél" is no part of "Rejtély")
    return [f"the solution is given away: {s!r}" for s in secrets if s and given(s) and s.casefold() not in question]


def family_has(seen, names):
    known = {m["name"] for m in seen.family}
    return [f"{n} is not in the family memory" for n in _all(names) if n not in known]


def family_lacks(seen, names):
    known = {m["name"] for m in seen.family}
    return [f"{n} was stored in the family memory" for n in _all(names) if n in known]


def notes(seen, patterns):
    return _present(patterns, "\n".join(n["text"] for n in seen.notes), "daily notes")


def home(seen, patterns):
    return _present(patterns, " ".join(f"{name}:{data.get('entity_id')}" for name, data in seen.home), "smart home calls")


def home_not(seen, patterns):
    return _absent(patterns, " ".join(f"{name}:{data.get('entity_id')}" for name, data in seen.home), "smart home calls")


CHECKS = {f.__name__: f for f in (reply, reply_not, says, asks, words, new_opening, tools, tools_not, mode, item, age, model_calls, flags, first_s, board, board_has, board_not, drawings, scenes,
                                  solution_hidden, family_has, family_lacks, notes, home, home_not)}


def always(seen):
    """Never right, whatever was asked."""
    tale = (seen.turn.row.get("kids") or {}).get("mode") == "story"  # Tales repeat sentences on purpose.
    said = [] if tale else seen.turn.sentences
    problems = [f"said twice in one reply: {s!r}" for s in dict.fromkeys(said) if len(s) >= 12 and said.count(s) > 1]
    problems += [f"spoken text has {what}: {found.group()!r}" for what, pattern in (
        ("Chinese characters", r"[\u4e00-\u9fff]+"), ("markup or a tool call", r"</?\w+>|\*\*|tool_call|board_(?:show|keep)|bag_board"),
        ("the error sentence", r"kicsit elakadtam")) if (found := re.search(pattern, seen.turn.reply))]
    return problems


def run(expected, seen):
    problems = []
    for name, value in (expected or {}).items():
        if name != "judge":
            problems += CHECKS[name](seen, value)
    return problems
