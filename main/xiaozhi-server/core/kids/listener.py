"""Who is listening and how old they are. The one lookup used by stories, learning and riddles."""
import logging
import re
import time
from dataclasses import dataclass, field, replace

from core import kids, voiceid
from core.agent_policy import allowed
from core.kids import first_names, games, level, lines
from core.learning.catalog import _GRADE, find_grade
from core.utils import turn_record
from core.utils.exit_phrases import _words, is_exit_phrase
from core.utils.stop_phrases import fold
from plugins_func.functions import family_core

log = logging.getLogger(__name__)

_UNITS = ("", "egy", "ketto", "harom", "negy", "ot", "hat", "het", "nyolc", "kilenc")
_TENS = {"tiz": 10, "tizen": 10, "husz": 20, "huszon": 20, "harminc": 30, "negyven": 40, "otven": 50, "hatvan": 60,
         "hetven": 70, "nyolcvan": 80, "kilencven": 90}
_NUMBERS = {unit: i for i, unit in enumerate(_UNITS) if unit} | {"ket": 2, "nyoc": 8} | {
    ten + unit: value + i for ten, value in _TENS.items() for i, unit in enumerate(_UNITS)
    if ten not in (("tiz", "husz") if unit else ("tizen", "huszon"))}
_NUMBERS |= {word[:-2]: value for word, value in _NUMBERS.items() if word.endswith("ketto")}  # "tizenkét"
_LONG_NUMBERS = _NUMBERS | {"masodik": 2, "kett": 2, "harm": 3, "szaz": 100, "ezer": 1000}
_NUMBER = r"(?:\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + ")"
_AGE = re.compile(rf"\b({_NUMBER})(?: es fel)? ?eves(?:ek)?\b")
_OWN_AFTER = re.compile(r"^ (?:is |mar |meg |csak )?(?:vagyok|lettem|multam|leszek)\b")
_OTHER = re.compile(r"\b(?:teso|testver|baty|ocs|hug|nover|barat|unokate|osztalytars|any(?:a(?!g)|u|ci)|ap(?:a|u|ci)|kisteso|nagy(?:i|mama|papa|mam|pap)"
                    r"|mama|papa|kutya|macska|cica)\w*")
_NEGATED = re.compile(r"\b(?:nem|sem)(?: vagyok)?(?: meg| mar)?$")
_NURSERY = ((re.compile(r"\bkiscsoport\w*"), 4), (re.compile(r"\bnagycsoport\w*"), 6),
            (re.compile(r"\b(?:kozepso(?: csoport\w*|s\w*)|ov(?:is|odas) vagyok|ovodaba jarok|oviba jarok)\b"), 5))
_BARE_FILLER = {"a", "az", "en", "mar", "meg", "majdnem", "csak", "vagyok", "lettem", "multam", "nemreg", "es", "hogy", "szia",
                "szerintem", "robi", "mikrobi", "nevem", "hivnak", "fel", "ezelott", "pont", "most", "eves", "evesek", "engem", "is"}
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8,
             "kilencedik": 9, "tizedik": 10, "tizenegyedik": 11, "tizenkettedik": 12}
_WORD = r"[A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]{1,19}"
_NAME = f"({_WORD})"
_DATIVE = re.compile(rf"\b{_NAME[:-1]}n[ae]k)(?: is)? h[ií]vnak\b")
_FINAL_E = frozenset(("Zoé", "Noé", "Chloé", "Kloé", "Salomé", "Máté"))  # Other names end in "e" before the dative: Bencének, Bence.
_ADULTS = frozenset("anya anyu anyuka anyuci apa apu apuka apuci mama papa nagymama nagypapa nagyi nagyanya nagyapa felnott".split())
# Never a name, however much they look like one of the household ("mi" and Mia), and whoever says so.
ORDINARY = frozenset("a az ez azt ezt o en te mi ti ok is es de ha hat hogy mert na no jo ja aha oke igen nem ne se sem mar meg most ma majd csak akkor inkabb is itt ott ide oda "
                     "ki kit mit mi miert hol egy egyet ket ketto nagy kis kicsi szep uj ugye persze talan valami valamit minden nekem neked velem engem teged "
                     "kerek kerlek kerem legyszi legyszives kerdezz kerdezzel mondj mondd mondjad meselj jatsszunk kezdjuk kezdd johet mehet gyere varj var vagy vagyok van volt lesz "
                     "tovabb megint ujra gyorsan robot szia hello hali koszi bocsi eves nehez nehezet nehezebb konnyu konnyut konnyebb".split())
_NO_NAMES = ORDINARY | _ADULTS | {"robi", "mikrobi", "kicsi", "nagyi", "ovis", "kesz", "alig", "mindig"}  # near to a name of the household, or the robot itself
_ADULT = re.compile(r"\b(?:apa|apu|apja|anya|anyu|anyja|edes\w+|nagy(?:mama|papa|anya|apa|szulo)\w*|nagy(?:anyja|apja)|mama|papa"
                    r"|ferj\w*|feleseg\w*|szulo\w*|hazigazda|tulajdonos\w*|gazda\w*)\b")

# A whole answer to our question. With anything left over the model answers.
_ALMOST = "(?:majdnem|mindjart|lassan|nemsokara|hamarosan)"
_AGE_ANSWER = re.compile(rf"\b(?:(?:majdnem|pont|nemreg|most) )*({_NUMBER})(?: es (?:fel|negyed|haromnegyed))?(?: ?eves)?(?: (?:vagyok|lettem|multam))?"
                         rf"(?: (?:(?:de|es|mar) )*{_ALMOST} ({_NUMBER})(?: ?eves)?(?: leszek)?)?\b")
_AROUND = frozenset("a az ez o en itt is mar meg csak most pont de vagyok nevem hivnak engem hogy szia sziasztok szervusz hello hali jo reggelt napot estet na "
                    "robi mikrobi kerlek kosz koszi koszonom szepen bocsi bocs bocsanat kislany kisfiu tessek szoval akkor igen ja aha oke persze ugyes jarok".split())
_FILL = r"(?:(?:na|hat|jo|az|ez|de|csak|mar|akkor|inkabb|kerlek|legyszi|robi|mikrobi) )*"
_DECLINE = re.compile(rf"{_FILL}(?:nem (?:mondom|tudom|akarom|szeretnem|arulom)(?: (?:meg|el|megmondani|elmondani|elarulni|(?:hogy )?hany eves vagyok))?"
                      r"|titok|mindegy|nem(?: koszonom)?)(?: (?:robi|mikrobi|kerlek))?")
_START = re.compile(rf"{_FILL}(?:nekem|nekunk|velem|velunk|kezdjuk(?: el)?|kezdd(?: el)?|mondd(?: el| mar)?|mondjad|mesel(?:j|d)(?: mar)?|johet|mehet|igen|jo|oke|ok|rendben|persze)"
                    r"(?: (?:johet|mehet|kezdjuk|kezdd|mondd|mondjad|meselj|el|mar|akkor|kerlek|robi|mikrobi))*")
_YES = frozenset("igen ja aha persze en vagyok az jo pontosan nana jol hallod hallottad ugy van".split())  # to "Te vagy az, Anna?"
_BESIDE_YES = _YES | _AROUND | {"kezdjuk", "johet", "mehet"}
ASK_SECONDS = 90
UNASKED_AGE = 8  # the middle level of the board games
WAITS = 2  # turns of ordinary talk that a request outlives

# Where the age came from. The admin page translates these.
SAID, EARLIER, PROFILE, FAMILY, ADULT, UNKNOWN = "said", "earlier", "profile", "family", "adult", "unknown"


# The steps of getting to know somebody. One question at a time.
NAME, AGAIN, CONFIRM, AGE = "name", "again", "confirm", "age"


@dataclass(frozen=True)
class Person:
    """Who the robot is with now, as far as it was said on this connection. What the household knows is looked up each time."""
    name: str = field(default="", repr=False)
    age: int | None = None
    grade: int | None = None
    sure: bool = False        # the name was understood exactly or confirmed; without it nothing is stored
    introduced: bool = False  # by words, so no voice result replaces them
    relayed: bool = False     # the name or age came through the model, or the name is a pet name of several: nothing of it is ever stored
    other: bool = False       # the child somebody asks for, not the one who speaks
    group: bool = False       # several children: neither a name nor an age is asked

    @property
    def key(self):
        return family_core._key(self.name)

    @property
    def told(self):
        """Whether an age or a grade was said."""
        return bool(self.age or self.grade)


@dataclass(frozen=True)
class Listener:
    household: str = ""
    name: str = field(default="", repr=False)  # also of a probable voice; use it only when certain
    certain: bool = False
    age: int | None = None
    grade: int | None = None
    source: str = UNKNOWN
    profile: dict | None = field(default=None, repr=False)
    level: int = 0            # so many bands harder (or easier) than the age says, by the child's wish
    board: bool = False       # for tic-tac-toe or memory, see for_board()
    person: Person = Person()
    maybe: str = field(default="", repr=False)  # somebody of the household whose name is close to the one heard

    @property
    def named(self):
        """Somebody said the name, or the voice is sure; not just the only profile."""
        return bool(self.person.name)

    @property
    def known(self):
        return self.source != UNKNOWN

    @property
    def adult(self):
        return self.source == ADULT or (self.age is not None and self.age >= kids.data()["adult_age"])

    @property
    def band(self):
        if self.adult:
            return kids.data()["bands"][-1]
        return level.on_board(self._own, self.level) if self.board else level.move(self._own, self.level)

    @property
    def hard(self):
        """Whether harder than the last band was wished for. None for an adult, who gets any question."""
        return None if self.adult else not self.board and level.beyond(self._own, self.level)

    @property
    def _own(self):
        """The band before any wish. Nobody is asked before a board game, so an unknown age is taken for 7-9 there."""
        return kids.band_for(self.age if self.known or not self.board else UNASKED_AGE)

    def wished(self, step):
        """The listener one step harder or easier. In a board game a step always leads to another strength, unless there is none."""
        if not self.board:
            return replace(self, level=self.level + step)
        now = level.strength(self._own, self.level)
        steps = now - level.strength(self._own, 0) + step  # Without what earlier wishes in a quiz went beyond the strengths there are.
        return self if level.strength(self._own, steps) == now else replace(self, level=steps)


@dataclass(frozen=True)
class Question:
    """What the robot has asked, and what to start afterwards."""
    mode: str
    request: str = field(repr=False)
    step: str = NAME
    maybe: str = field(default="", repr=False)  # the person it asked about
    asked: float = field(default_factory=time.monotonic)
    turns: int = 0  # of ordinary talk since
    wish: int = 0  # 1 or -1: harder or easier, said in the request
    topic: str = field(default="", repr=False)  # of the riddle
    again: bool = False  # the same step for the second time: there is no third
    about: str = field(default="", repr=False)  # the person it is about, as far as known
    score: object = field(default=None, repr=False)  # the quiz.Quiz whose score goes on with the answer

    @property
    def expired(self):
        return time.monotonic() - self.asked > ASK_SECONDS or self.turns >= WAITS

    def later(self):
        return replace(self, asked=time.monotonic(), turns=self.turns + 1)


@dataclass(frozen=True)
class Said:
    """A sentence that is an answer and nothing else."""
    name: str = field(default="", repr=False)
    age: int | None = None
    grade: int | None = None
    yes: bool = False
    no: bool = False
    refused: bool = False


@dataclass(frozen=True)
class Reply:
    """What the answer to a question leads to: the next question, or the mode with a few words before it."""
    listener: Listener
    step: str = ""
    lead: str = ""


def number(word):
    return int(word) if word.isdigit() else _NUMBERS.get(word)


def numeral(word):
    """The number in a folded word with its endings: "hetedikes" aside, "negyvenhetedikén", "öten", "hármat"."""
    for end in ("", "an", "en", "on", "n", "at", "et", "ot", "t", "ban", "ben"):
        stem = word[:len(word) - len(end)] if end and word.endswith(end) else word if not end else ""
        if not stem or stem == "egy":
            continue
        ordinal = re.fullmatch(r"(\w+?)[aeo]dik", stem)
        for form in filter(None, (stem, ordinal and ordinal[1])):
            value = _LONG_NUMBERS.get(form) if not form.isdigit() else int(form)
            if value:
                return value
    return None


def find_age(text):
    """The speaker's own age in a sentence. "A tesóm öt, én hét éves vagyok" is seven."""
    bare = nursery = None
    about_other = False
    for clause in re.split(r"[,.!?;:]+", text):
        words = _words(clause)
        for m in _AGE.finditer(words):
            before, value = words[:m.start()].rstrip(), number(m.group(1))
            if not value or _NEGATED.search(before):
                continue
            if _OWN_AFTER.match(words[m.end():]) or re.search(r"\b(?:en|vagyok)(?: mar| meg| csak| is)?$", before):
                return value
            # Without "vagyok" only as a clause of its own: "..., hét éves", not "aki hét éves" or "apukám negyven éves".
            if bare is None and not about_other and set((before + words[m.end():]).split()) <= _BARE_FILLER:
                bare = value
        for pattern, age in _NURSERY:
            m = pattern.search(words)
            if nursery is None and m and not _OTHER.search(words) and not re.search(r"\b(?:nem|sem|aki)\b", words):
                nursery = age
        about_other = bool(about_other or _OTHER.search(words)) and "vagyok" not in words.split()
    return bare or nursery


_IF = re.compile(r"\b(?:ha|majd|amikor|mikor|mintha|voltam|leszek|jatsszuk|jatszom)\b")


def overheard(conn, services, text, speaker):
    """What ordinary talk says about the speaker, kept for later: who they are ("Zsófi vagyok") or their age ("tíz éves vagyok").
    Only a plain statement about themselves counts."""
    words = _words(text)
    if not re.search(r"\b(?:vagyok|nevem|hivnak)\b", words):
        return None
    name = introduction(text, known_names(conn, services))
    plain = not _IF.search(words) and "?" not in text
    if name:
        return resolve(conn, services, text if plain else "", speaker, name=name)
    for clause in re.split(r"[,.!;:]+", text) if plain else ():
        said = _words(clause)
        if "vagyok" in said.split() and not _OTHER.search(said) and not _NEGATED.search(said.partition(" vagyok")[0]) \
                and (_AGE.search(said) or find_grade(clause)):
            listener = resolve(conn, services, clause, speaker)
            return listener if listener.source == SAID else None
    return None


_HELLO = r"(?:szia|sziasztok|szervusz|hello|hali|hallo|jo (?:reggelt|napot|estet)|robi|mikrobi|en)"
# The recogniser often leaves out the marks: "szia robi mondj egy viccet", "hét éves vagyok és kérek egy mesét".
_LEAD = re.compile(rf"^(?:(?:szia|sziasztok|szervusz|hell[oó]|hal+[ií]|hall[oó]|j[oó] (?:reggelt|napot|est[eé]t)|mikrobi|robi)\s+)*(?:(?:\w+ )?\w+ [eé]ves vagyok(?: [eé]s)?\s+)?", re.I)
_INTRODUCTION = re.compile(rf"(?:{_HELLO} )*(?:{_HELLO}|(?!nem )(?:\w+ )?\w+ vagyok|(?:az? )?(?:en )?nevem (?:\w+ )?\w+|(?:\w+ )?\w+n[ae]k hivnak)")


def request_only(text, marks=False):
    """The rest of "Szia! Zsófi vagyok. Mondj egy találós kérdést, hét éves vagyok!" or "Mesélj az unokámnak, Bencének!", or "" when it
    says nothing about anybody. marks: with the signs behind the parts, as they were."""
    if found := _whom(text, kids.names()):
        return found[1]
    said = [(part.strip(), sign) for part, sign in re.findall(r"([^,.!?;]+)([,.!?;]*)", text) if part.strip()]
    parts = [(part if _INTRODUCTION.fullmatch(_words(part)) else _LEAD.sub("", part) or part, sign) for part, sign in said]
    rest = [(part, sign) for part, sign in parts if find_age(part) is None and find_grade(part) is None and not _INTRODUCTION.fullmatch(_words(part))]
    if rest == said:
        return ""
    return " ".join(part + sign for part, sign in rest) if marks else ", ".join(part for part, _ in rest)


def age_from_grade(grade):
    return grade + 6


def answered_age(text):
    """An age in the reply to our question, where "Hét." or "Bence, hét" is enough."""
    said = understood(text)
    return said and (said.age or said.grade and age_from_grade(said.grade))


def understood(text, known=(), maybe=""):
    """The Said of a sentence that is nothing but a name, an age, both or a refusal, or None. maybe: the person we asked about ("Te vagy az, Anna?")."""
    said = re.findall(r"[^\W_]+", text)
    if len(said) > 1:
        said = [word for word in said if word.lower() != "hát"]  # Without its accent it means six.
    words = [fold(word) for word in said]
    if not words or "?" in text:
        return None
    if maybe:
        if words[0] in ("nem", "dehogy"):
            about = {"nem", "dehogy", "dehogyis", "hanem", *fold(maybe).split()}
            rest = [word for word in said if fold(word) not in about]
            return replace(found, no=True) if (found := _name_and_age(rest, known)) else Said(no=True) if set(map(fold, rest)) <= _AROUND else None
        if _YES.intersection(words) and _BESIDE_YES.issuperset(words):
            return Said(yes=True)
    if _DECLINE.fullmatch(" ".join(words)) or _START.fullmatch(" ".join(words)):
        return Said(refused=True)
    return _name_and_age(said, known)


def _name_and_age(said, known):
    words = " ".join(map(fold, said))
    grade = find_grade(words)  # "Másodikba járok", "2. osztályos vagyok"
    words = _GRADE.sub(" ", words) if grade else words
    ages = list(_AGE_ANSWER.finditer(words))
    age = number(ages[0][1]) if ages else None
    if len(ages) > 1 or ages and ages[0][2] and number(ages[0][2]) != age + 1:
        return None
    around = _AROUND | {"es"} if re.search(r"\b(?:vagyok|nevem|hivnak|\w*eves)\b", words) else _AROUND
    left = [word for word in _AGE_ANSWER.sub(" ", words).split() if word not in around]
    for word in list(left):
        school = _ORDINALS.get(word)
        nursery = find_age(f"{word} vagyok") or find_age(f"{word} jarok")
        if school or nursery:  # The age itself says more.
            left.remove(word)
            age, grade = age or nursery, grade or school
    spoken = [word for word in said if fold(word) in left]
    name = _called(spoken, known, told="nevem" in words.split() or "hivnak" in words.split()) if spoken else ""
    return Said(name, age, None if age else grade) if name or not spoken and (age or grade) else None


def _called(said, known, told=False):
    """The name that these words are, or "". told: "a nevem ..." may be followed by a name we do not know."""
    whole = " ".join(said)
    if exact := next((name for name in known if fold(name) == fold(whole)), ""):
        return exact
    if len(said) == 2 and first_names.is_family_name(said[0]):
        said = said[1:]
    if len(said) != 1:
        return ""
    word = said[0][:1].upper() + said[0][1:]
    if fold(word) in _ADULTS:
        return word
    for form in (word, nominative(word)) if inflected(word) else (word,):
        if form and (first_names.is_name(form) or fold(form) not in _NO_NAMES and any(first_names.match(form, known))):
            return form
    return (nominative(word) if _TO.search(word) else word) if told and word.isalpha() else ""


def bare_number(text):
    """"Hét." after "Hányadikos vagy?" is a grade, like "7"."""
    value = number(_words(text))
    return value if value and value <= 10 else None


def inflected(word):
    return bool(_ENDING.search(word))


def nominative(said):
    """"Bencének", "Annával" or "Péterrel" without the ending."""
    name = said[:-3]
    return name if name in _FINAL_E else name[:-1] + {"á": "a", "é": "e"}.get(name[-1:], name[-1:])


def introduction(text, known=()):
    """The name in a clear introduction such as "Zsófi vagyok" or "de most én vagyok Zsombi", or "". Anywhere in a talk "Éhes vagyok" has the
    same shape, so only a first name or somebody of the household counts. Not "Játsszuk, hogy Anna vagyok" or "nem Anna vagyok"."""
    own, spoken = "|".join(map(re.escape, known)), {fold(name) for name in known}
    name = rf"((?i:{own})|{_NAME[1:]}" if own else _NAME
    for pattern in (rf"\b{name} vagyok\b(?!\s*\?)", rf"\b[Éé]n vagyok (?:az? )?{name}\b(?!\s*\?)", rf"\b[Nn]evem (?:az, hogy )?{name}\b",
                    rf"\b[Nn]evem (?:az, hogy )?{_WORD} {name}\b", _DATIVE):
        for m in re.finditer(pattern, text):
            before = re.split(r"[.!?;]", text[:m.start()])[-1]
            if _PRETENDS.search(_words(before)) or re.search(r"\b(?:nem|sem)\b", _words(before.split(",")[-1])):
                continue
            said = nominative(m[1]) if pattern is _DATIVE else m[1]
            if fold(said) in spoken or fold(said) not in _NO_NAMES and (first_names.is_name(said) or any(first_names.match(said, known))):
                return said
    return ""


def _whom(text, names, *, near=True):
    """(the person a request is for, the request without them), or None when it is for the speaker: "az unokámnak, Bencének, hatéves",
    "az unokám, Bence, szívesen hallana egy mesét", "mesélj Annának". Only a word for a relative or one of the (folded) names counts, and what
    the tale is about never does. near: a name must stand beside the words that ask."""
    said = re.findall(r"[^\W_]+", _CONTENT.split(text)[0])
    words = [fold(word) for word in said]

    def called(i, relative=False):
        """The name at this place, or "". Beside "az unokámnak" a rare name counts, too."""
        if not 0 <= i < len(said) or not said[i][0].isupper() or words[i] in _NO_NAMES:
            return ""
        forms = [said[i]] + [nominative(said[i])] * bool(_TO.search(said[i]))
        return next((form for form in forms if fold(form) in names or relative and first_names.is_name(form)), forms[1] if relative and len(forms) > 1 else "")

    for i, word in enumerate(words):
        group = bool(_CHILDREN.fullmatch(word))
        relative = group or bool(_FOR_CHILD.fullmatch(word))
        if group:
            at = None
        elif relative or _MY_CHILD.fullmatch(word):
            at = next((j for j in (i + 1, i - 1, *(j for j in range(i + 2, len(said)) if _TO.search(words[j]))) if called(j, True)), None)
        else:
            asks = any(_ASKING.fullmatch(beside) for beside in words[max(i - 1, 0):i] + words[i + 1:i + 2]) or not near
            at = i if _TO.search(word) and asks and not _NOT_FOR.match(" ".join(words[i + 1:])) and called(i) else None
        if at is None and not relative and not (not near and _SOMEBODY.search(" ".join(words[:i + 1])) and (find_grade(text) or _AGED.search(_words(text)))
                                                and not _FIRST_PERSON.search(_words(text))):
            continue
        # The age stands right before "unokámnak" or somewhere behind it.
        start = next((j for j in (i - 2, i - 1) if j >= 0 and _AGED.fullmatch(" ".join(words[j:i]))), i)
        rest = " ".join(words[start:])
        age = next((n for m in _AGED.finditer(rest) if not _OWN_AFTER.match(rest[m.end():]) and (n := number(m[1])) and n < kids.data()["adult_age"]), None)
        grade = None if age or "vagyok" in words else find_grade(" ".join(words[i + 1:])) or find_grade(" ".join(words[max(i - 2, 0):i]))
        left = [w for j, w in enumerate(said) if j not in (i, at) and not start <= j < i and not (j == start - 1 and words[j] in ("a", "az"))]
        return (Person(called(at, True) if at is not None else "", age, grade, introduced=True, other=True, group=group),
                _AGED_WORDS.sub(" ", " ".join(left)).strip() + text[len(_CONTENT.split(text)[0]):])
    return None if near else _along(text, names)


def _along(text, names):
    """The same for a lesson together with somebody whose grade or age is told: "a szomszéd Petivel, ő hatodikos". Without the name: whose it is stays unsure."""
    words = _words(text)
    if _FIRST_PERSON.search(words) or re.search(r"\bvagyunk\b", words):
        return None
    beside = (nominative(word) for word in re.findall(r"[^\W_]+", text) if word[0].isupper() and _WITH.search(fold(word)))
    if not (_OTHER.search(words) or re.search(r"\bszomszed", words) or any(fold(name) in names or first_names.is_name(name) for name in beside)):
        return None
    age = next((number(m[1]) for m in _AGED.finditer(words)), None)
    grade = None if age else find_grade(text)
    return (Person("", age, grade, introduced=True, other=True), text) if age or grade else None


# Behind these the tale speaks, not the child: "ahol Bencének van egy sárkánya", "a hős azt mondja: Én Bence vagyok!".
_TOLD = r"ahol|ami\w*|amely\w*|aki\w*|arr[oó]l|mondja|mondta"
_CONTENT = re.compile(rf"\W*\b(?:{_TOLD}|hogy)\b", re.I)
_PRETENDS = re.compile(rf"\b(?:ha|majd|amikor|mikor|mintha|jatsszuk|jatszom|szerinted|{_TOLD})\b")
_ASKING = re.compile(r"(?:mesel|mond|ker|szeret|jatsz|jatek|olvas|kviz)\w*|\w*mese\w*")
_AGED = re.compile(rf"\b({_NUMBER})(?: es fel)? ?eves\w*")
_AGED_WORDS = re.compile(r"\b(?:[Őő] )?\w+ ?éves\w*")
_TO = re.compile(r"n[aeáé]k$")
_WITH = re.compile(r"\w\w(?:v[ae]l|(\w)\1[ae]l)$")
_ENDING = re.compile(r"\w\w(?:n[ae]k|v[ae]l|(\w)\1[ae]l)$")
_CHILD = r"(?:kis|nagy|kereszt)?(?:unoka|lany|fi|gyerek|gyermek)(?:am|om|em|m)"
_MY_CHILD = re.compile(_CHILD)
_SOMEBODY = re.compile(r"\baz? (?:\w+ ){0,2}\w{2,}n[ae]k$")  # with a level of their own: "taníts matekot a szomszéd fiúnak, hatodikos"
_FOR_CHILD = re.compile(rf"(?:{_CHILD}|(?:kis)?(?:teso|testver|hug|unokahug)(?:om|em|m)|(?:unoka)?ocsem|barat(?:om|nom)|gyerek|kicsi)n[ae]k")
_CHILDREN = re.compile(r"(?:kis|nagy)?(?:(?:unoka|lanya|fia|gyereke|gyermeke|testvere|teso|barata|huga|ocse)im|unokak|gyerekek|gyermekek|kicsik|lanyok|fiuk|sracok)n[ae]k")
_NOT_FOR = re.compile(r"(?:hivnak|hivjak)\b|(?:(?:meg|es) (?:az? )?\w+n[ae]k )*(?:az? (?:\w+ )?\w+(?:ja|je|ai|ei)(?:t|rol|val|vel)?|(?:az? )?(?:\w+ )?\w+(?:ja|je|ai|ei|ete)rol)\b")
# "Annának az új kutyájáról", "Jancsinak meg a Juliskának a kalandjairól"


def household_of(conn, services):
    scope = getattr(conn, "scope", None)
    if scope:
        return scope.household  # Fixed for this connection, unlike the shared service config.
    if hasattr(conn, "voice_household"):
        return conn.voice_household
    from core.utils.history_store import household_of as configured

    return configured(services.config, conn.device_id)


def family_of(conn, services, household):
    scope = getattr(conn, "scope", None)
    if scope and not scope.policy.allows("server_plugin", "family_memory"):
        return []
    return services.family.members(household)


def known_names(conn, services):
    """Reads files, so never call it under the turn lock."""
    household, profiles, family = _home(conn, services)
    return [p["name"] for p in profiles] + [m["name"] for m in family]


def _home(conn, services):
    household, learning = household_of(conn, services), getattr(services, "learning", None)
    return household, learning.children(household) if household and learning else [], family_of(conn, services, household) if household else []


def introduced(text, names):
    """The learning mode without the children's modes (core/learning/base.py) keeps this first version."""
    words = f" {_words(text)} "
    return next((n for n in names if f" {_words(n)} vagyok " in words or f" en vagyok {_words(n)} " in words
                 or f" en {_words(n)} vagyok " in words), "")


def heard(conn, speaker):
    if voiceid.enabled(conn) and isinstance(speaker, voiceid.VoiceTurn):
        decision = speaker.decision
        if decision.level in ("sure", "probable") and decision.name:
            return decision.name, decision.level == "sure"
    return "", False


def resolve(conn, services, text="", speaker=None, *, request=False, lesson=False, name="", sure=False, told=None):
    """Look the listener up. Reads files, so never call it under the turn lock.

    request: the sentence asks for a mode, or with lesson for a lesson, so it may say for whom. name and told, an (age, grade), were said as an
    introduction or in the answer to our question; sure: it is settled whom the name means."""
    before = getattr(conn, "kids_person", None) or Person()
    household, profiles, family = _home(conn, services)
    known = [p["name"] for p in profiles] + [m["name"] for m in family]
    names = {fold(n) for n in known} | (kids.names() if lesson else set())
    other, maybe, certain = _whom(text, names, near=not lesson) if (request or lesson) and not name else None, "", True
    person = other[0] if other else Person(name, introduced=True) if (name := name or introduction(text, known)) else None
    if person:
        if fold(person.name) in _ADULTS and not any(fold(n) == fold(person.name) for n in known):
            person, told = Person(introduced=True), (kids.data()["adult_age"], None)
        if person.name:
            means, maybe = ("", "") if sure else first_names.match(person.name, known)
            unsure = means and not first_names.same(person.name, means)  # A visiting Panni is perhaps not the Anna of this home.
            person = replace(person, name=means or person.name, sure=not maybe, relayed=bool(unsure))
            if person.key == before.key:
                person = replace(person, sure=person.sure or before.sure)
                maybe = "" if before.sure else maybe
        name = person.name
    elif before.introduced:
        person, name = before, before.name
        maybe = "" if before.sure or not name else first_names.match(name, known)[1]
    else:
        name, certain = heard(conn, speaker)
        person = Person(name if certain else "", sure=certain)
        if not name and len(profiles) == 1 and not voiceid.enabled(conn):
            name, certain = profiles[0]["name"], True
    key = family_core._key(name) if name else ""
    profile = next((p for p in profiles if key and family_core._key(p["name"]) == key), None)
    member = next((m for m in family if key and family_core._key(m["name"]) == key), None)
    base = dict(household=household or "", name=name, certain=bool(name) and certain, profile=profile, maybe=maybe)

    def with_age(person, source):
        return Listener(**base, person=person, age=person.age or age_from_grade(person.grade), grade=person.grade, source=source)

    age, grade = told or ((person.age, person.grade) if other else (find_age(text), find_grade(text)))
    if grade or age:
        return with_age(replace(person, age=age, grade=grade), SAID)
    same = bool(person.name) and person.key == before.key
    earlier = replace(person, age=before.age, grade=before.grade) if before.told and (same or not other) else None
    # An unnamed statement belongs to whoever is talking, until somebody is recognised for sure.
    if earlier and (same or not person.name):
        return with_age(earlier, EARLIER)
    person = replace(person, age=None, grade=None)
    age = family_core.current_age(member) if member else None
    if grade := (profile or {}).get("grade"):
        return Listener(**base, person=person, age=age_from_grade(grade), grade=grade, source=PROFILE)
    adult = kids.data()["adult_age"]
    if not base["certain"] and age is not None and age >= adult:
        age = None  # Perhaps a child sounding like a parent.
    if age is not None:
        return Listener(**base, person=person, age=age, source=ADULT if age >= adult else FAMILY)
    if base["certain"] and member and _ADULT.search(_words(member.get("relation") or "")):
        return Listener(**base, person=person, source=ADULT)
    if earlier and not before.name and not person.introduced:
        return with_age(earlier, EARLIER)
    return Listener(**base, person=person)


def lesson_for(conn, services, text):
    """The Person a lesson is asked for, when that is not the speaker, or None."""
    found = _whom(text, {fold(name) for name in known_names(conn, services)} | kids.names(), near=False)
    return found and found[0]


def changes(conn, listener):
    """Somebody else than before has introduced themselves, or the request is for somebody else."""
    before = getattr(conn, "kids_person", None) or Person()
    return listener.person.introduced and (listener.person.key != before.key or not before.introduced)


def answers_for(conn, listener, asked):
    """Whether the listener is the one our question was about. A name that we asked for tells who has been playing all along."""
    if listener.person.other:
        return False
    return asked.step != AGE or not listener.person.name or listener.person.key == Person(asked.about).key


def tells_of_another(conn, services, text):
    """Whether the sentence only tells of somebody else, who is going to play: "A húgom fog játszani, Lili, ő öt éves."."""
    words = _words(text)
    return bool(_OTHER.search(words)) and not _FIRST_PERSON.search(words) and not introduction(text, known_names(conn, services))


def remember(conn, listener):
    """Keep the person for the rest of the connection. A guessed voice never gives a name, and a voice alone is recognised again each time."""
    if listener.source == SAID or listener.person.introduced:
        conn.kids_person = listener.person


def for_board(listener, steps=0):
    """The listener of tic-tac-toe or memory. steps: what somebody of unknown age has wished for in these games. For every other mode the age stays
    unknown."""
    return replace(listener, board=True, level=listener.level if listener.known else steps)


def question(conn, listener, mode, request):
    """(text, Question) to ask before a mode, or None. After a question that got no answer there is no other one on this connection.
    The board games start at once, and the question stays free for the next mode."""
    if mode == "game" and request in games.UNASKED:
        return None
    options = kids.settings(getattr(conn, "config", None))
    if listener.known or listener.person.group or getattr(conn, "kids_asked", False) or options.get("ask_age", True) is False:
        return None
    return ask(conn, CONFIRM if listener.maybe else AGE if listener.named else NAME, listener, mode, request)


def ask(conn, step, listener, mode, request):
    if step == CONFIRM and listener.person.other:
        step = AGE
    if listener.person.other:
        key = "who.age.other" if step == AGE else "who.name.other"
    else:
        key = {NAME: "who.name.story" if mode == "story" else "who.name.play", AGAIN: "who.name.again", CONFIRM: "who.confirm", AGE: "who.age"}[step]
    said, name = lines.of(conn), listener.maybe if step == CONFIRM else listener.name
    text = said.say(key, name=name)
    if key == "who.age.other" and text.split()[0] == said.last("who.name.other").partition(" ")[0]:
        text = said.say(key, name=name)  # Not "Rendben! Csak ..." twice.
    return text, Question(mode, request, step, listener.maybe, about=listener.name)


def answer(conn, services, text, asked):
    """Read the reply to our question. None: it is more than an answer, or something else, so it goes to the model with entry.waiting()."""
    from core.utils import humor

    before = getattr(conn, "kids_person", None) or Person()
    if before.other and (adult := grown_up(conn, services, text, alone=True)) is not None:
        return child_again(conn, services, asked, adult)
    hesitates = not humor.without_hesitation(text) or asked.step != AGE and text.lower().strip(" .,!…") == "hát"
    said = Said(refused=True) if hesitates else understood(text, known_names(conn, services), asked.maybe if asked.step == CONFIRM else "")
    if said is None:
        return None
    if said.no and not (said.name or said.age or said.grade):
        return Reply(resolve(conn, services), AGAIN)
    name = asked.maybe if said.yes else said.name
    speaks = bool(_FIRST_PERSON.search(_words(text)))
    if before.other and grown_age(said.age):
        return child_again(conn, services, asked, "", name)
    if asked.step == AGE and name and fold(name) != fold(before.name) and (said.age or said.grade) and not speaks:
        return None  # "Zsombi öt éves."
    return reply(conn, settled_as(conn, services, asked, name, (said.age, said.grade), speaks), asked, named=bool(name), refused=_DECLINE.fullmatch(_words(text)))


def grown_up(conn, services, text, *, alone=False):
    """The name ("" when it was not said) of a grown-up who introduces themselves instead of the child they ask for: "Ilona vagyok, a nagymama".
    None for anybody else. alone: only when the sentence says nothing more."""
    words, name = _words(text), introduction(text, known_names(conn, services))
    said, rest = words.split(), _AGE_ANSWER.sub(" ", words).split()
    grown = [word for word in said if _ADULT.fullmatch(word) or word in _ADULTS]
    if not (grown or grown_age(find_age(text)) or name and resolve(conn, services, name=name).adult):
        return None
    if not name and not _FIRST_PERSON.search(words) and said != grown:
        return None
    extra = set(rest) - set(grown) - set(_words(name).split()) - _AROUND
    return None if alone and any(not first_names.is_family_name(word) for word in extra) else name


def grown_age(age):
    return (age or 0) >= kids.data()["adult_age"]


def child_again(conn, services, asked, adult, child=""):
    """Greet the grown-up and ask about the child once more, but not a third time. child: the name, when it was said together with an adult's age."""
    listener, say = settled_as(conn, services, asked, child, (None, None), False), lines.of(conn).say
    if asked.step == AGAIN and not listener.named or asked.again:
        return Reply(listener, lead=say("who.skip"))
    return Reply(listener, AGE if listener.named else AGAIN, f"Szia, {adult}!" if adult else "")


def settled_as(conn, services, asked, name, told, speaks):
    """The listener with the answer. speaks: "Bence vagyok" comes from Bence himself, "Bencének" from whoever asked for him."""
    before = getattr(conn, "kids_person", None) or Person()
    listener = resolve(conn, services, name=name, sure=bool(name) and asked.step in (AGAIN, CONFIRM), told=told if any(told) else None)
    if not name:
        return listener
    other = before.other and not speaks and (not before.name or before.key == listener.person.key)
    return replace(listener, person=replace(listener.person, other=other))


def age_in(text, name=""):
    """The (age, grade) of the speaker, or of the named child, in a sentence that says more: "Hat, de a húgom négy.". Behind words about
    somebody or something else ("Van egy kutyám, hét éves.") only the first person counts, and of two ages none."""
    found, elsewhere = set(), False
    for part in filter(str.strip, re.split(r"[.,!?;:]+|\b(?:de|és(?! fél))\b", text, flags=re.I)):
        words = _words(part)
        said, own = understood(re.sub(r"^\s*(?:hanem|de|és|vagy)\b", "", part, flags=re.I)), _FIRST_PERSON.search(words)
        if _OTHER.search(words) or not said and not own:
            elsewhere = True
        elif said and (said.age or said.grade) and (fold(said.name) == fold(name) if said.name else own or not elsewhere):
            found.add((said.age, said.grade))
    return found.pop() if len(found) == 1 else (None, None)


def reply(conn, listener, asked, *, named=True, refused=False):
    say = lines.of(conn).say
    met = named and listener.named and (asked.step != AGE or changes(conn, listener))  # They have just told who it is.
    if listener.known:
        return Reply(listener, lead=say("who.hello", name=listener.name) if met else "")
    if met:
        return Reply(listener, CONFIRM if listener.maybe else AGE)
    return Reply(listener, lead=say("who.skip.name" if refused and asked.step in (NAME, AGAIN) and not listener.person.other else "who.skip"))


_FIRST_PERSON = re.compile(r"\b(?:en|vagyok|lettem|multam|jarok|nevem|hivnak)\b")
# A stop, or no wish to play any more.
_STOP = re.compile(rf"{_FILL}(?:allj(?:al)?(?: meg)?|stop|eleg(?: lesz)?|hagyd abba|fejezd be|csend|hagyjuk(?: abba)?|megse\w*(?: kerem)?|kesobb|ne (?:mesel|mondj|kerdez)\w*|nem akarok (?:mar |most )?jatszani)(?: (?:inkabb|most|mar|robi|mikrobi|kerlek))*")


def moves_on(text):
    """Requests that are never an answer to our question and end what waits behind it."""
    from core.learning import phrases

    return is_exit_phrase(text) or _STOP.fullmatch(_words(text)) is not None or phrases.starts(text)


def save(conn, services, listener):
    """Add the age to somebody the family already knows. A stranger who only plays is not stored, and a stored age never replaced."""
    if (listener.source != SAID or not listener.person.sure or listener.person.relayed or not listener.name or not 3 <= listener.age <= 99
            or listener.person.other and grown_age(listener.age) or listener.grade or not listener.household or not allowed(conn, "server_plugin", "family_memory")):
        return
    try:
        family = services.family.members(listener.household)
        key = family_core._key(listener.name)
        member = next((m for m in family if family_core._key(m["name"]) == key), None)
        if member and family_core.current_age(member) is None:
            services.family.remember(listener.household, member["name"], age=listener.age,
                                     source=family_core.INTRODUCED)
    except Exception as exc:
        log.warning("Introduction not saved (%s)", type(exc).__name__)


def note(conn, sid, mode, listener, *, rules=True, **used):
    """Tell the local history which age this turn used and why. No band when the band's rules were not applied."""
    if not kids.enabled(conn):
        return
    turn_record.kids(conn, sid, dict(mode=mode, age=listener.age, band=listener.band["id"] if rules else "", source=listener.source,
                                     guess=bool(listener.name) and not listener.certain and listener.source in (PROFILE, FAMILY),
                                     **used))
