"""What a family did with the robot, for the first page of the portal: how long, with what, and what came of it.

Everything is counted from the saved conversations, so a deleted one leaves the numbers, too. Times are estimates, see `lengths`.
"""
import re
from collections import Counter
from datetime import date, datetime, timedelta

WEEK = 7
SPEECH = 13  # characters the robot says in a second
PAUSE = 45  # s; the longest silence after an answer that still counts as being together
LAST = 5  # s after the last answer of a talk
ROWS = 8  # activities shown by name; the rest is one row

NAMES = {"chat": "Beszélgetés", "tale": "Mese", "riddle": "Találós kérdés", "quiz": "Kvíz", "game": "Játék", "chess": "Sakk", "lesson": "Tanulás",
         "board": "Rajz a táblán", "bag": "Varázstáska", "home": "Otthoni kérés", "routine": "Napi rutin"}
MODES = {"story": "tale", "riddle": "riddle", "quiz": "quiz", "game": "game", "learning": "lesson", "language": "lesson", "routine": "routine"}
TOOLS = (("chess_", "chess"), ("board_", "board"), ("self_bag_", "bag"), ("home_control", "home"))
IDEAS = {"tale": ("Mese", "Mesélj egy mesét!"), "riddle": ("Találós kérdés", "Mondj egy találós kérdést!"), "quiz": ("Kvíz", "Játsszunk kvízt!"),
         "game": ("Memóriajáték", "Játsszunk memóriajátékot!"), "chess": ("Sakk a táblán", "Sakkozzunk!"), "lesson": ("Közös tanulás", "Gyakoroljuk a törteket!"),
         "board": ("Rajz a táblán", "Rajzolj egy űrhajót a táblára!")}
# Only questions about the world: not the time, the weather or what the robot can do.
CURIOUS = re.compile(r"(?i)^\W*(?:(?:mikrobi|robi|és|de|na)\W+)*(?:miért|mitől|hogyan|mi az az?|mit jelent|honnan|ki volt|kik voltak|mekkora"
                     r"|milyen (?:messze|magas|nagy|gyors|mély|nehéz)|hogy(?:an)? működik)\b(?=\W+\w+)")
ABOUT_ROBOT = re.compile(r"(?i)\b(?:nem|te|neked|téged|veled|tudsz|vagy|csinálsz|hallasz|mondod|mondtad|válaszolsz|beszélsz)\b")


def kind(row):
    """What the turn belonged to."""
    kids = row.get("kids") or {}
    if kids.get("item") == "chess":
        return "chess"
    if kids.get("mode") in MODES:
        return MODES[kids["mode"]]
    names = [str(call.get("name", "")) for call in row.get("tools") or []]
    for start, found in TOOLS:
        if any(name.startswith(start) for name in names):
            return found
    return "chat"


def lengths(rows):
    """Seconds of each turn: to the next turn of the same talk, but at most the answer read aloud and a short pause."""
    found = []
    for row, following in zip(rows, [*rows[1:], None]):
        said = len(row["assistant"]) / SPEECH
        spoken = (row.get("voice") or {}).get("speech_s") or 0
        if following and following.get("session_id") == row.get("session_id"):
            gap = (datetime.fromisoformat(following["ts"]) - datetime.fromisoformat(row["ts"])).total_seconds()
            found.append(max(0, min(gap, said + PAUSE)))
        else:
            found.append(spoken + said + LAST)
    return found


def summary(rows):
    """Numbers of one day. rows: the family's turns, without the wake events."""
    rows = sorted(rows, key=lambda r: r["ts"])
    seconds, made, before = Counter(), Counter(), None
    for row, length in zip(rows, lengths(rows)):
        what, kids = kind(row), row.get("kids") or {}
        move = kids.get("move")
        seconds[what] += length
        if move != "ask_age":  # Only the question before it: nothing has begun.
            if (what, row.get("session_id")) != before and what in ("tale", "chess"):
                made[what] += 1
            before = what, row.get("session_id")
        made["riddle"] += move == "get_riddle"
        made["solved"] += move in ("correct", "quiz_right")
        made["quiz"] += move == "quiz"
        made["game"] += move == "game" and what == "game"
        made["drawing"] += sum(call.get("name") == "board_show" and "error" not in call for call in row.get("tools") or [])
        text = row["user"]
        made["question"] += what in ("chat", "lesson", "board") and bool(CURIOUS.match(text)) and not ABOUT_ROBOT.search(text)
    return dict(turns=len(rows), seconds=seconds, made=made)


def minutes(seconds):
    return max(1, round(seconds / 60)) if seconds else 0


def split(seconds):
    """[{name, minutes}], the longest first."""
    rows = [(NAMES[what], value) for what, value in seconds.most_common() if value]
    if len(rows) > ROWS:
        rows[ROWS - 1:] = [("Egyéb", sum(value for _, value in rows[ROWS - 1:]))]
    return [dict(name=name, minutes=minutes(value)) for name, value in rows]


def results(made, topics):
    """What came of it, plainly: counts only, no claim about what a child has learnt."""
    solved = made["solved"]
    rows = [(made["question"], "kíváncsi kérdés a világról", ""), (made["tale"], "mese", ""),
            (made["riddle"] + made["quiz"], "találós és kvízkérdés", f"{solved} jó megfejtéssel" if solved else ""), (topics, "gyakorolt téma", ""),
            (made["game"], "közös játék", ""), (made["chess"], "sakkozás", ""), (made["drawing"], "ábra a táblán", "")]
    return [dict(count=count, name=name, more=more) for count, name, more in rows if count]


def ideas(week, ever, today):
    """Two things to try: what they never did, then what they did the least this week. Others every day."""
    order = list(IDEAS)
    turn = today.toordinal() % len(order)
    order = sorted(order[turn:] + order[:turn], key=lambda what: (ever[what] > 0, week[what]))
    return [dict(name=IDEAS[what][0], say=IDEAS[what][1], fresh=not ever[what]) for what in order[:2]]


def overview(day_summary, dates, topics, today=None):
    """day_summary(day) -> summary() of that day. dates: the days with saved talks."""
    today = today or date.today()
    known = {day: found for day in dates if day <= today.isoformat() and (found := day_summary(day))["turns"]}
    chosen = [(today - timedelta(days=n)).isoformat() for n in reversed(range(WEEK))]
    week, ever, made = Counter(), Counter(), Counter()
    for day, found in known.items():
        ever.update(found["seconds"])
        made.update(found["made"])
        if day in chosen:
            week.update(found["seconds"])
    return dict(days=[dict(date=day, minutes=minutes(sum(known[day]["seconds"].values())) if day in known else 0) for day in chosen],
                together=minutes(sum(week.values())), week=split(week), ever=split(ever), since=min(known, default=None),
                results=results(made, topics), ideas=ideas(week, ever, today))
