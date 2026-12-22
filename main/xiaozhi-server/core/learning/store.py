"""Child profiles and practice notes, one JSON file per robot scope (default data/learning.json).

{"households": {"home": {
   "children": [{"name": "Bence", "grade": 3, "subjects": ["matematika"], "enabled": true,
                 "homework": "explain", "updated": "2026-12-21"}],
   "progress": [{"id": "…", "child": "Bence", "subject": "matematika", "topic": "törtek", "status": "practice",
                 "day": "2026-12-21"}]}}}

`subjects` lists favourites offered first; an empty list means no preference. It never blocks a question.
The learning mode reads profiles and appends progress; the family portal edits both.
"""
import json
import logging
import os
import re
import threading
import uuid
from datetime import date, timedelta
from pathlib import Path

from core.utils.exit_phrases import _words
from core.utils.history_store import atomic_json
from core.utils.log_redact import safe_text
from plugins_func.functions import family_core

from .catalog import GRADES, SUBJECTS

log = logging.getLogger(__name__)
MAX_CHILDREN = 12
MAX_PROGRESS = 100   # rows per household
KEEP_DAYS = 90
MAX_TOPIC = 40
HOMEWORK = ("answers", "explain", "hints")   # direct answers, explain first (default), hints only
STATUS = ("new", "practice", "good")         # talked about it, needs more practice, went well
_FIELDS = {"name", "grade", "subjects", "enabled", "homework"}

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(path):
    # Portal and voice sessions may hold separate stores for the same file.
    with _locks_guard:
        return _locks.setdefault(str(path.absolute()), threading.RLock())


def _text(value, limit, what):
    if not isinstance(value, str):
        raise ValueError(f"Invalid {what}")
    text = " ".join(value.split())
    if not 1 <= len(text) <= limit or not text.isprintable() or safe_text(text) != text:
        raise ValueError(f"Invalid {what}")
    return text


_TOPIC = re.compile(r"[^\W\d_][\w ,:;()+×=%./'-]*")
_PERSONAL = re.compile(
    r"\d{4}|\b(?:utca|utcaban|korut|setany|hazszam|emelet|ajto|iranyitoszam|telefon\w*|telefonszam\w*|jelszo\w*|lak(?:ik|cim\w*)"
    r"|email\w*|www|http\w*)\b|\b(?:ut|uton|ter|teren|koz|sor|fasor|park|dulo)\b.*\d|\d.*\b(?:ut|ter|koz|sor|fasor|dulo)\b")


# "Apa kórházban van" is news about the family, not a topic. "Mi a számítógép" and "egybe vagy külön" are topics.
_SENTENCE = re.compile(
    r"\b(?:van|vannak|volt|voltak|lesz|lesznek|nincs|nincsenek|vagyok|vagyunk|jar|jarok|megy|megyek|jott|ment|elment|lakunk|dolgozik"
    r"|beteg|meghalt|elvalt\w*|elkoltoz\w*|veszeked\w*|faj|sir|sirt|utal\w*|felt|megutott\w*|bantott\w*|kapott|vett|korhaz\w*)\b")
_OWN_TOPICS = {t for s in SUBJECTS.values() for band in s["topics"].values() for t in band}


def clean_topic(value, names=()):
    """A short lesson topic ("törtek: fél és negyed"). Sentences, addresses, contacts and family names are refused."""
    text = _text(value, MAX_TOPIC, "topic")
    words = _words(text)
    if text in _OWN_TOPICS:
        return text
    if (not _TOPIC.fullmatch(text) or len(words.split()) > 6 or _PERSONAL.search(words) or _SENTENCE.search(words)
            or any(w and re.search(rf"\b{re.escape(w)}", words) for w in map(_words, names))):
        raise ValueError("Invalid topic")
    return text


def clean_child(item):
    """Validate a complete profile. Unknown fields are an error, missing optional ones get defaults."""
    if not isinstance(item, dict) or set(item) - _FIELDS:
        raise ValueError("Invalid child")
    grade = item.get("grade")
    if grade is not None and (type(grade) is not int or grade not in GRADES):
        raise ValueError("Invalid grade")
    subjects = item.get("subjects", [])
    if not isinstance(subjects, list) or any(not isinstance(s, str) or s not in SUBJECTS for s in subjects):
        raise ValueError("Invalid subjects")
    enabled = item.get("enabled", True)
    homework = item.get("homework", "explain")
    if type(enabled) is not bool or not isinstance(homework, str) or homework not in HOMEWORK:
        raise ValueError("Invalid child")
    return dict(name=_text(item.get("name"), family_core.MAX_NAME, "name"), grade=grade,
                subjects=[s for s in SUBJECTS if s in subjects], enabled=enabled, homework=homework)


def _valid_children(rows):
    """A hand-edited file must not break a reply: unusable rows are skipped, the file keeps them."""
    result = []
    for row in rows:
        try:
            result.append(dict(clean_child({k: v for k, v in row.items() if k in _FIELDS}), updated=row.get("updated", "")))
        except (AttributeError, TypeError, ValueError):
            log.warning("Invalid child profile skipped")
    return result


def _valid_row(row):
    """Known fields, a real date within the retention period, and a topic that would be accepted today."""
    if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("id", "child", "subject", "topic", "status", "day"))
            or row["subject"] not in SUBJECTS or row["status"] not in STATUS):
        return False
    try:
        clean_topic(row["topic"], (row["child"],))
        return 0 <= (date.today() - date.fromisoformat(row["day"])).days <= KEEP_DAYS
    except ValueError:
        return False


class LearningStore:
    def __init__(self, path="data/learning.json", *, scoped=False):
        self.path = Path(path)
        self.scoped = scoped
        self.lock = _lock_for(self.path)

    def _load(self):
        if self.scoped and os.path.realpath(self.path) != os.path.abspath(self.path):
            raise ValueError("Symlink in learning store")  # Same rule as the family store.
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"households": {}}
        expired = False
        for home in data["households"].values():
            if not isinstance(home, dict):
                continue  # A damaged household fails alone.
            rows = home.get("progress")
            kept = [r for r in rows if _valid_row(r)][-MAX_PROGRESS:] if isinstance(rows, list) else []
            expired |= bool(rows) and kept != rows
            home["progress"] = kept
            if not isinstance(home.get("children"), list):
                home["children"] = []
        if expired:
            try:
                atomic_json(self.path, data)
            except (OSError, UnicodeError):  # A lone surrogate elsewhere in the file must not cost a read.
                log.warning("Expired practice notes stay on disk for now")
        return data

    def purge(self):
        """Drop expired and unusable rows. Every read does it too; the hourly job covers a robot nobody learns with."""
        try:
            with self.lock:
                self._load()
        except Exception as exc:
            log.warning("Practice notes not purged (%s)", type(exc).__name__)

    @staticmethod
    def _home(data, household):
        return data["households"].setdefault(household, {"children": [], "progress": []})

    @staticmethod
    def _find(children, name):
        key = family_core._key(name) if isinstance(name, str) else ""
        return next((c for c in children if key and family_core._key(c["name"]) == key), None)

    def children(self, household):
        with self.lock:
            children = _valid_children(self._load()["households"].get(household, {}).get("children", []))
        if len(children) > MAX_CHILDREN:  # Added by hand. Never deleted here: the owner decides which to drop.
            log.warning("%d child profiles, only the first %d are used", len(children), MAX_CHILDREN)
        return children[:MAX_CHILDREN]

    def child(self, household, name):
        return self._find(self.children(household), name)

    def save_child(self, household, item, original=None):
        """Create (original None) or replace a profile. A rename carries the child's progress along."""
        child = clean_child(item)
        with self.lock:
            data = self._load()
            home = self._home(data, household)
            current = self._find(home["children"], original) if original is not None else None
            if original is not None and current is None:
                raise KeyError("child")
            other = self._find(home["children"], child["name"])
            if other is not None and other is not current:
                raise ValueError("Duplicate child")
            child["updated"] = date.today().isoformat()
            if current is None:
                if len(home["children"]) >= MAX_CHILDREN:
                    raise ValueError("Too many children")
                home["children"].append(child)
            else:
                old = family_core._key(current["name"])
                for row in home["progress"]:
                    if family_core._key(row["child"]) == old:
                        row["child"] = child["name"]
                current.clear()
                current.update(child)
            atomic_json(self.path, data)
            return dict(child)

    def delete_child(self, household, name):
        with self.lock:
            data = self._load()
            home = self._home(data, household)
            current = self._find(home["children"], name)
            if current is None:
                raise KeyError("child")
            home["children"].remove(current)
            key = family_core._key(name)
            home["progress"] = [r for r in home["progress"] if family_core._key(r["child"]) != key]
            atomic_json(self.path, data)

    def progress(self, household, child=None):
        """Newest first. Rows without a known child have child == ""."""
        with self.lock:
            rows = self._load()["households"].get(household, {}).get("progress", [])
        if child is not None:
            key = family_core._key(child)
            rows = [r for r in rows if family_core._key(r["child"]) == key]
        return rows[::-1]

    def add_progress(self, household, child, items, day=None, profile=False):
        """items: [{subject, topic, status}]. The same topic on the same day replaces the earlier row.
        profile=True: the child had a profile; skip the rows if it was deleted or renamed meanwhile."""
        day = day or date.today().isoformat()
        rows = []
        for item in items:
            if item["subject"] not in SUBJECTS or item["status"] not in STATUS:
                raise ValueError("Invalid progress")
            rows.append(dict(id=uuid.uuid4().hex, child=child or "", subject=item["subject"],
                             topic=clean_topic(item["topic"], (child or "",)), status=item["status"], day=day))
        if not rows:
            return
        with self.lock:
            data = self._load()
            home = self._home(data, household)
            if profile and self._find(home["children"], child) is None:
                return

            def key(row):
                return family_core._key(row["child"]), row["subject"], family_core._key(row["topic"]), row["day"]

            fresh = {key(r): r for r in rows}
            home["progress"] = ([r for r in home["progress"] if key(r) not in fresh]
                                + list(fresh.values()))[-MAX_PROGRESS:]
            atomic_json(self.path, data)

    def delete_progress(self, household, row_id):
        with self.lock:
            data = self._load()
            home = self._home(data, household)
            kept = [r for r in home["progress"] if r["id"] != row_id]
            if len(kept) == len(home["progress"]):
                raise KeyError("progress")
            home["progress"] = kept
            atomic_json(self.path, data)
