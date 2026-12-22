"""Age bands shared by the story, learning and riddle modes. The rules are data: config/assets/kids/*.json."""
import json
import logging
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parents[2] / "config/assets/kids"
_BAND_TEXTS = ("id", "label", "language", "story", "avoid", "learning")
MODES = ("story", "learning", "riddle", "quiz", "game", "language", "routine")


def settings(config):
    """The `kids` section. `kids: false` or anything that is no mapping turns it off."""
    value = (config or {}).get("kids")
    if value is None or value is True:
        return {}
    return value if isinstance(value, dict) else {"enabled": False}


def enabled(conn):
    return settings(getattr(conn, "config", None)).get("enabled", True) is not False


def validate(data):
    bands = data["bands"]
    if data["version"] != 1 or not bands or any(type(data[k]) is not int for k in ("default_age", "adult_age")):
        raise ValueError("Invalid bands")
    if any(type(b["story_words"]) is not int for b in bands):
        raise ValueError("Invalid story length")
    expected = data["default_age"]
    for band in bands:
        if (not all(isinstance(band[k], str) and band[k] for k in _BAND_TEXTS)
                or band["from"] != expected or band["to"] < band["from"] or not band["riddles"]):
            raise ValueError("Invalid band")
        for rule in band["riddles"]:
            if not rule.keys() <= {"min_age", "difficulty"} or rule["min_age"] > band["from"]:
                raise ValueError("Invalid riddle rule")
        expected = band["to"] + 1
    if expected != data["adult_age"]:
        raise ValueError("Bands must reach the adult age")
    if not all(isinstance(data["ask"][k], str) for k in ("riddle", "story", "riddle_named", "story_named")):
        raise ValueError("Invalid questions")
    return data


@lru_cache(maxsize=1)
def data():
    """Shipped with the server and covered by tests, so a damaged file is a deployment error."""
    return validate(json.loads((ASSETS / "bands_hu.json").read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def pictures():
    """Riddle ID -> emoji. Optional decoration."""
    try:
        rows = json.loads((ASSETS / "pictures_hu.json").read_text(encoding="utf-8"))["riddles"]
        return {k: v for k, v in rows.items() if isinstance(v, str) and v}
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        log.warning("Riddle pictures unavailable (%s)", type(exc).__name__)
        return {}


@lru_cache(maxsize=1)
def quiz_covers():
    """Quiz question ID -> board picture. Optional decoration."""
    try:
        rows = json.loads((ASSETS / "covers_hu.json").read_text(encoding="utf-8"))["quiz"]
        return {key: picture for picture, keys in rows.items() for key in keys}
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        log.warning("Quiz pictures unavailable (%s)", type(exc).__name__)
        return {}


@lru_cache(maxsize=1)
def names():
    """Common Hungarian first names, folded. Only to tell "Bence." from "Pizza."."""
    from core.utils.stop_phrases import fold

    try:
        return frozenset(fold(n) for n in json.loads((ASSETS / "names_hu.json").read_text(encoding="utf-8"))["names"])
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        log.warning("First names unavailable (%s)", type(exc).__name__)
        return frozenset()


def band_for(age):
    """The band of an age. Younger or unknown listeners get the first one, adults the last."""
    bands = data()["bands"]
    if type(age) is not int:
        return bands[0]
    return next((b for b in bands if age <= b["to"]), bands[-1])


def fits(band, riddle):
    return any(riddle["min_age"] == rule["min_age"]
               and ("difficulty" not in rule or riddle["difficulty"] in rule["difficulty"]) for rule in band["riddles"])
