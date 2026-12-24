"""ai-robot: story mode.

A story turn (the user asks for a tale, or to go on with one) is told a bit slower and calmer,
with a longer pause after every sentence. "Mesélj" alone does not decide it, because it can also mean "tell me": asks_tale()
is the one place that knows a clear request for a tale. Every other sentence is an ordinary turn, where the model may start
a tale with its start_mode tool (core/kids/entry.py), which turns the story voice on, too.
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

from core.kids import wish
from core.utils.stop_phrases import fold

_STORY = re.compile(r"\bmesél|\bmess?é[tkb]|\bmese\b|\bmesék", re.IGNORECASE)
_NOT_STORY = re.compile(r"\bne\s+mesél|\belég\b.*\bmesé|\bmesé\w*\s+elég", re.IGNORECASE)
# asks_tale() works on folded words. Do not grow these lists for new wordings: the model understands the rest.
_ASKS = re.compile(r"\b(?:(?:el)?mesel(?:j|nel|jel|hetnel|sz)|mond(?:j|jal|anal)|kerek|kerunk|kernek|(?:szeretnek|szeretnenk|akarok)(?! meselni)|johet|legyen|halljunk|hallgassunk"
                   r"|tudsz|tudnal|olvass|olvasnal)\b")
_NAMED = r"\w*mes(?:s?e(?:t|ket)|it)\b(?! (?:\w+ )?(?:irn|nezn|holnap))"  # "Szeretnék mesét írni."
_STORIES = r"(?:tortenetet|sztorit|legendat|mondat|balladat)\b(?! (?:a )?(?:magadrol|rolad|napodrol))"
_TALE = re.compile(rf"\b{_NAMED}|\bmeselj\w* (?:\w+ ){{0,4}}{_STORIES}")
# Recognition often writes no marks, so a "nem" belongs to the request only right before it, or with "hogy" and "ha": "Nem tudok aludni mesélj
# egy mesét", but "ne is mesélj", "nem mondtam hogy mesélj".
_NOT = r"\b(?:ne|nem|se|sem|soha)\b"
_BETWEEN = r"(?: (?:is|en|te|most|ma|mar|meg|inkabb|nekem|nekunk|nagyon|igazan))*"
_REFUSED = re.compile(rf"{_NOT}(?:.*\b(?:hogy|ha))?{_BETWEEN}$")
_NEAR = re.compile(rf"\w+(?: (?!{_NOT})\w+){{0,4}} {_NAMED}|meselj\w*(?: (?!{_NOT})\w+){{0,4}} {_STORIES}")
_GOES_BACK = re.compile(r"\b(?:folytas(?:d|sad|suk)|folytatn\w+) (?:\w+ ){0,2}mese(?:t|d|det)\b")
_BARE_TALE = re.compile(r"(?:(?:egy|esti|meg|akkor|jo|na|robi|mikrobi) )*mes(?:s?e(?:t|ket)|it)(?: (?:kerlek|legyszi|robi|mikrobi))*")
NOTHING = frozenset(  # Beside "mesélj" these name nothing to talk about.
    "meselj mesel meselnel meseljel tudsz tudnal meselni szeretnem ha nekem nekunk meg egy egyet valamit most legyszi kerlek robi "
    "mikrobi na akkor jo szepet erdekeset rovidet hosszut izgalmasat vicceset vidamat inkabb is".split())
_AROUND = NOTHING | frozenset("szia sziasztok hello hallo szepen oke igen hat figyelj koszi koszonom unatkozom nem tudom hagyjuk abba eleg volt".split())
_FOR_WHOM = re.compile(r"\b(?:az? )?(?!(?:ennek|annak|kinek|minek)\b)\w+n[ae]k(?:em|unk)?\b")  # "az unokámnak", "Annának"
# A little animal is somebody in a tale, and nobody asks for facts like that. No kitten or puppy: it may be their own. "A Holdról" and "a farkasról" can be either.
_LITTLE_ANIMAL = re.compile(r"\b(?:(?:az?|egy|ket|harom|het) )*kis ?(?:malac|nyul|nyuszi|roka|maci|macko|medve|eger|kacsa|liba|kakas"
                            r"|barany|gida|oz|sun|vereb|farkas)r[oe]l\b")
_WHO_LISTENS = re.compile(r"(?:\w+ ){0,4}(?:vagyok|eves)")  # "Zsófi vagyok", "hét éves"
_NEGATED = re.compile(_NOT)
_QUESTION = re.compile(r"\b(?:ki|mi|mit|milyen|melyik|hany|mennyi|miert|mikor|hol|hogy|hogyan)\b")
_PARTS = re.compile(r"[.!?;:…]+|,(?!\s*(?:hogy|ha)\b)", re.IGNORECASE)
_WHERE = re.compile(r"\b(?:ami|amely)", re.IGNORECASE)  # "Mesélj egy mesét, amiben megtanítasz számolni!" is a tale.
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


def asks_tale(text):
    """Whether the words alone ask for a tale: "Mesélj egy mesét!", "Mondj egy mesét!", "Mesélj!", "Mesélj a kismalacról!". The voice, the child
    rules and the end of a running game all follow this answer. False also for what only the context decides ("Mesélj a farkasról!")."""
    from core.learning import phrases  # Both need this module.
    from core.utils import humor

    text = humor.without_hesitation(humor._transcript(text))
    if not text or phrases.starts(_WHERE.split(text)[0]):
        return False
    if _POLITE.fullmatch(fold(text)):  # "Mondana egy mesét az unokámnak?", with nobody else named as the one who would tell it.
        return True
    parts = [words for part in _PARTS.split(text) if (words := fold(part))]
    if any(_names_tale(words) or wish.asks(words, wish.TALE, play=False, tell=True) for words in parts):
        return True
    others = [words for words in parts if not _just_tell(words)]
    return len(others) < len(parts) and all(map(_says_nothing, others))  # "Mesélj, mit tudsz!" says more.


def _names_tale(words):
    for asks in _ASKS.finditer(words):
        before = words[:asks.start()].rstrip()
        told = asks[0].startswith(("meselj", "mondj"))  # "Nem tudom mit csináljak mondj egy mesét"
        if _NEAR.match(words, asks.start()) and not _REFUSED.search(before) and (told or not _QUESTION.search(before)):
            return True
    if _NEGATED.search(words):
        return False
    asks = _ASKS.search(words)
    return bool(asks and _TALE.search(words) and not _QUESTION.search(words[:asks.start()]) or _BARE_TALE.fullmatch(words))


def _just_tell(words):
    """ "Mesélj!", "Mesélj valamit az unokámnak!" or "Mesélj a kismalacról!". "Mesélj még!" goes on with whatever was said before."""
    if _NEGATED.search(words):
        return False
    said = set(_FOR_WHOM.sub(" ", _LITTLE_ANIMAL.sub(" ", words)).split())
    return said <= _AROUND and any(word.startswith("mesel") for word in said) and ("meg" not in said or "egyet" in said)


def _says_nothing(words):
    return set(words.split()) <= _AROUND or bool(_WHO_LISTENS.fullmatch(words)) and not _QUESTION.search(words)


def beside_telling(text):
    """What else is said in a request that names no tale of its own: "Bence vagyok" of "Bence vagyok, mesélj!", "Bencének" of "Mesélj
    Bencének!", "" of "Mesélj egy mesét!".
    None for any other sentence."""
    from core.utils import humor

    parts = [part.strip() for part in _PARTS.split(humor.without_hesitation(humor._transcript(text))) if fold(part)]
    telling = [part for part in parts if _just_tell(fold(part)) or _names_tale(fold(part))]
    if not telling or not all(set(_FOR_WHOM.sub(" ", fold(part)).split()) <= _AROUND | {"mondj", "mondanal", "kerek", "kerunk", "meset"} for part in telling):
        return None
    whom = [word for part in telling for word in re.findall(r"\w+", part) if _FOR_WHOM.fullmatch(fold(word))]
    return ", ".join([part for part in parts if part not in telling] + whom)


def goes_back(conn, text):
    """"Folytasd a mesét!" after something else was talked about: the last tale of this conversation goes on. A bare "Folytasd!" can mean anything."""
    from core.utils import humor

    words = fold(humor._transcript(text))
    found = _GOES_BACK.search(words) if getattr(conn, "story_told", None) is not None else None
    return bool(found) and not _REFUSED.search(words[:found.start()].rstrip()) and not _QUESTION.search(words[:found.start()])


def mentions_telling(text):
    """Any "mesélj" or tale, asked for or not, so that a number in the sentence is no answer to a question about the age."""
    return bool(_STORY.search(text)) and not _NOT_STORY.search(text)


def is_story_control(text):
    """Include standalone continuations and tempo changes even outside story mode."""
    return any(pattern.search(text) for pattern in (_STORY, _GO_ON, _TEMPO))


RESUME = ("The tale was cut short only because the child wanted another volume. If the tool results show that it was not changed, say so in one short sentence. "
          "Then go on with the tale at the sentence where it was cut, straight to its real ending: no new beginning, no question.")


def _resumes(conn, query):
    """Whether a tale was cut only to change the volume: "Hangosabban!". Nobody asks for the rest then, but everybody waits for it."""
    from core import direct
    from core.utils.spoken_history import INTERRUPTED

    said = next((m.content for m in reversed(conn.dialogue.dialogue) if m.role == "assistant" and isinstance(m.content, str) and m.content), "")
    return said.rstrip().endswith(INTERRUPTED) and direct.louder_or_softer(query)


def on_user_turn(conn, query):
    """Called once per top-level user turn: is this reply a story (or its next chapter)?"""
    if not isinstance(query, str):
        return
    was_story = bool(getattr(conn, "story_active", False))
    conn.story_resumes = was_story and enabled(conn) and getattr(conn, "dialogue", None) is not None and _resumes(conn, query)
    go_on = conn.story_resumes or bool(_GO_ON.search(query)) or bool(_TEMPO.search(query))
    conn.story_active = enabled(conn) and (
        asks_tale(query) or goes_back(conn, query) or (was_story and go_on and not _NOT_STORY.search(query))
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
