"""ai-robot: Hungarian end-of-turn heuristic for the streaming ASR (installed as core/providers/asr/turn_end.py).

Pure Python, no server imports, so it is unit-testable on its own (server/tests/test_asr_turn_end.py).

turn_end_wait(text) looks at what Azure has heard so far (partial or final text) and says how long a silence
should end the turn:
  quick      – a known command or short question/exclamation ("mondd újra")     → fastest wait
  complete   – a likely finished sentence ("mesélj egy mesét")                  → adaptive short wait
  incomplete – ends in an article / conjunction / filler / unfinished request
               ("mesélj egy", "mondd, hogy", "szeretnék", "öö")                  → long wait
  vocative   – a name, optionally with a greeting ("Robi,", "szia Mikrobi")     → long wait (they go on)
  empty      – nothing heard yet (Azure lags ~0.7 s behind the audio)           → middle wait
"""
import re
from statistics import quantiles
from typing import Iterable, Optional, Tuple

DEFAULTS = {
    "quick_ms": 450,
    "short_ms": 800,
    "long_ms": 1800,
    "vocative_ms": 2000,
    "empty_ms": 1200,
}
MIN_SHORT_MS = 600
ADAPTIVE_MAX_MS = 1300

QUICK_PHRASES = frozenset({
    "mondd újra", "ismételd meg", "igen", "nem", "jó", "oké", "köszönöm", "köszi",
    "hangosabban", "halkabban", "állj", "stop", "elég", "csend", "szia", "viszlát", "jó éjt",
    "mit látsz", "mikor jön a busz", "mikor jön a villamos",
})

# words that cannot end a Hungarian sentence: articles, conjunctions, relative pronouns, "very"-type modifiers
OPEN_WORDS = {
    "a", "az", "egy",
    "és", "s", "vagy", "hogy", "mert", "de", "ha", "mint", "hanem", "illetve", "sőt", "pedig", "majd", "ezért",
    "amikor", "ami", "amit", "amiről", "aki", "akit", "akinek", "ahol", "ahova", "ahonnan", "amelyik", "amíg",
    "nagyon", "olyan", "ilyen", "minden", "néhány", "pár", "sok", "kevés", "több", "legalább",
    "valamint", "továbbá", "mégis", "bár",
}
# hesitation / thinking aloud
FILLERS = {"izé", "szóval", "tehát", "például", "na", "nos", "hát"}
_HESITATION = re.compile(r"[öő]+|hm+|m{2,}")
# request verbs that need an object or a clause after them
OPEN_VERBS = {
    "szeretnék", "szeretném", "szeretnéd", "akarok", "akarom", "akarod", "tudnál", "tudnád", "tudod", "kérnék",
    "kérném", "mondd", "mondjad", "mutass", "keress", "kérdezd", "tegyél", "rakj", "játszd", "játssz", "kapcsold",
}
# a question word on its own ("Mikor…", "Mit…") is a start, not a question
QUESTION_WORDS = {"mi", "mit", "mikor", "hol", "hová", "hova", "honnan", "hogyan", "miért", "ki", "kit", "kinek",
                  "hány", "mennyi", "melyik", "milyen", "merre", "mire", "miről", "mivel"}
# Detached preverb in common commands. A suffix test also matches nouns like
# "tej", "vaj" and "pad", where "meg" introduces the next item in a list.
MEG_IMPERATIVES = {
    "ismételd", "ismételjed", "nézd", "nézz", "nézzed", "mutasd", "mutass", "mondd", "mondjad",
    "csináld", "csinálj", "keresd", "keress", "kérdezd", "kérdezz", "hallgasd", "hallgass",
    "várd", "várj", "állj", "állítsd", "próbáld", "jegyezd", "értsd", "számold", "old", "add",
    "írd", "rajzold", "nyisd", "fogd", "tanuld", "tanítsd", "mentsd", "vedd", "tedd", "magyarázd",
}
GREETINGS = {"szia", "szió", "helló", "hello", "hali", "halló", "hé", "hej", "figyelj", "figyi", "jó", "napot",
             "reggelt", "estét", "kedves", "te"}
DEFAULT_NAMES = ("robi", "mikrobi", "robika", "robot")

_WORD = re.compile(r"\w+")


def _words(text: str):
    return _WORD.findall(text.lower())


def pause_p75(pauses_ms: Iterable[int]) -> int:
    """Interpolate between observed pauses, including the endpoints."""
    pauses = list(pauses_ms)
    if len(pauses) < 2:
        return pauses[0] if pauses else 0
    return round(quantiles(pauses, method="inclusive")[2])


def adapt_short_ms(base_ms: int, pauses_ms: Iterable[int], bumps: int,
                   max_ms: int = ADAPTIVE_MAX_MS, min_short_ms: int = MIN_SHORT_MS) -> int:
    """Use the base wait until three pauses are observed, then adapt in either direction."""
    pauses = list(pauses_ms)
    wait = base_ms
    if len(pauses) >= 3:
        wait = min(max_ms, max(min_short_ms, pause_p75(pauses) + 150))
    return min(max_ms, wait + 150 * bumps)


def classify(text: str, names: Iterable[str] = DEFAULT_NAMES,
             quick_phrases: Optional[Iterable[str]] = None) -> str:
    """'empty' | 'vocative' | 'incomplete' | 'quick' | 'complete'."""
    raw = (text or "").strip()
    words = _words(raw)
    if not words:
        return "empty"
    phrase = " ".join(words)
    names = {n.lower() for n in names}
    # partials cut names short ("rob" before "Robi."): a 3+ letter prefix of a name is that name
    words = [next((n for n in names if len(w) >= 3 and n.startswith(w)), w) for w in words]
    # Check before trailing punctuation. "Robi," is still an address, while
    # "szia" alone can be a complete goodbye.
    if any(w in names for w in words) and all(w in names or w in GREETINGS for w in words):
        return "vocative"
    # Azure finals end with a comma or an ellipsis when the speaker trailed off ("Robi, mesélj,")
    if raw.endswith((",", "...", "…", "-", "–", "—")):
        return "incomplete"
    if len(words) <= 6 and raw.endswith(("?", "!")):
        return "quick"
    if quick_phrases is None:
        quick_phrases = QUICK_PHRASES
    else:
        if isinstance(quick_phrases, str):
            quick_phrases = (quick_phrases,)
        quick_phrases = {" ".join(_words(p)) for p in quick_phrases}
    if phrase in quick_phrases:
        return "quick"
    last = words[-1]
    if last in OPEN_WORDS or last in FILLERS or last in OPEN_VERBS or _HESITATION.fullmatch(last):
        return "incomplete"
    if last in QUESTION_WORDS and (len(words) == 1 or words[-2] in names):
        return "incomplete"
    if last == "meg" and (len(words) == 1 or words[-2] not in MEG_IMPERATIVES):
        return "incomplete"
    return "complete"


def turn_end_wait(text: str, params: Optional[dict] = None, names: Iterable[str] = DEFAULT_NAMES) -> Tuple[int, str]:
    """(silence in ms that ends the turn, kind)."""
    p = dict(DEFAULTS)
    p.update({k: int(v) for k, v in (params or {}).items() if k in DEFAULTS and v is not None})
    kind = classify(text, names, (params or {}).get("quick_phrases"))
    return {
        "quick": p["quick_ms"],
        "complete": p["short_ms"],
        "incomplete": p["long_ms"],
        "vocative": p["vocative_ms"],
        "empty": p["empty_ms"],
    }[kind], kind
