"""Recognize standalone Hungarian requests to end a conversation."""

import re
import unicodedata


def _fold_accents(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFD", text)
        if not unicodedata.combining(char)
    )


_FILLER = r"(?:robi|mikrobi|kérlek|légyszi|most már|akkor|na|jó|oké|köszi|kösz|köszönöm)"
# After the command "jó"/"na" change the meaning ("elég jó"), so they only lead.
_TRAILER = r"(?:robi|mikrobi|kérlek|légyszi|akkor|oké|köszi|kösz|köszönöm)"
# Match fillers and the command together so "jó" can also start "jó éjt".
_EXIT_PHRASE = re.compile(
    _fold_accents(
        rf"(?:(?:figyelj robi|mondom hogy|{_FILLER}) )*"
        r"(?:"
        r"ne figyelj(?: tovább| rám)?|most ne figyelj|"
        r"aludj|menj aludni|pihenj(?: le)?|menj pihenni|elég|elég lesz|"  # not "kész": kids say it in games ("Kész!")
        r"ennyi|ennyi volt|szia|viszlát|jó éjt|jó éjszakát|csá|"
        r"kapcsolj ki|kapcsold ki magad|hagyj békén|ne zavarj|"
        r"lépj(?:él)? ki(?: figyelő üzemmódból)?|befejeztük"
        r")"
        rf"(?: {_TRAILER})*"
    )
)


# "szia"/"csá" are hello as well as bye: right after the wake word they are a greeting.
_GREETING_ONLY = re.compile(
    _fold_accents(rf"(?:{_FILLER} )*(?:szia|csá)(?: {_TRAILER})*")
)


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", _fold_accents(text.lower())))


# In the middle of other talk only with his name beside it: "... és szóval, Mikrobi, aludjál, és ha jön ...". "Robi, ne aludj!" and "Alszol, Robi?" do not match.
_ORDER = r"(?:aludj(?:al)?|menj(?:el)?(?: \w+)? (?:aludni|pihenni)|pihenj(?:el)?(?: le)?)"
_LITTLE = r"(?: (?:most|mar|akkor|na|jo|te|is|kerlek|legyszi|szepen))"
_SLEEP_ORDER = re.compile(rf"\b(?:mik ?)?robi{_LITTLE}{{0,3}} {_ORDER}\b|(?<!\bne )(?<!\bnehogy )\b{_ORDER}{_LITTLE}{{0,2}} (?:mik ?)?robi\b")


def is_sleep_order(text: str) -> bool:
    """Whether he is told by name to go to sleep, wherever it stands in these words."""
    return any(_SLEEP_ORDER.search(_words(part)) for part in re.findall(r"[^.!?？]+[.!]?(?![.!]*[?？])", text))


def is_exit_phrase(text: str) -> bool:
    """Keep questions and utterances with extra words in the normal chat flow."""
    if "?" in text or "？" in text:
        return False
    return _EXIT_PHRASE.fullmatch(_words(text)) is not None


def is_greeting_only(text: str) -> bool:
    """True when the exit phrase is just "szia"/"csá" (could be a hello)."""
    return _GREETING_ONLY.fullmatch(_words(text)) is not None
