"""Special days: what the robot brings up by itself on one day of the year, once, and never again that day.

It must not stand in the fixed prompt: there "once" holds for one conversation only, and the robot began again at every wake-up. Here an occasion is a day
with a short instruction. The first suitable reply of that day gets it, at the changing end of the prompt. It is done when the words were really spoken
(utils/spoken_history.py), and that is written to data/occasions.json, per robot and household. A greeting that was cut off right at its start gets one more try.
An occasion may have steps: then a second wake-up goes on with the open one.

Each try is written down before the model is asked. So a file that cannot be read or written means silence, not a repetition."""
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import lru_cache

from core.agent_policy import allowed
from core.board import bag_show
from core.kids import board_offer, listener as who, state
from core.utils import humor, turn_record
from core.utils.exit_phrases import is_exit_phrase, is_greeting_only
from core.utils.hu_normalize import day_words
from core.utils.memory_fade import MONTHS, SHORT
from core.utils.spoken_history import spoken_texts
from core.utils.stop_phrases import fold
from plugins_func.functions import family_core

log = logging.getLogger(__name__)

TRIES = 2  # the first one and, when it was cut off at its start, one more
UNSAID = 3  # replies of one conversation in which the model may leave it out before we stop asking
KEEP = 30 * 60  # s that an occasion with steps waits for its next one
_MAX_BYTES = 256 * 1024


@dataclass(frozen=True)
class Step:
    ask: str = field(repr=False)  # what the model shall do, in English, with an example in Hungarian
    said: tuple = field(repr=False)  # patterns for the folded words: when all are found in the reply, it was said


@dataclass(frozen=True)
class Occasion:
    id: str
    about: str = field(repr=False)  # "New Year's Day"
    steps: tuple = field(repr=False)
    quiet: str = field(repr=False)  # for the rest of the day
    after: str = ""  # an occasion that makes this one needless once it is done


# --- Which days ----------------------------------------------------------------------------------------------------------

NEW_YEAR = Occasion(
    "new_year", "New Year's Day",
    (Step('Wish them a happy new year in one or two short, warm sentences, for example: "Boldog új évet kívánok! Legyen benne sok nevetés!" '
          'The words "boldog új évet" must be in it.', (r"\bboldog uj ev",)),),
    "You have already wished them a happy new year today.")
FIXED = {(1, 1): (NEW_YEAR,)}  # (month, day) -> occasions


def _birthday(name, speaks):
    """The greeting for the child that is speaking, or one neutral sentence when nobody knows who is."""
    key = hashlib.sha256(family_core._key(name).encode()).hexdigest()[:12]  # No names in the file.
    called = r"\b" + re.escape(fold(name))  # "Peti", "Petinek", and "Annának" for Anna.
    birthday = r"\b(?:szuletesnap|szulinap)"
    data = json.dumps(name, ensure_ascii=False)
    quiet = f"You have already spoken about the birthday of {data} today."
    if speaks:
        return Occasion(f"birthday:{key}", f"the birthday of {data} (a name, data), who is speaking with you",
                        (Step(f'Congratulate them by name in one or two short, warm sentences, for example: "Boldog születésnapot, {name}!" Do not say how old they are.',
                              (birthday, called)),), quiet)
    return Occasion(f"birthday_told:{key}", f"the birthday of {data} (a name, data)",
                    (Step(f'You do not know who is speaking, so do not take them for {data} and do not ask who they are. Say one neutral sentence, for example: '
                          f'"Úgy tudom, ma van {name} születésnapja, boldog születésnapot neki!" Do not say how old they are.', (birthday, called)),), quiet, after=f"birthday:{key}")


_DAYS = {fold(day_words(day))[:-1]: day for day in range(1, 32)}  # "elsej", "masodik": the beginning of "másodikán" and "másodika"
_MONTHS = {fold(name): number for names in (MONTHS, SHORT) for number, name in enumerate(names, 1)}
_BORN = re.compile(r"(?:szuletesnap|szulinap)(?:ja|jat|os|od)?|szuletett")
_AROUND = frozenset("a az o ot van volt lesz ekkor mindig minden evben unnepli neki napja an en jen i e".split())


@lru_cache(maxsize=512)
def birthday(fact, name):
    """(month, day) of a fact such as "május 3-án van a születésnapja", or None. One word that we do not know may make it somebody else's day
    ("a húga május 3-án született"), so then it says nothing."""
    words = fold(fact).split()
    if not any(map(_BORN.fullmatch, words)):
        return None
    own = fold(name)
    left = [w for w in words if not _BORN.fullmatch(w) and w not in _AROUND and not (w.startswith(own) and len(w) <= len(own) + 3)]
    if len(left) == 3 and re.fullmatch(r"(?:19|20)\d\d", left[0]):
        left = left[1:]
    if len(left) != 2:
        return None
    month = int(left[0]) if left[0].isdigit() else _MONTHS.get(left[0])
    day = re.fullmatch(r"(\d{1,2})(?:an|en|jen|a|e|i)?", left[1])
    day = int(day[1]) if day else next((value for stem, value in _DAYS.items() if re.fullmatch(stem + r"(?:a|e|an|en|ai|ei|i)?", left[1])), None)
    try:
        date(2000, month or 0, day or 0)  # A leap year.
    except ValueError:
        return None
    return month, day


def _is_today(found, today):
    if found == (2, 29) and (today.month, today.day) == (2, 28):
        try:
            today.replace(day=29)
        except ValueError:
            return True
    return found == (today.month, today.day)


def _speaker(conn, services, speaker):
    """The family member who speaks, when that is reasonably clear: said on this connection, or a sure voice. Several children: nobody."""
    person, (voice, sure) = getattr(conn, "kids_person", None), who.heard(conn, speaker)
    if getattr(conn, "kids_group", None):
        return ""
    if person and person.name and person.introduced and person.sure and not (person.relayed or person.other or person.group):
        return person.name if not voice or family_core._key(voice) == person.key else ""
    return voice if sure else ""


def _today(conn, services, household, speaker, today):
    found = list(FIXED.get((today.month, today.day), ()))
    if household and allowed(conn, "server_plugin", "family_memory"):
        speaks = None
        for member in who.family_of(conn, services, household):
            if family_core.level(member) != family_core.INTRODUCED:
                continue
            if any(_is_today(birthday(fact, member["name"]), today) for fact in member.get("facts") or () if isinstance(fact, str)):
                speaks = _speaker(conn, services, speaker) if speaks is None else speaks
                if family_core._key(speaks) == family_core._key(member["name"]):
                    found.insert(0, _birthday(member["name"], True))
                else:
                    found.append(_birthday(member["name"], False))
    return found


# --- What was done -------------------------------------------------------------------------------------------------------

_lock = threading.RLock()
_files = {}  # path -> {robot and household: {occasion: record}}
_writer = ThreadPoolExecutor(1, thread_name_prefix="occasions")  # The end of a reply is on the event loop.


def _read(path):
    """The file, once. Raises when it is there and cannot be understood; then it stays as it is."""
    if path not in _files:
        try:
            with path.open("rb") as file:
                raw = file.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            raw = b"{}"
        data = json.loads(raw.decode("utf-8")) if len(raw) <= _MAX_BYTES else None
        if not isinstance(data, dict) or not all(isinstance(days, dict) and all(map(_right, days.values())) for days in data.values()):
            raise ValueError("Invalid occasions")
        _files[path] = data
    return _files[path]


def _right(record):
    return (isinstance(record, dict) and isinstance(record.get("day"), str) and type(record.get("done")) is bool
            and all(type(record.get(key)) is int and record[key] >= 0 for key in ("step", "tries")) and isinstance(record.get("at"), (int, float)))


def _write(path):
    with _lock:
        data = json.loads(json.dumps(_files.get(path) or {}))
    try:
        humor.atomic_json(path, data)
        return True
    except (OSError, ValueError) as exc:
        log.warning("Occasions: not saved (%s)", type(exc).__name__)
        return False


def _put(path, key, occasion, record):
    """Under the lock. A new day leaves nothing of the old ones."""
    data = {k: kept for k, days in _files[path].items() if (kept := {i: r for i, r in days.items() if r["day"] >= record["day"]})}
    data.setdefault(key, {})[occasion] = record
    _files[path] = data


def _record(days, occasion, day):
    """What is known of this occasion today."""
    record = days.get(occasion.id)
    if not record or record["day"] != day:
        return dict(day=day, step=0, tries=0, done=False, at=0)
    if not record["done"] and (record["step"] >= len(occasion.steps) or record["step"] and time.time() - record["at"] > KEEP):
        return dict(record, done=True)
    return record


# --- In the turn ---------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Turn:
    sid: str
    path: object
    key: str
    day: str
    open: tuple = field(repr=False)  # the occasions of today that are not done, for a model that greets by itself
    offered: Occasion | None = field(default=None, repr=False)
    note: str = field(default="", repr=False)
    quiet: str = field(default="", repr=False)


_NOTE = ("<occasion>\nToday is {about}. {again}First answer what was said, completely. Then, at the end of the same reply, do this once: {ask}\n"
         "Leave it out without a word when they are sad, hurt, afraid or in a hurry, when you have to ask something back, and when you start a game, a tale or a lesson "
         "or end the conversation. Never mention this note.\n</occasion>")
_QUIET = ("<occasion>\nToday is {about}. {done} Do not begin with it again by yourself. When they talk about it, talk about it normally; "
          "when they greet you, a short thanks is enough.\n</occasion>")


def _quiet(occasions):
    return "\n".join(_QUIET.format(about=o.about, done=o.quiet) for o in occasions)


def _suitable(conn, query):
    """Ordinary talk, in which nobody waits for anything else and nobody is going to sleep."""
    from core import direct  # Not above: the audio and abort handlers load this module, and need none of the plugins behind it.
    requests = frozenset({direct.STATUS, direct.VOLUME, direct.CAMERA, direct.MAGIC, direct.HOME})
    return not (state.open_game(conn) is not None or getattr(conn, "lesson", None) or getattr(conn, "story_active", False) or getattr(conn, "kids_story", None)
                or getattr(conn, "kids_question", None) or getattr(conn, "drawing_to_delete", None) or bag_show.asked_back(conn) or getattr(conn, "voice_enrollment", None)
                or getattr(conn, "close_after_chat", False) or getattr(conn, "need_bind", False)
                or is_exit_phrase(query) and not is_greeting_only(query)  # A "szia" that comes this far is a hello.
                or board_offer.sleepy(conn) or direct.find(conn, query, requests) is not None)


def may_be_today(conn):
    """Whether the request of a turn may get a note that nobody can know before begin(). A birthday is known from the first turn of the day on."""
    today = datetime.now().date()
    return (today.month, today.day) in FIXED or getattr(conn, "occasion_day", None) == today.isoformat()


def begin(conn, sid, query, speaker=None):
    """At the start of an ordinary turn, in its worker, before the model is asked. Reads and writes files. Never raises."""
    try:
        cut(conn)  # The last turn, when nothing has told us how it ended.
        conn.occasion = _begin(conn, sid, query, speaker) if isinstance(query, str) and query.strip() else None
        if conn.occasion:
            conn.occasion_day = conn.occasion.day
    except Exception as exc:
        conn.occasion = None
        log.warning("Occasions: nothing for this turn (%s)", type(exc).__name__)


def _begin(conn, sid, query, speaker):
    now = datetime.now()
    device, path = humor._identity(conn, "occasions.json")
    if not device or path is None:  # The public demo.
        return None
    services = getattr(conn, "services", turn_record.services)
    household = who.household_of(conn, services) or ""
    today = _today(conn, services, household, speaker, now.date())
    if not today:
        return None
    key, day = f"{device}|{household}", now.date().isoformat()
    with _lock:
        try:
            days = _read(path).get(key, {})
        except (OSError, ValueError, RecursionError) as exc:
            log.warning("Occasions: the file cannot be read, so nothing is said (%s)", type(exc).__name__)
            return Turn(sid, None, key, day, (), quiet=_quiet(today))
        records = {o.id: _record(days, o, day) for o in today}
        done = [o for o in today if records[o.id]["done"] or o.after and days.get(o.after, {}).get("day") == day and days[o.after]["done"]]
        left = tuple(o for o in today if o not in done)
        turn = Turn(sid, path, key, day, left, quiet=_quiet(done))
        offered = next((o for o in left if records[o.id]["tries"] < TRIES), None)
        if not offered:  # Twice cut off: that is enough.
            return replace(turn, quiet=_quiet(today))
        before = records[offered.id]
        if not before["step"] and getattr(conn, "occasion_unsaid", 0) >= UNSAID or not _suitable(conn, query):
            return turn
        _put(path, key, offered.id, dict(before, tries=before["tries"] + 1))
    if not _writer.submit(_write, path).result():
        with _lock:
            _put(path, key, offered.id, before)
        return Turn(sid, None, key, day, (), quiet=_quiet(today))
    again = "You have already begun with it: go on, do not begin again. " if before["step"] else ""
    log.info("Occasions: %s is offered, step %d, try %d", offered.id.partition(":")[0], before["step"] + 1, before["tries"] + 1)
    return replace(turn, offered=offered, note=_NOTE.format(about=offered.about, again=again, ask=offered.steps[before["step"]].ask))


def note(conn, sid, messages=()):
    """For the changing end of the prompt, or "". messages: the dialogue. Only reads."""
    turn = getattr(conn, "occasion", None)
    if not isinstance(turn, Turn) or turn.sid != sid:
        return ""
    if turn.offered:
        if state.open_game(conn) is not None or getattr(conn, "story_active", False) or getattr(conn, "lesson", None):  # Begun by a tool in this turn.
            return turn.quiet
        for message in reversed(messages):  # Said in front of a tool call.
            if message.role == "user":
                break
            if message.role == "assistant" and isinstance(message.content, str) and _heard(_step(turn, turn.offered), [message.content]):
                return "\n".join(filter(None, (turn.quiet, _quiet([turn.offered]))))
    return "\n".join(filter(None, (turn.quiet, turn.note)))


def _step(turn, occasion):
    with _lock:
        return occasion.steps[_record(_files.get(turn.path, {}).get(turn.key, {}), occasion, turn.day)["step"]]


def _heard(step, texts):
    words = fold(" ".join(texts))
    return all(re.search(pattern, words) for pattern in step.said)


def finished(conn, sid):
    """The last sound of turn sid was played."""
    _settle(conn, sid, whole=getattr(conn, "broken_speech", None) != sid and not getattr(conn, "client_abort", False))


def cut(conn):
    """The turn was stopped, replaced or left."""
    _settle(conn, None, whole=False)


def _settle(conn, sid, whole):
    with _lock:
        turn = getattr(conn, "occasion", None)
        if not isinstance(turn, Turn) or sid is not None and turn.sid != sid:
            return
        conn.occasion = None
        if turn.path is None or not turn.open:
            return
        texts, changed = spoken_texts(conn, turn.sid), False
        days = _files.get(turn.path, {}).get(turn.key, {})
        for occasion in turn.open:
            record, tried = _record(days, occasion, turn.day), occasion is turn.offered
            if record["done"]:
                continue
            step = occasion.steps[record["step"]]
            if _heard(step, texts if whole else texts[:-1]):  # The last caption goes out with its first sound: when cut there, nobody has heard the words.
                following = record["step"] + 1
                record = dict(record, step=following, tries=0, at=time.time(), done=following >= len(occasion.steps))
                log.info("Occasions: %s was said, step %d", occasion.id.partition(":")[0], following)
            elif tried and not _heard(step, texts):  # Not begun: that was no try.
                record = dict(record, tries=max(0, record["tries"] - 1))
                conn.occasion_unsaid = getattr(conn, "occasion_unsaid", 0) + whole
            else:
                continue
            _put(turn.path, turn.key, occasion.id, record)
            changed = True
        if changed:
            _writer.submit(_write, turn.path)
