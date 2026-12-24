"""ai-robot: how long a silence ends the turn in the streaming ASR.

Pure Python, no server imports, so it is unit-testable on its own (tests/test_asr_turn_end.py).

turn_end_wait() combines two things: what the words look like (classify) and the situation of the conversation
(core/kids/patience.py): a child who thinks about a riddle needs more time than one who chats.
  empty      - nothing heard yet (Azure lags ~0.7 s behind the audio)
  thinking   - "várj", "gondolkodom", "ööö", "várj, megszámolom" at the end: they go on
  command    - stop, volume, lamp, "mondd újra"
  vocative   - a name, optionally with a greeting ("Robi,", "szia Mikrobi"): they go on
  incomplete - ends in an article, a conjunction, an unfinished request or a usual beginning ("mesélj egy", "mondd, hogy", "szeretnék", "képzeld")
  complete   - anything else
"""
import re
from typing import Iterable, Tuple

# Every wait in ms, for all situations: the defaults. turn_end.waits in the configuration may override single ones, see tuned().
WAITS = {
    # What the conversation is about (patience.situation)
    "talk": 900,
    "yes_no": 800,       # the robot has asked a yes/no question, or offered another round
    "quiz": 1800,        # also a language round
    "riddle": 2500,      # also word guessing
    "lesson": 2500,      # a question of the learning mode, such as mental arithmetic
    "game": 2500,        # a move in memory or tic-tac-toe
    "tale": 2000,        # the robot asks something open inside a tale
    # What was said, whatever the situation
    "thinking": 4500,
    "command": 600,
    "no": 1200,          # a bare "nem" to a yes/no question
    "answer": 600,       # settled: the right answer, giving up, stop, asking for help (patience.settled)
    "guess": 1500,       # settled: a whole answer, only not the right one; never longer than the situation asks for
    "move": 900,         # settled: a complete move on the board
    # Never less than these, and never less than the situation asks for
    "empty": 1200,       # also a voice without words, "ööö"
    "incomplete": 1800,
    "vocative": 2000,
}

LIMITS = (300, 6000)  # ms, for a configured wait


def tuned(wanted) -> Tuple[dict, list]:
    """(WAITS with the configured ones instead, what was wrong with the others). A wrong one keeps its default."""
    waits, wrong = dict(WAITS), []
    if wanted is None:
        return waits, wrong
    if not isinstance(wanted, dict):
        return waits, ["waits is no mapping"]
    for name, ms in wanted.items():
        name = "no" if name is False else name  # YAML reads a bare no: as False.
        if name not in WAITS:
            wrong.append(f"unknown name {str(name)[:40]!r}")
        elif type(ms) not in (int, float) or not LIMITS[0] <= ms <= LIMITS[1]:  # A bool is no number here, and nan is in no range.
            wrong.append(f"{name} is not a number from {LIMITS[0]} to {LIMITS[1]}")
        else:
            waits[name] = round(ms)
    return waits, wrong


# Spoken commands and other short sentences that utils/humor.py does not take for a guess.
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
# "vagy" at the end is "you are", not "or", behind one of these: "hogy vagy", "hány éves vagy", "jól vagy"
_YOU_ARE = re.compile(rf"(?:^|.* )(?:(?:{'|'.join(sorted(QUESTION_WORDS))}|hogy)(?: \w+)?|jól|rosszul|ott|itt|éves|okos|ügyes|aranyos|kedves|vicces|fáradt|szomorú) vagy")
# Whole phrases that begin something. "van", "le" or "mit tudsz" alone are none, and "tudsz" and "talán" only with nothing before them.
_BEGINS = re.compile(r"(?:^|.* )(?:nekem van|és utána|és akkor|képzeld(?: el)?|(?:tudod|képzeld) mi történt|az úgy volt|mesélj nekem|kapcsold (?:le|fel))"
                     r"|(?:(?:na|hát|és|de|te|szia) )*(?:tudsz|talán)")
GREETINGS = {"szia", "szió", "helló", "hello", "hali", "halló", "hé", "hej", "figyelj", "figyi", "jó", "napot",
             "reggelt", "estét", "kedves", "te"}
DEFAULT_NAMES = ("robi", "mikrobi", "robika", "robot")

_WORD = re.compile(r"\w+")


def _words(text: str):
    return _WORD.findall(text.lower())


# "várj, megszámolom", "várj, megkérdezem anyát": what they do meanwhile. A number behind it would be the answer.
DOING = (r"(?:(?:meg)?számol(?:om|ok|juk|unk)|(?:ki|át)(?:találom|gondolom|számolom)"
         r"|(?:meg)?(?:kérdezem|nézem|keresem|hozom|mutatom)(?: (?:a|az|egy))?(?: (?!(?:öt|hat|hét|két)$)\w+t)?)")
_THINKING = re.compile(
    rf"(?:^|.* )(?<!\bne )várj(?:ál|atok|unk)? (?:(?:csak|egy|kicsit|picit|még|már|mindjárt|most|előbb) )*{DOING}"
    r"|(?:^|.* )(?<!\bne )(?:várj(?:ál|atok|unk)?|gondolko[dz](?:om|ok|unk|juk|jak|zak|junk|zunk|nom|ni)|pillanat(?:ot)?"
    r"|mindjárt (?:tudom|megvan|mondom|megmondom|kitalálom|rájövök)|ö{2,}h*m*|öh*m+|ő{2,}|h+m+|m{2,}|[eé]{2,}|izé)"
    r"(?: (?:csak|egy|kicsit|picit|még|már|na|hadd|robi|mikrobi|kérlek|légyszi))*"
    r"|(?:(?:na|jaj|de|még|várj) )*mindjárt")
_LAMP = r"(?:lámpá\w*|villany\w*|világítás\w*)"
_COMMAND = re.compile(
    r"állj(?: meg| le)?|álljál meg|stop|elég(?: lesz| volt)?|hagyd abba|fejezd be|cs[eö]nd(?: legyen)?"
    r"|(?:(?:legyél|légy|beszélj|egy|kicsit|még|sokkal) )*(?:hangosabb|halkabb)(?:an|ra)?"
    r"|(?:vedd|tekerd|állítsd) (?:le|fel|lejjebb|feljebb) (?:a )?hang(?:ot|erőt)|hang(?:ot|erőt) (?:le|fel|lejjebb|feljebb)"
    rf"|(?:kapcsol(?:d|j|jad)|olts(?:d|ad)?|gyújts(?:d|ad)?) (?:le|fel|el|be|ki|meg) (?:\w+ ){{0,3}}{_LAMP}"
    r"|(?:lámp(?:a|át)|villanyt?) (?:le|fel|el|be|ki)"
    r"|mond(?:d|jad) (?:(?:el|meg) )?(?:újra|még egyszer)|ismétel(?:d|jed) (?:meg|el)(?: (?:újra|még egyszer))?")
_POLITE = {"kérlek", "légyszi", "légyszíves"}


def classify(text: str, names: Iterable[str] = DEFAULT_NAMES) -> str:
    """'empty' | 'thinking' | 'vocative' | 'incomplete' | 'command' | 'complete'."""
    raw = (text or "").strip()
    words = _words(raw)
    if not words:
        return "empty"
    if "?" not in raw and _THINKING.fullmatch(" ".join(words)):
        return "thinking"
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
    if _COMMAND.fullmatch(" ".join(w for w in words if w not in names and w not in _POLITE)):
        return "command"
    asked = " ".join(w for w in words if w not in names)
    if "?" not in raw and _BEGINS.fullmatch(asked):
        return "incomplete"
    if len(words) <= 6 and raw.endswith(("?", "!")):
        return "complete"
    last = words[-1]
    if last == "vagy" and _YOU_ARE.fullmatch(asked):
        return "complete"
    if last in OPEN_WORDS or last in FILLERS or last in OPEN_VERBS or _HESITATION.fullmatch(last):
        return "incomplete"
    if last in QUESTION_WORDS and (len(words) == 1 or words[-2] in names):
        return "incomplete"
    if last == "meg" and (len(words) == 1 or words[-2] not in MEG_IMPERATIVES):
        return "incomplete"
    return "complete"


def turn_end_wait(text: str, situation: str = "talk", settled: str = "", names: Iterable[str] = DEFAULT_NAMES,
                  waits: dict = WAITS) -> Tuple[int, str]:
    """(silence in ms that ends the turn, kind). settled: "answer", "guess", "move" or "", see patience.settled()."""
    kind = classify(text, names)
    if settled == "move" or settled in ("answer", "guess") and kind == "complete":  # "B egy" is a cell although it ends in an article.
        kind = settled
    elif situation == "yes_no" and set(_words(text or "")) == {"nem"} and kind == "complete":
        kind = "no"
    wait = waits[situation if kind == "complete" else kind]
    if kind == "guess":
        return min(wait, waits[situation]), kind
    return max(wait, waits[situation]) if kind in ("empty", "incomplete", "vocative") else wait, kind
