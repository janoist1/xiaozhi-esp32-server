"""Who is listening and how old they are. The one lookup used by stories, learning and riddles."""
import logging
import re
import time
from dataclasses import dataclass, field, replace

from core import kids, voiceid
from core.agent_policy import allowed
from core.kids import level
from core.learning.catalog import find_grade
from core.utils import turn_record
from core.utils.exit_phrases import _words, is_exit_phrase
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
_DATIVE = re.compile(rf"\b{_NAME[:-1]}n[ae]k)(?: is)? h[ií]vnak\b")
_NO_NAMES = frozenset(
    "en te mar meg csak most pont szia hello igen nem jo na hat eves vagyok kislany nagylany lany kisfiu nagyfiu fiu gyerek ovis "
    "ovodas iskolas kicsi nagy ehes faradt majdnem robi mikrobi titok mindegy hogy szerintem kerek talan elsos masodikos harmadikos "
    "negyedikes otodikes hatodikos hetedikes nyolcadikos kilencedikes tizedikes anya apa nagymama nagypapa felnott oke persze "
    "nezd figyelj koszi koszonom semmi senki en is bocsi bocs bocsanat tessek hu huha jaj oh o ja aha izes ize szoval nos varj "
    "varjal halo juj jujj hurra naná nana biztos kozepsos kiscsoportos nagycsoportos iskola ovi ugyes okos kivancsi baratsagos vidam szomoru boldog almos alig mindig jol rosszul beteg eros gyors bator ".split())
_FINAL_E = frozenset(("Zoé", "Noé", "Chloé", "Kloé", "Salomé"))  # Other names end in "e" before the dative: Bencének, Bence.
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
_START = re.compile(rf"{_FILL}(?:kezdjuk(?: el)?|kezdd(?: el)?|mondd(?: el| mar)?|mondjad|mesel(?:j|d)(?: mar)?|johet|mehet|igen|jo|oke|ok|rendben|persze)"
                    r"(?: (?:johet|mehet|kezdjuk|kezdd|mondd|mondjad|meselj|el|mar|akkor|kerlek|robi|mikrobi))*")
_MAX_ANSWER_WORDS = 10
_NOT_A_REPLY = frozenset("stop allj csend halk hallgass eleg vege megallj pihenj aludj kesobb holnap most segits segitseg rendben helyes szuper "
                         "ugyes klassz jo reggelt napot estet ejszakat viszlat kosz bocsika varj".split())
ASK_SECONDS = 90

# Where the age came from. The admin page translates these.
SAID, EARLIER, PROFILE, FAMILY, ADULT, UNKNOWN = "said", "earlier", "profile", "family", "adult", "unknown"


@dataclass(frozen=True)
class Listener:
    household: str = ""
    name: str = ""            # also of a probable voice; use it only when certain
    certain: bool = False
    age: int | None = None
    grade: int | None = None
    source: str = UNKNOWN
    profile: dict | None = field(default=None, repr=False)
    level: int = 0            # so many bands harder (or easier) than the age says, by the child's wish
    named: bool = False       # somebody said the name, or the voice is sure; not just the only profile

    @property
    def known(self):
        return self.source != UNKNOWN

    @property
    def adult(self):
        return self.source == ADULT or (self.age is not None and self.age >= kids.data()["adult_age"])

    @property
    def band(self):
        return kids.data()["bands"][-1] if self.adult else level.move(kids.band_for(self.age), self.level)


@dataclass(frozen=True)
class Said:
    """What the child said about themselves on this connection."""
    key: str = ""
    age: int | None = None
    grade: int | None = None


@dataclass(frozen=True)
class Question:
    mode: str
    request: str = field(repr=False)
    asked: float = field(default_factory=time.monotonic)

    @property
    def expired(self):
        return time.monotonic() - self.asked > ASK_SECONDS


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
    """The speaker's own age in ordinary talk ("tíz éves vagyok"), kept for later. Only a plain statement about themselves counts."""
    words = _words(text)
    if "vagyok" not in words.split() or _IF.search(words) or "?" in text:
        return None
    for clause in re.split(r"[,.!;:]+", text):
        said = _words(clause)
        if "vagyok" in said.split() and not _OTHER.search(said) and not _NEGATED.search(said.partition(" vagyok")[0]) \
                and (_AGE.search(said) or find_grade(clause)):
            listener = resolve(conn, services, clause, speaker)
            return listener if listener.source == SAID else None
    return None


_HELLO = r"(?:szia|sziasztok|szervusz|hello|hali|hallo|jo (?:reggelt|napot|estet)|robi|mikrobi|en)"
_INTRODUCTION = re.compile(rf"(?:{_HELLO} )*(?:{_HELLO}|(?!nem )(?:\w+ )?\w+ vagyok|(?:az? )?(?:en )?nevem (?:\w+ )?\w+|(?:\w+ )?\w+n[ae]k hivnak)")


def request_only(text):
    """The rest of "Szia! Zsófi vagyok. Mondj egy találós kérdést, hét éves vagyok!", or "" when nobody was introduced."""
    parts = [part.strip() for part in re.split(r"[,.!?;]+", text) if part.strip()]
    rest = [part for part in parts if find_age(part) is None and find_grade(part) is None and not _INTRODUCTION.fullmatch(_words(part))]
    return ", ".join(rest) if len(rest) < len(parts) else ""


def age_from_grade(grade):
    return grade + 6


def answered_age(text, name=""):
    """An age in the reply to our question, where "Hét." or "Bence, hét" is enough."""
    age = find_age(text)
    if age is not None:
        return age
    names = {_words(w) for w in re.findall(r"\b[A-ZÁÉÍÓÖŐÚÜŰ]\w+", text)}  # "Kovács Bence, nyolc", but "Nyolc." stays
    said = [w for w in _words(text).split() if w not in _BARE_FILLER and w not in _words(name).split()
            and (w not in names or number(w) or w in _ORDINALS)]
    if len(said) == 2 and said[0] == "hat":
        said = said[1:]  # "Hát hét": the folded "hát" also means six.
    if len(said) == 1 and not _NEGATED.search(_words(text).partition(said[0])[0].rstrip()):
        grade = _ORDINALS.get(said[0])
        return age_from_grade(grade) if grade else number(said[0])
    return None


def bare_number(text):
    """"Hét." after "Hányadikos vagy?" is a grade, like "7"."""
    value = number(_words(text))
    return value if value and value <= 10 else None


def answered_name(text):
    """A first name in the reply to our question. Rather none than a wrong one."""
    if m := _DATIVE.search(text):
        name = m.group(1)[:-3]
        return name if name in _FINAL_E else name[:-1] + {"á": "a", "é": "e"}.get(name[-1], name[-1])
    for pattern in _NAME_PATTERNS:
        for m in pattern.finditer(text):
            word = _words(m.group(1))
            if (word not in _NO_NAMES and number(word) is None and not word.endswith("eves") and find_grade(word) is None):
                return m.group(1)
    return ""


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


def introduced(text, names):
    words = f" {_words(text)} "
    return next((n for n in names if f" {_words(n)} vagyok " in words or f" en vagyok {_words(n)} " in words
                 or f" en {_words(n)} vagyok " in words), "")


def heard(conn, speaker):
    if voiceid.enabled(conn) and isinstance(speaker, voiceid.VoiceTurn):
        decision = speaker.decision
        if decision.level in ("sure", "probable") and decision.name:
            return decision.name, decision.level == "sure"
    return "", False


def resolve(conn, services, text="", speaker=None, *, name="", clear=True):
    """Look the listener up. Reads files, so never call it under the turn lock.

    A name given by the caller was said in the answer to our question; clear=False when it may be no name at all."""
    said = getattr(conn, "kids_said", None) or Said()
    household = household_of(conn, services)
    learning = getattr(services, "learning", None)
    profiles = learning.children(household) if household and learning else []
    family = family_of(conn, services, household) if household else []
    names = [p["name"] for p in profiles] + [m["name"] for m in family]
    name, certain, named = name or introduced(text, names), True, clear
    if not name:
        name, certain = heard(conn, speaker)
        named = certain
    if not name and len(profiles) == 1 and not voiceid.enabled(conn):
        name, certain, named = profiles[0]["name"], True, False
    key = family_core._key(name) if name else ""
    profile = next((p for p in profiles if key and family_core._key(p["name"]) == key), None)
    member = next((m for m in family if key and family_core._key(m["name"]) == key), None)
    base = dict(household=household or "", name=name, certain=bool(name) and certain, profile=profile,
                named=bool(name) and named)

    grade, age = find_grade(text), find_age(text)
    if grade or age:
        return Listener(**base, age=age or age_from_grade(grade), grade=grade, source=SAID)
    # An unnamed statement belongs to whoever is talking, until somebody is recognised for sure.
    earlier = Listener(**base, age=said.age or age_from_grade(said.grade), grade=said.grade,
                       source=EARLIER) if said.age or said.grade else None
    if earlier and (not base["named"] or said.key == key):
        return earlier
    age = family_core.current_age(member) if member else None
    if grade := (profile or {}).get("grade"):
        return Listener(**base, age=age_from_grade(grade), grade=grade, source=PROFILE)
    adult = kids.data()["adult_age"]
    if not base["certain"] and age is not None and age >= adult:
        age = None  # Perhaps a child sounding like a parent.
    if age is not None:
        return Listener(**base, age=age, source=ADULT if age >= adult else FAMILY)
    if base["certain"] and member and _ADULT.search(_words(member.get("relation") or "")):
        return Listener(**base, source=ADULT)
    return earlier if earlier and not said.key else Listener(**base)


def remember(conn, listener):
    """Keep what was said for the rest of the connection. A guessed voice never gives it a name."""
    if listener.source == SAID:
        key = family_core._key(listener.name) if listener.named else ""
        conn.kids_said = Said(key, listener.age, listener.grade)


def question(conn, listener, mode, request):
    """The question to ask before a riddle or a tale, or None. At most once per connection."""
    options = kids.settings(getattr(conn, "config", None))
    if listener.known or getattr(conn, "kids_asked", False) or options.get("ask_age", True) is False:
        return None
    ask, mode_text = kids.data()["ask"], "story" if mode == "story" else "riddle"
    text = ask[f"{mode_text}_named"].replace("{name}", listener.name) if listener.certain else ask[mode_text]
    return text, Question(mode, request)


def answer(conn, services, text, speaker):
    """Read the reply to our question. None: the child went on to something else."""
    name = answered_name(text) if len(_words(text).split()) <= _MAX_ANSWER_WORDS else ""
    age = answered_age(text, name)
    words = _words(text)
    if age is None and not _DECLINE.fullmatch(words) and _wants_else(words) and not (name and _name_only(text, name)):
        return None
    listener = resolve(conn, services, text, speaker, name=name, clear=not name or _said_clearly(text, name))
    if age is not None and listener.source != SAID:
        listener = replace(listener, age=age, grade=None, source=SAID)
    if age is None and re.fullmatch(_NAME, text.strip(" .,!?")) and not _is_name(conn, services, listener, name):
        name = ""  # "Pizza." and "Tényleg." have the shape of a name too.
    # Only an age, a name, a refusal to tell or a go-ahead resumes. Anything else is an ordinary turn.
    if listener.source == SAID or (name and _name_only(text, name) and not _no_name(words)) or _DECLINE.fullmatch(words) or _START.fullmatch(words):
        return listener
    return None


def _is_name(conn, services, listener, name):
    """A common first name, or one this household already uses."""
    return bool(listener.profile) or family_core._key(name) in kids.names() or any(
        family_core._key(m["name"]) == family_core._key(name) for m in (family_of(conn, services, listener.household) if listener.household else ()))


def _no_name(words):
    """"Stop." and "Elég." look like a bare name. Said alone, a known command or courtesy is none."""
    from core.utils import humor, stop_phrases

    return bool(is_exit_phrase(words) or words in humor._COMMANDS or stop_phrases.fold(words) in _NOT_A_REPLY
                or (humor._COMMAND_WORDS | humor._SMALL_TALK).intersection(words.split()))


def _wants_else(words):
    from core.utils import humor

    said = words.split()
    return bool(_REFUSES.search(words) or humor._FEELING.search(words) or (len(said) > 1 and humor._QUESTION.intersection(said))
                or any(_ASKS_ACTION.fullmatch(word) for word in said[:2] if word not in _GO_AHEAD))


def moves_on(text):
    """Requests that are never an answer to our question."""
    from core.learning import phrases

    return is_exit_phrase(text) or phrases.aside(text) or phrases.starts(text)


def save(conn, services, listener):
    """Add the age to somebody the family already knows. A stranger who only plays is not stored, and a stored age never replaced."""
    if (listener.source != SAID or not listener.named or not listener.name or not 3 <= listener.age <= 99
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
