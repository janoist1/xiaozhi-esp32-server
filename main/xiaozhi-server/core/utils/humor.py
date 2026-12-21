"""Curated Hungarian humor and bounded, device-local playback history."""

import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from weakref import WeakValueDictionary

from core.agent_policy import HUMOR_TOOLS
from core.utils.stop_phrases import fold

log = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parents[2] / "config/assets/humor"
CATEGORIES = {
    "jokes": ["animals", "school", "family", "wordplay", "food", "robot_tech", "everyday",
              "silly", "nature", "sports_music"],
    "riddles": ["animals", "nature", "household", "body", "food", "objects", "wordplay",
                "logic", "weather_seasons", "people_jobs"],
}
_SEARCH_FIELDS = {"jokes": ("setup", "punchline"), "riddles": ("question", "answer")}
_lock = threading.Lock()
_MAX_DEVICES = 128
_REQUEST = re.compile(
    r"(?:(?:mondj|meselj|kerek|szeretnek|adj fel|tegyel fel|jatsszunk|"
    r"(?:tudsz|tudnal)(?: mondani| meselni)?) )?"
    r"(?:meg )?(?:egy )?(?:(?:jo|rovid|konnyu|nehez|\w+os|\w+es) )?"
    r"(?:(?P<joke>viccet|vicceket|poent|valami vicceset)|talalost|talalos ?kerdest|rejtvenyt|fejtorot)"
    r"(?: kerek)?"
)
_POLITE = re.compile(r"\b(?:kerlek|legyszi|mikrobi|robi|nekem)\b")
_AGAIN = re.compile(r"(?:(?:mondj|kerek) )?(?:meg egyet|(?:egy )?masikat)(?: kerek)?")
_GIVE_UP = re.compile(
    r"feladom|nem tudom|mi a megfejtes|"
    r"(?:(?:feladom|nem tudom) )?(?:mondd meg|aruld el)(?: a (?:megfejtest|valaszt))?"
)
_HINT = re.compile(
    r"(?:sugj|segits)(?: egy kicsit)?|segitseg|(?:kerek|adj) (?:egy )?(?:kis )?(?:tippet|segitseget)"
)
_UNRELATED = re.compile(
    r"\b(?:mennyi|mennyibe|hany|mikor|hol|hova|honnan|miert|hogyan|milyen|melyik|mit|"
    r"mi (?:az?|van|lesz)|meselj|mondj|kapcsold|mutasd|jatssz le|indits|allits|folytasd|nem kerek)\b"
)
_GUESS_PREFIX = re.compile(r"^(?:(?:a|az|egy|ez|szerintem|talan|biztos|hat|tippem|valasz|megfejtes)(?: |$))+")


@dataclass(frozen=True)
class Riddle:
    item: dict = field(repr=False)
    started: float
    hints_given: int = 0
    misses: int = 0

    @property
    def expired(self):
        return time.monotonic() >= self.started + 15 * 60


def _transcript(text):
    if isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            text = json.loads(text).get("content", "")
        except (ValueError, RecursionError):
            return ""
    return text if isinstance(text, str) else ""


def _request_words(text):
    return " ".join(_POLITE.sub("", fold(text)).split())


def _requested_tool(words, previous=None):
    """Match requests, including short accusative requests, never a topic mention."""
    if re.search(r"\b(?:ne|nem|se|sem|soha)\b", words):
        return None
    if words in ("nevettess meg", "viccelj"):
        return "tell_joke"
    match = _REQUEST.fullmatch(words)
    if match:
        return "tell_joke" if match["joke"] else "get_riddle"
    if previous and _AGAIN.fullmatch(words):
        return previous
    return None


def requested_tool(text, previous=None):
    """Match plain speech, allowing a follow-up only to the previous humor turn."""
    return _requested_tool(_request_words(text), previous)


def turn_tools(conn, text):
    previous = getattr(conn, "last_humor", None)
    game = getattr(conn, "active_riddle", None)
    if previous and (getattr(conn, "story_active", False) or (game and game.expired)):
        previous = None
    request = requested_tool(_transcript(text), previous)
    return {request} if request else set()


def filter_tools(functions, names):
    """Keep the original order of all other schemas, including external tools."""
    visible, offered = [], []
    for schema in functions:
        name = schema.get("function", {}).get("name")
        if name not in HUMOR_TOOLS:
            visible.append(schema)
        elif name in names:
            offered.append(schema)
    if not offered:
        return visible, None
    starters = " or ".join(schema["function"]["name"] for schema in offered)
    return visible + offered, f"Jokes/riddles: never invent them. Call {starters} immediately."


def spoken_fallback(name, result):
    if name in HUMOR_TOOLS and getattr(result, "spoken_fallback", False) is True:
        return result.response
    return None


def listener_age(conn, speaker):
    """Only a sure local Voice ID match with an admin-set age can raise the cap."""
    from core import voiceid
    from plugins_func.functions import family_core

    if not isinstance(speaker, voiceid.VoiceTurn) or speaker.decision.level != "sure":
        return 4
    config = getattr(conn, "common_config", None) or getattr(conn, "config", {})
    try:
        scope = getattr(conn, "scope", None)
        home = scope.household if scope else voiceid.household(conn, config)
        if not home or speaker.row.get("household") != home or getattr(conn, "voice_household", home) != home:
            return 4
        store = getattr(getattr(conn, "services", None), "family", None) or family_core.configured_store(config)
        for member in store.members(home):
            if (member.get("age_verified") is True
                    and family_core._key(member["name"]) == family_core._key(speaker.decision.name)):
                age = family_core.current_age(member)
                if type(age) is int and 0 <= age <= 120:
                    return age
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        log.warning("Cannot resolve listener age (%s)", type(exc).__name__)
    return 4


def _text(value):
    return isinstance(value, str) and bool(value.strip().encode("utf-8"))


def validate(kind, data):
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1
            or not isinstance(data.get("items"), list) or not data["items"]):
        raise ValueError("Expected a nonempty version 1 catalog")
    arrays = ("topics", "accept", "hints") if kind == "riddles" else ("topics",)
    ids = set()
    for index, item in enumerate(data["items"]):
        if (not isinstance(item, dict)
                or not all(_text(item.get(k)) for k in ("id", *_SEARCH_FIELDS[kind]))
                or (kind == "riddles" and not _text(item.get("explanation")))
                or item["id"] in ids or item.get("category") not in CATEGORIES[kind]
                or type(item.get("min_age")) is not int or item["min_age"] not in (4, 7, 10, 14)
                or type(item.get("quality")) is not int or not 6 <= item["quality"] <= 10):
            raise ValueError(f"Invalid or duplicate item at index {index}")
        ids.add(item["id"])
        for key in arrays:
            if not isinstance(item.get(key), list) or not all(map(_text, item[key])):
                raise ValueError(f"Invalid {key} at index {index}")
        if kind == "riddles" and (len(item["hints"]) != 2 or type(item.get("difficulty")) is not int
                                  or item["difficulty"] not in (1, 2, 3)):
            raise ValueError(f"Invalid hints or difficulty at index {index}")
    return data["items"]


@lru_cache(maxsize=2)
def _catalog(kind):
    path = ASSETS / f"{kind}_hu.json"
    try:
        items = validate(kind, json.loads(path.read_text(encoding="utf-8")))
        for item in items:
            terms = [*item["topics"], *(item[k] for k in _SEARCH_FIELDS[kind])]
            item["_search"] = "\n".join(map(fold, terms))
        return items
    except (OSError, ValueError, RecursionError) as exc:
        log.error("Cannot load %s: %s", path.name, exc)
        return []


def _pool(items, category, age, topic, difficulty):
    age = 4 if age is None else age
    if type(age) is not int or (difficulty is not None and type(difficulty) is not int):
        return [], False
    eligible = [i for i in items if i["min_age"] <= age
                and (difficulty is None or i.get("difficulty") == difficulty)]
    matching = [i for i in eligible if category is None or i["category"] == category]
    term = fold(topic) if isinstance(topic, str) else ""
    if term:
        prefix = re.compile(r"\b" + re.escape(term))
        hits = [i for i in matching if prefix.search(i["_search"])]
        if hits:
            return hits, False
    if matching:
        return matching, bool(term)
    return eligible, True


def _guess_words(text):
    words = _GUESS_PREFIX.sub("", fold(text))
    return re.sub(r" (?:lehet|szerintem)$", "", words)


def _one_edit(a, b):
    # One insertion, deletion or substitution. Short words need an exact match.
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return a[i + 1:] == b[i + 1:] if len(a) == len(b) else a[i:] == b[i + 1:]
    return True


def correct_guess(item, guess):
    words = _guess_words(guess)
    if not words or ("," in guess and sum(bool(_guess_words(part)) for part in guess.split(",")) > 1):
        return False
    answers = [_guess_words(v) for v in (item["answer"], *item["accept"])]
    # Two curated solutions themselves contain "nem" or "és". Only accept those verbatim.
    if words in answers:
        return True
    if re.search(r"\b(?:nem|ne|sem|se|vagy|es)\b", words):
        return False
    return any(_one_edit(words, answer) for answer in answers)


@dataclass(frozen=True)
class RiddleMove:
    action: str
    text: str = ""
    game: Riddle | None = None


def riddle_reveal(item):
    answer = item["answer"]
    end = "" if answer.endswith((".", "!", "?")) else "."
    return f'A megfejtés: {answer}{end} {item["explanation"]}'


def route_riddle(game, transcript):
    """Decide one move from a live game and the listener's words. No I/O or state changes."""
    if game is None:
        return RiddleMove("ordinary")
    text = _transcript(transcript)
    words = _request_words(text)
    item = game.item
    hints = item["hints"]
    variant = game.misses + game.hints_given + len(item["answer"])
    if _HINT.fullmatch(words):
        if game.hints_given == len(hints):
            return RiddleMove("no_hints", "Több tippem nincs. Feladod?", game)
        return RiddleMove("hint", hints[game.hints_given], replace(game, hints_given=game.hints_given + 1))

    if not _GIVE_UP.fullmatch(words):
        request = _requested_tool(words, "get_riddle")
        if request:
            return RiddleMove(request)
        if correct_guess(item, text):
            praise = ("Eltaláltad!", "Ügyes vagy!", "Úgy van!")
            return RiddleMove("correct", f'{praise[variant % len(praise)]} {item["explanation"]}')
        # A long list of alternatives is still a missed guess.
        long_sentence = len(_guess_words(text).split()) > 5 and not (
            words.startswith("vagy ") or text.count(",") >= 2
        )
        if _UNRELATED.search(words) or long_sentence:
            return RiddleMove("ordinary")
        if not words:
            return RiddleMove("retry", "Mire gondolsz?", game)
        if game.hints_given < len(hints):
            retry = ("Jó próbálkozás! Segítsek?", "Próbáld újra! Kérsz egy tippet?", "Még nem az. Súgjak?")
            return RiddleMove("wrong", retry[variant % len(retry)], replace(game, misses=game.misses + 1))

    return RiddleMove("reveal", riddle_reveal(item))


def current_move(conn, text):
    game = getattr(conn, "active_riddle", None)
    return route_riddle(game if game and not game.expired else None, text)


def _identity(conn):
    from core import households

    scope = getattr(conn, "scope", None)
    device = (getattr(scope, "device_id", None) or getattr(conn, "device_id", None)
              or getattr(getattr(conn, "lease", None), "device", None))
    device = households.normalize(device)
    if not device or device.startswith("demo:") or (scope and scope.policy.demo):
        return device, None
    path = scope.path("humor.json") if scope else Path("data/humor.json").absolute()
    return device, path


@lru_cache(maxsize=64)
def _history(path):
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or len(data) > _MAX_DEVICES:
            raise ValueError("Invalid history")
        for lists in data.values():
            if not isinstance(lists, dict) or not lists.keys() <= CATEGORIES.keys():
                raise ValueError("Invalid history keys")
            for ids in lists.values():
                if not isinstance(ids, list) or len(ids) > 150 or not all(map(_text, ids)):
                    raise ValueError("Invalid history IDs")
        return data
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError, OSError) as exc:
        log.error("Cannot load humor history: %s", exc)
        return {}


def _weighted(items, rng):
    return rng.choices(items, weights=[i["quality"] for i in items])[0]


class _Round:
    """Finish a pool larger than the persisted window before starting over."""

    def __init__(self):
        self.pool = set()
        self.remaining = set()
        self.first = None
        # Concurrent draws avoid each other. Dropping an uncommitted response releases its reservation.
        self.pending = WeakValueDictionary()

    def draw(self, pool, recent, rng):
        reserved = list(self.pending)
        seen = set(recent) | set(reserved)
        fresh = [i for i in pool if i["id"] not in seen]
        if not fresh:
            by_id = {i["id"]: i for i in pool}
            return next(by_id[key] for key in [*recent, *reserved] if key in by_id)

        ids = {i["id"] for i in pool}
        if ids == self.pool:
            remaining = [i for i in fresh if i["id"] in self.remaining]
            if remaining:
                return _weighted(remaining, rng)
            # At a full lap the oldest choice has already fallen out of recent.
            oldest = next((i for i in fresh if i["id"] == self.first), None)
            if oldest:
                return oldest
        return _weighted(fresh, rng)

    def record(self, pool, key):
        self.pending.pop(key, None)
        ids = {i["id"] for i in pool}
        if ids != self.pool or key not in self.remaining:
            self.pool = ids
            self.first = key
            self.remaining = ids.copy()
        self.remaining.remove(key)


@lru_cache(maxsize=2 * _MAX_DEVICES)
def _round(path, device, kind):
    return _Round()


def pick_recent(kind, age, recent, fits, *, rng=random):
    """Draw against a session's full oldest-first list without touching robot history."""
    pool, _ = _pool(_catalog(kind), None, age, None, None)
    pool = [item for item in pool if fits(item)]
    return _Round().draw(pool, recent, rng) if pool else None


def pick(conn, kind, category=None, age=None, topic=None, difficulty=None, *, speaker=None, rng=random):
    trusted = listener_age(conn, speaker)
    if age is None or (type(age) is int and age > trusted):
        age = trusted
    items = _catalog(kind)
    pool, relaxed = _pool(items, category, age, topic, difficulty)
    if not pool:
        return None, False, None
    try:
        device, path = _identity(conn)
    except (OSError, ValueError, RuntimeError) as exc:
        log.error("Cannot resolve humor history: %s", exc)
        device, path = "", None

    def commit():
        conn.last_humor = "tell_joke" if kind == "jokes" else "get_riddle"
        conn.story_active = False
        conn.active_riddle = Riddle(item, time.monotonic()) if kind == "riddles" else None
        with _lock:
            lap.record(pool, item["id"])
            _remember(path, device, kind, item["id"], min(150, len(items) * 3 // 5))

    with _lock:
        recent = _history(path).get(device, {}).get(kind, [])
        lap = _round(path, device, kind)
        item = lap.draw(pool, recent, rng)
        lap.pending[item["id"]] = commit
    return item, relaxed, commit


def atomic_json(path, data):
    # Keep robot storage off the public catalog import path.
    from core.utils import history_store

    history_store.atomic_json(path, data)


def _remember(path, device, kind, item_id, limit):
    # Keep both the devices and their distinct item IDs in oldest-first order.
    history = _history(path)
    lists = history.pop(device, {})
    recent = [key for key in lists.get(kind, []) if key != item_id] + [item_id]
    lists[kind] = recent[-limit:] if limit else []
    history[device] = lists
    if len(history) > _MAX_DEVICES:
        del history[next(iter(history))]
    if path is not None:
        try:
            atomic_json(path, history)
        except (OSError, ValueError) as exc:
            log.error("Cannot save humor history: %s", exc)
