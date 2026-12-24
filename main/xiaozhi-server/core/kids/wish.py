"""Which mode a short request names, by one rule for all of them: the name of the mode, a wish, and nothing else but small words. The recogniser
drops the marks and mishears the name ("amővel", "kvisz", "messét"), so each name has a few forms, but only the endings of a thing asked for: no
"memóriakártyát", "kvíznek" or "memóriajátékod". Any other word leaves the sentence to the model: a wrong start is worse than a slow one.
Works on folded words and knows nothing about a connection."""
import re

QUIZ, RIDDLE, JOKE, WORD, MEMORY, TICTACTOE = "quiz", "get_riddle", "tell_joke", "word", "memory", "tictactoe"
_VERB = r"[aeo]z(?:zunk|h[ae]t(?:unk|nank)|ni)"  # "amőbázzunk", "kvízezhetnénk", but "amőbázunk" only tells
_END = r"(?:[aeo]?t|[aeo]?s(?:[aeo]?t)?)?"  # "kvízt", "kvízes", "kvízeset"
_GAME = r"(?: ?jatek(?:ot|okat|os(?:at)?)?)?"
_QUESTION = r"(?: ?kerdes(?:[ae]?t|ek|eket|[ae]s(?:[ae]?t)?)?)?"


def _name(forms, verb, more=_GAME):
    return re.compile(rf"\b(?:(?:{forms}){_END}{more}|(?P<verb>(?:{verb})\w*?{_VERB}))\b")


NAMES = {
    WORD: _name(r"szo ?(?:ki ?)?tal(?:al)?(?:gat)?(?:o|as)|akasztofa|talald ki a szo", r"szo ?(?:ki ?)?tal|akasztof"),
    MEMORY: _name(r"(?<!jo )memor(?:i?j?a|i|y)|parkereso", r"memor|parkeres"),  # "Jó memóriát szeretnék" is no game.
    TICTACTOE: _name(r"am(?:o|bo)[bv](?:a|el|er)|ti[ck]k? ?ta[ck]k? ?toe?|iksz ?o", r"am(?:o|bo)[bv]"),
    QUIZ: _name(r"(?:kv|qu)i(?:zz?|sz)", r"(?:kv|qu)i[sz]", rf"(?:{_QUESTION}|{_GAME})"),
    RIDDLE: _name(r"talalos|talan[ao]s(?= ?kerdes)|rejtveny|fejtoro", r"talalos|rejtveny|fejtor", _QUESTION),
    JOKE: re.compile(r"\b(?:vicc?et|vicceket|poent)\b"),
}
TALE = re.compile(r"\b(?:(?:nep|esti ?))?mes(?:s?e(?:t|ket)?|it)\b")
_PLAY = frozenset("jatsszunk jatszunk jatszhatnank jatszhatunk jatszani jatszanal".split())
_TELL = frozenset("mondj mondanal meselj meselnel".split())
ASK = frozenset("kerek kerunk johet jojjon legyen inditsd inditsunk kezdjunk csinalj csinaljunk adj tegyel kerdezz szeretnek szeretnenk akarok akarunk".split())
SMALL = frozenset("a az egy egyet meg most akkor inkabb na jo gyere hat velem veled egyutt nekunk tolem jatek jatekot jatekkal kis kicsi kicsit rovid par masik uj valami "
                   "valamit lehetne lehet is ujra tudsz tudunk fel de csak gyorsan szepen esetleg kapni hallani hallgatni valaszolni igen oke mar".split())
_OFFERS = frozenset("szeretnel szeretnetek kersz kertek mondjak meseljek adjak feltegyek legyen johet kiprobaljuk kedved kedvetek jatsszunk".split())
_BESIDE_OFFER = _OFFERS | _PLAY | SMALL | frozenset("van hozza valamilyen talan".split())
_WITH = re.compile(r"(?<=[ao])val\b|(?<=z)zel\b")  # "játsszunk az amőbával"
_LONG = re.compile(r"\b(\w+(?:j|ts|zz|ss))[ae]l\b")  # "mondjál", "állítsál", "kérdezzél"
_BARE_LEAD = r"(?:(?:na|hat|akkor|most|inkabb|egy|meg|kis|jo (?=akkor|hat|egy|inkabb|most)) )*"


def short(words):
    """ "mondjál" as "mondj": one form of the imperative for every list."""
    return _LONG.sub(r"\1", words)


def asks(words, name, *, play=True, tell=False):
    """Whether these folded words are a wish for the mode of this name and nothing more."""
    words = short(words)
    if play and _PLAY.intersection(words.split()):
        words = _WITH.sub("", words)
    if not (found := name.search(words)):
        return False
    rest, verb = set((words[:found.start()] + " " + words[found.end():]).split()), found.groupdict().get("verb")
    wishes = ASK | (_PLAY if play else frozenset()) | (_TELL if tell else frozenset())
    wished = rest & (wishes | {"lehetne", "lehet"} if verb else wishes) or verb and not verb.endswith("zni")
    return bool(wished) and rest <= wishes | SMALL


def bare(words):
    """The mode of "Memóriát!" or "Na akkor szókitaláló.". What was asked before decides whether it is a wish at all."""
    return next((kind for kind, name in NAMES.items() if kind != JOKE and (found := re.fullmatch(rf"{_BARE_LEAD}(\w+(?: (?:jatek|kerdes)\w*)?)", words))
                 and name.fullmatch(found[1])), None)


def names(words, kind):
    """Whether the robot's question offers this mode among others, as in "Kvíz vagy memória legyen?", but not "Kvíz vagy memória a nehezebb?"."""
    if not NAMES[kind].search(words) or "vagy" not in words.split():
        return False
    for name in (*NAMES.values(), TALE):
        words = name.sub(" ", words)
    return set(words.split()) <= _BESIDE_OFFER | {"vagy"}
