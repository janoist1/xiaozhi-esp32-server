"""Curated Hungarian humor and bounded, device-local playback history."""

import json
import logging
import random
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from weakref import WeakValueDictionary

from core import kids
from core.agent_policy import HUMOR_TOOLS
from core.kids import wish
from core.kids.lines import Lines, of as lines_of
from core.providers.asr import turn_end
from core.utils import story_mode
from core.utils.exit_phrases import is_exit_phrase
from core.utils.stop_phrases import DEFAULT_STOP_PHRASES, fold

log = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parents[2] / "config/assets/humor"
CATEGORIES = {
    "jokes": ["animals", "school", "family", "wordplay", "food", "robot_tech", "everyday",
              "silly", "nature", "sports_music"],
    "riddles": ["animals", "nature", "household", "body", "food", "objects", "wordplay",
                "logic", "weather_seasons", "people_jobs"],
}
_SEARCH_FIELDS = {"jokes": ("setup", "punchline"), "riddles": ("question", "answer")}
_lock = threading.Lock()
_MAX_DEVICES = 128
_MAX_HISTORY_BYTES = 8_000_000
_MAX_LISTS = 20
_MAX_KEY = 128
_JUST_TOLD = 20  # So many riddles later one about the same topic may come again.
_LAST_FIRST_RIDDLE = 250  # The public demo and robots without the children's modes keep the first catalogue.
_RIDDLE_IDLE_SECONDS = 180  # Children think slowly, and playback counts too.
_TALK_SECONDS = 600  # Talk between two moves keeps a game open, but not longer than this after the last move.
_PAUSE_SECONDS = 45  # After this long a silence the rules are said again.
_QUOTES = re.compile("[\"'„“”‚‘’«»‹›]")
_INFINITIVE = r"(?:mondani|meselni|feladni|feltenni)"
_POSTPOSED = rf"(?:kerek|szeretnek|mondanal|meselnel|mondj|meselj|(?:tudsz|tudnal) {_INFINITIVE})"
_REQUEST = re.compile(
    r"(?:(?:mondj|meselj(?: el)?|kerek|szeretnek|adj fel|tegyel fel|felteszel|jatsszunk|mondanal|meselnel|"
    rf"(?P<modal>tudsz|tudnal)(?: {_INFINITIVE})?) )?"
    r"(?:meg )?(?:egy )?(?:(?:jo|rovid|konnyu|nehez|(?P<kind>\w+os|\w+es)) )?"
    r"(?:(?P<joke>viccet|vicceket|poent|valami vicceset)|talalost|talalos ?kerdest|rejtvenyt|fejtorot)"
    rf"(?(modal)(?: {_INFINITIVE})?|(?: {_POSTPOSED})?)"
    r"(?: (?:az? (?:\w+ )?)?(?P<about>\w+)rol)?"  # A trailing topic ends in -ról/-ről.
)
_THANKS = re.compile(r"\b(?:koszonom|koszi)\b")
_POLITE = re.compile(r"\b(?:kerlek(?: szepen)?|(?<=kerek )szepen|legyszi(?:ves)?|legy ?szives|mikrobi|robi|nekem)\b")
_AGAIN = re.compile(r"(?:(?:mondj|kerek) )?(?:meg egyet|(?:egy )?masikat)(?: kerek)?")
OFFER_YES = frozenset({"igen", "kerek", "jo", "persze"})
HINT_REPLY = re.compile(r"(igen|nem) kerek(?: (?:egy )?(?:kis )?(?:tippet|segitseget))?")
OFFER_NO = frozenset({"nem", "nem kerek", "ne aruld el"})
_GIVE_UP = re.compile(
    r"feladom|nem tudom|mi a megfejtes|mi a valasz|"
    r"(?:(?:feladom|nem tudom) )?(?:mondd meg|aruld el)(?: a (?:megfejtest|valaszt))?"
)
_HINT = re.compile(
    r"(?:sugj(?:al)?|segits(?:el)?)(?: egy kicsit)?|segitseg|(?:kerek|adj) (?:egy )?(?:kis )?(?:tippet|segitseget)|"
    r"(?:egy )?(?:kis )?(?:tippet|segitseget) kerek"
)
_REPEAT = re.compile(
    r"fejtsd meg|mi volt a kerdes|mit (?:is )?mondtal(?: az elobb)?|hogy is volt a kerdes|"
    r"(?:(?:mondd(?: el)?|mondanad) (?:ujra|meg egyszer)|ismeteld (?:meg|el)|(?:el|meg)ismetelned)"
    r"(?: a (?:talalos )?kerdest)?"
)
_CLUE_FILLERS = frozenset(fold(w) for w in (
    *turn_end.OPEN_WORDS, *turn_end.QUESTION_WORDS, "én", "te", "ez", "is", "meg", "van", "nem", "sem",
))
_GUESS_PREFIX = re.compile(r"^(?:(?:a|az|egy|ez|szerintem|talan|biztos|hat|tippem|valasz|megfejtes)(?: |$))+")
_GUESS_CUE = re.compile(r"\b(?:szerintem|talan|biztos|tippem|valasz|megfejtes|lehet)\b")
# Use the ASR command vocabulary even when punctuation or accents were lost.
_COMMANDS = frozenset(fold(p) for p in (*DEFAULT_STOP_PHRASES, *turn_end.QUICK_PHRASES, "csönd"))
_COMMAND_WORDS = frozenset(word for phrase in (
    *_COMMANDS, *turn_end.OPEN_VERBS, *turn_end.MEG_IMPERATIVES,
    "kérek hagyjuk lassan gyorsan hang hangot némán feljebb lejjebb számot következő előző",
) for word in fold(phrase).split())
_NON_GUESS_WORDS = _COMMAND_WORDS.union(word for phrase in (
    *OFFER_YES, *turn_end.DEFAULT_NAMES, *turn_end.GREETINGS, *turn_end.QUESTION_WORDS, *turn_end.OPEN_WORDS,
    "ne nem se sem soha sose nincs sincs semmi vagyok van vannak volt lesz mennyibe kérlek légyszi",
    "tudsz fel le be még másik másikat újra tovább rendben vége alvás ébresztő éjszakát kell micsoda pápá",
) for word in fold(phrase).split())
# Also catch unaccented ASR and inflected forms of control and activity names.
_CONTROL = re.compile(
    r"\b(?:mese|tortenet|sztori|szunet|tempo|normal|figyelj|megallas|leall|befejez|"
    r"zene|dal|muzsika|lejatsz|jatssz|jatsz|atugras|ismetles|(?:be|ki)kapcsol|"
    r"hanger|hangos|halk|nemit|mikrofon|fenyero|lassabb|gyorsabb|"
    r"vicc|poen|talalos|rejtveny|fejtoro|nevettess|tipp|segits|ebred|alud|pihen)"
)
_TOPIC = re.compile(
    r"\b(?:mai?\b|holnap|tegnap|reggel|delutan|este\b|hetvege|heti?\b|"
    r"idojaras|ido(?:pont|t|ben)?\b|ora\b|perc\b|datum|naptar|"
    r"homerseklet|elorejelzes|csapadek|menetrend|vonat|indulas|busz|villamos|metro|lampa|villany|kamera)"
)
# Words around a sure answer: "Könnyű, katica!", "Te egy katica vagy!".
_GUESS_FILLERS = frozenset(fold(word) for word in (
    "a az egy ez ezek én te ő is hát na ja ó jaj igen jó oké persze naná akkor már most csak biztos biztosan "
    "szerintem talán tuti tudom megvan könnyű egyszerű vagy vagyok lesz lehet hogy gondolok gondolom "
    "azt mondtam tippelek tippem válasz válaszom megfejtés megoldás robi mikrobi"
).split())
_QUESTION = frozenset(fold(word) for word in turn_end.QUESTION_WORDS)
# The child is still thinking: "Várj, gondolkodom" or a bare "Jó".
_WAIT = frozenset(fold(word) for word in "várj várjál jó nem oké igen persze gondolkodom gondolkozom".split())
_WAIT_FILLERS = _WAIT | {"na", "hat", "hm", "meg", "egy", "kicsit", "csak", "pillanat", "mar", "most",
                         "koszonom", "koszi"}
_BARE = frozenset({"igen", "nem", "jo", "oke", "ok", "persze", "aha"})
_HESITATION = re.compile(r"\b(?:ö{2,}h*m*|öh*m+|h+m+|m{2,}|[eé]{2,}|izé)\b[\s,.…?!-]*", re.I)
# These end a game at once. Anything else that it does not understand may go to the model while the game stays open.
_STOPS = frozenset(fold(p) for p in (*DEFAULT_STOP_PHRASES, "csend", "csönd"))
_LEAVES = re.compile(r"(?:(?:na|jo|akkor|en|hat|most|mar|inkabb) )*(?:hagyjuk(?: abba)?|abbahagyjuk|abbahagyom|fejezzuk be|kilepes|kilepek|kilepni|lepj(?:unk)? ki)"
                     r"(?: (?:most|mar|a jatekbol|a jatekot))*")
_KEEP_GOING = frozenset({"ne aruld el", "ne mondd meg", "nem adom fel"})
_UNSURE = re.compile(r"\b(?:nem tudom|fogalmam sincs|(?:hogy )?mi (?:is )?(?:az|ez|lehet)(?: ez| az)?)\b")
_ANSWER_TALK = re.compile(r"\b(?:szerintem|tippem|valasz\w*|megfejtes\w*)\b")
_RIDDLE_TALK = re.compile(r"\b(?:talalos|rejtveny|fejtoro)\w*")
_DECLINES = re.compile(r"\b(?:nem (?:kerek|kerunk|akarok|akarom|kell)|unom|unalmas\w*)\b")
# Command vocabulary that is also ordinary in a guess or in thinking aloud.
_WEAK_COMMAND_WORDS = _WAIT | {"a", "be", "el", "hang", "jon", "lesz", "meg", "mi", "mikrobi", "robi",
                               "koszonom", "koszi"}
# "Piros katica" or "pöttyös katica" still names the answer.
_ADJECTIVE = re.compile(
    r"kis|pici|picike|kicsi|kicsike|apro|nagy|hosszu|rovid|gyors|lassu|puha|meleg|hideg|oreg|fiatal|"
    r"szep|gyonyoru|cuki|vidam|boldog|feher|fekete|sarga|kek|zold|barna|szurke|lila|rozsaszin|\w{3,}(?:os|es)")
_NEW_RIDDLE = re.compile(r"\b(?:mond(?:j|asz|anal)|mesel(?:j|sz|nel)|masik|uj)\b")
_FEELING = re.compile(r"\b(?:faj|fazom|felek|ehes|szomjas|almos|faradt|szomoru|beteg|pisil\w*|kakil\w*)\b")
# "Szeretem a fagyit" or "Foci az iskolában" is small talk, unlike "Nem értem".
_STATEMENT = re.compile(
    r"\b(?!(?:meg)?ert|hallottam|mondtam|gondol)\w{2,}(?:tam|tem|unk|juk|[ae]tok|etek|[oe]gok|egek|ik|b[ae]n)\b")
_YOU_VERBS = ("d", "sz", "ik", "ni", "tok", "tek")
_MAX_REPLY_WORDS = 6
_SMALL_TALK = frozenset({"papa", "szia", "szio", "hello", "micsoda"})
_IMPERATIVE_ENDINGS = ("j", "zz", "ss", "ts", "jal", "jel", "sd", "zd", "dd", "ld", "rd", "gd", "bd", "junk")
_VERB_ENDINGS = (
    *_IMPERATIVE_ENDINGS, "d", "sz", "unk", "ni", "nek", "nal", "nel",
    "nam", "nem", "anak", "enek", "atok", "etek", "ik", "om", "em", "jon", "jen", "juk",
)


@dataclass(frozen=True)
class Riddle:
    item: dict = field(repr=False)
    started: float
    hints_given: int = 0
    misses: int = 0
    last_move: float | None = None
    asked_give_up: bool = False
    no_reveal_turns: int = 0
    unclear: int = 0  # Consecutive replies that were not understood.
    asked_hint: bool = False
    hesitated: bool = False
    talked: bool = field(default=False, compare=False)  # The model had the last word, so a bare "Igen" answers it.
    talked_at: float | None = field(default=None, compare=False)
    reminded: bool = field(default=False, compare=False)  # how to go on was said in this riddle
    missed: str = field(default="", compare=False, repr=False)  # the last wrong guess
    lines: Lines = field(default_factory=Lines, compare=False, repr=False)

    @property
    def expired(self):
        return self.expired_at(time.monotonic())

    def expired_at(self, now):
        return idle(self, now) >= _RIDDLE_IDLE_SECONDS


def idle(game, now):
    """Seconds since the last move, or since the model last talked about the open game."""
    since = game.started if game.last_move is None else game.last_move
    if game.talked_at is not None:
        since = max(since, min(game.talked_at, since + _TALK_SECONDS))
    return now - since


def _transcript(text):
    if isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            text = json.loads(text).get("content", "")
        except (ValueError, RecursionError):
            return ""
    return text if isinstance(text, str) else ""


def without_hesitation(text):
    """"Öö... két meg négy?" is "két meg négy?". Empty when nothing else was said."""
    said = _HESITATION.sub("", text).strip()
    return said if re.search(r"\w", said) else ""


def ended(words):
    return words in _STOPS or is_exit_phrase(words) or bool(_LEAVES.fullmatch(words))


def paused(game):
    """The child was silent for long, and may have forgotten how to go on."""
    return time.monotonic() - (game.started if game.last_move is None else game.last_move) >= _PAUSE_SECONDS


def request_words(text):
    # Folding punctuation would turn quoted speech into a direct request.
    if _QUOTES.search(text):
        return ""
    return " ".join(_POLITE.sub("", fold(text)).split())


def offer_reply(words):
    """Reduce "Nem, köszönöm" to a plain reply to an offer."""
    return " ".join(_THANKS.sub("", words).split())


def wants_hint(words):
    """Accept a hint offer. "Nem tudom" asks for help here and never gives up."""
    return words in OFFER_YES or bool(_UNSURE.fullmatch(words))


def _requested_tool(words, previous=None):
    """Match requests, including short accusative requests, never a topic mention."""
    if re.search(r"\b(?:ne|nem|se|sem|soha)\b", words):
        return None
    words = wish.short(words)
    if words in ("nevettess meg", "viccelj"):
        return "tell_joke"
    match = _REQUEST.fullmatch(words)
    if match:
        return "tell_joke" if match["joke"] else "get_riddle"
    if wish.asks(words, wish.NAMES[wish.JOKE], play=False, tell=True):
        return "tell_joke"
    if wish.asks(words, wish.NAMES[wish.RIDDLE], tell=True):
        return "get_riddle"
    if previous in HUMOR_TOOLS and _AGAIN.fullmatch(words):
        return previous
    return None


def requested_tool(text, previous=None):
    """Return the requested activity, with optional context for 'one more'."""
    return _requested_tool(request_words(_transcript(text)), previous)


_ANYTHING = frozenset("valami barmi akarmi minden mindenfele ilyesmi ez az mas".split())


def topic_of(text):
    """What a plain request wants the riddle to be about, or "". An adjective counts only when there is such a riddle: "vicces" names no topic."""
    for part in (text, *re.split(r"[.,!?;:…]+", text)):
        match = _REQUEST.fullmatch(wish.short(request_words(part)))
        if match and match["about"] and match["about"] not in _ANYTHING:
            return match["about"]
        if match and match["kind"] and known_topic(match["kind"]):
            return match["kind"]
    return ""


def known_topic(topic):
    return any(_is_about(item, topic) for item in _catalog("riddles"))


def listener_age(conn, speaker):
    # Profiles can be passively enrolled by name. There is no admin-verified
    # profile-to-member link, even for a sure match and an admin-verified age.
    return 4


def _text(value):
    return isinstance(value, str) and bool(value.strip().encode("utf-8"))


def validate(kind, data):
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1
            or not isinstance(data.get("items"), list) or not data["items"]):
        raise ValueError("Expected a nonempty version 1 catalog")
    arrays = ("topics", "accept", "hints") if kind == "riddles" else ("topics",)
    ids = set()
    for index, item in enumerate(data["items"]):
        if (not isinstance(item, dict)
                or not all(_text(item.get(k)) for k in ("id", *_SEARCH_FIELDS[kind]))
                or (kind == "riddles" and not _text(item.get("explanation")))
                or item["id"] in ids or item.get("category") not in CATEGORIES[kind]
                or type(item.get("min_age")) is not int or item["min_age"] not in (4, 7, 10, 14)
                or type(item.get("quality")) is not int or not 6 <= item["quality"] <= 10):
            raise ValueError(f"Invalid or duplicate item at index {index}")
        ids.add(item["id"])
        for key in arrays:
            if not isinstance(item.get(key), list) or not all(map(_text, item[key])):
                raise ValueError(f"Invalid {key} at index {index}")
        if kind == "riddles" and (len(item["hints"]) != 2 or type(item.get("difficulty")) is not int
                                  or item["difficulty"] not in (1, 2, 3)):
            raise ValueError(f"Invalid hints or difficulty at index {index}")
    return data["items"]


@lru_cache(maxsize=2)
def _catalog(kind):
    path = ASSETS / f"{kind}_hu.json"
    try:
        items = validate(kind, json.loads(path.read_text(encoding="utf-8")))
        if kind == "riddles":
            from core.kids import library

            items = [item for item in items if library.usable(item)]
        for item in items:
            terms = [*item["topics"], *(item[k] for k in _SEARCH_FIELDS[kind])]
            item["_search"] = "\n".join(map(fold, terms))
        return items
    except (OSError, ValueError, RecursionError) as exc:
        log.error("Cannot load %s: %s", path.name, exc)
        return []


# "kutyák", "kutyás", "kutyásat", "kutyákról" beside "kutya"
_TOPIC_END = re.compile(r"(?:[aeo]?k)?(?:[aeo]?s)?(?:[aeo]?k)?(?:[aeo]?t)?(?:rol)?")


def _is_about(riddle, topic):
    """Whether the answer or a topic of the riddle names it. Its question does not count: "kutya bajom" is about no dog."""
    words = set(fold(" ".join((riddle["answer"], *riddle["accept"], *riddle["topics"]))).split()) - _GUESS_FILLERS
    return any(_same_topic(asked, word) for asked in fold(topic).split() if asked not in _GUESS_FILLERS
               for word in (*words, *(("allat",) if riddle["category"] == "animals" else ())))


def _same_topic(asked, word):
    """The same but for the ending, or a longer word that begins with a long one: "karácsony" and "karácsonyfa", not "hal" and "háló"."""
    short, long = sorted((asked, word), key=len)
    return short == long or long.startswith(short) and (len(short) > 2 and bool(_TOPIC_END.fullmatch(long[len(short):])) or len(asked) > 4 and short == asked)


def _pool(items, category, age, topic, difficulty):
    age = 4 if age is None else age
    if type(age) is not int or (difficulty is not None and type(difficulty) is not int):
        return [], False
    eligible = [i for i in items if i["min_age"] <= age
                and (difficulty is None or i.get("difficulty") == difficulty)]
    matching = [i for i in eligible if category is None or i["category"] == category]
    term = fold(topic) if isinstance(topic, str) else ""
    if term:
        prefix = re.compile(r"\b" + re.escape(term))
        hits = [i for i in matching if (_is_about(i, topic) if "answer" in i else prefix.search(i["_search"]))]
        if hits:
            return hits, False
    if matching:
        return matching, bool(term)
    return eligible, True


def _guess_words(text):
    words = _GUESS_PREFIX.sub("", fold(text))
    return re.sub(r" (?:lehet|szerintem)$", "", words)


def correct_guess(item, guess):
    words = _guess_words(guess)
    if not words or ("," in guess and sum(bool(_guess_words(part)) for part in guess.split(",")) > 1):
        return False
    return any(words == _guess_words(v) for v in (item["answer"], *item["accept"]))


def _spoken(text):
    return re.findall(r"\w+", unicodedata.normalize("NFC", text).lower())


def _is_answer(word, answer):
    """Allow the endings a guess takes, as in "katicát" or "katicára gondolok".

    Accents tell "tevét" from "tévét". A transcript without any accents still counts.
    """
    forms = {answer}
    if len(answer) >= 4:
        stem = answer[:-1] + {"a": "á", "e": "é"}.get(answer[-1], answer[-1])
        forms |= {stem + ending for ending in ("t", "ot", "at", "et", "öt", "ra", "re")}
    return word in forms or (word.isascii() and word in map(fold, forms))


@lru_cache(maxsize=1024)
def _own_forms(noun):
    """"kutyám", "kutyád", "kutyánk" of "kutya". Not "villám", the answer of another riddle. "akasztom" is a verb, so "akasztóm" needs its accents."""
    if len(noun) < 4:
        return frozenset()  # "várunk" waits, "állunk" stands.
    if noun[-1] in "aáeéiíoóöőuúüű":
        stem = noun[:-1] + {"a": "á", "e": "é"}.get(noun[-1], noun[-1])
        forms = {stem + ending for ending in ("m", "d", "nk")}
    else:
        forms = {noun + ending for ending in ("am", "om", "em", "öm", "ad", "od", "ed", "öd", "unk", "ünk")}
    forms = {form for form in forms if fold(form) not in riddle_answers()}
    return frozenset(forms if noun[-1] in "óő" else forms | set(map(fold, forms)))


def _is_noun(item):
    return item["answer"].lower().startswith(("a ", "az "))  # "hallgatom" is no form of a noun.


def names_answer(item, text):
    """Find an answer inside a natural reply such as "Könnyű, katica!" or "Te egy katica vagy!"."""
    said = _spoken(text)
    # Prefer "fehér gólya" to "gólya", which would leave "fehér" unexplained.
    answers = [_spoken(v)[-len(_guess_words(v).split()):] for v in (item["answer"], *item["accept"]) if _guess_words(v)]
    for answer in sorted(answers, key=len, reverse=True):
        if (_QUESTION | _GUESS_FILLERS).issuperset(map(fold, answer)):
            continue  # The note "mi" is also the question "what".
        for start in range(len(said) - len(answer) + 1):
            end = start + len(answer)
            if (all(word == part or word == fold(part) for word, part in zip(said[start:end - 1], answer))
                    and (_is_answer(said[end - 1], answer[-1]) or _is_noun(item) and said[end - 1] in _own_forms(answer[-1]))):
                return [*map(fold, said[:start])], [*map(fold, said[end:])]
    return None


def _answers(item, text):
    """Accept an answer surrounded by filler, never a negated answer, a choice or a list."""
    if correct_guess(item, text):
        return True
    # A question such as "Te egy katica vagy?" may be about the robot.
    if _QUOTES.search(text) or "?" in text or text.rstrip().endswith(("…", "...")):
        return False
    # Punctuation separates "Könnyű, katica!" from the list "Teknős, katica".
    named = set()
    for part in re.split(r"[,;:.!?]+", text):
        found = names_answer(item, part)
        before, after = found or (fold(part).split(), [])
        while found and before and _ADJECTIVE.fullmatch(before[-1]):
            before = before[:-1]
        # A trailing "vagy" can mean "you are". Elsewhere it offers a choice.
        # A bare "Katica vagy" is unfinished.
        copula = after[-1:] == ["vagy"] and ("egy" in before or "te" in before)
        if "vagy" in before or "vagy" in after[:-1] or (after[-1:] == ["vagy"] and not copula):
            return False
        if not _GUESS_FILLERS.issuperset([*before, *after]):
            return False
        if found:
            named.add(" ".join(fold(part).split()[len(found[0]):]))
    return len(named) == 1  # Two different answers are a list. An excited repeat is not.


def _sound(words):
    return "".join(words).replace("ly", "j")


def sounds_like(answer, text):
    """The answer alone, written as one word or with the other letter for the same sound: "Adagáj" is "a dagály". No guessing beyond that."""
    if re.search(r"[,?…]|\.\.", text) or not re.search(r"\w", text):
        return False
    core, said = _spoken(answer), _spoken(text)
    while len(core) > 1 and core[0] in ("a", "az", "egy"):
        core = core[1:]
    if len(said) > len(core) + (said[0] in ("a", "az", "egy")):
        return False  # Only joined words, not "Kati ca".
    core = _sound(core)
    return len(core) >= 5 and _sound(said) in {article + core for article in ("", "a", "az", "egy")}


def _near_answer(item, text, least=0.6):
    """Ask again after a likely mishearing such as "Katika". "Villa" also resembles "villám"."""
    guess = _guess_words(text)
    return any(SequenceMatcher(None, guess, _guess_words(v)).ratio() >= least
               for v in (item["answer"], *item["accept"]))


_NUMBER_TALK = frozenset("perc percig perce alatt forint forintba kerul nap napig napon ho honap ev darab eves evente mind szerintem talan hat az a lesz".split()) - {"eves"}


def _number_guess(item, words):
    """True or False for "öt perc alatt" when the answer is a number, None when no single number was said."""
    from core.kids.listener import numeral

    wanted = {n for w in _guess_words(item["answer"]).split() if (n := numeral(w))}
    said = words.split()
    if len(wanted) != 1 or len(said) > _MAX_REPLY_WORDS or {"nem", "ne", "se", "kerek", "vagy"}.intersection(said):
        return None
    numbers = {n for w in said if (n := numeral(w))}
    known = {w for form in (item["answer"], *item["accept"]) for w in _guess_words(form).split()} | _GUESS_FILLERS | _NUMBER_TALK
    if any(numeral(w) is None and w not in known for w in said):
        return None  # "Állíts be öt perces időzítőt!" only mentions the number.
    return numbers == wanted if len(numbers) == 1 else None


def _bare_reply(words):
    words = set(offer_reply(words).split())
    return bool(words & _BARE) and words <= _BARE | {"na", "hat", "akkor", "robi", "mikrobi"}


def _waits(words):
    if words in _KEEP_GOING:
        return True
    words = set(words.split())
    return bool(words & _WAIT) and words <= _WAIT_FILLERS


# "Várj!" may arrive clipped, as "Vár!", the answer of a riddle. With an article ("A vár!", "Egy vár!") it is a guess.
_WAIT_SOUND = r"(?:var(?:j(?:a|al|unk|atok)?)?|gondolko\w+|mindjart|(?:(?:egy|fel) )?(?:pillanat|perc)(?:ot|et)?)"
_BESIDE_WAIT = "na|hat|jaj|csak|meg|most"
_MAY_WAIT = re.compile(rf"(?:(?:{_BESIDE_WAIT}) )*{_WAIT_SOUND}(?: (?:{_WAIT_SOUND}|{_BESIDE_WAIT}|egy|kicsit))*")


def may_wait(text):
    """Whether these words sound like nothing but a request to wait. Only as the answer of the open question are they a guess."""
    return bool(_MAY_WAIT.fullmatch(fold(text)))


def _is_question(text, words):
    """Tell "Ki vagy?" or "Hány éves vagy?" from "Nem tudom, mi az" and "Az egy pók?"."""
    said = words.split()
    content = [word for word in _UNSURE.sub("", words).split() if word not in _GUESS_FILLERS]
    if not content and "vagy" not in said:
        return False
    if _QUESTION.intersection(said) or re.match(r"hogy (?!mi\b)", words):
        return not _ANSWER_TALK.search(words)
    if not text.rstrip().endswith("?") or _GUESS_CUE.search(words):
        return False
    return (len(content) > 3 or "van" in content or (said[-1:] == ["vagy"] and "egy" not in said)
            or (len(content) > 1 and content[0].endswith(_YOU_VERBS))
            or any(word.endswith(("sz", "ik")) or word in ("szereted", "ismered") for word in content))


def _leaves_game(item, text):
    """Commands, questions, everyday topics and long unrelated speech end the game."""
    words = fold(text)
    named, near = names_answer(item, text), _near_answer(item, text)
    # The answer itself can be a topic: "Nem a vonat" is still about the train riddle.
    rest = " ".join([*named[0], *named[1]]) if named else words
    said = rest.split()
    riddle_talk = _RIDDLE_TALK.search(words)
    if (_QUOTES.search(text) or is_exit_phrase(words)
            # "Még" alone continues a story, but not in "Nem tudom, még gondolkodom".
            or (story_mode.is_story_control(text) and not _UNSURE.search(words))
            or _CONTROL.search(_RIDDLE_TALK.sub("", rest)) or _DECLINES.search(words) or _FEELING.search(rest)
            or (_COMMAND_WORDS - _WEAK_COMMAND_WORDS | _SMALL_TALK).intersection(said)
            or (_TOPIC.search(rest) and not _GUESS_CUE.search(words))
            or (riddle_talk and _NEW_RIDDLE.search(words))
            # Short nouns such as "tej" and "hold" look like imperatives too.
            or (not near and len(said) > 1 and len(said[0]) > 3 and said[0].endswith(_IMPERATIVE_ENDINGS))
            or (not near and len(said) == 1 and len(rest) > 4
                and rest.endswith(("lj", "rj", "junk", "zz", "dd", "sd", "zd")))):
        return True
    if riddle_talk:
        return False
    if _is_question(text, rest):
        return True
    if not _GUESS_CUE.search(words) and not _UNSURE.search(words) and len(words.split()) > 1:
        if _STATEMENT.search(rest) or ("vagyok" in said and "egy" not in said):
            return True
    if near:
        return False
    return not named and len(said) > _MAX_REPLY_WORDS and not (_ANSWER_TALK.search(words) or _UNSURE.search(words))


def _short_guess(text):
    # During a live riddle a lone noun like "Lámpa!" or "Anna" is ambiguous.
    # Count it as a guess, invite a retry and stop guessing after a minute of inactivity.
    # Exact answers already matched. Count "ez" and "az" in uncued comments like "Ez unalmas".
    folded = fold(text)
    if not _GUESS_CUE.search(folded) and not re.fullmatch(r"(?:(?:a|egy|hat) )*\w+", folded):
        return False
    guess = _guess_words(text)
    words = guess.split()
    if not 1 <= len(words) <= 3 or "," in text or _NON_GUESS_WORDS.intersection(words):
        return False
    if story_mode.is_story_control(text) or _CONTROL.search(guess):
        return False
    if len(words) > 1 and _TOPIC.search(guess):
        return False
    return not any(is_exit_phrase(word) or word.endswith(_VERB_ENDINGS) for word in words)


def _sure_guess(words):
    said = words.split()
    return 1 <= len(said) <= _MAX_REPLY_WORDS and not (_NON_GUESS_WORDS - _GUESS_FILLERS).intersection(said) and not _DECLINES.search(words)


def _asks_help(text):
    """Whether it ends with a wish for a hint, as in "Piac? Az öt betű... Kérek egy segítséget!"."""
    said = [part for part in re.split(r"[.,!?;:…]+", text) if fold(part)]
    return len(said) > 1 and bool(_HINT.fullmatch(request_words(said[-1])))


_CALLS = frozenset("gyere haha hihi hehe hopp jee juhu siess varj".split())  # "Gyere, gyere!"


def _said_twice(text):
    """The word in "Cinege! Azt mondtam, hogy cinege!", or None."""
    said = [word for word in _spoken(text) if fold(word) not in _GUESS_FILLERS]
    return said[0] if len(said) > 1 and len(set(said)) == 1 and "?" not in text and _short_guess(said[0]) and fold(said[0]) not in _CALLS else None


@dataclass(frozen=True)
class RiddleMove:
    action: str
    text: str = ""
    game: Riddle | None = None
    talk: bool = False  # Not understood, or no answer at all: the model may take it, and the game stays open.


def _own_words(item):
    """The riddle's own words and the small ones around a guess: neither is another guess."""
    return _GUESS_FILLERS | _QUESTION | _WAIT_FILLERS | set(fold(" ".join((item["question"], *item["hints"]))).split())


def _only_answer(item, text):
    """The answer after its own beginning or the riddle's words: "Ma, ma, a mamát!"."""
    begins = tuple(fold(answer).split()[-1] for answer in (item["answer"], *item["accept"]))
    beside = [part for part in re.split(r"[.,!?…]+", text) if not _answers(item, part)]
    others = [word for part in beside for word in fold(part).split()]
    from core.kids import remarks

    return not any(map(remarks.doubts, beside)) and bool(_answer_beside(item, text)) and all(word in _own_words(item) or any(answer.startswith(word) for answer in begins) for word in others)


_NAMED_THINGS = frozenset("alma bodza boglarka bors hajnalka ibolya jazmin margareta rozsa viola virag".split())  # First names, but also a guess.

_NAME = r"[A-ZÁÉÍÓÖŐÚÜŰ][^\W\d_]+"
_SENTENCE_END = r"[.!…]+|,?\s+(?=mert\b)"
_CALLED = re.compile(rf"(?:[Aa]z? )?{_NAME}\s*(?:[.,!;:…]+\s*|$)")  # "Bodri!", "a Bodri!" behind "A kutyám"

_OTHER_GUESS = re.compile(  # Behind the answer: an animal the catalogue may not have as an answer, or a correction.
    r"\b(?:(?:farkas|sakal|oroszlan|tigris|medv|hien|roka|macsk|cic|nyul|nyusz|eger|horcsog|majom|majm|elefant|zsiraf|zebra|krokodil|kigyo|beka|"
    r"madar|galamb|holl|sas|bagoly|bagly|tehen|boci|diszno|malac|birk|barany|kecsk|szamar|csacsi|lov|hal|cap|delfin|balna|pok|hangy|meh|bogar|leguan|teknos|"
    r"papagaj|gyik|hattyu|dino|kacsa|kacsat|liba|kakas|tyuk|csirke|mokus|vakond|denever|pava|pulyka|strucc|pingvin|foka|panda|koala|vidra|borz|gorilla|patkany|"
    r"szunyog|lepke|pillango|giliszta|csiga|polip|meduza|kenguru)\w*|"
    r"lo|mondj|menj|gyere|hagyd|hol|masik\w*|gondolt\w*|ugy ertem|vagyis|azaz|pontosabban|marmint|szerint(?!em\b)\w*|akart\w* mondani|feladom|rossz)\b")


def _changes_mind(item, first, words):
    """Whether the words behind the answer may be another guess, a correction or a request: "Kutya. Farkasra gondoltam.", "Hárman. Négyen voltak."."""
    from core.kids.listener import numeral

    named = {n for word in fold(first).split() if (n := numeral(word))}
    known = fold(" ".join((item["answer"], *item["accept"], item["explanation"])))
    return (any(one[0] not in known for one in _OTHER_GUESS.finditer(words)) or words in _NON_GUESS_WORDS
            or words.split()[:1] and words.split()[0] in _COMMAND_WORDS - _WEAK_COMMAND_WORDS - _GUESS_FILLERS - {"az", "ez"}
            or bool(_requested_tool(words)) or bool(named and {n for word in words.split() if (n := numeral(word))} - named))


def _answer_first(item, text):
    """The answer, and after it only a reason, an explanation or a name: "Hárman. Nagyapa, apa, fiú.", "A kutyám! Bodri!". Words that may be another guess,
    a doubt or a wish do not count as one."""
    from core.kids import first_names, quiz, remarks

    for ends in (_SENTENCE_END, r",", rf"\s+(?={_NAME}(?:[.,!…]|$))"):
        first, *rest = re.split(ends, text.strip(), maxsplit=1)
        rest = rest[0].strip(" .!…") if rest else ""
        if rest and _answers(item, first):
            break
    else:
        return False
    words = fold(rest)
    known = _own_words(item) | set(fold(" ".join((item["explanation"], *item["accept"]))).split())
    if ("?" in rest or _changes_mind(item, first, words) or _GUESS_CUE.search(words) or remarks.replaces(rest) or quiz.asks_else(words)
            or remarks._TROUBLE.search(words) or any(word not in known and word in riddle_answers() for word in words.split())):
        return False
    if (called := _CALLED.match(rest)) and item["category"] == "animals" and _is_noun(item) and any(
            _spoken(first)[-1] in _own_forms(_spoken(v)[-1]) for v in (item["answer"], *item["accept"])):
        rest = rest[called.end():]  # "My dog" has a name.
        words = fold(rest)
        if not rest:
            return True
    elif ends != _SENTENCE_END:
        return False
    elif re.fullmatch(_NAME, rest):
        return first_names.is_name(rest) and words not in _NAMED_THINGS
    if words.startswith("mert "):
        return True
    # "A farkas" or "Farkas, sakál" may be another guess.
    return all(known.issuperset(part) or len([word for word in part if word not in _GUESS_FILLERS and not _ADJECTIVE.fullmatch(word)]) > 1
               for part in (fold(part).split() for part in re.split(r"[.,!;:…]+", rest.replace("-", ""))))


def _more_than_clue(item, text):
    """Whether something of its own stands beside the repeated clue: "Erdőn vágták... A mosófa? Vagy a mosódeszka?"."""
    parts = [part for part in re.split(r"(?<=[.!?…])\s+", text) if not _repeats_clue(item["question"], part)]
    return bool(parts) and not _own_words(item).issuperset(fold(" ".join(parts)).split())


def riddle_reveal(item):
    answer = item["answer"]
    end = "" if answer.endswith((".", "!", "?")) else "."
    return f'A megfejtés: {answer}{end} {item["explanation"]}'


@lru_cache(maxsize=1)
def riddle_answers():
    """The answers of all riddles, folded and without their article."""
    return frozenset(_guess_words(form) for item in _catalog("riddles") for form in (item["answer"], *item["accept"]))


def _repeats_clue(question, text):
    clue, said = fold(question).split(), fold(text).split()
    if clue == said:
        return True
    # Clues themselves can contain commands. New directions such as "Rajzolj"
    # take priority over a partial or reordered match.
    content = set(said) - _CLUE_FILLERS
    if any(word in _COMMAND_WORDS or word.endswith(_IMPERATIVE_ENDINGS) or _CONTROL.match(word)
           for word in content.difference(clue)):
        return False
    # A paraphrase can reorder the clue. Require three distinct matches covering at least half the content.
    if len(content.intersection(clue)) >= max(3, len(content) / 2):
        return True
    # Six consecutive words identify a phrase even in a long clue. Allow ASR
    # omissions across half the clue, but never match just a shared "Mi az?".
    if len(said) < 4:
        return False
    blocks = SequenceMatcher(None, said, clue).get_matching_blocks()
    longest = max(block.size for block in blocks)
    return longest >= 6 or (longest >= 4 and sum(b.size for b in blocks) >= len(clue) / 2)


HINT_OFFER, LAST_REMINDER = "Kérsz egy tippet?", "Ha feladod, mondd azt, hogy feladom!"


def riddle_reminder(game):
    """How to go on. After the last hint no more help may be offered."""
    return game.lines.say("riddle.remind") if game.hints_given < len(game.item["hints"]) else LAST_REMINDER


_LOST_FILLERS = frozenset("ezt azt sajnos bocs bocsi se sem nehez tul nagyon nekem mert de".split())  # "Sajnos ezt nem tudom, túl nehéz."


def _ask_again(game, unclear, words, lines=None):
    """Not understood. Without lines the wording of robots without the children's modes. "Nem tudom" with more beside it is for the model, too."""
    unsure = bool(_UNSURE.search(words))
    talk = not unsure or not _GUESS_FILLERS | _WAIT_FILLERS | _LOST_FILLERS >= set(_UNSURE.sub(" ", words).split())
    game = replace(game, unclear=unclear + 1)
    if (unclear or unsure) and game.hints_given < len(game.item["hints"]):
        lead = "Semmi baj!" if unsure else lines.say("game.unclear") if lines else "Ezt sem értettem."
        return RiddleMove("unclear", f"{lead} {HINT_OFFER}", replace(game, asked_hint=True), talk)
    text = f"{lines.say('game.unclear')} {riddle_reminder(game)}" if lines else "Ezt nem értettem. Tippelj újra, vagy mondd, hogy feladom!"
    return RiddleMove("unclear", text, replace(game, reminded=True), talk)


def route_riddle(game, transcript, *, numbers=True, sure=False):
    """Decide one move from a live game and the listener's words. No I/O or state changes.

    numbers=False keeps the first matcher and its few fixed lines, for robots without the children's modes.
    sure: the model has understood it as a guess, so it is judged even if it looks like a verb or a little like the answer."""
    if game is None:
        return RiddleMove("ordinary")
    lines = game.lines if numbers else None
    text = _transcript(transcript)
    words = request_words(text)
    if game.asked_hint or game.asked_give_up:
        words = offer_reply(words)
    item = game.item
    no_reveal = game.no_reveal_turns
    unclear = game.unclear
    if game.asked_hint:
        game = replace(game, asked_hint=False)
        if reply := HINT_REPLY.fullmatch(words):
            words = reply[1]
        if wants_hint(words):
            words = "segits"
        elif words in OFFER_NO:
            return RiddleMove("continue", "Rendben, tippelj tovább!",
                              replace(game, unclear=0, no_reveal_turns=2))
    if unclear:
        game = replace(game, unclear=0)
    # After declining, "Nem tudom" still means uncertainty for two more turns.
    require_explicit = game.asked_give_up or game.no_reveal_turns > 0
    if game.no_reveal_turns:
        game = replace(game, no_reveal_turns=game.no_reveal_turns - 1)
    if (require_explicit and words == "nem tudom") or (game.asked_give_up and words in OFFER_YES):
        return RiddleMove("confirm", riddle_reminder(game) if lines else "Ha feladod, mondd, hogy feladom.", game)
    if game.asked_give_up and words in OFFER_NO:
        return RiddleMove("continue", "Rendben, tippelj tovább!",
                          replace(game, asked_give_up=False, no_reveal_turns=2))
    if _asks_help(text) and not names_answer(item, text):
        words = "segitseg"
    # Two repeat commands are also quick ASR phrases. Keep them in the game.
    again = _REPEAT.match(words)
    if (_REPEAT.fullmatch(words) or _repeats_clue(item["question"], text)
            or (again and _repeats_clue(item["question"], words[again.end():]))) and words != "segitseg":
        return RiddleMove("repeat", item["question"], game, talk=numbers and not _REPEAT.match(words) and _more_than_clue(item, text))
    for hint in item["hints"][:game.hints_given]:
        # "Miért habzik a víz?" asks about the hint instead of repeating it.
        asks = _QUESTION.intersection(fold(text).split()) - set(fold(hint).split())
        if not asks and words != "segitseg" and _repeats_clue(hint, text):
            return RiddleMove("repeat", hint, game)
    # A standalone stop wins even over an alias such as "csend" in r0159.
    if _waits(words):
        return RiddleMove("wait", lines.say("game.wait") if lines else "Rendben, gondolkodj csak!", replace(game, no_reveal_turns=no_reveal))
    if not words or words in _COMMANDS or ended(words):
        return RiddleMove("ordinary", talk=not ended(words))
    request = _requested_tool(words, "get_riddle")
    if request:
        return RiddleMove(request)
    if _GIVE_UP.fullmatch(words):
        return RiddleMove("reveal", riddle_reveal(item))
    hints = item["hints"]
    variant = game.misses + game.hints_given + len(item["answer"])
    if _HINT.fullmatch(words):
        if game.hints_given == len(hints):
            return RiddleMove("no_hints", "Több tippem nincs. Feladod?", replace(game, asked_give_up=True))
        return RiddleMove("hint", hints[game.hints_given], replace(game, hints_given=game.hints_given + 1))

    number = _number_guess(item, words) if numbers else None
    if sure and (_only_answer(item, text) or _answer_first(item, text)):
        text = item["answer"]
    if number or _answers(item, text) or numbers and any(sounds_like(v, text) for v in (item["answer"], *item["accept"])):
        praise = ("Eltaláltad!", "Ügyes vagy!", "Úgy van!")
        return RiddleMove("correct", f'{lines.say("riddle.right") if lines else praise[variant % len(praise)]} {item["explanation"]}')
    if not sure and may_wait(text):
        return RiddleMove("wait", lines.say("game.wait") if lines else "Rendben, gondolkodj csak!", replace(game, no_reveal_turns=no_reveal))
    if sure and _sure_guess(words):
        if _near_answer(item, text, 0.8) or names_answer(item, text):  # Most likely the answer, misheard or beside something unclear.
            return _ask_again(game, unclear, "", lines)
    elif number is None and (not _short_guess(text) or _near_answer(item, text)):
        if _leaves_game(item, text):
            return RiddleMove("ordinary", talk=True)
        if _RIDDLE_TALK.search(words):  # An answer may stand beside it: "Jég? Ez jobb, mint a babás találós kérdések."
            return RiddleMove("repeat", item["question"], game, talk=True)
        return _ask_again(game, unclear, words, lines)
    missed = replace(game, misses=game.misses + 1, missed=" ".join(word for word in _spoken(text) if fold(word) not in _GUESS_FILLERS))
    if lines:
        remind = not game.reminded and (lines.teach("riddle.remind") or paused(game))
        return RiddleMove("wrong", " ".join([lines.say("riddle.wrong"), *([riddle_reminder(game)] if remind else [])]), replace(missed, reminded=game.reminded or remind))
    retry = ("Nem talált. Próbáld újra, vagy mondd, hogy feladom!",
             "Még nem az. Tippelj újra, vagy mondd, hogy feladom!",
             "Most nem találtad el. Próbálkozz újra, vagy mondd, hogy feladom!")
    feedback = retry[variant % len(retry)]
    return RiddleMove("wrong", feedback, missed)


def current_move(conn, text, game=None):
    game = game or getattr(conn, "active_riddle", None)
    if not game or game.expired:
        previous = None if game or getattr(conn, "story_active", False) else getattr(conn, "last_humor", None)
        if previous == "get_riddle" and kids.enabled(conn) and _only_level(_transcript(text)):
            return RiddleMove("get_riddle")
        return RiddleMove(requested_tool(text, previous) or "ordinary")
    config = getattr(conn, "config", {})
    open_ = replace(game, offered=None) if getattr(game, "offered", None) is not None else game  # A suggested card is only for this answer.
    game = open_ if game.talked else game
    commands = (config.get("wakeup_words"), getattr(conn, "cmd_exit", config.get("exit_commands")),
                (config.get("barge_in") or {}).get("phrases"))
    words = fold(_transcript(text))
    # "Várj" stops speech, but it does not end a riddle.
    configured = [fold(cmd) for group in commands for cmd in group or ()
                  if isinstance(cmd, str) and not _waits(fold(cmd))]
    if any(words.replace(" ", "") == cmd.replace(" ", "") for cmd in configured):
        return RiddleMove("ordinary")
    if getattr(game, "kind", "") == "chess":  # Its moves were understood before (core/kids/chess.py): this is talk, and the game stays open.
        return RiddleMove("ordinary") if game.over else RiddleMove("game_talk", "", replace(game, talked_at=time.monotonic()))
    if not kids.enabled(conn):
        if turn_end.classify(_transcript(text)) == "thinking":  # "Ööö..." is no guess.
            return RiddleMove("wait", "Rendben, gondolkodj csak!", game)
        return _route(game, text, configured, numbers=False)
    from core.kids import passed_on, remarks, state

    said = without_hesitation(_transcript(text))
    if game.talked and _bare_reply(fold(said)):  # An answer to the model: "Abbahagyjuk, vagy segítsek?"
        if getattr(open_, "heard", ()) and remarks.doubts(said):
            open_ = replace(open_, heard=())  # "Fentre gondolsz?" "Nem!"
        return RiddleMove("game_talk", "", replace(open_, talked_at=time.monotonic()))
    if said:
        whole = said = remarks.without_reason(game, said)
        if again := _other_level(game, said):
            return again
        riddle = getattr(game, "riddle", game)
        verdict = remarks.verdict(game, whole) if state.open_game(conn) else None
        said = isinstance(riddle, Riddle) and verdict != remarks.OTHER and (_said_twice(said) or _answer_beside(riddle.item, said)) or said
        move = _route(replace(game, hesitated=False, talked=False), said, configured)
        if move.action in remarks.JUDGED and verdict == remarks.OTHER or move.action in ("wrong", "quiz_unclear") and remarks.objects(game, whole):
            move = replace(move, talk=True)
    else:
        move = _transcript(text).strip() and _still_thinking(open_) or RiddleMove("ordinary")
    if move.talk and getattr(conn, "intent_type", "") == "function_call":
        kept = game if isinstance(getattr(game, "offered", None), tuple) and not remarks.replaces(said) else open_  # The model may pass on the other half of a place.
        if hasattr(kept, "heard"):
            kept = replace(kept, heard=(game.heard[-1] if game.talked and game.heard else None, passed_on.half_said(said)))
        return RiddleMove("game_talk", "", replace(kept, talked=True, talked_at=time.monotonic()))
    return move


def _answer_beside(item, text):
    """The answer in "Csiga! Ugye jó?" or "Csiga, ugye?". What else may stand there is decided in remarks.py."""
    return next((part for ends in (r"[.!?…]+", r"[.,!?…]+") for part in re.split(ends, text) if _answers(item, part)), None)


_LEVEL_FILLERS = frozenset("jatek jatekot szo szot szavakat talalos kviz kvizt rejtvenyt feladvanyt tudsz".split())


def _only_level(text):
    """Whether the sentence is only "Valami nehezebbet kérek!"."""
    from core.kids import level, quiz

    return bool(level.wanted(text)) and set(request_words(text).split()) <= quiz._HOW_HARD | quiz._TURN_FILLERS | _LEVEL_FILLERS | {"inkabb", "kerunk", "szeretnek", "lehetne"}


def _other_level(game, text):
    """The next item instead of the open or finished one. modes.enter() chooses how hard it is."""
    from core.kids import games, quiz

    if not _only_level(text) or isinstance(game, (games.Offer, games.Request)):
        return None
    if isinstance(game, Riddle):
        return RiddleMove("get_riddle")
    if isinstance(game, quiz.Quiz):
        return RiddleMove("quiz")
    return RiddleMove("game", game=games.again(game)) if game.kind else None


def judge_guess(conn, text):
    """A guess that the model passed on and the child did say. "ordinary" when it is none."""
    game = getattr(conn, "active_riddle", None)
    if not isinstance(getattr(game, "riddle", game), Riddle):
        return RiddleMove("ordinary")
    from core.kids import games

    game = replace(game, hesitated=False, talked=False)
    return route_riddle(game, text, sure=True) if isinstance(game, Riddle) else games.guess(game, text)


def _route(game, text, configured, numbers=True):
    if not isinstance(game, Riddle):
        from core.kids import games, quiz

        return (quiz if isinstance(game, quiz.Quiz) else games).route(game, text)
    move = route_riddle(game, text, numbers=numbers)
    reserved = set(" ".join(configured).split()) - _GUESS_FILLERS - _WEAK_COMMAND_WORDS
    if move.action in ("wrong", "unclear") and reserved.intersection(fold(_transcript(text)).split()):
        return RiddleMove("ordinary", talk=True)
    return move


def _still_thinking(game):
    """Only "ööö" was said: patience first, the second time in a row how to go on. None when nothing is asked now."""
    from core.kids import games, quiz

    remind, action = (
        (lambda: riddle_reminder(game), "wait") if isinstance(game, Riddle)
        else (quiz.reminder(game), "quiz_wait") if isinstance(game, quiz.Quiz) else (games.reminder(game), "game_wait"))
    if not remind:
        return None
    text = remind() if game.hesitated else game.lines.say("game.wait")
    return RiddleMove(action, text, replace(game, hesitated=not game.hesitated))


def retire(conn):
    """A wake or exit can bypass chat and leave the old sentence ID in place."""
    with getattr(conn, "_turn_lock", nullcontext()):
        conn._humor_cancelled = True
        if drop := getattr(conn, "drop_pending", None):
            drop()
        conn._pending_riddle = conn._pending_board = None
        conn.active_riddle = conn.last_humor = conn.kids_left = None
        if getattr(conn, "chess_key", None):  # A wake word does not end a game of chess.
            from core.kids import chess

            conn.active_riddle = chess.kept(conn)
            conn.chess_awaits = False
        conn.kids_question = conn.kids_board = None
        if getattr(conn, "kids_group", None):
            from core.kids import group

            group.new_conversation(conn)


def _identity(conn, name="humor.json"):
    from core import households

    scope = getattr(conn, "scope", None)
    device = (getattr(scope, "device_id", None) or getattr(conn, "device_id", None)
              or getattr(getattr(conn, "lease", None), "device", None))
    device = households.normalize(device)
    if not device or device.startswith("demo:") or (scope and scope.policy.demo):
        return device, None
    path = scope.path(name) if scope else Path("data", name).absolute()
    return device, path


@lru_cache(maxsize=64)
def _history(path):
    if path is None:
        return {}
    try:
        with path.open("rb") as file:
            raw = file.read(_MAX_HISTORY_BYTES + 1)
        if len(raw) > _MAX_HISTORY_BYTES:
            raise ValueError("History too large")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or len(data) > _MAX_DEVICES or any(len(key) > _MAX_KEY for key in data):
            raise ValueError("Invalid history")
        for lists in data.values():
            # Lists of a newer server are kept, so that a rollback does not empty the file.
            if not isinstance(lists, dict) or len(lists) > _MAX_LISTS or not all(_text(k) and len(k) <= _MAX_KEY for k in lists):
                raise ValueError("Invalid history keys")
            for ids in lists.values():
                if not isinstance(ids, list) or len(ids) > 150 or not all(_text(i) and len(i) <= _MAX_KEY for i in ids):
                    raise ValueError("Invalid history IDs")
        return data
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError, OSError) as exc:
        log.error("Cannot load humor history: %s", exc)
        return {}


def _weighted(items, rng):
    return rng.choices(items, weights=[i["quality"] for i in items])[0]


class _Round:
    """Finish a pool larger than the persisted window before starting over."""

    def __init__(self):
        self.pool = set()
        self.remaining = set()
        self.first = None
        # Concurrent draws avoid each other. Dropping an uncommitted response releases its reservation.
        self.pending = WeakValueDictionary()

    def draw(self, pool, recent, rng):
        reserved = list(self.pending)
        seen = set(recent) | set(reserved)
        fresh = [i for i in pool if i["id"] not in seen]
        if not fresh:
            by_id = {i["id"]: i for i in pool}
            return next(by_id[key] for key in [*recent, *reserved] if key in by_id)

        ids = {i["id"] for i in pool}
        if ids == self.pool:
            remaining = [i for i in fresh if i["id"] in self.remaining]
            if remaining:
                return _weighted(remaining, rng)
            # At a full lap the oldest choice has already fallen out of recent.
            oldest = next((i for i in fresh if i["id"] == self.first), None)
            if oldest:
                return oldest
        return _weighted(fresh, rng)

    def record(self, pool, key):
        self.pending.pop(key, None)
        ids = {i["id"] for i in pool}
        if ids != self.pool or key not in self.remaining:
            self.pool = ids
            self.first = key
            self.remaining = ids.copy()
        self.remaining.remove(key)


@lru_cache(maxsize=2 * _MAX_DEVICES)
def _round(path, device, kind):
    return _Round()


def _first_catalogue(item):
    return not item["id"][1:].isdigit() or int(item["id"][1:]) <= _LAST_FIRST_RIDDLE


def pick_recent(kind, age, recent, fits, *, rng=random):
    """Choose from a session's oldest-first history without a device or file-backed history."""
    pool, _ = _pool(_catalog(kind), None, min(age, 4) if type(age) is int else age, None, None)
    pool = [item for item in pool if (kind != "riddles" or _first_catalogue(item)) and fits(item)]
    return _Round().draw(pool, recent, rng) if pool else None


@dataclass(frozen=True)
class PickCommit:
    """Playback ownership protects activation. Only the history lock protects disk I/O."""

    activate: Callable
    remember: Callable
    item: dict | None = field(default=None, repr=False)

    def __call__(self):
        self.activate()
        self.remember()


def pick(conn, kind, category=None, age=None, topic=None, difficulty=None, *, speaker=None, band=None, rng=random):
    """band (core.kids) replaces the fixed age limit for riddles. Jokes keep it."""
    trusted = listener_age(conn, speaker)
    if age is None or (type(age) is int and age > trusted):
        age = trusted
    items = _catalog(kind)
    if kind == "riddles" and not kids.enabled(conn):
        items = [item for item in items if _first_catalogue(item)]
    everything = items
    if band and kind == "riddles":
        items, age = [i for i in items if kids.fits(band, i)], band["to"]
    pool, relaxed = _pool(items, category, age, topic, difficulty)
    if band and kind == "riddles" and topic and relaxed:  # An easier one about the dog is better than one about something else.
        bands = kids.data()["bands"]
        easier = (_pool([i for i in everything if kids.fits(b, i)], category, b["to"], topic, difficulty) for b in reversed(bands[:bands.index(band)]))
        pool, relaxed = next((found for found in easier if found[0] and not found[1]), (pool, relaxed))
    if not pool:
        return None, False, None
    try:
        device, path = _identity(conn)
    except (OSError, ValueError, RuntimeError) as exc:
        log.error("Cannot resolve humor history: %s", exc)
        device, path = "", None

    def activate():
        conn.last_humor = "tell_joke" if kind == "jokes" else "get_riddle"
        conn.story_active = False
        conn.active_riddle = Riddle(item, time.monotonic(), lines=lines_of(conn)) if kind == "riddles" else None

    def remember():
        with _lock:
            lap.record(pool, item["id"])
            _remember(path, device, kind, item["id"], min(150, len(items) * 3 // 5))

    with _lock:
        recent = _history(path).get(device, {}).get(kind, [])
        lap = _round(path, device, kind)
        if kind == "riddles" and topic and not relaxed and {i["id"] for i in pool} <= set(recent[-_JUST_TOLD:]):
            pool, relaxed = _pool(items, category, age, None, difficulty)[0], True
        item = lap.draw(pool, recent, rng)
        commit = PickCommit(activate, remember, item)
        lap.pending[item["id"]] = commit
    return item, relaxed, commit


def atomic_json(path, data):
    # Keep robot storage off the public catalog import path.
    from core.utils import history_store

    history_store.atomic_json(path, data)


def _remember(path, device, kind, item_id, limit):
    # Keep both the devices and their distinct item IDs in oldest-first order.
    history = _history(path)
    lists = history.pop(device, {})
    recent = [key for key in lists.get(kind, []) if key != item_id] + [item_id]
    lists[kind] = recent[-limit:] if limit else []
    history[device] = lists
    if len(history) > _MAX_DEVICES:
        del history[next(iter(history))]
    if path is not None:
        try:
            atomic_json(path, history)
        except (OSError, ValueError) as exc:
            log.error("Cannot save humor history: %s", exc)
