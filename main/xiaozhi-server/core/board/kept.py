"""Drawings a household asked to keep: one JSON file each in data/drawings, below the scope root of an isolated robot.

{"household": "home", "drawings": [{"id": "3f2a9c1e", "title": "Cica a kertben", "date": "2026-12-23", "child": "Zsófi",
                                    "op": {"op": "draw", "id": "pic", "back": "meadow", "parts": ["🐱 50 70 50"], "alt": "Cica a kertben"}}]}

Oldest first. The operation is the validated one from the board, never a picture. It passes the validation again whenever it is read.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
import unicodedata
import uuid
from datetime import date, timedelta
from pathlib import Path

from core.device_scope import store_path
from core.utils.history_store import atomic_json
from core.utils.stop_phrases import fold

from .validation import Invalid, Scene

log = logging.getLogger(__name__)
LIMIT = 50  # drawings per household

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(path):
    # The admin panel and every connection hold stores of their own for the same file.
    with _locks_guard:
        return _locks.setdefault(str(path.absolute()), threading.RLock())


def _valid(row):
    if (not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("id", "title", "date", "child"))
            or not isinstance(row.get("op"), dict) or row["op"].get("op") != "draw"):
        return False
    try:
        date.fromisoformat(row["date"])
        Scene().apply([row["op"]])
        return True
    except (Invalid, ValueError):
        return False


class DrawingStore:
    def __init__(self, config):
        self.config = config

    def _path(self, household):
        # A household name is free text, so it is no file name.
        name = hashlib.sha256(household.encode()).hexdigest()[:32]
        return store_path(self.config, Path("drawings") / f"{name}.json")

    def _rows(self, path):
        """Everything in the file. One that cannot be read is set aside, so that the next drawing does not overwrite it."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("drawings"), list):
            return data["drawings"]
        os.replace(path, path.with_name(f"{path.name}.damaged-{time.time_ns()}"))
        log.warning("Damaged file of kept drawings set aside")
        return []

    def _usable(self, rows):
        usable = [row for row in rows if _valid(row)]
        if len(usable) < len(rows):
            log.warning("Kept drawings skipped, not valid any more: %d", len(rows) - len(usable))
        return usable

    def list(self, household):
        path = self._path(household)
        with _lock_for(path):
            return self._usable(self._rows(path))

    def keep(self, household, op, child="", today=None):
        """("kept", the entry), ("already", the entry) or ("full", all entries)."""
        path = self._path(household)
        with _lock_for(path):
            rows = self._rows(path)
            usable = self._usable(rows)
            same = next((row for row in usable if all(row["op"][key] == op[key] for key in ("back", "parts"))), None)
            if same:
                return "already", same
            if len(usable) >= LIMIT:
                return "full", usable
            row = dict(id=uuid.uuid4().hex[:8], title=op["alt"], date=(today or date.today()).isoformat(), child=child, op=op)
            atomic_json(path, dict(household=household, drawings=[*rows, row]))
            return "kept", row

    def delete(self, household, key):
        """Whether the drawing was there."""
        path = self._path(household)
        with _lock_for(path):
            rows = self._rows(path)
            rest = [row for row in rows if not isinstance(row, dict) or row.get("id") != key]
            if len(rest) < len(rows):
                atomic_json(path, dict(household=household, drawings=rest))
            return len(rest) < len(rows)

    def delete_household(self, household):
        """All drawings of a household, with what was set aside."""
        path = self._path(household)
        with _lock_for(path):
            for file in path.parent.glob(path.name + "*"):
                file.unlink()

    def households(self):
        """Household -> its drawings, for the owner. A household that is no longer configured is still in here."""
        found = {}
        for path in sorted(store_path(self.config, "drawings").glob("*.json")):
            try:
                household = json.loads(path.read_text(encoding="utf-8"))["household"]
                if self._path(household) == path:
                    found[household] = self.list(household)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                log.warning("Unreadable file of kept drawings")
        return found


_SHORT = str.maketrans("áéíóőúű", "aeioöuü")  # "madár", "madarat": only the length of a vowel changes with an ending.
_STEMS = {"lo": "lov", "ko": "kov", "kö": "köv", "fü": "füv", "to": "tav", "ho": "hav"}
_CASE = "[aeoö]?[tn]|b[ae]n?|b[oö]l|r[ae]|r[oö]l|n[ae]l|h[oeö]z|t[oö]l|n[ae]k|v[ae]l|ig|ert|kent"
_PLAIN_ENDING = re.compile(f"(?:[aeoö]?k)?(?:{_CASE})?")
_ENDING = re.compile(f"(?:[aeoö]?s|i|[aeoö]?csk[ae])?(?:[aeoö]?k|j?[ae]i?|[aeoöu]?[md]|[uü]?nk)?(?:{_CASE})?")


def _ends(stem, word, strict):
    """Whether word is stem with a Hungarian ending: "lovagosat" is a "lovag", "farkas" is no "fa"."""
    if not word.startswith(stem):
        return False
    rest = word[len(stem):]
    if not rest:
        return True
    if stem[-1] not in "aeioöuü" and rest[0] in "skmdn" and not re.match("n[ae][kl]|kent", rest):
        return False  # These need a vowel before them: "labdát" is no "láb".
    # "kerttel" and "cicákkal" have the ending -val, -vel too.
    rest = re.sub(r"([^aeioöuü])\1([ae]l)$", r"\1v\2", stem[-1] + rest)[1:]
    return bool((_PLAIN_ENDING if len(stem) < 3 + strict else _ENDING).fullmatch(rest)
                or len(stem) == 2 and not strict and _PLAIN_ENDING.fullmatch(rest.removeprefix("s")))


def _same_word(one, other, strict):
    for stem, word in ((one, other), (other, one)):
        if _ends(stem, word, strict) or stem in _STEMS and _ends(_STEMS[stem], word, strict):
            return True
        if not strict and len(stem) >= 5 and word.startswith(stem):  # "tűzoltó" is in "tűzoltóautó"
            return True
    return any(_ends(one[:length], one, strict) and _ends(one[:length], other, strict)
               for length in range(3 + strict, min(len(one), len(other))))


_SMALL = frozenset("a az egy es meg is rajz rajzot rajzom rajzomat rajza rajzat kep kepet".split())


def words(text):
    return [word for word in re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).lower().translate(_SHORT)) if word not in _SMALL]


def matches(text, title, *, strict=False):
    """Whether every word that counts in text is in the title, in any form. strict: no guess, for a word that decides about a deletion.
    "Város" could be a "vár" with an ending, so a short word gets only the plainest ones there."""
    return all(any(_same_word(word, other, strict) for other in words(title)) for word in words(text))


def day_of(text, today=None):
    """"today", "yesterday" or an ISO date as a date. ValueError for anything else."""
    today = today or date.today()
    known = {"today": today, "yesterday": today - timedelta(days=1)}
    return known.get(text.strip().lower()) or date.fromisoformat(text.strip())


def find(rows, *, key="", title="", child="", day=None):
    """The drawings that fit, newest first."""
    if key and (hits := [row for row in rows if row["id"] == key]):
        return hits
    hits = [row for row in reversed(rows) if matches(title, row["title"]) and (day is None or row["date"] == day.isoformat())]
    if child:  # Who drew it is often not known, and then not stored.
        hits = [row for row in hits if row["child"] and matches(child, row["child"])] or [row for row in hits if not row["child"]]
    exact = [row for row in hits if title and fold(row["title"]) == fold(title)]
    return exact or hits  # Otherwise "Cica" could never be told from "Cica a kertben".
