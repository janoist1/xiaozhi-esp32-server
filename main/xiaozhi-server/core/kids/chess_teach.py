"""What the robot teaches in a game of chess: hints, warnings, reasons, praise and how the pieces move.

Every line is a fixed one (lines_hu.json), filled from an answer of the chess service. Nothing here reads a position by itself, and nothing here asks the
service or changes a game: chess.py does. `say` is lines.Lines.say, or anything of the same shape."""
import re

from core.kids import chess_moves as said_moves

# --- What the child asks for, in folded words ----------------------------------------------------------------------------

_LEAD = r"(?:(?:na|jo|jaj|es|de|hat|akkor|most|figyelj|figyi|szerinted|nem tudom|oke|egy|kicsit|megint) )*"
_HINT = re.compile(
    _LEAD + r"(?:(?:segits?(?:el)? ){0,3}segits?(?:el)?|segitenel|segitesz|tudsz segiteni|tudnal segiteni|segitseg|segitseget|kell(?:ene)? (?:egy )?(?:kis )?segitseg"
    r"|kerek (?:egy )?(?:kis )?(?:segitseget|tippet|otletet|tanacsot)|(?:adj|mondj|adnal|mondanal)(?:al)? (?:egy )?(?:kis |jo )?(?:segitseget|tippet|otletet|tanacsot)|tippet|sugj(?:al)?|sugsz"
    r"|(?:segits?(?:el)? )?(?:mutasd(?: meg)? |mondd(?: meg)? )?(?:hogy )?(?:mit|hova|mivel|merre) (?:is )?(?:lepjek|lephetnek|lephetek|lepnel|lepjunk|kellene lepnem|kene lepnem|kell lepnem)"
    r"|(?:mi|melyik)(?: lenne| volna)? (?:a |egy )?(?:legjobb|jo) lepes)"
    r"(?: (?:szerinted|most|itt|egy|kicsit|a helyemben|lepni|kitalalni|kerek|megint|mit lepjek))*")
_MORE = re.compile(_LEAD + r"(?:meg|meg (?:egy|egyet|egy kicsit|egy tippet|tippet|tobbet|segitseget|segits(?:el)?|valamit|mondj(?:al)?)|mondj(?:al)? meg(?: tobbet| valamit| egyet)?"
                   r"|(?:mondj(?:al)? )?tobbet|tovabb|(?:meg mindig )?nem (?:tudom|latom|ertem|jovok ra)|mutasd(?: meg)?)(?: kerek)?")
_HELP_AGAIN = re.compile(_LEAD + r"(?:(?:mar|most mar|megis|megiscsak|ujra|azert) )+(?:segits(?:el)?|segithetsz|sugj(?:al)?|sughatsz|kerek (?:segitseget|tippet))(?: (?:nyugodtan|megis|ujra|most))*"
                         r"|" + _LEAD + r"(?:segithetsz|segits(?:el)? (?:megis|ujra|most mar))(?: (?:nyugodtan|mar|most|ujra|megint))*")
_PIECES = ((said_moves.PAWN, "gyalog|paraszt"), (said_moves.KNIGHT, "huszar|lo"), (said_moves.BISHOP, "futo"), (said_moves.ROOK, "bastya|torony"),
           (said_moves.QUEEN, "kiralyno|vezer|dama"), (said_moves.KING, "kiraly"))
_PIECE = "(?:" + "|".join(rf"(?P<{piece}>{stems})" for piece, stems in _PIECES) + ")"
_ANY_PIECE = "(?:gyalog|paraszt|huszar|lov|lo|futo|basty|torony|torny|kiralyno|vezer|dama|kiraly)"
_WHY = re.compile(
    r"(?:(?:na|es|de|jo|hat|te|robi) )*(?:(?:mi ?ert|hogyhogy)(?: (?:te|pont|epp|eppen|most|is|azt|ezt|oda|ide|igy|a|az))* (?:lepted|leptel|lepsz|utotted|utottel|mentel|sancoltal|tetted|raktad)"
    rf"(?: (?:le|oda|ide|azt|ezt|igy|most|pont|epp|meg|a|az|{_ANY_PIECE}\w*|[a-h] ?[1-8](?: ?r[ae])?))*"
    r"|(?:mi ?ert|mire) (?:volt )?(?:jo|jo volt) (?:ez|az)(?: a lepes)?(?: neked)?|mi volt (?:ezzel )?a (?:terved|celod)(?: ezzel)?|mit akarsz ezzel)")

_HOW = (r"(?:hogyan|hogy|merre|mikeppen)(?: is)?(?: (?:kell|lehet|szabad|tud))?", r"(?:lep(?:het|nek|hetnek|ni|ked)?|mozog(?:hat|nak|ni)?|ut(?:het|nek|hetnek|ni)?)")
_BEFORE = r"(?:(?:na|es|de|jo|hat|akkor|mondd|mondd el|magyarazd el|elmondod|tudod|robi) )*"
_AFTER = r"(?: (?:a sakkban|sakkban|pontosan|is|egyaltalan|most))*"
_MOVES = re.compile(rf"{_BEFORE}(?:{_HOW[0]} {_HOW[1]} (?:a|az|egy) {_PIECE}(?:ok|k|val|vel|ral|rel|jal|t)?(?: lepni| utni)?{_AFTER})")
_MOVES_TOO = re.compile(rf"{_BEFORE}(?:(?:a|az|es a) {_PIECE}(?:ok|k|val|vel|ral|rel|jal)? {_HOW[0]} {_HOW[1]}{_AFTER}|mit tud (?:a|az|egy) {_PIECE.replace('?P<', '?P<x')}{_AFTER})")
_WHAT = (rf"{_BEFORE}(?:mi(?: is)?(?: (?:az|a))*|mit jelent(?: (?:az|a|hogy))*|mi az hogy|mikor (?:van|lehet|szabad)(?: (?:a|az))*|(?:hogyan|hogy) (?:kell|lehet|tudok|szabad))"
         r" (?:{})" + _AFTER)
_TOPICS = (
    ("castle", re.compile(_WHAT.format(r"s[zc]?anc(?:olas|olni|ot)?"))),
    ("mate", re.compile(_WHAT.format(r"(?:sakk ?)?matt(?:ot adni)?"))),
    ("check", re.compile(_WHAT.format(r"sakk(?:ot adni)?"))),  # Only in a game: else it is the game itself.
    ("stalemate", re.compile(_WHAT.format(r"patt(?:helyzet)?"))),
    ("passing", re.compile(_WHAT.format(r"en ?pas+an[t]?|an ?pas+[zs]?an+t?|menet ?kozben(?:i)? (?:utes|utni)|menet ?kozbeni utes"))),
    ("promotion", re.compile(_WHAT.format(r"(?:gyalog)?atvaltozas|(?:a )?gyalog atvaltozasa")
                             + rf"|{_BEFORE}(?:mi (?:tortenik|lesz|van)(?: \w+)?|mive valtozik|mive valtozhat)(?: \w+){{0,4}} (?:gyalog|gyalogom|gyalogbol|gyalogombol|gyaloggal|gyalogommal)(?: (?:ha|beer|ater|a|az|tulso|masik|vegere|utolso|sorba|oldalra|er|ott))*"
                             + rf"|{_BEFORE}mi (?:tortenik|lesz|van)(?: akkor)? ha (?:beer|ater) (?:a|egy|az en) gyalog(?:om)?(?: \w+){{0,3}}")),
    ("worth", re.compile(rf"{_BEFORE}(?:(?:melyik|a|az) (?:babu|figura) )?(?:mennyit|hany pontot|mennyi pontot) er(?:nek)?(?: (?:a|az|egy) (?:babuk|figurak|{_ANY_PIECE}\w*)| melyik babu| melyik)?{_AFTER}"
                         rf"|{_BEFORE}melyik(?: a)? (?:legerosebb|legertekesebb|legtobbet ero) (?:babu|figura){_AFTER}")),
)
_SAID = r"(?:ezt|azt|akkor|is|igen|biztos|biztosan|lepem|lepjuk|lepd|lepni|szeretnem|akarom|kerem|meg|nyugodtan|vagyok|benne|jo|lesz|legyen|persze)"
_YES = re.compile(rf"(?:(?:igen|jo|hat|na|de|oke|ja|en|persze|aha) )*(?:igen|jo|oke|persze|aha|ja|nana|hogyne|biztos|biztosan|tuti|ezt|akkor is|azert is|lepd meg|lepjuk(?: meg)?|meglepem|meglepjuk|mehet|johet|legyen|nem baj|szeretnem|akarom)(?: {_SAID})*")
_NO = re.compile(r"(?:(?:nem|jaj|akkor|inkabb|jo|hopp|hoppa|o|ja|hat|megse|megsem) )*(?:nem|ne|megse|megsem|hoppa|vissza|visszavonom|visszaveszem|inkabb (?:nem|mast|masikat)|mast|masikat|ne lepd meg|ne lepjuk meg|(?:ezt|azt) (?:nem|ne|megse|megsem)"
                 r"|(?:meg )?(?:atgondolom|meggondolom|megnezem)|meggondoltam(?: magam)?)(?: (?:inkabb|ezt|azt|akkor|lepek|lepem|lepjuk|mast|lepni|koszonom|koszi|biztos|biztosan|vagyok|benne|szeretnem|akarom|jo|tudom|megis|meg|egyszer))*")


def asks_hint(words):
    return bool(_HINT.fullmatch(words))


def asks_more(words):
    return bool(_MORE.fullmatch(words))


def helps_again(words):
    return bool(_HELP_AGAIN.fullmatch(words))


def asks_why(words):
    return bool(_WHY.fullmatch(words))


def confirms(words):
    """True for a yes to "Biztosan ezt szeretnéd lépni?", False for a no, None for anything else."""
    return False if _NO.fullmatch(words) and words != "nem baj" else True if _YES.fullmatch(words) else None


def topic(words, playing):
    """What is asked about the rules: the letter of a piece, or castle, mate, check, stalemate, passing, promotion or worth. Else ""."""
    if found := _MOVES.fullmatch(words) or _MOVES_TOO.fullmatch(words):
        piece = next(name for name, value in found.groupdict().items() if value)[-1]
        return piece if playing or not re.search(r"\blo(?:k|val|t)?\b", words) else ""  # Without a game it is an animal.
    return next((name for name, pattern in _TOPICS if pattern.fullmatch(words) and (playing or name != "check")), "")


_PIECE_LINES = {said_moves.PAWN: "chess.how.pawn", said_moves.KNIGHT: "chess.how.knight", said_moves.BISHOP: "chess.how.bishop", said_moves.ROOK: "chess.how.rook",
                said_moves.QUEEN: "chess.how.queen", said_moves.KING: "chess.how.king"}


def explain(say, asked):
    return say(_PIECE_LINES.get(asked) or f"chess.how.{asked}")


def ways(piece, legal):
    """The moves of the piece of this kind that has the most of them, as arrows."""
    found = {}
    for move in legal:
        if move["piece"] == piece:
            found.setdefault(move["from"], []).append(move["uci"][:4])
    return tuple(dict.fromkeys(max(found.values(), key=len)))[:32] if found else ()


# --- What the robot says -------------------------------------------------------------------------------------------------

def _placed(piece, at, own, forms=said_moves.YOURS):
    """ "a vezéredet", or "az e4 mezőn álló bástyádat" when the child has more than one of them."""
    name = forms[piece]
    return f"a {name}" if own.count(piece) < 2 else f"{the(at)} mezőn álló {name}"


def the(square):
    return f"{'az' if square[0] in 'aef' else 'a'} {square}"


def warning(say, risk, own):
    """risk: ("mate",) or (piece, its square, the robot's piece, its square). own: the letters of the child's pieces."""
    if risk[0] == "mate":
        return say("chess.sure.mate")
    piece, at, by, _ = risk
    return say("chess.sure", by=said_moves.MY_WITH[by], piece=_placed(piece, at, own))


def _way(move, legal):
    """ "huszárral g1-ről f3-ra", "sánc a rövid oldalra" """
    if move["castle"]:
        return f"sánc a {'rövid' if move['castle'] == 'short' else 'hosszú'} oldalra"
    origin = f" {said_moves.off(move['from'])}" if said_moves.unclear_from(move, legal) else ""
    turns = f", és legyen belőle {said_moves.NAMES[move['promotion']]}" if move["promotion"] else ""
    return f"{said_moves.WITH[move['piece']]}{origin} {said_moves.onto(move['to'])}{turns}"


def still(say, move, legal):
    return say("chess.sure.still", move=_way(move, legal))


# kind -> the forms of the piece that its line names, or None
_HINTED = {"mate": None, "promotes": None, "takes": said_moves.MINE, "saves": said_moves.YOUR, "escapes_check": None, "check": None, "fork": None, "attacks": said_moves.MINE,
           "castles": None, "develops": None, "centre": None}
_MEANT = {"promotes": None, "takes": said_moves.YOURS, "saves": said_moves.MINE, "escapes_check": None, "check": None, "fork": None, "attacks": said_moves.YOURS,
          "castles": None, "develops": None, "centre": None}
_PRAISED = {"takes": said_moves.MINE, "saves": said_moves.YOURS, "fork": None}
_WORTH = ("mate", "promotes", "takes.big", "takes.free", "fork", "saves", "attacks", "takes", "escapes_check", "check", "castles", "develops", "centre")


def _worth(motive):
    kind = motive["kind"]
    if kind == "takes":  # A queen or a rook is what a child has to see first, also when the robot can take back.
        kind = "takes.big" if motive.get("piece") in (said_moves.QUEEN, said_moves.ROOK) else "takes.free" if motive.get("free") else kind
    return _WORTH.index(kind) if kind in _WORTH else len(_WORTH)


def _best(forms, motives):
    """The motive that is worth the most to a child and has a line, or None. The service lists them in another order."""
    return next((m for m in sorted(motives, key=_worth) if m["kind"] in forms and (not forms[m["kind"]] or m.get("piece"))), None)


def _motive(say, group, forms, motives, own=()):
    """The line of the best motive, or "". own: the letters of the child's pieces, where one of them is named that may have a twin."""
    if motive := _best(forms, motives):
        kind, piece = motive["kind"], motive.get("piece")
        slots = {"piece": forms[kind][piece]} if forms[kind] else {}
        if (group, kind) in (("hint", "saves"), ("why", "attacks")):
            slots["piece"] = _placed(piece, motive["at"], own, forms[kind])
        return say(f"chess.{group}.{kind}{'.free' if kind == 'takes' and motive.get('free') and group != 'praise' else ''}", **slots)
    return ""


def steps(say, move, motives, legal, own, whole):
    """The hints for one position, from the vaguest on, each as a function that says it. whole: with the move itself."""
    many = own.count(move["piece"]) > 1
    yours = said_moves.YOURS[move["piece"]]
    found = [lambda: say("chess.hint.piece.at", piece=yours, at=the(move["from"])) if many else say("chess.hint.piece", piece=yours)]
    if _best(_HINTED, motives):
        found.append(lambda: _motive(say, "hint", _HINTED, motives, own))
    if whole:
        found.append(lambda: say("chess.hint.move", move=_way(move, legal)))
    return found


def meant(say, motives, own):
    """Why the robot has moved, when the child asks."""
    return _motive(say, "why", _MEANT, motives, own) or say("chess.why.none")


def _strong(motives):
    return [m for m in motives if m["kind"] in ("fork", "attacks", "saves") or m["kind"] == "takes" and m.get("free")]


def reason(say, motives, own):
    """Why the robot has moved, unasked: only when there is something to see, else ""."""
    return _motive(say, "why", _MEANT, _strong(motives), own)


def praise(say, motives, landed, reasons=()):
    """What was good about the child's move, or "". landed: where the robot has moved since; reasons: the motives of its move, if one was just told. Nothing is
    praised as saved that was taken or attacked at once, and no fork right after a fork."""
    told = _best(_MEANT, _strong(reasons)) or {}
    return _motive(say, "praise", _PRAISED, [m for m in _strong(motives) if not (
        m["kind"] == "saves" and (m["at"] == landed or told.get("kind") == "attacks" and told["piece"] == m["piece"]) or m["kind"] == told.get("kind") == "fork")])
