"""Prepared content and its checks. An item is used only while a checker's "pass" belongs to exactly this text.

The writer edits the content files, the independent checker's results live in checks_hu.json. Editing an item changes its
digest, so it goes back to "unchecked" by itself."""
import hashlib
import json
import logging
from functools import lru_cache

from core import kids

log = logging.getLogger(__name__)
KINDS = {"riddle": "../humor/riddles_hu.json", "quiz": "quiz_hu.json", "tale": "tales_hu.json", "topic": "topics_hu.json", "word": "words_hu.json",
         "language": "languages_hu.json", "routine": "routines_hu.json"}
PASS, FIX, DROP, UNCHECKED = "pass", "fix", "drop", "unchecked"
OWN = "saját szöveg"
_REQUIRED = {"quiz": ("id", "band", "question", "answer", "explanation", "origin", "source"),
             "tale": ("id", "band", "title", "kind", "seed", "origin", "source"),
             "word": ("id", "band", "category", "word", "origin", "source"),
             "language": ("id", "lang", "band", "kind", "topic", "origin", "source"),
             "routine": ("id", "band", "kind", "name", "start", "end", "origin", "source"),
             "topic": ("id", "text", "origin")}


def digest(item):
    """Everything the child can hear, and where it comes from. Tuning fields such as quality do not count."""
    content = {k: v for k, v in item.items() if not k.startswith("_") and k not in ("quality", "check")}
    if "seed" in item:
        content["spoken_origin"] = spoken_origin(item)
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def _load(name):
    return json.loads((kids.ASSETS / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def origins():
    data = _load("origins_hu.json")
    return {key: dict(id=key, label=label, group=group, group_label=data["groups"][group])
            for key, (label, group) in data["origins"].items()}


def spoken_origin(tale):
    """Where the robot says the tale is from. Part of what is checked."""
    return origins()[tale["origin"]]["label"]


def curriculum():
    """Name, address and reading date of the core curriculum the topics are tied to."""
    return _load(KINDS["topic"])["curriculum"]


@lru_cache(maxsize=1)
def languages():
    """Language code -> its Hungarian name and the locale of the voice."""
    return _load(KINDS["language"])["languages"]


@lru_cache(maxsize=1)
def checks():
    data = _load("checks_hu.json")
    return data["items"]


def check(item):
    """{status, date, score, note} for this very text."""
    row = checks().get(item["id"])
    if not row or row["digest"] != digest(item):
        return dict(status=UNCHECKED, date="", score=None, note="")
    return {k: row.get(k) for k in ("status", "date", "score", "note")}


def validate(kind, data):
    items, bands, seen = data["items"], {b["id"] for b in kids.data()["bands"]}, set()
    if data["version"] != 1:
        raise ValueError("Unknown version")
    for item in items:
        if (item["id"] in seen or not all(isinstance(item[k], str) and item[k].strip() for k in _REQUIRED[kind])
                or item["origin"] not in origins() or ("band" in item and item["band"] not in bands)):
            raise ValueError(f"Invalid {kind} {item.get('id')}")
        if kind == "quiz":
            options = [item["answer"], *item["wrong"]]
            if len(options) != 3 or len({o.casefold() for o in options}) != 3 or any(len(o) > 48 for o in options) \
                    or len(item["question"]) > 180 or not all(isinstance(a, str) and a for a in item["accept"]):
                raise ValueError(f"Invalid choices {item['id']}")
        if kind == "word" and ("".join(item["syllables"]) != item["word"] or not item["word"].isalpha() or len(item["clues"]) != 3
                               or not all(isinstance(c, str) and c and item["word"] not in c.lower().split() for c in item["clues"])):
            raise ValueError(f"Invalid word {item['id']}")
        if kind == "routine" and not (2 <= len(item["steps"]) <= 8 and all(
                0 < len(s["say"]) <= 160 and 0 < len(s["short"]) <= 40 and 0 <= s.get("seconds", 0) <= 180 for s in item["steps"])
                and sum(s.get("seconds", 0) for s in item["steps"]) <= 300):  # They keep the conversation open.
            raise ValueError(f"Invalid steps {item['id']}")
        if kind == "language":
            _validate_round(item, data["languages"])
        seen.add(item["id"])
    return items


def _validate_round(item, languages):
    words = item["words"]
    if item["lang"] not in languages or len(words) != 3 or len({w["say"] for w in words}) != 3 or len({w["means"].casefold() for w in words}) != 3:
        raise ValueError(f"Invalid round {item['id']}")
    for word in words:
        said = [word["say"], *([word["plural"]] if "plural" in word else [])]
        # A mark inside a phrase would cut it in two before it reaches the voice.
        if (not all(isinstance(t, str) and 0 < len(t) <= 48 for t in (*said, word["means"], *word["accept"]))
                or any(not c.isalpha() and c != " " for t in said for c in t)):
            raise ValueError(f"Invalid word in {item['id']}")
        noun = item["lang"] == "de" and word["say"].split()[0] in ("der", "die", "das")
        if noun != ("plural" in word) or noun and not word["plural"].startswith("die "):
            raise ValueError(f"German nouns need article and plural: {item['id']}")
        if item["lang"] == "de" and item["kind"] == "szó" and not noun and word["say"][0].isupper():
            raise ValueError(f"German noun without article: {item['id']}")


@lru_cache(maxsize=8)
def everything(kind):
    """All items with their checks, also the inactive ones, for the checker. Raises when a file is damaged."""
    items = _load(KINDS[kind])["items"] if kind == "riddle" else validate(kind, _load(KINDS[kind]))
    return [dict(item, origin=item.get("origin", "general"), source=item.get("source", OWN),
                 check=dict(check(item), digest=digest(item))) for item in items]


@lru_cache(maxsize=8)
def active(kind):
    """Only what the checker passed. A damaged file costs this content, never the conversation."""
    try:
        return [item for item in everything(kind) if item["check"]["status"] == PASS]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.error("Children's content unavailable: %s (%s)", kind, type(exc).__name__)
        return []


def listed(kind):
    """The same for the admin page: a damaged file shows as empty."""
    try:
        return everything(kind)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.error("Children's content unavailable: %s (%s)", kind, type(exc).__name__)
        return []


def usable(item):
    """For catalogues loaded elsewhere (riddles)."""
    try:
        return check(item)["status"] == PASS
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.error("Check results unavailable (%s)", type(exc).__name__)
        return False
