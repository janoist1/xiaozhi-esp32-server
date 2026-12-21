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
_JOKE = re.compile(r"\b(?:vicc(?:et|ek(?:et)?|elj|el|eset)?|nevettess|poent)\b")
_RIDDLE = re.compile(r"\b(?:talalos(?:t|kerdes\w*)?|rejtveny(?:t|eket)?|fejtoro(?:t|ket)?)\b")
_AGAIN = re.compile(r"(?:(?:kerlek|mondj|kerek|legyszi) )*(?:meg egyet|(?:egy )?masikat)"
                    r"(?: (?:kerlek|legyszi|kerek))?")


@dataclass(frozen=True)
class Riddle:
    item: dict = field(repr=False)
    started: float
    hints_given: int = 0
    wrong_after_hints: int = 0

    @property
    def expired(self):
        return time.monotonic() >= self.started + 15 * 60


def turn_tools(conn, text):
    """Resolve follow-ups before the next reply replaces the activity marker."""
    game = getattr(conn, "active_riddle", None)
    if game and game.expired:
        conn.active_riddle = game = None
    if isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            text = json.loads(text).get("content", "")
        except ValueError:
            pass
    words = fold(text) if isinstance(text, str) else ""
    return requested_tools(words, getattr(conn, "last_humor", None), game=game,
                           story_active=getattr(conn, "story_active", False))


def requested_tools(words, previous=None, *, game=False, story_active=False):
    """Match folded speech and immediate follow-ups without inspecting a connection."""
    names = set()
    if _JOKE.search(words):
        names.add("tell_joke")
    if _RIDDLE.search(words):
        names.add("get_riddle")
    again = _AGAIN.fullmatch(words)
    if story_active and (again or words == "folytasd"):
        return set()
    if previous and again:
        names.add(previous)
    if game:
        names.add("riddle_answer")
    return names


def filter_tools(functions, names):
    """Keep the registered schemas intact and mention only tools offered this turn."""
    visible = []
    offered = set()
    for schema in functions:
        name = schema.get("function", {}).get("name")
        if name in HUMOR_TOOLS:
            if name not in names:
                continue
            offered.add(name)
        visible.append(schema)
    if not offered:
        return visible, None
    rule = "Jokes/riddles: never invent them."
    starters = offered - {"riddle_answer"}
    if starters:
        rule += " Call " + " or ".join(sorted(starters)) + " immediately."
    if "riddle_answer" in offered:
        rule += " Call riddle_answer only for guesses, hint requests or giving up. Never solve it yourself."
    return visible, rule


def listener_age(conn, speaker):
    """Only a recognized speaker in this household can raise the household minimum."""
    from core import households, voiceid
    from plugins_func.functions import family_core

    config = getattr(conn, "common_config", None) or getattr(conn, "config", {})
    try:
        if hasattr(conn, "voice_household"):
            home = conn.voice_household
        elif getattr(conn, "scope", None):
            home = conn.scope.household
        elif households.enabled(config):
            info = households.device_info(config, conn.device_id)
            home = info[1] if info else None
        else:
            home = "default"
        if not home:
            return 4
        store = getattr(getattr(conn, "services", None), "family", None) or family_core.configured_store(config)
        ages = {family_core._key(member["name"]): age for member in store.members(home)
                if type(age := family_core.current_age(member)) is int and 0 <= age <= 120}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        log.warning("Cannot resolve listener age (%s)", type(exc).__name__)
        return 4
    youngest = min(ages.values(), default=4)
    if isinstance(speaker, voiceid.VoiceTurn):
        if speaker.row.get("household") != home:
            return youngest
        if speaker.decision.level == "sure":
            return ages.get(family_core._key(speaker.decision.name), youngest)
        speaker = speaker.upstream
    if getattr(speaker, "speaker_id", None):
        return ages.get(family_core._key(speaker.name), youngest)
    return youngest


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
    filler = {"a", "az", "egy", "szerintem", "talan", "biztos", "hat", "tippem", "valasz", "megfejtes"}
    return " ".join(word for word in fold(text).split() if word not in filler)


def _one_edit(a, b):
    # One insertion, deletion or substitution. Short words need an exact match.
    if len(b) < 4 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return a[i + 1:] == b[i + 1:] if len(a) == len(b) else a[i:] == b[i + 1:]
    return True


def correct_guess(item, guess):
    words = _guess_words(guess)
    for variant in (item["answer"], *item["accept"]):
        answer = _guess_words(variant)
        if answer and (f" {answer} " in f" {words} " or _one_edit(words, answer)):
            return True
    return False


def judge(game, action, guess, *, praise="Ügyes vagy!", encourage="Most nem találtad el. Segítsek?",
          reveal_prefix="A megfejtés:"):
    """Return only the authorized instruction, spoken fallback and next state."""
    item = game.item
    if action == "hint":
        if game.hints_given == len(item["hints"]):
            return ("No hints left. Offer giving up. Do not reveal.",
                    "Több segítségem nincs. Feladod?", game)
        hint = item["hints"][game.hints_given]
        return f"Give only this hint: {hint}", hint, replace(game, hints_given=game.hints_given + 1)
    if action == "guess" and isinstance(guess, str) and fold(guess):
        if correct_guess(item, guess):
            explanation = item["explanation"]
            return f"Correct. Praise briefly and say: {explanation}", f"{praise} {explanation}", None
        if game.hints_given < len(item["hints"]):
            return "Wrong. Encourage, offer a hint. Do not reveal.", encourage, game
        game = replace(game, wrong_after_hints=game.wrong_after_hints + 1)
    if action == "give_up" or game.wrong_after_hints:
        answer = item["answer"]
        end = "" if answer.endswith((".", "!", "?")) else "."
        reveal = f'{reveal_prefix} {answer}{end} {item["explanation"]}'
        return f"Reveal and explain: {reveal}", reveal, None
    return "Ask for a guess. Do not reveal.", "Mire gondolsz?", game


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
    """A session keeps its full oldest-first list, so no shared lap or reservation is needed."""
    pool, _ = _pool(_catalog(kind), None, age, None, None)
    pool = [item for item in pool if fits(item)]
    if not pool:
        return None
    item = _Round().draw(pool, recent, rng)
    key = item["id"]
    if key in recent:
        recent.remove(key)
    recent.append(key)
    return item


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
        if kind == "riddles":
            conn.active_riddle = Riddle(item, time.monotonic())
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
