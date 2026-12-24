"""Chess moves as a child says them, and as the robot says its own. Hungarian only, like the other games.

Nothing here knows the rules: a sentence is only compared with the legal moves that the chess service has listed. A sentence with one word too many is
no move but talk, so "láttam egy huszárt" goes to the model. No I/O: the recogniser asks on the event loop whether a move is complete."""
import re
from dataclasses import dataclass, replace

from core.utils.stop_phrases import fold

PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING = "p", "n", "b", "r", "q", "k"
FILES = "abcdefgh"

# --- Understanding -------------------------------------------------------------------------------------------------------

_FILE = {"a": "a", "b": "b", "be": "b", "p": "b", "pe": "b", "c": "c", "ce": "c", "cee": "c", "sz": "c", "sze": "c", "d": "d", "de": "d", "t": "d", "te": "d", "e": "e",
         "f": "f", "ef": "f", "eff": "f", "g": "g", "ge": "g", "gee": "g", "h": "h", "ha": "h"}  # Folded, also as misheard: there is no file P or T.
_RANK = {"egy": 1, "elso": 1, "ketto": 2, "kett": 2, "ket": 2, "harom": 3, "harm": 3, "negy": 4, "ot": 5, "hat": 6, "het": 7, "nyolc": 8, **{str(n): n for n in range(1, 9)}}
_FILES = "|".join(sorted(_FILE, key=len, reverse=True))
_TO = r"r[ae]|[ae]?n|on|b[ae]n?|[ae]?t|ot"
_FROM = r"r[ou]l|b[ou]l|t[ou]l"
_SQUARE = re.compile(
    rf"(?:^|(?<= ))(?P<file>{_FILES})(?: ?(?P<digit>[1-8])|(?P<gap> )(?P<word>egy|ketto?|ket|har[o]?m|negy|ot|hat|het|nyolc)|(?P<fused>ketto|harom|negy|nyolc))"
    rf" ?(?P<of>[aeo]s)? ?(?P<end>{_TO}|{_FROM})?(?= |$)")
_LINE = re.compile(rf"(?:^|(?<= ))(?P<file>{_FILES})(?: (?:s|vonal\w*|oszlop\w*))(?= |$)")
_STEMS = ((QUEEN, "kiralyno|vezer|dama"), (KING, "kiraly"), (PAWN, "gyalog|paraszt"), (KNIGHT, "huszar"), (BISHOP, "futo"), (ROOK, "bastya|torony|torny"))
_OWN = r"(?:[aeo]?(?:mm?|dd?))?"  # "gyalogom", "gyalogodat", "huszárommal"
_PIECE = re.compile(r"(?:^|(?<= ))(?:" + "|".join(rf"(?P<{piece}>{stems})" for piece, stems in _STEMS) + rf"){_OWN}(?:(?P<acc>[aeo]?t)|(?P<with>[a-z]{{0,2}}[ae]l)|(?P<into>[vr][ae]))?(?= |$)")
_HORSE = re.compile(r"(?:^|(?<= ))(?:lo|lovam|lovad)(?= |$)|(?:^|(?<= ))(?P<acc>lovat|lovamat|lovadat)(?= |$)|(?:^|(?<= ))(?P<with>loval|lovammal)(?= |$)|(?:^|(?<= ))(?P<into>lova)(?= |$)")
_TAKES = re.compile(r"(?:^|(?<= ))(?:(?:le|ki|meg|el) ?)?(?:ut|uti|utom|utok|utni|usd|ussed|utes|utessel)(?: (?:le|ki))?(?= |$)|(?:^|(?<= ))(?:leveszi|leveszem|leveszek|levenni|vedd le|elviszi|elviszem|x)(?= |$)")
_CASTLE = re.compile(r"(?:^|(?<= ))(?:(?P<side>kis|kicsi|rovid|rovidre|rovidet|kiralyoldali|nagy|hosszu|hosszura|hosszut|vezeroldali) ?)?(?:el)?(?:s[zc]?anc|sancz|rosad)"
                     r"(?:ot|olok|olni|olj|olunk|olas|olast|olnek|ot kerek)?(?: (?P<after>kis|rovid|rovidre|kiralyoldalra|nagy|hosszu|hosszura|vezeroldalra))?(?= |$)")
_SHORT = frozenset("kis kicsi rovid rovidre rovidet kiralyoldali kiralyoldalra".split())
_PASSING = re.compile(r"(?:^|(?<= ))(?:en ?passant|an ?pas+zan+|am ?pas+zan+|menet ?kozben)(?= |$)")
_FILLERS = frozenset(
    "a az azt ez ezt en akkor most na jo oke okes igen es is legyen lepek lepem lepj lep lepni lepjen lepjunk lepne lepes lepesem leptetem leptesd megy megyek menni menjen menjunk menj "
    "teszem teszek tegyem tedd tegyuk rakom rakd huzom huzok huzd viszem vidd akarok akarom szeretnek szeretnem szerintem kerem kerek kerlek legyszi legyszives robi mikrobi ide oda ra re el fel "
    "inkabb mezo mezot mezore mezorol kocka kockara ezzel ezt valtozzon valtozik valtozzek atvaltozik sakk sakkot matt feher fekete feheret feketet hadd megis tudod figyelj figyi "
    "kozben utana egyet lepessel vele raleptem johet jojjon".split())
_UNSURE = frozenset("nem tudom hm hmm oo oooo varj var csak meg ja jaj bocs bocsi bocsanat megse megsem".split())
_CORRECTS = re.compile(r"\b(?:mégsem?|hanem|bocsi?|bocsánat|jaj|várj|pardon|inkább)\b|\bnem\s*[,.!…–—-]", re.I)


@dataclass(frozen=True)
class Said:
    """What a sentence says about a move. Everything may be missing, but then nothing is left over either."""
    piece: str = ""
    later: str = ""  # a piece named after the square: the mover, or what the pawn turns into
    source: str = ""  # a square, or only its file
    target: str = ""
    takes: bool = False
    victim: str = ""
    castle: str = ""  # short, long or "?"
    passing: bool = False
    begun: bool = False  # it ends in a file without its number

    @property
    def complete(self):
        return bool(self.target or self.castle or self.takes or self.passing) and not self.begun


def _words(text):
    return fold(re.sub(r"\bhát\b", " ", text.lower()))  # Folded, "hát" (well) would be "hat" (six).


def _rank(match):
    return match["digit"] or str(_RANK[match["word"] or match["fused"]])


def _read(text):
    words = _words(text)
    if not words:
        return None
    found, squares, pieces = {}, [], []

    def cut(pattern, keep):
        nonlocal words

        def one(match):
            keep(match)
            return " " * len(match[0])  # The places of the others stay comparable.
        words = pattern.sub(one, words)

    cut(_CASTLE, lambda m: found.update(castle="?" if not (side := m["side"] or m["after"]) else "short" if side in _SHORT else "long"))
    cut(_PASSING, lambda m: found.update(passing=True, takes=True))
    cut(_TAKES, lambda m: found.update(takes=True))

    def square(match):
        end = match["end"] or ""
        name = _FILE[match["file"]] + _rank(match)
        squares.append((match.start(), name, "from" if re.fullmatch(_FROM, end) else "to" if re.fullmatch(r"r[ae]", end) else "of" if match["of"] and not end else ""))
    cut(_SQUARE, square)
    cut(_LINE, lambda m: found.setdefault("line", _FILE[m["file"]]))
    cut(_PIECE, lambda m: pieces.append((m.start(), next(p for p, _ in _STEMS if m[p]), "acc" if m["acc"] else "with" if m["with"] else "into" if m["into"] else "")))
    cut(_HORSE, lambda m: pieces.append((m.start(), KNIGHT, "acc" if m["acc"] else "with" if m["with"] else "into" if m["into"] else "")))
    pieces.sort()
    rest = words.split()
    if len(rest) > 0 and rest[-1] in _FILE and rest[-1] not in ("a", "de", "ha", "te", "t", "p", "sz") and words.rstrip().endswith(rest[-1]) and fold(text).endswith(rest[-1]):
        found["begun"], rest = True, rest[:-1]
    if len(pieces) == 1 and not found.get("begun") and not squares:
        for at, word in enumerate(rest):  # "a bé huszárral", "a gé bástya"
            if word in _FILE and word not in ("a", "de", "ha", "te"):
                found["line"] = _FILE[word]
                del rest[at]
                break
    if not set(rest) <= _FILLERS or len(squares) > 2 or len(pieces) > 3 or found.get("castle") and (squares or found.get("takes")):
        return None
    if not (found or squares or pieces):
        return None

    source, target = found.pop("line", ""), ""
    if len(squares) == 2:
        first, second = squares
        first, second = (second, first) if second[2] in ("from", "of") and first[2] not in ("from", "of") else (first, second)
        source, target = first[1], second[1]
    elif squares:
        _, name, role = squares[0]
        source, target = (name, "") if role == "from" or role == "of" and pieces and pieces[-1][0] > squares[0][0] else (source, name)
    if source and source == target:
        return None
    takes, piece, later, victim = found.get("takes", False), "", "", ""
    end = max((at for at, name, _ in squares if name == target), default=None)
    for at, name, role in pieces:
        if role == "into" or role == "acc" and not takes and piece:
            later = name
        elif takes and role == "acc":
            victim = name
        elif not piece and end is not None and at > end and role in ("", "acc") and not takes:
            later = name
        elif not piece:
            piece = name
        elif takes and not victim:  # "a gyalog üti a futó" lost its ending
            victim = name
        else:
            later = name
    if not piece and later and not target:
        piece, later = later, ""
    if found.get("castle") and set(name for _, name, _ in pieces) - {KING, ROOK}:
        return None
    if found.get("castle"):
        piece = later = ""
    return Said(piece, later, source, target, takes, victim, found.get("castle", ""), found.get("passing", False), found.get("begun", False))


def read(text):
    """What the sentence says about a move, or None when it is, even in part, about something else. "E négy... nem, e három!" is E3."""
    if said := _read(text):
        return said
    parts = _CORRECTS.split(text)
    if len(parts) > 1 and all(not fold(part) or _read(part) or set(_words(part).split()) <= _FILLERS | _UNSURE for part in parts[:-1]):
        return _read(parts[-1])
    return None


def fits(said, legal):
    """The legal moves that the words may mean."""
    if said.castle:
        return [m for m in legal if m["castle"] and said.castle in ("?", m["castle"])]
    found = [m for m in legal if (not said.piece or m["piece"] == said.piece)
             and (not said.target or m["to"] == said.target)
             and (not said.source or m["from"].startswith(said.source))
             and (not said.takes or m["captures"] or m["en_passant"])
             and (not said.victim or m["captures"] == said.victim)
             and (not said.passing or m["en_passant"])]
    if said.later:
        turned = [m for m in found if m["promotion"] == said.later]
        return turned or ([m for m in found if m["piece"] == said.later] if not said.piece else [])
    if not said.piece and not said.source and said.target and not said.takes:  # "E négy" is the pawn's move, by the usage of chess players.
        return [m for m in found if m["piece"] == PAWN] or found
    return found


def paths(moves):
    """How many different moves these are, when the four pieces of a promotion count as one."""
    return len({(m["from"], m["to"]) for m in moves})


_ORDINALS = (r"\b(?:az )?elso", r"\b(?:a )?masodik", r"\b(?:a )?harmadik")


def choose(text, moves):
    """The moves that an answer to "Melyik huszárral?" leaves: "a bé egyes", "a gé", "az elsővel", "e ötre"."""
    words = _words(text)
    for number, ordinal in enumerate(_ORDINALS[:len(moves)]):
        if re.search(ordinal, words):
            return [moves[number]]
    said = _read(text)
    if said is None:
        bare = [w for w in words.split() if w in _FILE and w != "a"]
        said = Said(source=_FILE[bare[0]]) if len(bare) == 1 and set(words.split()) - set(bare) <= _FILLERS else None
    if said is None:
        return []
    if said.begun and not said.piece:
        said = replace(said, begun=False, source=_FILE[words.split()[-1]])
    named = [said.source, said.target]
    keep = [m for m in moves if all(not name or m["from"].startswith(name) or m["to"] == name for name in named)
            and (not said.piece or said.piece in (m["piece"], m["promotion"]))]
    return keep if any(named) or said.piece else []


def promotion(text):
    """The piece in "Vezért kérek!", or ""."""
    said = _read(text)
    return said.piece or said.later if said and not (said.target or said.source or said.takes or said.castle) and (said.piece or said.later) in (QUEEN, ROOK, BISHOP, KNIGHT) else ""


def supported(move, text):
    """Whether the child's own sentence backs the move that the model has understood: it may untangle the words, not make up a move."""
    said, words = read(move), _words(text)
    if said is None:
        return False
    ranks = {str(n) for word in re.findall(r"[a-z]+|\d", words) for form, n in _RANK.items() if re.fullmatch(rf"{form}(?:[aeo]?s)?(?:{_TO}|{_FROM})?", word)}
    ranks |= {_rank(m) for m in _SQUARE.finditer(words)}
    pieces = {next(p for p, _ in _STEMS if m[p]) for m in _PIECE.finditer(words)} | ({KNIGHT} if _HORSE.search(words) else set())
    if said.castle:
        return bool(_CASTLE.search(words))
    if said.target and said.target[1] not in ranks or pieces and {said.piece, said.later} - {"", *pieces}:
        return False
    return bool(said.target or pieces and (said.piece or said.later) or said.takes and _TAKES.search(words))


# --- Saying --------------------------------------------------------------------------------------------------------------

NAMES = {PAWN: "gyalog", KNIGHT: "huszár", BISHOP: "futó", ROOK: "bástya", QUEEN: "vezér", KING: "király"}
WITH = {PAWN: "gyaloggal", KNIGHT: "huszárral", BISHOP: "futóval", ROOK: "bástyával", QUEEN: "vezérrel", KING: "királlyal"}
YOUR = {PAWN: "gyalogod", KNIGHT: "huszárod", BISHOP: "futód", ROOK: "bástyád", QUEEN: "vezéred", KING: "királyod"}
YOURS = {PAWN: "gyalogodat", KNIGHT: "huszárodat", BISHOP: "futódat", ROOK: "bástyádat", QUEEN: "vezéredet", KING: "királyodat"}
INTO = {KNIGHT: "huszárrá", BISHOP: "futóvá", ROOK: "bástyává", QUEEN: "vezérré"}
MINE = {PAWN: "gyalogomat", KNIGHT: "huszáromat", BISHOP: "futómat", ROOK: "bástyámat", QUEEN: "vezéremet", KING: "királyomat"}
MY_WITH = {PAWN: "gyalogommal", KNIGHT: "huszárommal", BISHOP: "futómmal", ROOK: "bástyámmal", QUEEN: "vezéremmel", KING: "királyommal"}
_LOW = "368"  # három, hat and nyolc take -ra and -ról


def onto(name):  # hu_normalize lets the voice say "á hatra".
    return f"{name}-{'ra' if name[1] in _LOW else 're'}"


def off(name):
    return f"{name}-{'ról' if name[1] in _LOW else 'ről'}"


def sentence(words):
    return words[0].upper() + words[1:]


def listed(options):
    return options[0] if len(options) == 1 else f"{', '.join(options[:-1])} vagy {options[-1]}"


def unclear_from(move, legal):
    """Whether a listener could not tell which piece moved."""
    return any(m["piece"] == move["piece"] and m["to"] == move["to"] and m["from"] != move["from"] for m in legal)


def past(uci, san):
    """A move of the list, as far as its two notations tell it."""
    castle = "short" if san.startswith("O-O") and not san.startswith("O-O-O") else "long" if san.startswith("O-O-O") else None
    return {"piece": KING if castle else san[0].lower() if san[0] in "NBRQK" else PAWN, "from": uci[:2], "to": uci[2:4], "castle": castle}


def told(move, who):
    """ "huszárral f3-ra léptél" (who: you), "... léptem" (me), "... lépni" (to)."""
    steps, castles = {"you": ("léptél", "sáncoltál"), "me": ("léptem", "sáncoltam"), "to": ("lépni", "sáncolni")}[who]
    return castles if move["castle"] else f"{WITH[move['piece']]} {onto(move['to'])} {steps}"
