"""Curated Hungarian humor and bounded, device-local playback history."""

import json
import logging
import random
import re
import threading
import time
from functools import lru_cache
from pathlib import Path

from core.households import normalize
from core.utils.history_store import atomic_json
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
    age = 10 if age is None else age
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


def start_riddle(conn, item):
    # Keep the solution out of tool history, which legacy intent can discard.
    conn.active_riddle = (getattr(conn, "sentence_id", None), time.monotonic() + 15 * 60, item)


def riddle_context(conn, sentence_id):
    active = getattr(conn, "active_riddle", None)
    if not active:
        return None
    asked_on, expires, item = active
    if time.monotonic() >= expires:
        conn.active_riddle = None
        return None
    if sentence_id == asked_on:
        return None
    return (
        "SECRET for follow-ups to the last riddle only. Accept synonyms and speech recognition errors.\n"
        "Correct guess: praise and explain.\n"
        "Wrong guess with hints left: encourage and offer the next hint. Give requested hints in order.\n"
        "Giving up (feladom, mondd meg, nem tudom) or a miss after both hints: reveal the answer and explain.\n"
        f"Answer: {item['answer']}\nAccept: {', '.join(item['accept'])}\n"
        f"Hints: 1. {item['hints'][0]} 2. {item['hints'][1]}\nExplanation: {item['explanation']}"
    )


def _identity(conn):
    scope = getattr(conn, "scope", None)
    device = (getattr(scope, "device_id", None) or getattr(conn, "device_id", None)
              or getattr(getattr(conn, "lease", None), "device", None))
    device = normalize(device)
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

    def draw(self, pool, recent, rng):
        seen = set(recent)
        fresh = [i for i in pool if i["id"] not in seen]
        if not fresh:
            by_id = {i["id"]: i for i in pool}
            return next(by_id[key] for key in recent if key in by_id)

        ids = {i["id"] for i in pool}
        if ids != self.pool:
            self.pool = ids
            self.first = None
            self.remaining.clear()
        pending = [i for i in fresh if i["id"] in self.remaining]
        if pending:
            item = _weighted(pending, rng)
        else:
            # At a full lap the oldest choice has already fallen out of recent.
            oldest = next((i for i in fresh if i["id"] == self.first), None)
            item = oldest or _weighted(fresh, rng)
            self.first = item["id"]
            self.remaining = ids.copy()
        self.remaining.remove(item["id"])
        return item


@lru_cache(maxsize=2 * _MAX_DEVICES)
def _round(path, device, kind):
    return _Round()


def pick(conn, kind, category=None, age=None, topic=None, difficulty=None, *, rng=random):
    # Synchronous plugins run on worker threads. Keep selection and update indivisible.
    with _lock:
        items = _catalog(kind)
        pool, relaxed = _pool(items, category, age, topic, difficulty)
        if not pool:
            return None, False
        try:
            device, path = _identity(conn)
        except (OSError, ValueError, RuntimeError) as exc:
            log.error("Cannot resolve humor history: %s", exc)
            return _weighted(pool, rng), relaxed

        # Keep both the devices and their distinct item IDs in oldest-first order.
        history = _history(path)
        lists = history.pop(device, {})
        recent = lists.get(kind, [])
        limit = min(150, len(items) * 3 // 5)
        item = _round(path, device, kind).draw(pool, recent, rng)
        recent = [key for key in recent if key != item["id"]] + [item["id"]]
        lists[kind] = recent[-limit:] if limit else []
        history[device] = lists
        if len(history) > _MAX_DEVICES:
            del history[next(iter(history))]
        if path is not None:
            try:
                atomic_json(path, history)
            except (OSError, ValueError) as exc:
                log.error("Cannot save humor history: %s", exc)
        return item, relaxed
