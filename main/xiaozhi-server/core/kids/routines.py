"""Everyday routines with spoken steps, and timers. No model takes part.

State belongs to the robot, not to one connection: the robot closes the connection when it falls asleep, and the server cannot
wake it. So the robot itself signals only short times, which keep the conversation open. A longer timer needs a board: that counts
down and rings on its own. Everything is in memory; a server restart ends it."""
import re
import time
from dataclasses import dataclass, replace

from core.households import normalize
from core.kids import boards, games, library, lines, listener as who, wish
from core.utils import follow_up, humor
from core.utils.stop_phrases import fold

SHORT = 180            # seconds the robot stays awake for
LONGEST = 3600
KEEP = 1800            # an unfinished routine, or a timer nobody could be told about
LATE = 20
TURN_LIMIT = 45        # A turn that never closed must not silence a timer for ever.
KEEP_AWAKE = 45_000    # ms; well inside the 120 s after which both sides hang up

_ASK = frozenset("segits segitesz kezdjuk kezdjunk kezdodjon induljon inditsd johet jojjon csinaljuk kerem kerek kerunk legyen szeretnem szeretnenk keszuljunk vezess".split())
_FILLERS = _ASK | frozenset("a az egy most akkor na jo hat gyere velem veled egyutt meg is robi mikrobi el fel ma reggel este megyek megyunk ideje itt van".split())
_ROOM, _TOYS = r"(?: az? szoba(?:m|nk)?ban)?", r"(?: az? jatek(?:ot|okat|omat|aimat|ainkat))?"
# kind -> (its name, which needs a request next to it; a wording that is a request by itself)
_KINDS = {
    "morning": (r"reggeli (?:rutin\w*|keszulodes\w*|teendo\w*)", r"keszul(?:od)?junk (?:el )?(?:az )?(?:oviba|iskolaba|suliba|ovodaba)"),
    "teeth": (r"fogmosas\w*", r"(?:mossunk|mosunk|mosok|mosni) (?:meg )?fogat|mossuk meg (?:az? )?fog(?:amat|unkat|ainkat)|fogat (?:mossunk|mosunk|mosok|mosni)"),
    "evening": (r"esti (?:rutin\w*|keszulodes\w*|teendo\w*)", r"keszul(?:od)?junk (?:el )?(?:a )?(?:lefekveshez|alvashoz|lefekvesre|alvasra|lefekudni|aludni)"),
    "tidy": (rf"(?:rendrakas\w*|rendet rakni{_ROOM}|(?:ossze|el) ?pakolni{_TOYS})", rf"(?:rakjunk|tegyunk|pakoljunk) rendet{_ROOM}|(?:rakjuk|tegyuk) rendbe az? szoba(?:t|mat|nkat)|pakoljunk (?:ossze|el){_TOYS}|pakoljuk (?:ossze|el)(?= az? jatek){_TOYS}"),
    "bag": (r"(?:taskapakolas\w*|(?:be ?pakolni (?:az? )?(?:iskola)?taskat|(?:iskola)?taskat (?:be ?)?pakolni))",
            r"pakoljuk (?:be )?(?:az? )?(?:sulis |iskolai |iskola)?taska(?:t|mat|nkat)(?: holnapra)?|pakoljunk be (?:az? )?iskolataska\w*"),
}
_KINDS = {kind: tuple(re.compile(rf"\b(?:{p})\b") for p in patterns) for kind, patterns in _KINDS.items()}

_LEAD = r"(?:(?:na|jo|igen|mar|es|akkor|ezzel) )*"
_DONE = re.compile(_LEAD + r"(?:kesz(?: vagyok| vagyunk| van| lettem)?|megvan(?: ez)?|megvagyok|megcsinaltam|megtettem|johet(?: a kovetkezo)?|mehet|tovabb|kovetkezo)(?: (?:is|mar|ez is))?")
_NOT_YET = re.compile(_LEAD + r"(?:meg )?nem(?: vagyok| vagyunk)?(?: meg)? kesz(?: meg)?|meg nem|varj(?: meg| egy kicsit| kicsit)?|egy pillanat")
_SKIP = re.compile(_LEAD + r"(?:hagyjuk ki|kihagyom|kihagyjuk|ugorjuk at|ugorjunk|ezt mar megcsinaltam)(?: ezt)?")
_WHERE = re.compile(r"hol tartunk|mi (?:jon|van)(?: most| hatra)|mi a kovetkezo|mit kell(?: most)? csinalni(?: most)?|mit csinaljak(?: most)?")
_QUIT = re.compile(_LEAD + r"(?:hagyjuk abba|abbahagyjuk|abbahagyom|nem csinaljuk(?: tovabb)?)")
_LEFT = re.compile(r"mennyi(?: ido)?(?: van)?(?: meg)?(?: van)?(?: (?:hatra|vissza))|mennyi(?: ido)? van meg|meddig tart meg|mikor jar le")
_CANCEL = re.compile(r"(?:allitsd (?:le|meg)|torold|kapcsold ki|nem kell) (?:az |a )?(?:idozitot?|visszaszamlalast?)|(?:az |a )?(?:idozitot|visszaszamlalast) (?:allitsd (?:le|meg)|torold|kapcsold ki)")

_TIME = re.compile(rf"\b(?:(\d{{1,3}}|masfel|fel|{who._NUMBER})(?: (es fel))? ?(perc|masodperc)\w*|(haromnegyed|fel|negyed|egy) ?ora\w*)")
_TIMER = re.compile(r"\b(?:idozit\w*|idozot?\b|visszaszaml\w*|szamol[jd] vissza)")
_BREAK = re.compile(r"\b(?:szunet\w*|pihenj?unk|pihenes\w*)")
_NEW_TIMER = re.compile(r"\b(?:allits|indits|kerek|tegyel|mer[jd]\b|mostantol|uj(?:ra|at|abb\w*)?\b|elolrol|megint|masik|hosszabb|meg egy\b|meg \w+ perc\w*(?! (?:van|maradt|kell)))")
_MENTIONS = re.compile(r"\bha (?:letelt|lejart)\b")
JUST_SET = 15          # The same wish again this soon is an echo or a repeated sentence.
_TELL = re.compile(r"\b(?:szolj|jelezz)\b")
_TIMER_FILLERS = frozenset(
    "a az egy most akkor na jo hat be el ra allits allitsd allitsunk indits inditsd inditsunk inditanal allitanal kerek kerem kerunk legyen szeretnek johet "
    "tartsunk tartok tartunk kell meg mulva ha letelt lejart utan mulvara vissza merj merjel merd merjunk szamolj kapcsolj idot is robi mikrobi "
    "nekem nekunk legy szives legyszives legyszi kerlek "
    "kis kicsi tudsz tudnal beallitani inditani allitani".split())


@dataclass(frozen=True)
class Timer:
    seconds: int
    label: str = ""      # "" or "szünet"
    ends: float = 0.0
    told: float = 0.0    # when the last full minute was said


@dataclass
class Desk:
    """What runs for one robot."""
    timer: Timer | None = None
    item: dict | None = None     # the routine
    index: int = 0
    ends: float = 0.0            # of a timed step
    after: tuple | None = None   # (routine, step) that this one was part of
    touched: float = 0.0
    shown: str | None = None     # the board session that has our picture
    hold: float = 0.0            # A sentence is on its way to the robot.
    said: str | None = None      # its turn, until it is heard
    tries: int = 0


@dataclass(frozen=True)
class Step:
    """One reply. apply() runs when the robot starts to say it, scene() draws the board after that."""
    text: str
    apply: object = None
    scene: object = None
    item: str = ""
    note: str = "routine"


_desks = {}
now = time.time


def _key(conn):
    return getattr(getattr(conn, "scope", None), "key", "legacy"), normalize(getattr(conn, "device_id", None))


def _used(key):
    """The desk without what is too old to matter, None when nothing is left."""
    desk = _desks.get(key)
    if desk and desk.item and now() - desk.touched > KEEP:
        desk.item, desk.after, desk.ends = None, None, 0.0
    if desk and desk.timer and now() - desk.timer.ends > KEEP:
        desk.timer = None
    if desk and not desk.item and not desk.timer:
        _desks.pop(key, None)
        return None
    return desk


def desk_of(conn):
    return _used(_key(conn))


def _open(conn):
    for key in tuple(_desks):
        _used(key)  # Robots that never came back.
    if not desk_of(conn):
        _desks[_key(conn)] = Desk()
    return _desks[_key(conn)]


# --- Requests ----------------------------------------------------------------------------------------------------------

def duration(words):
    """(seconds, the other words) of a request, or (None, words)."""
    found = _TIME.search(words)
    if not found:
        return None, words
    number, half, unit, hour = found.groups()
    if number in ("fel", "masfel"):
        seconds = (30 if number == "fel" else 90) if unit == "perc" else None
    elif hour:
        seconds = {"negyed": 900, "fel": 1800, "haromnegyed": 2700, "egy": 3600}[hour]
    else:
        seconds = who.number(number) * (60 if unit == "perc" else 1) + (30 if half and unit == "perc" else 0)
    return seconds, words[:found.start()] + " " + words[found.end():]


def timer_requested(text):
    """Timer(seconds), seconds 0 when no time was said; None when it is about something else."""
    words = re.sub(r"\bstoppolj le\b", "merj", wish.short(humor.request_words(text)))
    if re.search(r"\bszeretne(?:k|nk)\b", words):  # "két perc szünetet szeretnék tartani", but "kell tartani" may tell of the school.
        words = re.sub(r"\btartani\b", "", words)
    if "?" in text and not re.search(r"\btud(?:sz|nal)\b", words) or re.search(r"\b(?:ne|nem|se|sem)\b", words):
        return None
    seconds, rest = duration(words)
    label = "szünet" if _BREAK.search(rest) else ""
    named = _TIMER.search(rest)
    if seconds and _TELL.search(rest) and re.search(r"\bmulva\b|\bha (?:letelt|lejart)\b", words):
        # "Szólj öt perc múlva, hogy vegyem ki a sütit!" We only tell the time, whatever it is for.
        return Timer(seconds, label)
    rest = _BREAK.sub(" ", _TIMER.sub(" ", rest)).split()
    if not set(rest) <= _TIMER_FILLERS:
        return None
    if named and (seconds or set(rest) & {"allits", "allitsd", "allitsunk", "indits", "inditsd", "inditsunk", "kerek", "kerem", "szeretnek", "be"}):
        return Timer(seconds or 0, label)
    if seconds and (label or set(rest) & {"merj", "merjel", "merd", "merjunk", "szamolj"}):
        return Timer(seconds, label)
    return None


def requested(text):
    """The kind of routine asked for: "mossunk fogat", "kezdjük a reggeli rutint"."""
    words = wish.short(humor.request_words(text))
    if "?" in text or re.search(r"\b(?:ne|nem|se|sem)\b", words):
        return None
    for kind, (name, verb) in _KINDS.items():
        for pattern, needs_request in ((verb, False), (name, True)):
            rest, count = pattern.subn(" ", words, count=1)
            rest = set(rest.split())
            if count and rest <= _FILLERS and (not needs_request or not rest or rest & _ASK):
                return kind
    return None


# --- What is said ------------------------------------------------------------------------------------------------------

def spell(seconds):
    if seconds < 60 or seconds % 60 not in (0, 30):
        minutes, rest = divmod(seconds, 60)
        return f"{_count(minutes)} perc {_count(rest)} másodperc" if minutes else f"{_count(rest)} másodperc"
    return _count(seconds // 60) + (" és fél" if seconds % 60 else "") + " perc"


def _count(n):
    return games.quiz._NUMBERS[n] if n <= 10 else str(n)


def _left(seconds):
    """A rough remaining time; nobody needs "két perc tizenhét másodperc"."""
    if seconds >= 90:
        return f"körülbelül {_count(round(seconds / 60))} perc"
    return "körülbelül egy perc" if seconds >= 45 else "kevesebb mint egy perc"


def _over(timer, late=False):
    said = spell(timer.seconds)
    # "az öt perc", but "a két perc"; numbers above ten are digits: 50-59 and 11 aside, none starts with a vowel.
    article = "az" if said[0] in "eéoóöő" or said[0] == "5" else "a"
    if timer.label:
        return "Közben véget ért a szünet." if late else "Vége a szünetnek!"
    return f"Közben letelt {article} {said}." if late else f"Letelt {article} {said}!"


# --- Changes -----------------------------------------------------------------------------------------------------------

def _go(conn, item, index, after=None):
    """Move to a step, or finish after the last one."""
    def apply():
        desk = _open(conn)
        desk.touched, desk.hold = now(), 0.0
        if index >= len(item["steps"]):
            desk.item, desk.after, desk.ends = None, None, 0.0
            return
        desk.item, desk.index, desk.after = item, index, after
        seconds = item["steps"][index].get("seconds")
        desk.ends = now() + seconds if seconds else 0.0
    return apply


def _drop(conn, *, timer=False):
    def apply():
        if desk := _desks.get(_key(conn)):
            if timer:
                desk.timer = None
            else:
                desk.item, desk.after, desk.ends = None, None, 0.0
    return apply


def _wind(conn, timer):
    def apply():
        desk = _open(conn)
        desk.timer, desk.hold = replace(timer, ends=now() + timer.seconds, told=now()), 0.0
    return apply


def set_timer(conn, timer):
    if not timer.seconds:
        return Step("Hány perces legyen? Mondd így: állíts be ötperces időzítőt!", note="timer_ask")
    if timer.seconds > LONGEST:
        return Step("Legfeljebb egy órát tudok mérni.", note="timer_no")
    if timer.seconds < 10:
        return Step("Ez nagyon kevés idő. Legalább tíz másodperc legyen!", note="timer_no")
    if timer.seconds > SHORT and not boards.connected(conn):
        from core.kids import board_offer  # It builds on this module.

        return board_offer.timer_needs(conn, timer)
    start = f"Rendben, {spell(timer.seconds)}{' szünet' if timer.label else ''}."
    said = f"{start} Szólok, ha letelt." if timer.seconds <= SHORT else \
        f"{start} A táblán látod, mennyi van hátra. Ha elalszom közben, a tábla jelez." if lines.of(conn).teach("timer.board", times=1) else start
    return Step(said, _wind(conn, timer), lambda: ops(_desks.get(_key(conn))), note="timer")


def runs(conn, seconds, text, *, plain=False):
    """Whether the sentence only talks about the timer that is running: "Hét perc, ugye? Szólj, ha letelt."
    plain: the server itself recognised a request. The model's call needs words that ask for a new one."""
    desk, words = desk_of(conn), fold(text)
    if not (desk and desk.timer and desk.timer.seconds == seconds and desk.timer.ends > now()):
        return False
    if now() - (desk.timer.ends - seconds) < JUST_SET or re.search(r"\bugye\b", words):
        return True
    return not _NEW_TIMER.search(words) and (not plain or bool(_MENTIONS.search(words)))


def time_left(conn):
    return _left(desk_of(conn).timer.ends - now())


def start(conn, kind, listener):
    """The routine for this age. Older children who ask get the one for 7-9."""
    own = [r for r in library.active("routine") if r["kind"] == kind]
    small = listener.band["id"] == "4-6"
    item = next((r for r in own if (r["band"] == "4-6") == small), None) or next(iter(own), None)
    if not item:
        return None
    desk = desk_of(conn)
    # "Mossunk fogat!" at the tooth step of the morning: go on with the morning afterwards.
    inside = desk and desk.item and desk.item["kind"] != kind and desk.item["steps"][desk.index]["short"] == item["name"]
    after = (desk.item, desk.index) if inside else None
    begin = _go(conn, item, 0, after)

    def apply():
        """Under the turn lock. The child has turned to something else: "kész" must not go to an open game or lesson."""
        from core.learning import lesson  # It builds on the children's modes.

        begin()
        conn.active_riddle = conn.last_humor = None
        lesson.leave(conn)
    hint = "" if item["steps"][0].get("seconds") else " Ha megvan, mondd: kész!"
    return Step(f"{item['start']} {item['steps'][0]['say']}{hint}", apply, _drawing(conn, item, 0), item["id"], "routine_start")


def _drawing(conn, item, index):
    return lambda: ops(_desks.get(_key(conn))) if index < len(item["steps"]) else _finished(item)


def route(conn, text, listener, *, busy=False):
    """A Step, or None when the sentence is about something else. busy: a game or lesson is open, so only plain requests count."""
    text = humor._transcript(text)
    if not getattr(conn, "device_id", None):
        return None
    if (timer := timer_requested(text)) and not runs(conn, timer.seconds, text, plain=True):
        return set_timer(conn, timer)
    if kind := requested(text):
        if step := start(conn, kind, listener()):
            return step
    words, desk = " ".join(humor.request_words(text).split()), desk_of(conn)
    if _CANCEL.fullmatch(words):
        if desk and desk.timer:
            return Step("Rendben, leállítottam az időzítőt.", _drop(conn, timer=True), lambda: _CLEARED, note="timer_stop")
        return Step("Most nem megy időzítő.", note="timer_stop")
    if not desk:
        return None
    if desk.timer and _LEFT.fullmatch(words):
        left = desk.timer.ends - now()
        return Step(f"Még {_left(left)} van hátra." if left > 0 else _over(desk.timer), note="timer")
    if busy or not desk.item:
        return None
    item, index = desk.item, desk.index
    note = dict(item=item["id"])
    if _QUIT.fullmatch(words) or humor._LEAVES.fullmatch(words):
        return Step("Rendben, itt abbahagyjuk.", _drop(conn), lambda: _CLEARED, note="routine_stop", **note)
    if _DONE.fullmatch(words) or _SKIP.fullmatch(words):
        return _next(conn, item, index, "Rendben." if _SKIP.fullmatch(words) else ("Szuper!", "Ügyes!", "Remek!")[index % 3])
    if _WHERE.fullmatch(words) or humor._REPEAT.fullmatch(words):
        return Step(f"Most ez jön: {item['steps'][index]['say']}", lambda: setattr(desk, "touched", now()), lambda: ops(desk), **note)
    if _NOT_YET.fullmatch(words) or humor._waits(words):
        return Step("Rendben, ráérünk. Szólj, ha kész!", **note)
    if _LEFT.fullmatch(words):
        left = len(item["steps"]) - index
        return Step(f"Ezzel együtt még {_count(left)} lépés van hátra." if left > 1 else "Ez az utolsó lépés.", **note)
    return None


def _next(conn, item, index, praise=""):
    last, after = index + 1 >= len(item["steps"]), _desks[_key(conn)].after
    if last and after:
        praise, (item, index), after = f"{praise} {item['end']}".strip(), after, None
        last = index + 1 >= len(item["steps"])
    said = item["end"] if last else item["steps"][index + 1]["say"]
    return Step(f"{praise} {said}".strip(), _go(conn, item, index + 1, after), _drawing(conn, item, index + 1), item["id"], "routine_done" if last else "routine")


# --- While time passes -------------------------------------------------------------------------------------------------

def _due(conn, desk):
    """The sentence whose time has come."""
    t, timer = now(), desk.timer
    if timer and t >= timer.ends:
        return Step(_over(timer, late=t - timer.ends > LATE), _drop(conn, timer=True), lambda: _ended(timer))
    if desk.item and desk.ends and t - desk.ends > KEEP_AWAKE / 1000:
        desk.ends = 0.0  # The robot was asleep. Wait at this step until the child says it is done.
    if desk.item and desk.ends and t >= desk.ends:
        return _next(conn, desk.item, desk.index)
    if timer and timer.seconds <= SHORT:
        left = timer.ends - t
        minute = round(left / 60)
        # Also keeps the robot from hanging up in the silence.
        if minute >= 1 and abs(left - minute * 60) < 2 and t - timer.told > 30:
            return Step(f"Még {_count(minute)} perc.", lambda: setattr(desk, "timer", replace(timer, told=now())))
    return None


async def check(conn, have_voice):
    """Called for every microphone frame, so the robot is awake and listening."""
    if not _desks:
        return
    try:
        await _check(conn, have_voice)
    except Exception as exc:  # A timer must never stop the hearing.
        library.log.warning("Timer check failed (%s)", type(exc).__name__)


def _give_up(desk):
    """Said, but cut off or never audible. Do not say it again and again."""
    t, desk.said, desk.tries = now(), None, 0
    if desk.timer and t >= desk.timer.ends:
        desk.timer = None
    elif desk.ends and t >= desk.ends:
        desk.ends = 0.0  # Wait at this step for the child's "kész".


def stay_awake(conn):
    """The robot must not hang up in the silence."""
    t = now() * 1000
    if t - (getattr(conn, "last_activity_time", 0) or 0) > KEEP_AWAKE and not getattr(conn, "close_after_chat", False):
        conn.last_activity_time = t


def busy(conn, have_voice):
    """Whether an unasked sentence would speak into something."""
    return bool(have_voice or getattr(conn, "client_have_voice", False) or getattr(conn, "client_is_speaking", False) or getattr(conn, "close_after_chat", False)
                or not getattr(conn, "tts", None) or getattr(conn, "_pending_riddle", None))


async def unasked(conn, text, heard, scene=None, begins=None):
    """Say it without a question of the child. heard() runs with the first sound, begins(sid) before it; both under the turn lock."""
    def prepare(sid):
        with conn._turn_lock:
            if conn.sentence_id != sid:
                return
            conn.foreign_speech, conn._playback_only_sid = None, sid
            conn._pending_riddle = heard
            if begins:
                begins(sid)
            if scene and boards.connected(conn):
                conn._pending_board = (sid, scene)
    await follow_up.speak(conn, text, prepare)


async def _check(conn, have_voice):
    if not (desk := desk_of(conn)):
        return
    _show(conn, desk)
    t = now()
    if desk.said and (conn.sentence_id != desk.said or conn.client_abort) or desk.tries >= 2 and t >= desk.hold:
        _give_up(desk)
    # Only while something is really running, so that a stuck announcement cannot keep the line open.
    ends = max(desk.ends, desk.timer.ends if desk.timer and desk.timer.seconds <= SHORT else 0.0)
    if t < ends + LATE:
        stay_awake(conn)
    if t < desk.hold or not (step := _due(conn, desk)):
        return
    waited = t - (desk.timer.ends if desk.timer and t >= desk.timer.ends else desk.ends or t)
    if busy(conn, have_voice) or getattr(conn, "_history_turn", None) and waited < TURN_LIMIT:
        return
    desk.hold, desk.tries = t + 10, desk.tries + 1

    def heard():
        desk.said, desk.tries = None, 0
        step.apply()

    await unasked(conn, step.text, heard, step.scene, lambda sid: setattr(desk, "said", sid))


# --- Board -------------------------------------------------------------------------------------------------------------

_CLEARED = [{"op": "clear"}]


def _clock(ends, seconds):
    return {"op": "countdown", "id": "clock", "ends": int(ends * 1000), "total": seconds}


def _ended(timer):
    return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Vége a szünetnek!" if timer.label else "Letelt az idő!"}, _clock(timer.ends, timer.seconds)]


def _finished(item):
    return [{"op": "clear"}, {"op": "text", "id": "title", "text": item["name"]}, {"op": "text", "id": "done", "text": "🎉 Kész!"}]


def ops(desk):
    """The routine with its ticked steps, otherwise the timer."""
    if desk and desk.item:
        steps = desk.item["steps"]
        lines = [f"✅ {s['short']}" if i < desk.index else f"**👉 {s['short']}**" if i == desk.index else f"▫️ {s['short']}" for i, s in enumerate(steps)]
        picture = [{"op": "clear"}, {"op": "text", "id": "title", "text": desk.item["name"]}, {"op": "markdown", "id": "steps", "text": "\n".join(lines)}]
        return picture + ([_clock(desk.ends, steps[desk.index]["seconds"])] if desk.ends else [])
    if desk and desk.timer:
        return [{"op": "clear"}, {"op": "text", "id": "title", "text": desk.timer.label.capitalize() or "Időzítő"}, _clock(desk.timer.ends, desk.timer.seconds)]
    return _CLEARED


def _show(conn, desk):
    """Waking the robot clears the board. Put our picture back once per conversation."""
    if desk.shown == conn.session_id:
        return
    if desk.shown is not None and boards.connected(conn):
        boards.publish(conn, ops(desk))
    desk.shown = conn.session_id


def leaving(conn):
    """The robot falls asleep: whatever is on the board, a running timer must be seen and heard there."""
    try:
        desk = desk_of(conn) if _desks else None
        if desk and desk.timer and desk.timer.ends > now() and boards.connected(conn):
            boards.publish(conn, ops(replace(desk, item=None)))
    except Exception as exc:
        library.log.warning("Timer not shown (%s)", type(exc).__name__)
