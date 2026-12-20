"""ai-robot: story mode.

A story turn (the user asks for a story, or to go on with one) is told a bit slower and calmer,
with a longer pause after every sentence.
Stopping by voice while the robot talks was given up (2026-12-20: the speaker's echo buries the
child's voice), so a story is stopped with the robot's button only.
Config (optional): story_mode: {enabled: true, rate: -20, pause_ms: 1500}. rate is added to the TTS
provider's own rate (the robot voice runs at +8%, so stories come out at -12%); pause_ms is the
break after every sentence (0 = none). The admin panel can override rate/pause_ms (OVERRIDE_PATH).
"""

import json
import os
import re
import threading

_STORY = re.compile(r"\bmesél|\bmesé[tkb]|\bmese\b|\bmesék", re.IGNORECASE)
_NOT_STORY = re.compile(r"\bne\s+mesél|\belég\b.*\bmesé|\bmesé\w*\s+elég", re.IGNORECASE)
_GO_ON = re.compile(r"\bfolytas|\bfolytatn|\btovább\b|\bmég\s+egy|\bmég\b|\bés\s+aztán\b|\bmi\s+történt\b",
                    re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?…][\"'”»)\s]*$")


# Admin panel overrides (data/admin/story.json) win over the YAML story_mode section. They live here at
# module level, not in conn.config (a per-connection copy), so a change applies from the next sentence on,
# without a restart.
OVERRIDE_PATH = "data/admin/story.json"
LIMITS = {"pause_ms": (0, 3000), "rate": (-50, 20)}
DEFAULTS = {"rate": -20, "pause_ms": 1500}
_lock = threading.Lock()
_override = None


def overrides():
    global _override
    with _lock:
        if _override is None:
            try:
                with open(OVERRIDE_PATH, encoding="utf-8") as f:
                    data = json.load(f)
                _override = {k: int(v) for k, v in data.items() if k in LIMITS and type(v) is int}
            except (OSError, ValueError, AttributeError):
                _override = {}
        return dict(_override)


def set_overrides(values):
    """Validate, persist and apply at once. {} = back to the YAML values."""
    clean = {}
    for key, value in values.items():
        low, high = LIMITS.get(key, (None, None))
        if low is None or type(value) is not int or not low <= value <= high:
            raise ValueError(f"Invalid {key}")
        clean[key] = value
    global _override
    with _lock:
        os.makedirs(os.path.dirname(OVERRIDE_PATH), exist_ok=True)
        tmp = OVERRIDE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f)
        os.replace(tmp, OVERRIDE_PATH)
        _override = clean
    return dict(clean)


def _config(conn):
    config = getattr(conn, "config", None) or {}
    return {**(config.get("story_mode") or {}), **overrides()}


def effective(config):
    """rate/pause_ms from a full server config plus the overrides (for the admin panel)."""
    merged = {**(config.get("story_mode") or {}), **overrides()}
    return {k: int(merged.get(k, v)) for k, v in DEFAULTS.items()}


def enabled(conn):
    return _config(conn).get("enabled", True) is not False


def is_story_request(text):
    return bool(text) and bool(_STORY.search(text)) and not _NOT_STORY.search(text)


def on_user_turn(conn, query):
    """Called once per top-level user turn: is this reply a story (or its next chapter)?"""
    if not isinstance(query, str):
        return
    was_story = bool(getattr(conn, "story_active", False))
    conn.story_active = enabled(conn) and (
        is_story_request(query) or (was_story and bool(_GO_ON.search(query)) and not _NOT_STORY.search(query))
    )


def active(conn):
    return conn is not None and bool(getattr(conn, "story_active", False)) and enabled(conn)


def ends_sentence(text):
    return bool(_SENTENCE_END.search(text or ""))


def tts_params(conn):
    """Prosody rate offset (percent) and the pause after a sentence (ms), or None outside stories."""
    if not active(conn):
        return None
    config = _config(conn)
    return {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}
