"""Who is listening and how old they are. The one lookup used by stories, learning and riddles."""
import logging
import re
import time
from dataclasses import dataclass, field

from core import kids, voiceid
from core.agent_policy import allowed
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
_NUMBER = r"(?:\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + ")"
_AGE = re.compile(rf"\b({_NUMBER})(?: es fel)? ?eves(?:ek)?\b")
_OWN_AFTER = re.compile(r"^ (?:is |mar |meg |csak )?(?:vagyok|lettem|multam|leszek)\b")
_OTHER_BEFORE = re.compile(
    r"\b(?:teso|testver|baty|ocs|hug|nover|barat|unokate|osztalytars|anya|apa|kisteso|nagy(?:mama|papa)|kutya|macska|cica)\w*"
    r"(?: (?:mar|meg|is|most|csak))?$")
_NURSERY = ((re.compile(r"\bkiscsoport\w*"), 4), (re.compile(r"\bnagycsoport\w*"), 6),
            (re.compile(r"\b(?:kozepso(?: csoport\w*|s\w*)|ov(?:is|odas) vagyok|ovodaba jarok|oviba jarok)\b"), 5))
_BARE_FILLER = {"a", "az", "en", "mar", "meg", "majdnem", "csak", "vagyok", "lettem", "multam", "nemreg", "es", "hogy", "szia",
                "szerintem", "robi", "mikrobi", "nevem", "hivnak", "fel", "ezelott", "pont", "most"}
_ORDINALS = {"elso": 1, "masodik": 2, "harmadik": 3, "negyedik": 4, "otodik": 5, "hatodik": 6, "hetedik": 7, "nyolcadik": 8,
             "kilencedik": 9, "tizedik": 10, "tizenegyedik": 11, "tizenkettedik": 12}
_NAME = r"([A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű]{1,19})"
_NAME_PATTERNS = (re.compile(rf"\bnevem (?:az, hogy )?{_NAME}\b"), re.compile(rf"\b{_NAME}(?: a nevem| vagyok)\b"),
                  re.compile(rf"\b(?:vagyok|én) {_NAME}\b"), re.compile(rf"^{_NAME}\s*[,.]"))
_DATIVE = re.compile(rf"\b{_NAME[:-1]}n[ae]k)(?: is)? h[ií]vnak\b")
_NO_NAMES = frozenset(
    "en te mar meg csak most pont szia hello igen nem jo na hat eves vagyok kislany nagylany lany kisfiu nagyfiu fiu gyerek ovis "
    "ovodas iskolas kicsi nagy ehes faradt majdnem robi mikrobi titok mindegy hogy szerintem kerek talan elsos masodikos harmadikos "
    "negyedikes otodikes hatodikos hetedikes nyolcadikos kilencedikes tizedikes anya apa nagymama nagypapa felnott oke persze "
    "nezd figyelj koszi koszonom semmi senki en is".split())
_ADULT = re.compile(r"\b(?:apa|apu|apja|anya|anyu|anyja|edes\w+|nagy(?:mama|papa|anya|apa|szulo)\w*|nagy(?:anyja|apja)|mama|papa"
                    r"|ferj\w*|feleseg\w*|szulo\w*|hazigazda|tulajdonos\w*|gazda\w*)\b")
_DECLINE = re.compile(r"\b(?:nem (?:mondom|tudom|akarom|szeretnem|arulom)|titok|mindegy|hagyjuk|semmi|minek|miert|nem|kezdjuk|kezdd|na|johet)\b")
_MAX_ANSWER_WORDS = 10
_SHORT_WORDS = 3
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


def find_age(text):
    """The speaker's own age in a sentence. "A tesóm öt, én hét éves vagyok" is seven."""
    words, first = _words(text), None
    for m in _AGE.finditer(words):
        before, value = words[:m.start()].rstrip(), number(m.group(1))
        if not value:
            continue
        if _OWN_AFTER.match(words[m.end():]) or re.search(r"\ben(?: mar| meg| csak| is)?$", before):
            return value
        if first is None and not _OTHER_BEFORE.search(before) and words[m.end():].strip() in ("", "robi", "mikrobi"):
            first = value
    if first is None:
        first = next((age for pattern, age in _NURSERY
                      for m in [pattern.search(words)] if m and not _OTHER_BEFORE.search(words[:m.start()].rstrip())), None)
    return first


def without_age(text):
    """The rest of "Mondj egy találós kérdést, hét éves vagyok!", or "" when no age was given."""
    parts = [part.strip() for part in re.split(r"[,.!?;]+", text) if part.strip()]
    rest = [part for part in parts if find_age(part) is None and find_grade(part) is None]
    return ", ".join(rest) if len(rest) < len(parts) else ""


def age_from_grade(grade):
    return grade + 6


def answered_age(text, name=""):
    """An age in the reply to our question, where "Hét." or "Bence, hét" is enough."""
    age = find_age(text)
    if age is not None:
        return age
    said = [w for w in _words(text).split() if w not in _BARE_FILLER and w not in _words(name).split()]
    if len(said) == 2 and said[0] == "hat":
        said = said[1:]  # "Hát hét": the folded "hát" also means six.
    if len(said) == 1:
        grade = _ORDINALS.get(said[0])
        return age_from_grade(grade) if grade else number(said[0])
    return None


def answered_name(text):
    """A first name in the reply to our question. Rather none than a wrong one."""
    if m := _DATIVE.search(text):
        name = m.group(1)[:-3]
        return name[:-1] + {"á": "a", "é": "e"}.get(name[-1], name[-1])
    for pattern in _NAME_PATTERNS:
        for m in pattern.finditer(text):
            word = _words(m.group(1))
            if word not in _NO_NAMES and number(word) is None:
                return m.group(1)
    return ""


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


def resolve(conn, services, text="", speaker=None, *, name=""):
    """Look the listener up. Reads files, so never call it under the turn lock.

    A name given by the caller was said in the answer to our question."""
    said = getattr(conn, "kids_said", None) or Said()
    household = household_of(conn, services)
    learning = getattr(services, "learning", None)
    profiles = learning.children(household) if household and learning else []
    family = family_of(conn, services, household) if household else []
    names = [p["name"] for p in profiles] + [m["name"] for m in family]
    name, certain = name or introduced(text, names), True
    if not name:
        name, certain = heard(conn, speaker)
    if not name and len(profiles) == 1 and not voiceid.enabled(conn):
        name, certain = profiles[0]["name"], True
    key = family_core._key(name) if name else ""
    profile = next((p for p in profiles if key and family_core._key(p["name"]) == key), None)
    member = next((m for m in family if key and family_core._key(m["name"]) == key), None)
    base = dict(household=household or "", name=name, certain=bool(name) and certain, profile=profile)

    grade, age = find_grade(text), find_age(text)
    if grade or age:
        return Listener(**base, age=age or age_from_grade(grade), grade=grade, source=SAID)
    # An unnamed statement belongs to whoever is talking, until somebody is recognised for sure.
    if (said.age or said.grade) and (not base["certain"] or not said.key or said.key == key):
        return Listener(**base, age=said.age or age_from_grade(said.grade), grade=said.grade, source=EARLIER)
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
    return Listener(**base)


def remember(conn, listener):
    """Keep what was said for the rest of the connection. A guessed voice never gives it a name."""
    if listener.source == SAID:
        key = family_core._key(listener.name) if listener.certain else ""
        conn.kids_said = Said(key, listener.age, listener.grade)


def question(conn, listener, mode, request):
    """The question to ask before a riddle or a tale, or None. At most once per connection."""
    options = kids.settings(getattr(conn, "config", None))
    if listener.known or getattr(conn, "kids_asked", False) or options.get("ask_age", True) is False:
        return None
    ask = kids.data()["ask"]
    text = ask[f"{mode}_named"].replace("{name}", listener.name) if listener.certain else ask[mode]
    return text, Question(mode, request)


def answer(conn, services, text, speaker):
    """Read the reply to our question. None: the child went on to something else."""
    name = answered_name(text) if len(_words(text).split()) <= _MAX_ANSWER_WORDS else ""
    age = answered_age(text, name)
    listener = resolve(conn, services, text, speaker, name=name)
    if age is not None and listener.source != SAID:
        listener = Listener(listener.household, listener.name, listener.certain, age, None, SAID, listener.profile)
    if listener.source == SAID or listener.known and name:
        return listener
    words = _words(text)
    short = len(words.split()) <= _SHORT_WORDS and "?" not in text
    if name or short or (_DECLINE.match(words) and len(words.split()) <= 6):
        return listener
    return None


def moves_on(text):
    """Requests that are never an answer to our question."""
    from core.learning import phrases

    return is_exit_phrase(text) or phrases.aside(text) or phrases.starts(text)


def save(conn, services, listener):
    """A child who told both name and age is known next time. Never replaces a stored age."""
    if (listener.source != SAID or not listener.certain or not listener.name or not 3 <= listener.age <= 99
            or listener.grade or not listener.household or not allowed(conn, "server_plugin", "family_memory")):
        return
    try:
        family = services.family.members(listener.household)
        key = family_core._key(listener.name)
        member = next((m for m in family if family_core._key(m["name"]) == key), None)
        if member is None or family_core.current_age(member) is None:
            services.family.remember(listener.household, (member or {}).get("name", listener.name), age=listener.age,
                                     source=family_core.INTRODUCED)
    except Exception as exc:
        log.warning("Introduction not saved (%s)", type(exc).__name__)


def note(conn, sid, mode, listener, **used):
    """Tell the local history which age this turn used and why."""
    turn_record.kids(conn, sid, dict(mode=mode, age=listener.age, band=listener.band["id"], source=listener.source,
                                     guess=bool(listener.name) and not listener.certain and listener.source in (PROFILE, FAMILY),
                                     **used))
