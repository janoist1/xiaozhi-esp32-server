"""Who is listening and how old they are. The one lookup used by stories, learning and riddles."""
import logging
import re
import time
from dataclasses import dataclass, field, replace

from core import kids, voiceid
from core.agent_policy import allowed
from core.kids import first_names, lines
from core.learning.catalog import find_grade
from core.utils import turn_record
from core.utils.exit_phrases import _words, is_exit_phrase
from core.utils.stop_phrases import fold
from plugins_func.functions import family_core

log = logging.getLogger(__name__)

_UNITS = ("", "egy", "ketto", "harom", "negy", "ot", "hat", "het", "nyolc", "kilenc")
_TENS = {"tiz": 10, "tizen": 10, "husz": 20, "huszon": 20, "harminc": 30, "negyven": 40, "otven": 50, "hatvan": 60,
         "hetven": 70, "nyolcvan": 80, "kilencven": 90}
_NUMBERS = {unit: i for i, unit in enumerate(_UNITS) if unit} | {"ket": 2} | {
    ten + unit: value + i for ten, value in _TENS.items() for i, unit in enumerate(_UNITS)
    if ten not in (("tiz", "husz") if unit else ("tizen", "huszon"))}
_LONG_NUMBERS = _NUMBERS | {"masodik": 2, "kett": 2, "harm": 3, "szaz": 100, "ezer": 1000}
_NUMBER = r"(?:\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + ")"
_AGE = re.compile(rf"\b({_NUMBER})(?: es fel)? ?eves(?:ek)?\b")
_OWN_AFTER = re.compile(r"^ (?:is |mar |meg |csak )?(?:vagyok|lettem|multam|leszek)\b")
_OTHER = re.compile(r"\b(?:teso|testver|baty|ocs|hug|nover|barat|unokate|osztalytars|any(?:a|u|ci)|ap(?:a|u|ci)|kisteso|nagy(?:i|mama|papa|mam|pap)"
                    r"|mama|papa|kutya|macska|cica)\w*")
_NEGATED = re.compile(r"\b(?:nem|sem)(?: vagyok)?(?: meg| mar)?$")
_NURSERY = ((re.compile(r"\bkiscsoport\w*"), 4), (re.compile(r"\bnagycsoport\w*"), 6),
            (re.compile(r"\b(?:kozepso(?: csoport\w*|s\w*)|ov(?:is|odas) vagyok|ovodaba jarok|oviba jarok)\b"), 5))
_BARE_FILLER = {"a", "az", "en", "mar", "meg", "majdnem", "csak", "vagyok", "lettem", "multam", "nemreg", "es", "hogy", "szia",
                "szerintem", "robi", "mikrobi", "nevem", "hivnak", "fel", "ezelott", "pont", "most", "eves", "evesek", "engem", "is"}
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8,
             "kilencedik": 9, "tizedik": 10, "tizenegyedik": 11, "tizenkettedik": 12}
_NAME = r"([A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]{1,19})"
_WEAK_NAME = re.compile(rf"^{_NAME}\s*(?:[,.!]|$)")  # "Bence, hét", but also "Bocsi, hét éves vagyok"
_NAME_PATTERNS = (re.compile(rf"\bnevem (?:az, hogy )?(?:{_NAME.replace('(', '(?:')} )*{_NAME}\b"), re.compile(rf"\b{_NAME}(?: a nevem| vagyok)\b"),
                  re.compile(rf"\b(?:vagyok|én) {_NAME}\b"), _WEAK_NAME)
_WORD = r"[A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]+"
_DATIVE = re.compile(rf"\b{_NAME[:-1]}n[ae]k)(?: is)? h[ií]vnak\b")
_WITH = re.compile(r"\W*(?:(?:[Hh]át|[Aa]z?),? )*([A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]{1,16}(?:v|(\w)\2)[ae]l)\W*")
_NO_NAMES = frozenset(
    "en te mar meg csak most pont szia hello igen nem jo na hat eves vagyok kislany nagylany lany kisfiu nagyfiu fiu gyerek ovis "
    "ovodas iskolas kicsi nagy ehes faradt majdnem robi mikrobi titok mindegy hogy szerintem kerek talan elsos masodikos harmadikos "
    "negyedikes otodikes hatodikos hetedikes nyolcadikos kilencedikes tizedikes anya apa nagymama nagypapa felnott oke persze "
    "nekem nekunk nezd figyelj koszi koszonom semmi senki en is bocsi bocs bocsanat tessek hu huha jaj oh o ja aha izes ize szoval nos varj "
    "varjal halo juj jujj hurra naná nana biztos kozepsos kiscsoportos nagycsoportos iskola ovi ugyes okos kivancsi baratsagos vidam szomoru boldog almos alig mindig jol rosszul beteg eros gyors bator ".split())
_FINAL_E = frozenset(("Zoé", "Noé", "Chloé", "Kloé", "Salomé", "Máté"))  # Other names end in "e" before the dative: Bencének, Bence.
# After our question these are no answers: the child wants no tale or riddle, or something else.
_REFUSES = re.compile(
    r"\bne (?:mesel|mondj|kerdez|jatssz)\w*|\b(?:nem|se|sem) (?:kerek|kerem|kerunk|kell|akarok|akarunk|szeretnek|erdekel)\b"
    r"|\b(?:hagyjuk|hagyd|megse\w*|inkabb|elment a kedvem)\b")
_GO_AHEAD = frozenset("kezdjuk kezdd mesel meselj mondd mondjad johet".split())
_ASKS_ACTION = re.compile(r"\w{2,}(?:j|zz|ssz|ss|ts|[bdgklmnrsvz]d|unk|juk)")
_ADULT = re.compile(r"\b(?:apa|apu|apja|anya|anyu|anyja|edes\w+|nagy(?:mama|papa|anya|apa|szulo)\w*|nagy(?:anyja|apja)|mama|papa"
                    r"|ferj\w*|feleseg\w*|szulo\w*|hazigazda|tulajdonos\w*|gazda\w*)\b")
_FILL = r"(?:(?:na|hat|jo|az|ez|de|csak|mar|akkor|inkabb|kerlek|legyszi|robi|mikrobi) )*"
_DECLINE = re.compile(rf"{_FILL}(?:nem (?:mondom|tudom|akarom|szeretnem|arulom)(?: (?:meg|el|megmondani|elmondani|elarulni|(?:hogy )?hany eves vagyok))?"
                      r"|titok|mindegy)(?: (?:robi|mikrobi|kerlek))?")
_START = re.compile(rf"{_FILL}(?:nekem|nekunk|velem|velunk|kezdjuk(?: el)?|kezdd(?: el)?|mondd(?: el| mar)?|mondjad|mesel(?:j|d)(?: mar)?|johet|mehet|igen|jo|oke|ok|rendben|persze)"
                    r"(?: (?:johet|mehet|kezdjuk|kezdd|mondd|mondjad|meselj|el|mar|akkor|kerlek|robi|mikrobi))*")
_NO = re.compile(r"(?:nem|dehogy\w*)\b")
_NO_FIRST = re.compile(r"^\W*(?:nem|dehogy\w*)\b\W*", re.I)
_RATHER = re.compile(rf"\bhanem (?:az? |én )?{_NAME}")
_YES = frozenset("igen ja aha persze az en vagyok pontosan nana jol hallod hallottad ugy van".split())  # to "Te vagy az, Anna?"
_MAX_ANSWER_WORDS = 10
_NOT_A_REPLY = frozenset("stop allj csend halk hallgass eleg vege megallj pihenj aludj kesobb holnap most segits segitseg rendben helyes szuper "
                         "ugyes klassz jo reggelt napot estet ejszakat viszlat kosz bocsika varj".split())
ASK_SECONDS = 90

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
        return kids.data()["bands"][-1] if self.adult else kids.band_for(self.age)


@dataclass(frozen=True)
class Question:
    """What the robot has asked, and what to start afterwards."""
    mode: str
    request: str = field(repr=False)
    step: str = NAME
    maybe: str = field(default="", repr=False)  # the person it asked about
    asked: float = field(default_factory=time.monotonic)

    @property
    def expired(self):
        return time.monotonic() - self.asked > ASK_SECONDS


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
_INTRODUCTION = re.compile(rf"(?:{_HELLO} )*(?:{_HELLO}|(?!nem )(?:\w+ )?\w+ vagyok|(?:az? )?(?:en )?nevem (?:\w+ )?\w+|(?:\w+ )?\w+n[ae]k hivnak)")


def request_only(text):
    """The rest of "Szia! Zsófi vagyok. Mondj egy találós kérdést, hét éves vagyok!" or "Mesélj az unokámnak, Bencének!", or "" when it
    says nothing about anybody."""
    if found := _whom(text):
        return found[1]
    parts = [part.strip() for part in re.split(r"[,.!?;]+", text) if part.strip()]
    rest = [part for part in parts if find_age(part) is None and find_grade(part) is None and not _INTRODUCTION.fullmatch(_words(part))]
    return ", ".join(rest) if len(rest) < len(parts) else ""


def age_from_grade(grade):
    return grade + 6


def answered_age(text, name=""):
    """An age in the reply to our question, where "Hét." or "Bence, hét" is enough."""
    if len(text.split()) > 1:
        text = re.sub(r"\b[Hh]át\b,?", "", text)  # Without its accent it means six.
    text = re.sub(r"^\s*[Őő]\b", "", text)  # "Ő hat éves", about the child they ask for.
    age = find_age(text)
    if age is not None:
        return age
    capitals = {_words(w) for w in re.findall(r"\b[A-ZÁÉÍÓÖŐÚÜŰ]\w+", text)}  # "Kovács Bence, nyolc", but "Nyolc." stays
    said = [w for w in _words(text).split() if w not in _BARE_FILLER and w not in _words(name).split()
            and (w not in capitals or number(w) or w in _ORDINALS)]
    if len(said) == 2 and said[0] == "hat":
        said = said[1:]  # "Hát hét": the folded "hát" also means six.
    if len(said) == 1 and not _NEGATED.search(_words(text).partition(said[0])[0].rstrip()):
        grade = _ORDINALS.get(said[0])
        return age_from_grade(grade) if grade else number(said[0])
    return None


def _their_age(text, name):
    """The age in the reply, sentence by sentence: "Jaj, köszönöm! Bence hat éves, kedves robot." Not that of somebody else who is named."""
    own = fold(name).split()
    for sentence in re.split(r"[.!?]+", text):
        words = _words(sentence)
        if own and (m := re.search(rf"\b{re.escape(own[-1])} (?:(?:mar|most|is|meg|csak|pont) )*{_AGED.pattern}", words)) and number(m[1]):
            return number(m[1])
        named = [word for word in re.findall(_WORD, sentence) if fold(word) not in own and first_names.is_name(word) and _can_be_name(word)]
        if (not named or "vagyok" in words.split() or not own) and (age := answered_age(sentence, name)) is not None:
            return age
    return None


def bare_number(text):
    """"Hét." after "Hányadikos vagy?" is a grade, like "7"."""
    value = number(_words(text))
    return value if value and value <= 10 else None


def answered_name(text):
    """A first name in the reply to our question. Rather none than a wrong one."""
    if m := _DATIVE.search(text):
        return _nominative(m.group(1))
    if (m := _WITH.fullmatch(text)) and first_names.is_name(name := _nominative(m[1])):
        return name  # "Kivel fogok játszani?" "Annával."
    for pattern in _NAME_PATTERNS:
        for m in pattern.finditer(text):
            if _can_be_name(m.group(1)):
                return m.group(1)
    return ""


def _can_be_name(said):
    word = _words(said)
    return word not in _NO_NAMES and number(word) is None and not word.endswith("eves") and find_grade(word) is None


def _nominative(said):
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
            said = _nominative(m[1]) if pattern is _DATIVE else m[1]
            if fold(said) in spoken or _can_be_name(said) and (first_names.is_name(said) or first_names.match(said, known)[0]):
                return said
    return ""


def _whom(text, known=()):
    """(the person a request is for, the request without them), or None when it is for the speaker: "az unokámnak, Bencének, hatéves",
    "az unokám, Bence, szívesen hallana egy mesét", "mesélj Annának". Name and age as far as they were given, never those of the adult who speaks."""
    said = re.findall(r"[^\W_]+", text)
    words, spoken = [fold(word) for word in said], {fold(name) for name in known}

    def called(i, near=False):
        """The name at this place, or "". Beside "az unokámnak" a rare name counts too."""
        if not 0 <= i < len(said) or not said[i][0].isupper():
            return ""
        forms = [name for name in (said[i], _TO.search(said[i]) and _nominative(said[i])) if name and _can_be_name(name)]
        return next((name for name in forms if fold(name) in spoken or first_names.is_name(name)), forms[1] if near and len(forms) > 1 else "")

    for i, word in enumerate(words):
        relative, places = _FOR_CHILD.fullmatch(word), ()
        after = next((j for j in range(i + 1, len(words)) if words[j] not in _LINKS), i + 1)
        if _MY_CHILD.fullmatch(word):
            places = (after,)
        elif relative:
            places = (i + 1, i - 1, *(j for j in range(i + 2, len(said)) if _TO.search(words[j])))
        elif _TO.search(word) and not _NOT_FOR.match(" ".join(words[i + 1:])):
            places = (i,)
        at = next((j for j in places if called(j, relative and j == i + 1)), None)
        if at is None and not relative:
            continue
        # The age stands right before "unokámnak" or somewhere behind it.
        start = next((j for j in (i - 2, i - 1) if j >= 0 and _AGED.fullmatch(" ".join(words[j:i]))), i)
        rest = " ".join(words[start:])
        age = next((n for m in _AGED.finditer(rest) if not _OWN_AFTER.match(rest[m.end():]) and (n := number(m[1])) and n < kids.data()["adult_age"]), None)
        grade = None if age or "vagyok" in words else find_grade(rest)
        left = [w for j, w in enumerate(said) if j not in (i, at) and not start <= j < i and not (j == start - 1 and words[j] in ("a", "az"))]
        return Person(called(at, True) if at is not None else "", age, grade, introduced=True), _AGED_WORDS.sub(" ", " ".join(left)).strip()
    return None


_PRETENDS = re.compile(r"\b(?:ha|majd|amikor|mikor|mintha|jatsszuk|jatszom|szerinted)\b")
_AGED = re.compile(rf"\b({_NUMBER})(?: es fel)? ?eves\w*")
_AGED_WORDS = re.compile(r"\b(?:[Őő] )?\w+ ?éves\w*")
_TO = re.compile(r"n[ae]k$")
_CHILD = r"(?:kis|nagy|kereszt)?(?:unoka|lany|fi|gyerek|gyermek)(?:am|om|em|m)"
_MY_CHILD = re.compile(rf"{_CHILD}(?:at|et)?")
_LINKS = frozenset("pedig neve meg a az".split())  # "a kisunokám pedig Bence"
_FOR_CHILD = re.compile(rf"(?:{_CHILD}|(?:kis)?(?:teso|testver|hug|unokahug)(?:om|em|m)|(?:unoka)?ocsem|barat(?:om|nom)|gyerek(?:ek|eim)?|unokaim|kicsi(?:k)?)n[ae]k")
_NOT_FOR = re.compile(r"(?:hivnak|hivjak)\b|(?:(?:meg|es) (?:az? )?\w+n[ae]k )*(?:az? (?:\w+ )?\w+(?:ja|je|ai|ei)(?:t|rol|val|vel)?|(?:az? )?(?:\w+ )?\w+(?:ja|je|ai|ei|ete)rol)\b")
# "Annának az új kutyájáról", "Jancsinak meg a Juliskának a kalandjairól"


def _name_only(text, name):
    return set(_words(text).split()) <= _BARE_FILLER | {"nevem", "hivnak"} | set(_words(name).split()) | {_words(name)} or bool(
        _DATIVE.fullmatch(text.strip(" .!")))


def _said_clearly(text, name):
    """Whether the name may be stored. "Tessék, hét éves vagyok" could be any first word."""
    others = [p for p in _NAME_PATTERNS if p is not _WEAK_NAME]
    return bool(_DATIVE.search(text)) or any(m.group(1) == name for p in others for m in p.finditer(text)) or "vagyok" not in _words(text)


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


def resolve(conn, services, text="", speaker=None, *, request=False, name="", sure=False, clear=True):
    """Look the listener up. Reads files, so never call it under the turn lock.

    request: the sentence asks for something, so it may say for whom. A name given by the caller was said as an introduction or in the answer
    to our question; sure: it is settled whom it means; clear=False: "Anna, hét éves vagyok" may only call Anna."""
    before = getattr(conn, "kids_person", None) or Person()
    household, profiles, family = _home(conn, services)
    known = [p["name"] for p in profiles] + [m["name"] for m in family]
    other, maybe, certain = _whom(text, known) if request and not name else None, "", True
    person = other[0] if other else Person(name, introduced=True) if (name := name or introduction(text, known)) else None
    if person:
        if person.name:
            means, maybe = ("", "") if sure else first_names.match(person.name, known)
            exact = next((n for n in known if fold(n) == fold(person.name)), "")
            person = replace(person, name=exact or means or person.name, sure=clear and not maybe and (sure or bool(exact) or not means))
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

    def told(person, source):
        return Listener(**base, person=person, age=person.age or age_from_grade(person.grade), grade=person.grade, source=source)

    grade, age = (person.grade, person.age) if other else (find_grade(text), find_age(text))
    if grade or age:
        return told(replace(person, age=age, grade=grade), SAID)
    same = bool(person.name) and person.key == before.key
    earlier = replace(person, age=before.age, grade=before.grade) if before.told and (same or not other) else None
    # An unnamed statement belongs to whoever is talking, until somebody is recognised for sure.
    if earlier and (same or not person.name):
        return told(earlier, EARLIER)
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
        return told(earlier, EARLIER)
    return Listener(**base, person=person)


def changes(conn, listener):
    """Somebody else than before has introduced themselves, or the request is for somebody else."""
    before = getattr(conn, "kids_person", None) or Person()
    return listener.person.introduced and (listener.person.key != before.key or not before.introduced)


def remember(conn, listener):
    """Keep the person for the rest of the connection. A guessed voice never gives a name, and a voice alone is recognised again each time."""
    if listener.source == SAID or listener.person.introduced:
        conn.kids_person = listener.person


def question(conn, listener, mode, request):
    """(text, Question) to ask before a mode, or None. After a question that got no answer there is no other one on this connection."""
    options = kids.settings(getattr(conn, "config", None))
    if listener.known or getattr(conn, "kids_asked", False) or options.get("ask_age", True) is False:
        return None
    return ask(conn, CONFIRM if listener.maybe else AGE if listener.named else NAME, listener, mode, request)


def ask(conn, step, listener, mode, request):
    key = {NAME: "who.name.story" if mode == "story" else "who.name.play", AGAIN: "who.name.again", CONFIRM: "who.confirm", AGE: "who.age"}[step]
    text = lines.of(conn).say(key, name=listener.maybe if step == CONFIRM else listener.name)
    return text, Question(mode, request, step, listener.maybe)


def answer(conn, services, text, speaker, asked):
    """Read the reply to our question. None: the child went on to something else."""
    from core.utils import humor

    known, words = known_names(conn, services), _words(text)
    if _whom(text, known):  # "Ilona vagyok, de a mesét Bencének szánom."
        return _reply(conn, resolve(conn, services, text, speaker, request=True), asked)
    settled = asked.step in (AGAIN, CONFIRM)
    no = asked.step == CONFIRM and _NO.match(words)
    said = _NO_FIRST.sub("", text) if no else text
    name = clearly = introduction(said, known)
    if not name and len(words.split()) <= _MAX_ANSWER_WORDS:
        name = answered_name(said)
        clearly = name if _WITH.fullmatch(said) else ""
    if no and fold(name) == fold(asked.maybe):  # "Nem Anna vagyok, hanem Hanna."
        name = clearly = m[1] if (m := _RATHER.search(text)) else ""
    unsure = words == "hat" and "hát" in said.lower() and asked.step != AGE  # "Hát..." is six only as an answer about the age.
    age = None if unsure else _their_age(said, name or (getattr(conn, "kids_person", None) or Person()).name)
    refused = _DECLINE.fullmatch(words) or not no and words in ("nem", "nem koszonom")
    if no and not name and age is None and not refused:
        return None if _wants_else(words) else Reply(resolve(conn, services), AGAIN)
    if asked.step == CONFIRM and not no and (fold(name) == fold(asked.maybe) or not name and set(words.split()) <= _YES):
        name = clearly = asked.maybe
    silent = unsure or not humor.without_hesitation(text)
    if age is None and not refused and _wants_else(words, met=bool(clearly)) and not (name and _name_only(text, name)):
        return None
    if age is None and re.fullmatch(_NAME, said.strip(" .,!?")) and not (first_names.is_name(name) or any(first_names.match(name, known))):
        name = clearly = ""  # "Pizza." and "Tényleg." have the shape of a name too.
    listener = resolve(conn, services, said, speaker, name=name, sure=settled and bool(name), clear=not name or _said_clearly(said, name))
    if age is not None and listener.source != SAID:
        listener = replace(listener, age=age, grade=None, source=SAID, person=replace(listener.person, age=age, grade=None))
    # Only an age, a name, a refusal to tell, a go-ahead or a mere "öö" resumes. Anything else is an ordinary turn.
    if listener.source == SAID or clearly or (name and _name_only(said, name) and not _no_name(words)) or refused or silent or _START.fullmatch(words):
        return _reply(conn, listener, asked, named=bool(name), refused=refused)
    return None


def _reply(conn, listener, asked, *, named=True, refused=False):
    say = lines.of(conn).say
    met = named and listener.named and (asked.step != AGE or changes(conn, listener))  # They have just told who it is.
    if listener.known:
        return Reply(listener, lead=say("who.hello", name=listener.name) if met else "")
    if met:
        return Reply(listener, CONFIRM if listener.maybe else AGE)
    return Reply(listener, lead=say("who.skip.name" if refused and asked.step in (NAME, AGAIN) else "who.skip"))


def _no_name(words):
    """"Stop." and "Elég." look like a bare name. Said alone, a known command or courtesy is none."""
    from core.utils import humor, stop_phrases

    return bool(is_exit_phrase(words) or words in humor._COMMANDS or stop_phrases.fold(words) in _NOT_A_REPLY
                or (humor._COMMAND_WORDS | humor._SMALL_TALK).intersection(words.split()))


def _wants_else(words, met=False):
    """met: they have just introduced themselves, so a question to the robot beside it does not hold up what they asked for."""
    from core.utils import humor

    said = words.split()
    return bool(_REFUSES.search(words) or humor._FEELING.search(words) or (not met and len(said) > 1 and humor._QUESTION.intersection(said))
                or any(_ASKS_ACTION.fullmatch(word) for word in said[:2] if word not in _GO_AHEAD))


def moves_on(text):
    """Requests that are never an answer to our question."""
    from core.learning import phrases

    return is_exit_phrase(text) or phrases.aside(text) or phrases.starts(text)


def save(conn, services, listener):
    """Add the age to somebody the family already knows. A stranger who only plays is not stored, and a stored age never replaced."""
    if (listener.source != SAID or not listener.person.sure or not listener.name or not 3 <= listener.age <= 99
            or listener.grade or not listener.household or not allowed(conn, "server_plugin", "family_memory")):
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
