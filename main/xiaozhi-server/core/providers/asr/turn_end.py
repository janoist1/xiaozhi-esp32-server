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
    "talk": 900,         # a question, a greeting, a set phrase or an order of one word
    "telling": 1600,     # ordinary talk that is anything else, see tells(): it may go on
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
    "order": 1200,       # an order of several words in ordinary talk or after a yes/no question: more often follows than behind a question
    "half_order": 1500,  # an order without its object after a yes/no question; elsewhere it is incomplete
    "failed": 1500,      # the recogniser broke down: there are no words to judge; never less than the situation asks for
    "move": 900,         # settled: a complete move on the board
    # Never less than these, and never less than the situation asks for
    "empty": 1200,       # also a voice without words, "ööö"
    "incomplete": 1800,
    "vocative": 2000,
}

LIMITS = (300, 8000)  # ms, for a configured wait. The admin page has its own (core/turn_settings.py).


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
    "vagyis", "azaz", "tizen", "huszon",  # "tizen…" is the start of a number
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
_TELLS_NEXT = re.compile(r"(?:(?:na|hát|és|de|te|szia) )*(?:tudod|képzeld) mit")  # "Tudod mit?": also with a question mark.
_BEGINS = re.compile(r"(?:^|.* )(?:nekem van|és utána|és akkor|képzeld(?: el)?|(?:tudod|képzeld) mi történt|az úgy volt|mesélj nekem|kapcsold (?:le|fel|be))"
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
    r"|(?:(?:legyél|légy|beszélj|egy|kicsit|még|sokkal) )*(?:hangosabb|halkabb)(?:an|ra)?(?: (?:egy )?(?:kicsit|picit)| sokkal)?"
    r"|(?:vedd|tekerd|állítsd) (?:le|fel|lejjebb|feljebb) (?:a )?hang(?:ot|erőt)|hang(?:ot|erőt) (?:le|fel|lejjebb|feljebb)"
    rf"|(?:kapcsol(?:d|j|jad)|olts(?:d|ad)?|gyújts(?:d|ad)?) (?:le|fel|el|be|ki|meg) (?:\w+ ){{0,3}}{_LAMP}"
    r"|(?:lámp(?:a|át)|villanyt?) (?:le|fel|el|be|ki)"
    r"|mond(?:d|jad) (?:(?:el|meg) )?(?:újra|még egyszer)|ismétel(?:d|jed) (?:meg|el)(?: (?:újra|még egyszer))?")
_POLITE = {"kérlek", "légyszi", "légyszíves"}


# In ordinary talk a question, a request and a set phrase are over when they are over. Everything else tells something and may go on.
_SET_PHRASE = re.compile(
    r"(?:(?:igen|nem|jó|oké|ok|persze|aha|rendben|köszönöm|köszi|köszike|kösz|szépen|szia|sziasztok|szió|helló|hello|hali|viszlát|pápá|jó|reggelt|napot|estét|éjt|éjszakát"
    r"|kérek|kérem|kérlek|légyszi|jól vagyok|jól|mindegy|semmi|semmit|nem tudom|jöhet|mehet|még egyszer|még egyet)(?: |$))+")
_SKIPPED = GREETINGS | FILLERS | {"és", "de", "akkor", "most", "inkább", "kérlek", "légyszi", "légyszíves", "oké", "igen", "nem", "egy", "kicsit", "még", "a", "az", "ezt", "azt"}
# "szuper", "hű, de jó", "na jó": a reaction is over at once. Only when nothing else is said.
_REACTION = re.compile(
    r"(?:(?:na|hát|de|ez|az|ó|oh|nagyon|tök|olyan|igazán|így|nem|ne|már|jól|van|robi"
    r"|szuper|klassz|király|remek|nagyszerű|csodás|csodaszép|fantasztikus|szép|jó|vicces|menő|csúcs|állati|izgi|érdekes|furcsa|fura|rossz|kár"
    r"|h[űú]+(?:ha)?|húha|ejha|azta|wow|jé+|juhé|juhú|hurrá|éljen|naná|ja|aha|haha\w*|fúj|pfuj|jaj|juj|ajaj|bocsi?|bocsánat"
    r"|értem|tényleg|dehogy(?:is)?|biztos(?:an)?|pontosan|persze|talán|lehet)(?: |$))+")
_NO_ORDER = {"föld", "zöld", "kezd", "küld", "kard", "térd", "friss", "kiss", "férj", "szomj", "fürj", "éhes", "rend", "gond", "csend", "hold", "majd", "szabad", "kedd", "múltkor"}
# An order in -j has a consonant before it ("adj", "írj"): "új", "tej", "papagáj" and "olaj" are none. "lőj", "nőj" and "szőj" are.
_ORDER = re.compile(r"\w*[^\Waáeéiíoóöőuúüű]j|\w+(?:őj|j[áé]l|gy[áé]l|junk|jünk|zunk|zünk|ssunk|ssünk|zz|ss|ts|jatok|jetek|[bdglnrszy]d)|gyere|gyertek")
_ASKS_FOR = {"kérek", "kérnék", "kérhetek", "kérem", "szeretnék", "szeretném", "szeretnénk", "akarok", "lehet"}
_WE = re.compile(r"\w+(?:unk|ünk|tuk|tük|juk|jük)")
# "apa azt mondta, gyere": behind a verb in the past or of saying it is no question or request to us any more
_TOLD = re.compile(r"\w+(?:t[ae]m?|t[aáeé]l|tunk|tünk|t[ae]k|tuk|tük|dom|dja|dják)|volt\w*|hogy|mert|ha|amikor")


# What follows belongs to the clause before it: "mesélj arról, ami tegnap történt".
_DEPENDS = {"ami", "amit", "amiben", "amiről", "aki", "akit", "akinek", "ahol", "ahová", "ahogy", "amikor", "amíg", "mert", "hogy", "ha", "mintha", "amelyik", "amelyiket", "hiszen", "ugye", "kérlek", "légyszi"}
_LISTEN = {"figyelj", "figyeljél", "nézd", "nézzed", "várj", "képzeld"}
# Behind it somebody else's words follow: "anya azt mondta, gyere".
_SAID = re.compile(r"(?:.* )?(?:azt |így |rám )?(?:mond(?:t[aeá]\w*|ja|ják|tam|tuk)|szólt\w*|kiabál\w*|kiált\w*|kért\w*|kérte\w*|üzen\w*|válaszol\w*)(?: \w+)?")


# Only asks for attention; what comes behind it decides. Azure often leaves the comma out: "Képzeld tegnap elestem."
_ATTENTION = re.compile(r"(?:(?:na|hát|és|de|te|szia|hé|jaj|hű|ó) )*(?:várj(?: csak)?(?! (?:csak|egy|még|meg|rám?|itt|ott|amíg|kicsit)\b)|képzeld(?: csak)?(?: el)?|figyelj(?:él)?(?: csak| ide)?|figyi|nézd(?: csak)?|hallgass ide|hallod|tudod)(?: hogy)? (?=\w)")
# "nézd meg az időt", "nézd a kutyát", "képzeld el hogy sárkány vagy": here it is the order itself.
_TRY_IT = re.compile(r"(?:.* )?(?:nézd (?:meg|az? (?:\w+ )?\w+t)\b.*|képzeld (?:csak )?el (?:hogy )?(?!.*\b(?:tegnap|ma)\b)(?:te .*|.* (?:vagy|lennél|vagyunk|lennénk)))")
_FIRST_PERSON = re.compile(r"\w+(?:j|gy|s|z)(?:ak|ek|am|em|unk|ünk)")  # "hogy őszinte legyek" is no question
_I_DID = re.compile(r"\w+(?:t[ae]m|tunk|tünk)|voltam|voltunk")
# No order counts behind these: it is somebody else's, or part of what is told.
_LEADS = FILLERS | {"és", "de", "akkor", "most", "inkább", "oké", "jó", "igen", "nem", "még", "szia", "kicsit"}
_NOT_TO_US = re.compile(r"mond(?:t[aeá]\w*|ja|ják|tam|tuk)|szólt\w*|kiabál\w*|kiált\w*|kért\w*|kérte\w*|üzen\w*|válaszol\w*|hogy|ha|mert|mintha|hiába|amikor|ami\w*|aki\w*")

# A time, a place or a person alone: nothing has been told yet, and in ordinary talk it is a beginning.
_DAY = r"(?:hétfő|kedd|szerda|szerdá|csütörtök|péntek|szombat|vasárnap)(?:[eoö]n|n)?"
_TIME = (rf"(?:tegnap(?:előtt)?|ma|holnap(?:után)?|reggel|délelőtt|délben|délután|este|éjjel|éjszaka|hajnalban|most|nemrég|régen|egyszer|múltkor|az előbb|{_DAY}"
         r"|hétvégén|(?:a )?(?:múlt|jövő|ezen a|a) (?:héten|hétvégén|hónapban|évben)|egy(?:ik)? (?:nap|reggel|este|délután)|nyáron|télen|tavasszal|ősszel|karácsonykor|húsvétkor)")
_PLACE = r"(?:az? (?:\w+ )?\w{2,}(?:ban|ben|ba|be|n[áé]l|on|en|ön|ra|re|hoz|hez|höz)|(?!többen)\w{3,}(?:ban|ben|nál|nél)|itthon|otthon|suliba|oviba|kint|bent)"
_PERSON = (r"(?:(?:az? )?(?:én )?(?:kis|nagy)?(?:anyu?(?:ci|kám)?|anya|apu?(?:ci|kám)?|apa|mama|papa|nagyi|nagypapa|nagymama|tes[óo]m|öcsém|bátyám|húgom|nővérem|barátom|barátnőm)"
           r"|az? (?:kis |nagy |legjobb )?\w{2,}[aeoöáéóőúűiíuü]m|az? (?!\w*(?:dik|[aeioöuüáéíóőúű]t|lt)\b)\w{3,})")  # "A békát!" and "A huszadik." choose something.
_SETTING = re.compile(rf"(?:(?:(?:és|meg|én|mi|is|na|hát|szóval) )*(?:{_TIME}|{_PLACE}|{_PERSON})(?: is| meg| és)?(?: |$))+")


def only_setting(text, names=DEFAULT_NAMES):
    """"tegnap", "ma az oviban", "képzeld el a kutyám": when, where or who, but not yet what."""
    said = _behind_attention(" ".join(word for word in _words(text) if word not in {name.lower() for name in names}))
    return "?" not in text and not _REACTION.fullmatch(said) and bool(_SETTING.fullmatch(said))


def _behind_attention(said):
    if _TRY_IT.fullmatch(said):
        return said
    while match := _ATTENTION.match(said):
        said = said[match.end():]
    return said


def _deciding(sentence):
    """The words of the clause that says what the sentence is: the last one that stands by itself."""
    clauses = [_words(part) for part in re.split(r"[,;:]", sentence) if _words(part)]
    if any(_SAID.fullmatch(" ".join(clause)) for clause in clauses[:-1]):
        return _words(sentence)
    while len(clauses) > 1 and clauses[-1][0] in _DEPENDS:
        clauses.pop()
    # "Rajzolj egy házat, egy fát": still the order. "Figyelj, tegnap elestem" is none.
    return next((clause for clause in clauses if _ORDER.fullmatch(clause[0]) and clause[0] not in _NO_ORDER | _LISTEN), clauses[-1])


# Azure drops a lone article at the end: "Tedd fel a ..." comes as "Tedd fel." These need an object, and only a preverb, a place or a person is there.
_NEEDS = (r"(?:tedd|tegyél|rakd|rakj|vedd|vegyél|varázsol[jd]|rajzol[jd]|mutasd|mutass|játszd|keresd|keress|indítsd|indíts|állítsd|állíts|írd|írj|jegyezd|jegyezz"
          r"|kérdezd|küldd|küldj|olvasd|olvass|nyisd|csinálj|hozd|hozz|adj|add|mond(?:d|jad)|nézd(?= meg)|mentsd|töröld|kérek|kérnék|szeretnék|szeretném|akarok|akarom|legyen)")
_WHERE = r"(?:nekem|nekünk|neki|(?:az? )?(?:\w+ )?\w+(?:r[ae]|b[ae]n?|h[oeö]z|n[ae]k|r[óő]l|b[óő]l)|az? (?:\w+ )?\w+[oeö]n)"
_WISH = r"(?:(?:azt )?(?:szeretném|szeretnék|akarom|kérem|kérlek|kérném) hogy )?"  # "Szeretném, hogy rajzolj egy ..."
_NO_OBJECT = re.compile(rf"{_WISH}(?:{_WHERE} )?{_NEEDS}(?: (?:fel|le|rá|be|ki|el|meg|át|ide|oda|vissza|hozzá))?(?: {_WHERE})?")
_HABIT = {"mindig", "általában", "néha", "sokszor", "mindennap", "gyakran"}  # "mindig két gombócot kérek" tells something


def _request(text, names):
    """The words of the last clause without the names and what only leads in, "" for a question."""
    parts = [part for part in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if _words(part)]
    if not parts or parts[-1].endswith("?"):
        return []
    words = _behind_attention(" ".join(word for word in _deciding(parts[-1]) if word not in names and word not in _POLITE)).split()
    while len(words) > 1 and words[0] in _LEADS:
        words.pop(0)
    return words


def without_object(text: str, names: Iterable[str] = DEFAULT_NAMES) -> bool:
    """"Tedd fel.", "Varázsolj a táskára.": an order that still lacks what it is about."""
    names = {name.lower() for name in names}
    words, said = _request(text, names), [word for word in _words(text) if word not in names and word not in _POLITE]
    if "igen" in said or "nem" in said or said[len(said) - len(words):] != words:  # "Igen, töröld!"; "Kérdezd meg, mennyi háromszor négy": its object follows.
        return False
    return bool(_NO_OBJECT.fullmatch(" ".join(words)))


def long_order(text: str, names: Iterable[str] = DEFAULT_NAMES) -> bool:
    """An order of several words. "Mesélj!", "Játsszunk!", "Folytasd!" are over at once."""
    words = _request(text, {name.lower() for name in names})
    if len(words) < 2 or _SET_PHRASE.fullmatch(" ".join(words)) or words[0] in QUESTION_WORDS:
        return False
    return any(word in _ASKS_FOR - {"lehet"} or word not in _NO_ORDER | _LISTEN and _ORDER.fullmatch(word) or word == "nézd" and "meg" in words for word in words)


def tells(text: str, names: Iterable[str] = DEFAULT_NAMES) -> bool:
    """Whether a whole sentence tells something: no question, request, greeting, thanks or set answer. In doubt it does."""
    parts = [part for part in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if _words(part)]
    if not parts or parts[-1].endswith("?"):
        return False
    names = {name.lower() for name in names}
    said = " ".join(word for word in _words(parts[-1]) if word not in names)
    if _REACTION.fullmatch(said) or _TRY_IT.fullmatch(said):
        return False
    words = [word for word in _deciding(parts[-1]) if word not in names]
    words = _behind_attention(" ".join(words)).split()
    said = " ".join(words)
    if not words or _SET_PHRASE.fullmatch(said) or _YOU_ARE.fullmatch(said):
        return False
    while len(words) > 1 and words[0] in _SKIPPED:
        words.pop(0)
    we = words[0] == "mi" and any(map(_WE.fullmatch, words))  # "Mi elmentünk", not "Mi ez".
    if words[0] == "mikor" and len(words) > 3 and any(map(_I_DID.fullmatch, words[1:3])):  # "Mikor hazaértem, ott volt a nagyi."
        return True
    for word in words[:3]:
        if (word in QUESTION_WORDS and not we or word == "hogy" and word is words[0] and not any(map(_FIRST_PERSON.fullmatch, words[1:3])) or word in _ASKS_FOR or word in OPEN_VERBS and word != "tudod"
                or word not in _NO_ORDER and _ORDER.fullmatch(word)):
            return False
        if _TOLD.fullmatch(word) or word == "hiába":
            break
    if not _HABIT.isdisjoint(words):
        return True
    # Without a comma: "holnap dolgozatot írok segíts tanulni", "fáradt vagyok kérek egy mesét".
    for word in words:
        if _NOT_TO_US.fullmatch(word):
            return True
        if word in ("kérek", "kérnék") or word not in _NO_ORDER | _LISTEN | {"mond"} and _ORDER.fullmatch(word):
            return False
    return True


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
    if "?" not in raw and _BEGINS.fullmatch(asked) or _TELLS_NEXT.fullmatch(asked):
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
    """(silence in ms that ends the turn, kind). settled: "answer", "guess", "move", "begun", "asked" or "", see patience.settled(); "whole": see direct.whole();
    "part": only what is known already, see settled() in core/thread_note/note.py."""
    kind = classify(text, names)
    if settled == "move" or settled in ("answer", "guess") and kind == "complete":  # "B egy" is a cell although it ends in an article.
        kind = settled
    elif settled == "part" and kind == "complete":
        kind = "incomplete"
    elif settled == "begun":
        kind = "thinking"
    elif situation == "yes_no" and set(_words(text or "")) == {"nem"} and kind == "complete":
        kind = "no"
    elif kind == "complete" and without_object(text, names):
        kind = "half_order" if situation == "yes_no" else "incomplete"
    elif situation == "talk" and kind == "complete" and only_setting(text, names):
        kind = "complete" if settled == "asked" else "incomplete"
    elif situation == "talk" and kind == "complete" and tells(text, names):
        kind = "telling"
    elif situation in ("talk", "yes_no") and kind == "complete" and settled != "whole" and long_order(text, names):
        kind = "order"
    wait = waits[situation if kind == "complete" else kind]
    if kind == "guess":
        return min(wait, waits[situation]), kind
    return max(wait, waits[situation]) if kind in ("empty", "incomplete", "telling", "vocative", "order", "half_order", "failed") else wait, kind
