"""Which Hungarian sentences start or end a lesson. Works on folded words (no accents, no punctuation)."""
import re

from core.utils.exit_phrases import _words

from .catalog import find_subject

_FILLER = r"(?:na|jo|oke|akkor|most|mostmar|mar|ma|mara|robi|mikrobi|kerlek|legyszi|legyszives|koszi|koszonom)"
_HOMEWORK = r"(?:hazi(?:m|nk|k)?(?:t|at|ban|hoz|ba|rol)?(?! (?:kedvenc|allat|nyul|nyusz))|hazifeladat\w*|lecke\w*)"
_QUIZ = r"(?:kerdezz ki|kikerdez(?:el|nel|hetsz|hetnel)?|kerdeznel ki|kviz\w*)"
_START = re.compile(
    r"\b(?:(?:tanul|gyakorol)(?:junk|hatnank|hatunk)|gyakoroljuk|(?:tanul|gyakorol)ni (?:szeretne(?:k|nk)|akar(?:ok|unk))"
    r"|(?:szeretne(?:k|nk)|akar(?:ok|unk)) (?:\w+ ){0,3}(?:tanulni|gyakorolni)|matekozzunk|kvizezzunk"
    r"|kerdezz ki|kikerdez(?:el|nel|hetsz|hetnel)|kerdeznel ki"
    r"|(?:jatsszunk|csinalj\w*|kerek|johet|legyen) (?:\w+ ){0,3}kviz\w*|kviz\w* (?:kerek|johet|legyen)"
    r"|korrepetal(?:j|jal|nal|sz)|tanits"
    rf"|(?:segits|segitesz|segitenel|segitseg)\b.*\b(?:{_HOMEWORK}|tanulni|tanulas\w*))\b"
)
_HELP = re.compile(r"\b(?:segits|segitesz|segitenel)\b")
# Directly before the request: "ne tanuljunk", "nem kérek kvízt", "hogyan tanuljunk". Elsewhere in the sentence a "nem" is
# usually about something else: "nem értem", "ne legyen nehéz".
_NOT_START = re.compile(r"\b(?:ne|nem|se|sem|soha|hogyan|miert|amikor)(?: (?:most|ma|mar|is|robi))?$")

_STUDY = r"(?:tanul|gyakorol|gyakorl|kviz|lecke|tanora|matekoz)\w*"
_SUBJECT = r"(?:matek|matematika|angol|tori|tortenelem|magyar|nyelvtan|kornyezet|informatika)\w*"
_QUIT = r"(?:hagyjuk abba|fejezzuk be|befejez(?:ni|zuk|hetjuk)|abbahagy(?:ni|juk|hatjuk|hatnank))"
# "Ezt még nem tanultuk" and "elég nehéz ez a lecke" are part of a lesson, not its end.
_STOP = re.compile(
    rf"\beleg (?:volt |lesz |mara |most |ennyi )*(?:a |az |ebbol a )?(?:{_STUDY}|{_SUBJECT}bol\b)"
    rf"|\bvege (?:van )?(?:a |az )?(?:{_STUDY}|{_SUBJECT}nek\b)"
    rf"|\b{_QUIT} (?:most )?(?:a |az |ezt a )?(?:{_STUDY}|{_SUBJECT})|\b(?:{_STUDY}|{_SUBJECT}) {_QUIT}\b"
    r"|\bne (?:tanul|gyakorol)junk\b"
    r"|\bnem (?:akarok|szeretnek|akarunk|szeretnenk) (?:mar |tobbet |most |ma |tovabb )*(?:tanulni|gyakorolni)\b"
)
_NOT_STOP = re.compile(r"\b(?:ne|nem|nincs|sincs|mikor)(?: (?:akarom|akarjuk|szeretnem|szeretnenk|meg|most|van))?$")
# Whole utterances only: "hagyjuk abba" ends a lesson, "elég nehéz" does not.
_STOP_ALONE = re.compile(
    rf"(?:{_FILLER} )*(?:hagyjuk(?: abba)?|abbahagyhatjuk|abbahagynam|abba (?:akarom|szeretnem) hagyni|fejezzuk be|eleg(?: volt)?"
    rf"|eleg ennyi|ennyi eleg|(?:mara )eleg|csinaljunk mast|jatsszunk mast|mast szeretnek)(?: {_FILLER})*"
)


def _match(pattern, veto, words):
    return any(not veto.search(words[:m.start()].rstrip()) for m in pattern.finditer(words))


def starts(text):
    words = _words(text)
    return _match(_START, _NOT_START, words) or bool(_match(_HELP, _NOT_START, words) and find_subject(text))


def stops(text):
    words = _words(text)
    return bool(_STOP_ALONE.fullmatch(words)) or _match(_STOP, _NOT_STOP, words)


def asks_quiz(text):
    """ "Kérdezz ki a meséből!" is a lesson about a story, "mesélj a kvízről" is a story."""
    words = _words(text)
    return starts(text) and bool(re.search(rf"\b{_QUIZ}\b", words)) and "mesel" not in words
