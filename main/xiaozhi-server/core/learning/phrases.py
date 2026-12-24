"""Which Hungarian sentences start or end a lesson. Works on folded words (no accents, no punctuation)."""
import re

from core.utils.exit_phrases import _words

from .catalog import find_subject

_FILLER = r"(?:na|jo|oke|akkor|most|mostmar|mar|ma|mara|robi|mikrobi|kerlek|legyszi|legyszives|koszi|koszonom)"
_HOMEWORK = r"(?:hazi(?:m|nk|k)?(?:t|at|ban|hoz|ba|rol)?(?! (?:kedvenc|allat|nyul|nyusz))|hazifeladat\w*|lecke\w*)"
_QUIZ = r"(?:kerdezz ki|kikerdez(?:el|nel|hetsz|hetnel)?|kerdeznel ki|kviz\w*)"
# "Megtanítasz számolni?" is a request, "Te tanítasz olvasni?" a question about the robot.
_TEACH = r"(?:(?:meg)?tanit(?:s|sal|satok|anal|hatnal|hatsz)|megtanitasz|tanitasz(?= (?:meg|engem|nekem|minket)\b))"
_SUBJECT = r"(?:matek|matematika|angol|tori|tortenelem|magyar|nyelvtan|kornyezet|informatika)\w*"
_START = re.compile(
    r"\b(?:(?:tanul|gyakorol)(?:junk|hatnank|hatunk|nal velem|nank veled)|gyakoroljuk|(?:tanul|gyakorol)ni (?:szeretne(?:k|nk)|akar(?:ok|unk))"
    r"|(?:szeretne(?:k|nk)|akar(?:ok|unk)) (?:\w+ ){0,3}(?:tanulni|gyakorolni|matekozni|kvizezni)|matekozzunk|kvizezzunk"
    r"|kerdezz ki|kikerdez(?:el|nel|hetsz|hetnel)|kerdeznel ki"
    r"|(?:jatsszunk|csinalj\w*|kerek|johet|legyen) (?:\w+ ){0,3}kviz\w*|kviz\w* (?:kerek|johet|legyen)"
    r"|korrepetal(?:j|jal|nal|sz)"
    rf"|{_TEACH} (?:\w+ ){{0,4}}(?:szamolni|olvasni|irni|szorozni|osztani|osszeadni|kivonni)"
    rf"|(?:segits|segitesz|segitenel|segitseg)\b.*\b(?:{_HOMEWORK}|tanulni|tanulas\w*))\b"
)
# Only as the whole sentence: "holnap matekozni szeretnék", "a húgomnak kéne egy kis gyakorlás matekból" and "matekozni szeretnék de nem most" are for the
# model, like a bare "tanulni kéne".
_SHOULD = r"(?:kene|kellene|jo lenne)"
_STUDIED = (r"(?:matekot|matematikat|angolt|torit|tortenelmet|magyart|nyelvtant|kornyezetet|kornyezetismeretet|informatikat"
            r"|szorzotablat|osszeadast|kivonast|szorzast|osztast|helyesirast)")  # Not the piano.
_FROM = r"(?:az? )?(?:matekbol|matematikabol|angolbol|toribol|tortenelembol|magyarbol|nyelvtanbol|kornyezetbol|kornyezetismeretbol|informatikabol)"
_WHOLE = re.compile(
    rf"(?:{_FILLER} )*(?:{_SHOULD} matekozni|matekozni (?:{_SHOULD}|szeretne(?:k|nk)|akar(?:ok|unk))"
    rf"|(?:az? )?{_STUDIED} (?:{_SHOULD} (?:be|at)?gyakorolni|(?:be|at)?gyakorolni {_SHOULD})"
    rf"|(?:kene|kellene|kerek|johet|szeretnek) (?:egy )?(?:kis |kicsi )?gyakorlas {_FROM}"
    r"|(?:(?:elsos|\w+dikos) vagyok )?(?:(?:holnap|holnaputan) )?(?:dolgozat|temazaro)(?:om|unk)? lesz (?:(?:az? )?\w+b[oe]l )?keszuljunk (?:fel )?ra"
    r"|keszuljunk (?:fel )?a (?:(?:matek|angol|tori|magyar|nyelvtan|kornyezet) ?)?(?:dolgozat|temazaro)ra"
    rf"|kerdezd ki (?:az? )?(?:{_STUDIED}|lecket|hazit|hazimat|leckemet))(?: {_FILLER})*")
# Directly before the request: "ne tanuljunk", "nem kérek kvízt", "hogyan tanuljunk". Elsewhere in the sentence a "nem" is
# usually about something else: "nem értem", "ne legyen nehéz".
_NOT_START = re.compile(r"\b(?:ne|nem|se|sem|soha|sose|sosem|hogyan|miert|mikor|amikor|kit|kiket|kinek)(?: (?:most|ma|mar|is|robi))?$")

_STUDY = r"(?:tanul|gyakorol|gyakorl|kviz|lecke|tanora|matekoz)\w*"
# School help only: "segíts a matekban", "taníts angolra". "Segíts lefordítani ezt angolra" is an ordinary request.
_HELP = re.compile(
    rf"\b(?:(?:segits|segitesz|segitenel) (?:\w+ ){{0,2}}{_SUBJECT}(?:ban|ben|bol|bel)"
    rf"|(?:segits|segitesz|segitenel) (?:\w+ ){{0,2}}{_SUBJECT} (?:\w+ )?(?:feladat|pelda|dolgozat|temazaro|tananyag)\w*"
    rf"|{_TEACH} (?:meg |engem |nekem |minket )*{_SUBJECT})\b"
)
_QUIT = r"(?:hagyjuk abba|hagyd abba|fejezzuk be|fejezd be|befejez(?:ni|zuk|hetjuk)|abbahagy(?:ni|juk|hatjuk|hatnank))"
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
    rf"(?:{_FILLER} )*(?:hagyjuk(?: abba)?|hagyd abba|fejezd be|abbahagyhatjuk|abbahagyhatnank|abbahagynam|abba (?:akarom|szeretnem) hagyni|fejezzuk be|eleg(?: volt| lesz)?"
    rf"|eleg ennyi|ennyi eleg|(?:mara )eleg|csinaljunk mast|jatsszunk mast|mast szeretnek)(?: {_FILLER})*"
)

# A stop at the head of a sentence that goes on to something else: "Hagyjuk abba, mesélj inkább!"
_STOP_FIRST = re.compile(
    rf"^(?:{_FILLER} )*(?:hagyjuk abba|hagyd abba|abbahagyhat(?:juk|nank)|fejezzuk be|fejezd be|eleg ennyi|ennyi eleg)\b")
# "Elég volt, mesélj!" but not "elég nehéz ez. Milyen idő lesz?" or "elég volt két szelet".
_ENOUGH = re.compile(rf"^(?:{_FILLER} )*eleg(?: volt| lesz)? (?:(?:{_FILLER}|inkabb) )*")
_ENOUGH_PAUSE = re.compile(r"^\W*(?:(?:na|jó|oké|most|már|robi|mikrobi|kérlek)\W+)*el[eé]g(?: volt| lesz)?\s*[,.!;](?!\s*(?:ha|hogy)\b)",
                           re.IGNORECASE)
_STORY = re.compile(r"\bmesel|\bmeset\b")
_INSTEAD = re.compile(r"\b(?:inkabb|helyett)\b")

# Other things the robot does. During a lesson these turns are answered without the teaching instructions.
# Requests only: "ha felkapcsoljuk a lámpát, folyik az áram" is an answer.
_DEVICE = (r"(?:lampa|villany|futes|klima|termosztat|homerseklet|redony|roletta|fuggony|garazs|kapu|ventilator|tv|teve|radio"
           r"|hang(?:ot|jat|od|ero)|zene|idozito|ebreszto)\w*")
_DO = (r"(?:fel|le|be|ki|at|el|meg)?(?:kapcsol|huz|enged|nyis|nyit|csuk|zar|olt|gyujt|gyujs|allit|allis|emel|csokkent|csokkents|novel|teker"
       r"|vedd|ven|vegy|tedd|ten|tegy|indit|indits)(?:d|j|jad|sd|sad|s|z|zd|el|ed|nad|ned|nal|nel|anad|ened|anal|enel|hatnad|hetned|ni|ani|eni|jatok)?")
_ASIDE = re.compile(
    rf"\b{_DO} (?:\w+ ){{0,3}}{_DEVICE}|\b{_DEVICE} (?:\w+ ){{0,3}}{_DO}\b"
    r"|\b(?:fel|le|be|ki|at)?kapcsol(?:d|j|jad|jatok|nad|nal|natok|hatnad|hatod|od|ni)\b"
    r"|\b(?:le|el|fel|meg)?(?:olts(?:d|ad)|oltanad|gyujts(?:d|ad)|gyujtanad)\b"
    r"|\b(?:vedd|venned|vegyel|vennel|tekerd|tekerned|allitsd|allitanad) (?:\w+ ){0,3}(?:lejjebb|feljebb|halkabbra|hangosabbra)\b"
    r"|\b(?:fel|le)?(?:hangosits|hangositan|halkits|halkitan)\w*|\b(?:hangosabban|halkabban|hangerot?)\b"
    r"|\b(?:be|at)?allit(?:s|an|ha)\w* (?:\w+ ){0,4}fokra\b"
    r"|\b(?:ebressz|ebresztenel|emlekeztess|emlekeztetnel|jegyezd|jegyezned|enekelj|enekelnel|enekelned)\b"
    r"|\b(?:le)?(?:jatssz|jatszd|jatszod|jatszanal|jatszanad|jatszani|tegyel|tennel|kerek|szeretnek) (?:\w+ ){0,3}(?:zenet|dalt|radiot)\b"
    r"|\bhany ora(?: van| lehet)?(?: most)?$|\bhany ora van\b|\bmennyi az ido\b|\bmilyen (?:nap|datum) van\b|\bhanyadika van\b"
    r"|\bmilyen (?:lesz )?(?:\w+ ){0,2}ido (?:lesz|van|varhato|volt)\b|\bmilyen (?:(?:lesz|most) (?:\w+ ){0,3}|az )ido\b"
    r"|\b(?:mi|milyen|mondd|mondanad|tudod) (?:\w+ ){0,4}idojaras(?:t|jelentest?)?\b"
    r"|\b(?:lesz|varhato) (?:\w+ )?(?:eso|ho|vihar)\b|\b(?:esni fog|fog esni|esik az eso)\b"
    r"|\bhany fok (?:van|lesz) (?:\w+ )?(?:kint|odakint|bent|ma|holnap|szobaban)\b"
    r"|\bmikor (?:\w+ ){0,3}(?:busz|villamos|metro|hev|troli|vonat)\w*|\bviccet\b|\bvicc(?:elj|elnel)\b|\b(?:mond|mesel|mutas|tud)\w* (?:\w+ ){0,2}vicces\w*|\btalalos kerdes\w*"
)
# The words to translate are not a request: "Fordítsd angolra: tanuljunk együtt!"
_TRANSLATE = re.compile(r"\b(?:le)?fordit(?:s|sd|sad|od|ani|ana|anad|anal|hatod|hatnad)\b"
                        r"|\bhogy(?:an)? (?:is )?(?:mondjak|mondjuk|mondanad|mondod|mondom|mondanam|van|kell mondani)\b|\bmit jelent\b")
_QUOTED = re.compile(r"[„“”\"«»][^„“”\"«»]*[“”\"«»]")


_LEARNS = re.compile(rf"\b(?:{_HOMEWORK}|(?:tanul|gyakorol|gyakorl|dolgozat|temazaro)\w*|felel(?:ek|ni|unk|es\w*))\b")


def _spoken(text):
    """Folded words of the child's own sentence, without quoted text."""
    return _words(_QUOTED.sub(" ", text))


def _match(pattern, veto, words):
    return any(not veto.search(words[:m.start()].rstrip()) for m in pattern.finditer(words))


def starts(text):
    words = _spoken(text)
    return not _TRANSLATE.search(words) and (_WHOLE.fullmatch(words) is not None or _match(_START, _NOT_START, words) or _match(_HELP, _NOT_START, words))


_BARE = re.compile(rf"(?:{_FILLER} )*(?:egy kis )?(?:matekot|matematikat|nyelvtant|kornyezetet|kornyezetismeretet|informatikat)(?: {_FILLER})*")


def names_subject(text):
    """ "Matekot!" is a wish when nothing was asked that it could answer."""
    return "?" not in text and bool(_BARE.fullmatch(_spoken(text)))


def learns(text):
    """Whether it tells of something to learn: "Holnap dolgozatom lesz. Kvízezzünk!"."""
    return find_subject(text) is not None or _LEARNS.search(_spoken(text)) is not None


def stops(text):
    words = _spoken(text)
    return bool(_STOP_ALONE.fullmatch(words)) or _match(_STOP, _NOT_STOP, words)


def aside(text):
    return bool(_ASIDE.search(_spoken(text)))


def leaves(text):
    """Ends the lesson and goes on to something else, so that request is answered without a lesson."""
    words = _spoken(text)
    if starts(text) or _STOP_ALONE.fullmatch(words):
        return False
    other = bool(_STORY.search(words) or _ASIDE.search(words))
    enough = _ENOUGH.match(words)
    rest = words[enough.end():] if enough else ""
    return bool(_STOP_FIRST.search(words) or _ENOUGH_PAUSE.match(text) or _STORY.match(rest) or _ASIDE.match(rest)
                or (other and (stops(text) or _INSTEAD.search(words))))


def asks_quiz(text):
    """ "Kérdezz ki a meséből!" is a lesson about a story, "mesélj a kvízről" is a story."""
    words = _spoken(text)
    return starts(text) and bool(re.search(rf"\b{_QUIZ}\b", words)) and "mesel" not in words
