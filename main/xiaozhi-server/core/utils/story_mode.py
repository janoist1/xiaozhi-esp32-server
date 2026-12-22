"""ai-robot: story mode.

A story turn (the user asks for a story, or to go on with one) is told a bit slower and calmer,
with a longer pause after every sentence.
Stopping by voice while the robot talks was given up (2026-12-20: the speaker's echo buries the
child's voice), so a story is stopped with the robot's button only.
Config (optional): story_mode: {enabled: true, rate: -20, pause_ms: 1500}. rate is added to the TTS
provider's own rate (the robot voice runs at +8%, so stories come out at -12%); pause_ms is the
break after every sentence (0 = none). The admin panel can override rate/pause_ms (OVERRIDE_PATH).
That is the base; the child can shift it by voice ("mesélj lassabban", "hosszabb szünetekkel", the
story_tempo tool). The shift lives on the connection (conn.story_offset), so it ends when the robot
goes to sleep, or on "normál tempóban"; the base never changes.
"""

import json
import os
import re
import threading

from core.utils.stop_phrases import fold

_STORY = re.compile(r"\bmesél|\bmesé[tkb]|\bmese\b|\bmesék", re.IGNORECASE)
_NOT_STORY = re.compile(r"\bne\s+mesél|\belég\b.*\bmesé|\bmesé\w*\s+elég", re.IGNORECASE)
_MONDANA = re.compile(r"\bmondana\b", re.IGNORECASE)
_BESIDE = r"(?:(?:akkor|na|jo|kerem|kedves|robi|mikrobi|most|meg|esetleg|az?|egy|szep|rovid|magyar|esti|(?!ennek|annak)\w+n[ae]k(?:em|unk)?|nekem|nekunk) )*"
_POLITE = re.compile(rf"{_BESIDE}mondana {_BESIDE}(?:nep)?meset(?: (?:az?|kerem|robi|mikrobi|nekem|nekunk|\w+n[ae]k))*")
_GO_ON = re.compile(r"\bfolytas|\bfolytatn|\btovább\b|\bmég\s+egy|\bmég\b|\bés\s+aztán\b|\bmi\s+történt\b",
                    re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?…][\"'”»)\s]*$")
# "lassabban", "rövidebb szünetekkel", "normál tempóban" after a story: still the story (the tool adjusts it)
_TEMPO = re.compile(r"\blassabb|\bgyorsabb|\bszünet|\btempó|\bnormál", re.IGNORECASE)


# Admin panel overrides (data/admin/story.json) win over the YAML story_mode section. They live here at
# module level, not in conn.config (a per-connection copy), so a change applies from the next sentence on,
# without a restart.
OVERRIDE_PATH = "data/admin/story.json"
LIMITS = {"pause_ms": (0, 3000), "rate": (-50, 20)}
DEFAULTS = {"rate": -20, "pause_ms": 1500}
_lock = threading.RLock()
_override = None

# Voice adjustment (story_tempo tool): one step, and how far the shift may go from the base.
STEP = {"rate": 5, "pause_ms": 250}
OFFSET_LIMITS = {"rate": (-20, 20), "pause_ms": (-1500, 1500)}
CHANGES = {
    "slower": ("rate", -1),
    "faster": ("rate", 1),
    "shorter_pauses": ("pause_ms", -1),
    "longer_pauses": ("pause_ms", 1),
}


def overrides(scope=None):
    global _override
    with _lock:
        legacy = scope is None or scope.legacy
        if legacy and _override is not None:
            return dict(_override)
        path = OVERRIDE_PATH if legacy else scope.path("admin/story.json")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            values = {k: int(v) for k, v in data.items() if k in LIMITS and type(v) is int}
        except (OSError, ValueError, AttributeError):
            values = {}
        if legacy:
            _override = values
        return dict(values)


def set_overrides(values, scope=None, *, merge=False):
    """Validate, persist and apply at once. {} = back to the YAML values."""
    clean = {}
    for key, value in values.items():
        low, high = LIMITS.get(key, (None, None))
        if low is None or type(value) is not int or not low <= value <= high:
            raise ValueError(f"Invalid {key}")
        clean[key] = value
    global _override
    with _lock:
        if merge:
            clean = {**overrides(scope), **clean}
        legacy = scope is None or scope.legacy
        path = OVERRIDE_PATH if legacy else scope.path("admin/story.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = OVERRIDE_PATH + ".tmp" if legacy else scope.path("admin/story.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f)
        os.replace(tmp, path)
        if legacy:
            _override = clean
    return dict(clean)


def _config(conn):
    config = getattr(conn, "config", None) or {}
    return {**(config.get("story_mode") or {}), **overrides(getattr(conn, "scope", None))}


def effective(config, scope=None):
    """rate/pause_ms from a full server config plus the overrides (for the admin panel)."""
    merged = {**(config.get("story_mode") or {}), **overrides(scope)}
    return {k: int(merged.get(k, v)) for k, v in DEFAULTS.items()}


def enabled(conn):
    return _config(conn).get("enabled", True) is not False


def is_story_request(text):
    if text and _MONDANA.search(text):
        return asks_politely(text)
    return bool(text) and bool(_STORY.search(text)) and not _NOT_STORY.search(text)


def asks_politely(text):
    """"Mondana egy mesét az unokámnak?" to the robot, with nobody else named as the one who would tell it."""
    return bool(_POLITE.fullmatch(fold(text)))


def is_story_control(text):
    """Include standalone continuations and tempo changes even outside story mode."""
    return any(pattern.search(text) for pattern in (_STORY, _GO_ON, _TEMPO))


def on_user_turn(conn, query):
    """Called once per top-level user turn: is this reply a story (or its next chapter)?"""
    if not isinstance(query, str):
        return
    was_story = bool(getattr(conn, "story_active", False))
    go_on = bool(_GO_ON.search(query)) or bool(_TEMPO.search(query))
    conn.story_active = enabled(conn) and (
        is_story_request(query) or (was_story and go_on and not _NOT_STORY.search(query))
    )


def active(conn):
    return conn is not None and bool(getattr(conn, "story_active", False)) and enabled(conn)


def ends_sentence(text):
    return bool(_SENTENCE_END.search(text or ""))


def tts_params(conn):
    """Prosody rate offset (percent) and the pause after a sentence (ms), or None outside stories."""
    if not active(conn):
        return None
    return _effective(conn)


def _base(conn):
    config = _config(conn)
    return {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}


def _offset(conn):
    offset = getattr(conn, "story_offset", None) or {}
    return {k: int(offset.get(k, 0)) for k in DEFAULTS}


def _effective(conn):
    base, offset = _base(conn), _offset(conn)
    return {k: max(LIMITS[k][0], min(LIMITS[k][1], base[k] + offset[k])) for k in DEFAULTS}


def adjust(conn, change, steps=1):
    """Shift the story tempo/pause by voice for this session (conn.story_offset); "normal" clears it.

    Returns a short English status for the LLM; at_limit tells it that the change could not go further.
    """
    if change == "normal":
        conn.story_offset = {}
        return {"at_limit": False, "status": "Story pace and pauses are back to normal."}
    if change not in CHANGES:
        raise ValueError(f"Unknown change {change!r}")
    key, sign = CHANGES[change]
    steps = max(1, min(4, int(steps or 1)))
    offset = _offset(conn)
    before = _effective(conn)[key]
    low, high = OFFSET_LIMITS[key]
    offset[key] = max(low, min(high, offset[key] + sign * steps * STEP[key]))
    conn.story_offset = offset
    after = _effective(conn)[key]
    at_limit = after == before or offset[key] in (low, high) or after in LIMITS[key]
    return {"at_limit": at_limit, "status": describe(conn)}


def describe(conn):
    offset = _offset(conn)

    def part(key, slower_word, faster_word, unit):
        steps = offset[key] // STEP[key] if offset[key] else 0
        if not steps:
            return "normal"
        return f"{abs(steps)} step{'s' if abs(steps) > 1 else ''} {slower_word if steps < 0 else faster_word} ({unit})"

    pace = part("rate", "slower", "faster", f"{_effective(conn)['rate']:+d}% on the voice")
    pauses = part("pause_ms", "shorter", "longer", f"{_effective(conn)['pause_ms']} ms")
    return f"Story pace: {pace}; pauses: {pauses}. Applies to stories until the robot goes to sleep."
