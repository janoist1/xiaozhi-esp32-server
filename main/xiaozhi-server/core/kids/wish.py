"""Which mode a short request names, by one rule for all of them: the name of the mode, a wish, and nothing else but small words. The recogniser
drops the marks, mishears the name ("amővel", "kvisz", "messét") and bends it freely, so names are stems here. Any other word leaves the sentence to
the model: a wrong start is worse than a slow one. Works on folded words and knows nothing about a connection."""
import re

QUIZ, RIDDLE, JOKE, WORD, MEMORY, TICTACTOE = "quiz", "get_riddle", "tell_joke", "word", "memory", "tictactoe"
_VERB = r"[aeo]z(?:z?unk|h[ae]t(?:unk|nank)|ni)"  # "amőbázzunk", "kvízezhetnénk" (not "kvízeztünk")


def _name(stem, more=r"(?: jatek\w*)?", never=""):
    return re.compile(rf"\b(?:(?:{stem})(?!\w*(?:[aeo]z{never}))\w*{more}|(?P<verb>(?:{stem})\w*?{_VERB}))\b")


NAMES = {
    WORD: _name(r"szo ?(?:ki ?)?tal|akasztof|talald ki a szot"),
    MEMORY: _name(r"memor(?!iz|and|it\w|ia[md]\b)|parkeres"),  # "memorizálni" and "memoriter" are school words.
    TICTACTOE: _name(r"am(?:o[bv]|bo[bv])|ti[ck]k? ?ta[ck]k? ?to|iksz ?o"),
    QUIZ: _name(r"(?:kv|qu)i[sz]", r"(?: ?(?:kerdes|jatek)\w*)?", "|mester|musor"),
    RIDDLE: _name(r"talalos|talan[ao]s ?kerdes|rejtveny|fejtoro", r"(?: ?kerdes\w*)?"),
    JOKE: re.compile(r"\b(?:vicc?et|vicceket|poent)\b"),
}
TALE = re.compile(r"\b(?:(?:nep|esti ?))?mes(?:s?e(?:t|ket)?|it)\b")
_PLAY = frozenset("jatsszunk jatszunk jatszhatnank jatszhatunk jatszani jatszanal".split())
_TELL = frozenset("mondj mondanal meselj meselnel".split())
ASK = frozenset("kerek kerunk johet jojjon legyen inditsd inditsunk kezdjunk csinalj csinaljunk adj tegyel kerdezz szeretnek szeretnenk akarok akarunk".split())
SMALL = frozenset("a az egy egyet meg most akkor inkabb na jo gyere hat velem veled egyutt nekunk tolem jatek jatekot jatekkal kis kicsi kicsit rovid par masik uj valami "
                   "valamit lehetne lehet is ujra tudsz tudunk fel de csak gyorsan szepen esetleg kapni hallani hallgatni valaszolni igen oke mar".split())
_OFFERS = frozenset("szeretnel szeretnetek kersz kertek mondjak meseljek adjak feltegyek legyen johet kiprobaljuk van kedved kedvetek hozza valamilyen talan jatszani tanulni".split())
_LONG = re.compile(r"\b(\w+(?:j|ts|zz|ss))[ae]l\b")  # "mondjál", "állítsál", "kérdezzél"
_BARE_LEAD = r"(?:(?:na|hat|akkor|most|inkabb|egy|meg|kis|jo (?=akkor|hat|egy|inkabb|most)) )*"
_YES = frozenset("igen persze jo oke ok aha nana kerek kerunk johet mehet szeretnek szeretnenk legyen hogyne".split())
_BESIDE_YES = _YES | frozenset("azt az akkor na egyet egy mondj meselj jatsszunk adj nagyon koszi koszonom robi mikrobi kerem szepen hat most jatszani kvizezni tanulni".split())


def short(words):
    """ "mondjál" as "mondj": one form of the imperative for every list."""
    return _LONG.sub(r"\1", words)


def asks(words, name, *, play=True, tell=False):
    """Whether these folded words are a wish for the mode of this name and nothing more."""
    if not (found := name.search(words := short(words))):
        return False
    rest, verb = set((words[:found.start()] + " " + words[found.end():]).split()), found.groupdict().get("verb")
    wishes = ASK | (_PLAY if play else frozenset()) | (_TELL if tell else frozenset())
    wished = rest & (wishes | {"lehetne", "lehet"} if verb else wishes) or verb and not verb.endswith("zni")
    return bool(wished) and rest <= wishes | SMALL


def bare(words):
    """The mode of "Memóriát!" or "Na akkor szókitaláló.". What was asked before decides whether it is a wish at all."""
    return next((kind for kind, name in NAMES.items() if kind != JOKE and (found := re.fullmatch(rf"{_BARE_LEAD}(\w+(?: (?:jatek|kerdes)\w*)?)", words))
                 and name.fullmatch(found[1])), None)


def offered(words):
    """The one mode that the robot's own question offers: "Kvízezni szeretnél?", "Játsszunk egy amőbát?", else None."""
    found = {kind: found for kind, name in {**NAMES, "tale": TALE}.items() if (found := name.search(words))}
    if len(found) != 1:
        return None
    (kind, name), = found.items()
    rest = set((words[:name.start()] + " " + words[name.end():]).split())
    return kind if rest & _OFFERS | rest & _PLAY and rest <= _OFFERS | _PLAY | SMALL else None


def names(words, kind):
    """Whether the robot's question speaks of this mode, as in "Kvíz vagy memória legyen?"."""
    return bool(NAMES[kind].search(words)) and "vagy" in words.split()


def agrees(words):
    said = set(words.split())
    return bool(said & _YES) and said <= _BESIDE_YES
