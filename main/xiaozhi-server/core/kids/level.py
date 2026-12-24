"""Harder or easier for the rest of the conversation: "Nehezebbet!", "Valami könnyebbet kérek!"."""
import re

from core import kids
from core.utils.stop_phrases import fold

_ASKS = r"(?:legyen|johet|jojjon|kerek|kerunk|szeretnek|akarok|mondj|adj|kerdezz|valami|inkabb|lehetne)"
_WISHES = {step: re.compile(rf"\b(?:{given}|{_ASKS} (?:\w+ ){{0,3}}{plain}|{plain} (?:\w+ ){{0,2}}{_ASKS})\b") for step, given, plain in (
    (1, "nehezebb(?:et|eket)|nehezet", "nehez(?:ebb)?"), (-1, "konnyebb(?:et|eket)|konnyut", "konny(?:u|ebb)"))}
_NOT = re.compile(r"\b(?:ne|nem|se|sem|volt|lett|tul)\b")


def wanted(text):
    """1 for harder, -1 for easier, 0 when the sentence asks for neither, or takes it back."""
    clauses = [fold(clause) for clause in re.split(r"[.,!?;:…]+", text)]
    if {"nem", "vagy", "vagy nem"} & set(clauses):
        return 0
    steps = {step for clause in clauses if not _NOT.search(clause) for step, wish in _WISHES.items() if wish.search(clause)}
    return steps.pop() if len(steps) == 1 else 0


GROWN = 2  # steps from the first band, which an unknown age gets, to 10-13
_LITTLE = r"(?:ovis|ovodas|babas|dedos|(?:kis)?gyerekes)(?:[aeo]?t|[ae]k|[ae]k[ae]t)?(?: szintut?)?"
_SMALL = re.compile(rf"\b(?:ne|nem|semmi)(?: (?:a|az|is|mar|legyen|kell|kerek|kerunk|ilyen|olyan|tul|nagyon|annyira|ennyire|valami))* "
                    rf"(?:{_LITTLE}|(?:ovis|ovodas|baba|kicsi|(?:kis)?gyerek)(?:[aeo]?k)?n[ae]k)\b"
                    rf"|\bnem vagy(?:ok|unk) (?:(?:mar|en|mi|egy) )*(?:ovis|ovodas|(?:kis)?gyerek)(?:[oe]k)?\b|\btul {_LITTLE}\b|\b(?<!ne )(?<!nem )felnottes(?:et)?\b")
_STATES = re.compile(r"(?:nem|tul) .*(?:s|[oae]k)|felnottes")  # what somebody is, not what is wanted: "ovisat"
_OWN_WORDS = re.compile(r"\b(?:nem vagy(?:ok|unk)|legyen|kell)\b")


def _of_another(before, found):
    """Whether such words tell about somebody else, by what stands before them: "A tesóm nem ovis!", "Marci nem ovis!", "A tesómnak ne ovisat!"."""
    from core.kids import first_names, listener

    said = re.split(r"\b(?:de|mert|hogy|es)\b", before)[-1]
    others = [word for word in said.split() if word == "o" or listener._OTHER.fullmatch(word) 
              or any(name not in listener._NO_NAMES and first_names.is_name(name) for name in (word, re.sub(r"n[ae]k$", "", word)))]
    if _STATES.fullmatch(found) and not _OWN_WORDS.search(found):
        return bool(others) and not re.search(r"\b(?:szerint|vagyok|en)\b", said)
    return any(re.search(r"n[ae]k$", word) for word in others)


def not_small(text):
    """The words that say it must not be for little ones: "Ne ovisat!", "Nem vagyok kisgyerek!". Not "Nem vagyok baba": a child of four says that, too."""
    return " ".join(found[0] for clause in map(fold, re.split(r"[.,!?;:…]+", text)) for found in _SMALL.finditer(clause)
                    if not _of_another(clause[:found.start()], found[0])
                    and not (found[0].startswith("felnottes") and re.search(r"\b(?:ne|nem|se|sem)\b", clause[:found.start()])))  # "Ne legyen túl felnőttes!"


def without_small(words):
    """Folded words of a request without such a remark."""
    return re.sub(r" de$", "", _SMALL.sub("", words).strip())


def compares(text):
    """Whether it asks for easier or harder than the last one ("könnyebbet"), not just for something easy ("könnyűt")."""
    return re.search(r"\b(?:konnyebb|nehezebb)", fold(text)) is not None


_STRENGTHS = ("4-6", "7-9", "10-13")  # of the board games: 14-16 plays like 10-13


def strength(band, steps):
    """How hard a board game is for this band after so many steps, as a place in _STRENGTHS."""
    own = _STRENGTHS.index(band["id"]) if band["id"] in _STRENGTHS else len(_STRENGTHS) - 1
    return max(0, min(len(_STRENGTHS) - 1, own + steps))


def on_board(band, steps):
    """The band a board game takes its strength from."""
    at = strength(band, steps)
    return band if at == strength(band, 0) else next(b for b in kids.data()["bands"] if b["id"] == _STRENGTHS[at])


def beyond(band, steps):
    """Whether so many places further is past the last band: the quiz has hard questions for that."""
    bands = kids.data()["bands"]
    return bands.index(band) + steps >= len(bands)


def move(band, steps):
    """The band so many places further, within the bands there are."""
    bands = kids.data()["bands"]
    return bands[max(0, min(len(bands) - 1, bands.index(band) + steps))]
