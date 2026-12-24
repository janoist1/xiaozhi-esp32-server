"""Spoken games: word guessing, memory and tic-tac-toe. Rules and state are here; no model takes part.

A game lives in conn.active_riddle like a riddle or a quiz. The board only shows it, moves are spoken."""
import random
import re
import time
from dataclasses import dataclass, field, replace
from functools import partial

from core import kids
from core.kids import library, played, quiz, remarks, wish
from core.kids.lines import Lines, of as lines_of
from core.utils import humor
from core.utils.stop_phrases import fold

WORD, MEMORY, TICTACTOE = "word", "memory", "tictactoe"
NAMES = {WORD: "szókitaláló", MEMORY: "memória", TICTACTOE: "amőba"}
UNASKED = (MEMORY, TICTACTOE)  # They start without the question about name and age, and have three strengths.
ANOTHER_TIME = "Rendben, akkor máskor játszunk."
IDLE_SECONDS = 300
MAX_UNCLEAR = 2  # The next reply that makes no sense is no longer about the game.

_NAMED = {kind: wish.NAMES[kind] for kind in (WORD, MEMORY, TICTACTOE)}
_ONCE_MORE = frozenset("jatsszunk jatszunk jatszanek jatszom jatszok kezdjuk kezdhetjuk ujra megint egyszer kor kort uj menet jatekhoz nekifutunk nekifussunk fussunk "
                       "futunk neki gyerunk szivesen veled".split())
_MENU = re.compile(r"(?:(?:na|jo|gyere|akkor|hat|most|unatkozom) )*(?:jatsszunk|jatszunk|jatszhatnank|(?:szeretnek|akarok) jatszani)"
                   r"(?: (?:valamit|egyet|egyutt|velem|most|egy kicsit|egy jot))*|(?:mit|milyen jatekot|milyen jatekokat) (?:tudsz jatszani|jatszhatunk|jatsszunk)|milyen jatekokat tudsz")
_SURRENDER = re.compile(r"(?:(?:na|jo|akkor|en) )*feladom")
_WHERE = re.compile(r"(?:hol tartunk|mi a helyzet|ki jon|mit latsz|hogy allunk|mi van a tablan|mondd el a tablat)(?: most)?")
_NOTHING = dict(question="", answer="-", accept=[], hints=[])


@dataclass(frozen=True)
class Live:
    band: dict | None = field(default=None, repr=False)
    started: float = field(default_factory=time.monotonic)
    last_move: float | None = None
    unclear: int = 0
    over: bool = False
    hesitated: bool = False
    talked: bool = field(default=False, compare=False)
    age_unknown: bool = False  # the band is only the middle level of a board game
    talked_at: float | None = field(default=None, compare=False)
    lines: Lines = field(default_factory=Lines, compare=False, repr=False)

    kind = ""

    @property
    def expired(self):
        return self.expired_at(time.monotonic())

    def expired_at(self, now):
        return humor.idle(self, now) >= IDLE_SECONDS

    @property
    def item(self):
        """What the local history and the admin page call it."""
        return dict(id=self.kind)


@dataclass(frozen=True)
class Request(Live):
    """A game to be started by start()."""
    wanted: str = ""
    robot_first: bool = False
    warmed_up: bool = False  # see holds_back()

    @property
    def item(self):
        return dict(id=self.wanted.partition(":")[0], **(dict(lang="") if self.wanted.startswith("language") else {}))


@dataclass(frozen=True)
class Offer(Live):
    """The robot has just offered these games."""
    kinds: tuple = ()
    waits: Request | None = None  # the game that needs the board and starts when it opens


def requested(text):
    """The game asked for in a plain request: "játsszunk amőbát", "memóriát kérek"."""
    words = humor.request_words(humor._transcript(text))
    return next((kind for kind, name in _NAMED.items() if wish.asks(words, name)), None)


def menu_requested(text):
    return bool(_MENU.fullmatch(humor.request_words(humor._transcript(text))))


def menu(viewer):
    kinds = (WORD, MEMORY, TICTACTOE) if viewer else (WORD,)
    names = ["Találós kérdés", "kvíz", *(NAMES[k] for k in kinds)]
    return humor.RiddleMove("game_menu", f"Jó, játsszunk! {', '.join(names[:-1])} vagy {names[-1]} legyen?", Offer(kinds=kinds))


def _examples(game):
    """What a line may suggest: only free cells, or cards that are not found yet, whatever is on them."""
    if isinstance(game, TicTacToe):
        free = [i for i, cell in enumerate(game.cells) if not cell] or [4]
        one, two = random.sample(free, 2) if len(free) > 1 else free * 2
        return dict(cell=cell_name(one), other=cell_name(two), place=_SPOTS[one], that=_SPOTS[two])
    if isinstance(game, Memory):
        left = [i + 1 for i in range(len(game.cards)) if i not in game.found]
        one, two = random.sample(left, 2) if len(left) > 1 else (*left, *left) if left else (1, 2)
        return dict(one=_COUNTED[one], two=_COUNTED[two], this=_CARDS[one] + "t", that=_CARDS[two] + "t")
    return {}


def _cue(game, teach, short, remind):
    """How to go on: explained twice in a conversation and again after a long silence, else a few words or nothing."""
    if game.lines.teach(teach):
        return game.lines.say(teach, **_examples(game))
    if humor.paused(game):
        return game.lines.say(remind, **_examples(game))
    return game.lines.say(short) if random.random() < 0.7 else ""


def _join(*parts):
    return " ".join(filter(None, parts))


# --- Tic-tac-toe -------------------------------------------------------------------------------------------------------

_LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
CHILD, ROBOT = "X", "O"
_COLUMN = {"a": 0, "b": 1, "be": 1, "p": 1, "pe": 1, "c": 2, "ce": 2, "sz": 2, "sze": 2}  # also as misheard
_CELL = re.compile(r"(?:^| )(a(?! ?(?:egyes|kettes|harmas))|be?|pe?|ce?|sze?) ?(1|2|3|egyes|egy|elso|ketto|kettes|ket|harom|harmas)(?: ?(?:re|ra|be|ba|ben|ban|on|en|at|et|t))?(?= |$)")
_ROW = {"1": 0, "egy": 0, "egyes": 0, "elso": 0, "2": 1, "ketto": 1, "kettes": 1, "ket": 1, "3": 2, "harom": 2, "harmas": 2}
_SIDE = {"bal": ("col", 0), "jobb": ("col", 2), "felso": ("row", 0), "fent": ("row", 0), "fel": ("row", 0), "felul": ("row", 0), "folso": ("row", 0),
         "font": ("row", 0), "folul": ("row", 0), "legfelul": ("row", 0), "legfelso": ("row", 0), "fonn": ("row", 0), "fenn": ("row", 0),
         "also": ("row", 2), "lent": ("row", 2), "alul": ("row", 2), "le": ("row", 2),
         "legalul": ("row", 2), "legalso": ("row", 2), "lenn": ("row", 2)}
_BY_THE_MIDDLE = re.compile(r"\b(kozep\w*) (?:(fole|folott)|(?:ala|alatt))\b")  # Above or below anything else is for the model.
_MIDDLE = re.compile(r"kozep\w*")
_PLACE_FILLERS = frozenset(
    "a az en akkor most na jo hat legyen mezo mezore mezobe mezot sarok sarokba sarokra szelen szelere oldalon oldalra reszre szerintem teszek "
    "teszem tennek tennem tedd rakok rakom raknek raknam rakd kerem kerek iksz ikszet ikszem x ot oda ide megyek lepek johet jojjon es inkabb robi mikrobi "
    "kerlek ott szele szelso sor sorba sorban valasztom valasztok ra re be ba talan ugye".split())


@dataclass(frozen=True)
class TicTacToe(Live):
    cells: tuple = (None,) * 9
    robot_first: bool = False
    warmed_up: bool = False  # a child of unknown age has won or drawn a round, or has asked for a harder one
    offered: tuple | None = field(default=None, compare=False)  # ("row" or "col", its index, whether a corner): the half in our question about the other half, until the next turn
    heard: tuple = field(default=(), compare=False)  # such halves in the last two sentences that went to the model, the older one first; None for none

    kind = TICTACTOE


# The cells in words, for those who do not know the letters. place() understands each of them.
_SPOTS = ("fent balra", "fent középre", "fent jobbra", "középen balra", "középre", "középen jobbra", "lent balra", "lent középre", "lent jobbra")


def cell_name(index):
    return "ABC"[index % 3] + str(index // 3 + 1)


def _small(game):
    """A child who may not know the letters, also one whose age nobody has told: the robot names the cells only in words. Older ones hear both."""
    return game.age_unknown or (game.band or {}).get("id") == "4-6"


def _line(game, key):
    return f"{key}.small" if _small(game) else key


def _on(game, index):
    return _SPOTS[index] if _small(game) else cell_name(index) + ("-ra" if index // 3 == 2 else "-re")


def winner(cells):
    return next((cells[a] for a, b, c in _LINES if cells[a] and cells[a] == cells[b] == cells[c]), None)


def by_the_middle(words):
    """ "a közepe fölé" as "a közepe fent"."""
    return _BY_THE_MIDDLE.sub(lambda m: f"{m[1]} {'fent' if m[2] else 'lent'}", words)


def place(text):
    """The one cell named in the sentence, or None."""
    words = re.sub(r"\b(te(?:dd|gyed|szem|szek)|rak(?:d|om|ok)) be egy\b", r"\1", by_the_middle(fold(text)))  # "Tedd be egy sarokba" names no B1.
    found = {_COLUMN[m[1]] + 3 * _ROW[m[2]] for m in _CELL.finditer(words)}
    rest = _CELL.sub(" ", words).split()
    if not found:
        sides, rest = [], []
        for word in words.split():
            stem = re.sub(r"(?:ra|re|ba|be|t)$", "", word)
            if side := _SIDE.get(word) or _SIDE.get(stem):
                sides.append(side)
            elif not _MIDDLE.fullmatch(word):
                rest.append(word)
        middle = bool(_MIDDLE.search(words))
        if len(dict(sides)) != len(set(sides)) or not (len(set(sides)) == 2 or middle):
            return None
        spot = dict(sides)
        found = {spot.get("col", 1) + 3 * spot.get("row", 1)}
    return next(iter(found)) if len(found) == 1 and _PLACE_FILLERS.issuperset(rest) else None


def _directions(text):
    """The directions in a sentence that says nothing else, as {("row" or "col", index)}, the middle as (None, 1), else None."""
    said = set()
    for word in fold(text).split():
        if side := _SIDE.get(word) or _SIDE.get(re.sub(r"(?:ra|re|ba|be|t)$", "", word)):
            said.add(side)
        elif _MIDDLE.fullmatch(word):
            said.add((None, 1))
        elif word not in _PLACE_FILLERS:
            return None
    return said


def place_in(game, text):
    """place(), or the cell that the missing half completes after our question: "Alulra!" "Balra, középre vagy jobbra tegyem?" "Jobbra!"."""
    said = game.offered and _directions(text)
    if not said or len(said) > 1:
        return place(text)
    (held, line, corner), (axis, index) = game.offered, *said
    if axis == held or axis is None and corner or "inkabb" in fold(text).split():
        return None
    return line * 3 + index if held == "row" else line + index * 3


def _ask_other_half(game, text):
    """Our question when only a row or a side was said: "Oda alulra! A sarokba!". None when it is not certain, or was asked just now."""
    words, said = fold(text).split(), _directions(text)
    if not said or len(said) > 1 or (None, 1) in said:
        return None
    (axis, line), noun = *said, any(re.match(r"oldal|resz|sar[ok]|sor|szel", word) for word in words)
    if not noun and {"jobb", "fel", "le"}.intersection(words) or game.offered and game.offered[:2] == (axis, line):  # "Az jobb!" only likes something.
        return None
    corner = any(word.startswith("sarok") for word in words)
    if all(game.cells[line * 3 + i if axis == "row" else line + i * 3] for i in ((0, 2) if corner else (0, 1, 2))):
        return None
    if corner:
        one, other = ("A bal", "a jobb") if axis == "row" else ("A felső", "az alsó")
        ask = game.lines.say("ttt.half.corner", one=one, other=other)
    else:
        ask = game.lines.say("ttt.half.row" if axis == "row" else "ttt.half.column")
    return humor.RiddleMove("game_unclear", ask, replace(game, unclear=0, offered=(axis, line, corner)))


def holds_back(game):
    """Whether the robot leaves its own three alone. It never says so."""
    return (game.band or {}).get("id") == "4-6" or game.age_unknown and not game.warmed_up


def reply(cells, band, rng=random, *, gentle=False):
    """The robot's cell. Small children meet a careless opponent, older ones one that can still be beaten.
    gentle: it completes its own three only when nothing else is free, as always with small children."""
    free = [i for i, c in enumerate(cells) if not c]
    if gentle or (band or {}).get("id") == "4-6":
        free = [i for i in free if winner(_put(cells, i, ROBOT)) != ROBOT] or free
    care = {"4-6": 0.0, "7-9": 0.6}.get((band or {}).get("id"), 1.0)
    if rng.random() < care:
        for who in (ROBOT, CHILD):
            for i in free:
                if winner((*cells[:i], who, *cells[i + 1:])) == who:
                    return i
        if care == 1 and not cells[4]:
            return 4
    return rng.choice(free)


def _put(cells, index, who):
    return (*cells[:index], who, *cells[index + 1:])


def _place_beside(text, read=place):
    """The cell in "C1! Nehogy már te nyerj!": said clearly, once, beside a short remark that asks, denies and wishes nothing."""
    return _beside(text, read, lambda part: _CELL.search(part) or not _SIDE.keys().isdisjoint(part.split()))


def _beside(text, read, moves):
    """What read() finds in a sentence of its own, when no other one holds a move. What else may stand there is decided for all games in remarks.py."""
    if humor._QUOTES.search(text):
        return None
    for ends in (".!?…", ".,;:!?…"):
        parts = [(said, mark, read(said)) for said, mark in remarks.parts(text, ends)]
        found = {step for _, _, step in parts if step is not None}
        if len(found) == 1 and not any(step is None and moves(fold(said)) for said, _, step in parts):
            return found.pop()
    return None


def _place_move(game, text, rng):
    counts = quiz.left_of(text)
    if counts != text:
        game = replace(game, offered=None)  # "Alulra!" "Mégse! Jobbra!": the half is taken back, too.
    read = partial(place_in, game)
    index = read(counts)
    if index is None:
        index = _place_beside(counts, read)
    asks, game = index is None and _ask_other_half(game, counts), replace(game, offered=None, heard=())
    if asks:
        return asks
    if index is None:
        if counts != text and _CELL.search(fold(text)) and not _CELL.search(fold(counts)):  # "B2! Mégse!"
            return humor.RiddleMove("game_unclear", reminder(game)(), replace(game, unclear=0))
        return None
    if game.cells[index]:
        return humor.RiddleMove("game_unclear", game.lines.say(_line(game, "ttt.taken.yours" if game.cells[index] == CHILD else "ttt.taken.mine"), cell=cell_name(index)), replace(game, unclear=0))
    cells = _put(game.cells, index, CHILD)
    if winner(cells):
        return _finish(game, "game_won", "ttt.won", cells=cells)
    if all(cells):
        return _finish(game, "game_draw", "ttt.draw", cells=cells)
    mine = reply(cells, game.band, rng, gentle=holds_back(game))
    stopped = winner(_put(cells, mine, CHILD)) == CHILD
    cells, said = _put(cells, mine, ROBOT), game.lines.say(_line(game, "ttt.put"), cell=_on(game, mine))
    if winner(cells):
        return _finish(game, "game_lost", _line(game, "ttt.lost"), said, cells=cells)
    if all(cells):
        return _finish(game, "game_draw", "ttt.draw", said, cells=cells)
    game = replace(game, cells=cells, unclear=0)
    return humor.RiddleMove("game_move", _join(said, game.lines.say("ttt.block") if stopped else "", _cue(game, _line(game, "ttt.turn.teach"), "ttt.turn", _line(game, "ttt.remind"))), game)


def _finish(game, action, key, said="", *, cells):
    return humor.RiddleMove(action, _join(said, game.lines.say(key), game.lines.say("game.again")), replace(game, cells=cells, over=True))


def _listed(names):
    return ", ".join(names[:-1]) + f" és {names[-1]}" if len(names) > 1 else names[0]


def _where_tictactoe(game):
    parts = [f"{owner}: {_listed(held)}." for owner, who in (("A te jeleid", CHILD), ("Az enyéim", ROBOT))
             if (held := [_SPOTS[i].replace("középre", "középen") if _small(game) else cell_name(i) for i, c in enumerate(game.cells) if c == who])]
    return " ".join([*parts, game.lines.say(_line(game, "ttt.remind"), **_examples(game))])


# --- Memory ------------------------------------------------------------------------------------------------------------

PICTURES = {"🍎": "alma", "🐶": "kutya", "🚗": "autó", "🌞": "nap", "🐟": "hal", "🌷": "virág", "🎈": "lufi", "🐱": "macska", "🍌": "banán", "🚂": "vonat",
            "🦋": "pillangó", "⭐": "csillag", "🍄": "gomba", "🐸": "béka", "⚽": "labda", "🔑": "kulcs"}
_PAIRS = {"4-6": 3, "7-9": 4}
_CARDS = ("", "az egyes", "a kettes", "a hármas", "a négyes", "az ötös", "a hatos", "a hetes", "a nyolcas", "a kilences", "a tízes", "a tizenegyes", "a tizenkettes")
_COUNTED = ("", "egy", "kettő", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc", "tíz", "tizenegy", "tizenkettő")
_CARD_FORMS = {form: n for n, forms in enumerate((
    "", "1 egy egyes elso", "2 ketto kettes ket masodik", "3 harom harmat harmas harmadik", "4 negy negyes negyedik", "5 ot otos otodik", "6 hat hatos hatodik",
    "7 het hetes hetedik", "8 nyolc nyolcas nyolcadik nyoc nyocas", "9 kilenc kilences kilencedik", "10 tiz tizes tizedik", "11 tizenegy tizenegyes tizenegyedik",
    "12 tizenketto tizenkettes tizenkettedik")) for form in forms.split()}
_CARD_FILLERS = frozenset("a az es meg vagy en akkor most na jo legyen kerem kerek kartya kartyat lap lapot szamu forditsd forditom forditsuk fordits fel "
                          "nezzuk mutasd nyisd szerintem talan utana aztan inkabb par parja robi mikrobi kerlek johet valasztom".split()) - {"vagy"}


@dataclass(frozen=True)
class Memory(Live):
    cards: tuple = ()
    found: frozenset = frozenset()
    shown: tuple = ()  # cards face up besides the found ones
    tries: int = 0
    seen: frozenset = frozenset()  # cards that were open in an earlier try
    streak: int = 0  # pairs in a row
    offered: int | None = field(default=None, compare=False)  # the card in "Nézzük meg mondjuk a hármast?", until the next turn

    kind = MEMORY


def cards_said(text, count):
    """The card numbers named in the sentence, None when it is about something else."""
    text = re.sub(r"\bhát\b", " ", text.lower())  # Folded, "hát" (well) and "hat" (six) are the same.
    text = re.sub(r"(\d)-?(?:[aeoö]?s?t|[aeoö]s)\b", r"\1", text)  # "3-at", "a 12-est"
    numbers = []
    for word in fold(text).split():
        if word in _CARD_FILLERS:
            continue
        if not (named := card_numbers(word, count)):
            return None
        numbers += named
    return numbers or None


def card_numbers(word, count):
    """The numbers in one folded word, usually one or none."""
    if word == "ott":  # there, not five
        return []
    forms = (word, *(word[:-len(end)] for end in ("ost", "at", "et", "ot", "t") if word.endswith(end)))
    if number := next((_CARD_FORMS[f] for f in forms if f in _CARD_FORMS), None):
        return [number]
    if not word.isdigit() or len(word) > 3:
        return []
    digits = [int(d) for d in word]  # "kettő öt" is often written as "25".
    return digits if len(digits) == 2 and all(1 <= d <= count for d in digits) else [int(word)]


_PICTURE_FILLERS = _CARD_FILLERS | frozenset("masik masikat azt akarom kell hol nem tudom hat oke igen ugyanolyan ugyanolyat ilyet ilyen kep kepet robot".split()) - {"hol"}


_COUNTED_PICTURES = re.compile(rf"\b(?:egy|k[eé]t)\s+(?={'|'.join(name.rstrip('aó') for name in PICTURES.values())})")  # "két autó" names no card 2.


def _card_or_picture(game, text):
    """The cards of "a békát meg az ötöst": a picture stands for a card that was open before. None in the place of a picture whose card nobody has
    seen. The whole is None when the sentence is about something else."""
    text = re.sub(r"\bnem tudom\b", " ", re.sub(r"\bhát\b", " ", text.lower()))
    if "?" in text and humor._QUESTION.intersection(fold(text).split()):
        return None
    waiting = game.shown if len(game.shown) == 1 else ()
    said, pictures = [], {fold(name): sign for sign, name in PICTURES.items()}
    for word in fold(_COUNTED_PICTURES.sub(" ", text)).split():
        sign = next((sign for name, sign in pictures.items() if word == name or word.startswith(name) and word[len(name):] in quiz._ENDINGS), None)
        if sign:
            said.append(sign)
        elif numbers := card_numbers(word, len(game.cards)):
            said += numbers
        elif word not in _PICTURE_FILLERS or word == "nem":
            return None
    if not any(isinstance(one, str) for one in said):
        return None
    used = {*waiting, *(one - 1 for one in said if isinstance(one, int))}
    if len(used) > 1:  # "Kettő meg hat, békák!": the numbers are the move, the pictures only say what is there.
        return [one for one in said if isinstance(one, int)]
    found = []
    for one in said:
        if isinstance(one, str):
            known = sorted(i for i in (game.seen | set(game.shown)) - game.found - used if game.cards[i] == one)
            one = known[0] + 1 if known else None
            used |= {known[0]} if known else set()
        found.append(one)
    return found


# "Egy és négy, inkább kettő és hét", "Egy és négy! Én kettő és hét!": the second pair takes the place of the first or is somebody else's.
_WAVERS = frozenset("inkabb vagy talan legyen jo en".split())
_BETWEEN_PAIRS = (r"[.!]+", r"[.,;:!]+", r"\b(?:aztán|azután|utána|majd)\b", r"\b(?:és|meg)\b")


def _two_pairs(text, numbers, read):
    """The cards of "Egy-négy az alma, kettő-hét a labda!" as two pairs, when the sentence itself falls into them, else None."""
    if len(numbers) != 4 or len(set(numbers)) != 4 or re.search(r"\?|…|\.\.", text):
        return None
    for between in _BETWEEN_PAIRS:
        parts = [(part, cards) for part in re.split(between, text.lower()) if (cards := read(part))]
        if [len(cards) for _, cards in parts] == [2, 2] and [*parts[0][1], *parts[1][1]] == list(numbers):
            return None if _WAVERS.intersection(fold(parts[1][0]).split()) else [tuple(n - 1 for n in cards) for _, cards in parts]
    return None


_AGREES = frozenset("igen jo azt az oke ok persze rendben legyen nezzuk mehet johet".split())


def _open_cards(game, text):
    read = lambda said: tuple(cards_said(said, len(game.cards)) or ()) or None  # noqa: E731
    waiting = game.shown if len(game.shown) == 1 else ()
    say, offered = game.lines.say, game.offered
    if offered is not None and "?" not in text and (words := set(fold(text).split())) and words <= _AGREES:
        text = str(offered + 1)
    game = replace(game, offered=None)
    if (counts := quiz.left_of(text)) != text:
        if read(quiz.TAKES_BACK.split(text.lower())[0]) is None and not read(counts):
            return None
        if not read(counts):  # "Egy és kettő! Mégse!"
            return humor.RiddleMove("game_unclear", reminder(game)(), replace(game, unclear=0))
        text = counts
    numbers = read(text)
    if not numbers and (numbers := _card_or_picture(game, text)) and None in numbers:
        left = [i for i in range(len(game.cards)) if i not in game.found and i not in waiting]
        down = [i for i in left if i not in game.shown] or left
        card = random.choice([i for i in down if i not in game.seen] or down)
        this = _CARDS[card + 1] + "t"
        line = say("memory.picture", one=_COUNTED[card + 1] if card else _CARDS[1], this=this)  # A bare "egy" sounds cut off.
        return humor.RiddleMove("game_unclear", line, replace(game, unclear=0, offered=card if this in line else None))
    numbers = numbers or _beside(text, read, lambda part: any(card_numbers(word, len(game.cards)) for word in part.split()))
    if not numbers:
        return None
    unclear = lambda key, **slots: humor.RiddleMove("game_unclear", say(key, **slots), replace(game, unclear=0))  # noqa: E731
    if any(not 1 <= n <= len(game.cards) for n in numbers):
        return unclear("memory.range", count=len(game.cards))
    if not waiting and (pairs := _two_pairs(text, numbers, lambda said: read(said) or _card_or_picture(game, said))) and game.found.isdisjoint(sum(pairs, ())):
        first = _turn_up(game, pairs[0], going_on=True)
        if not first.game.found > game.found:  # They have to see these cards before they choose again.
            return first
        second = _turn_up(first.game, pairs[1])
        return replace(second, text=_join(first.text, second.text))
    opened = tuple(dict.fromkeys((*waiting, *(n - 1 for n in numbers))))  # A card named again is no further card: "Három! Az a három!"
    if len(opened) > 2:
        return unclear("memory.first.teach" if waiting else "memory.many")
    if any(i in game.found for i in opened):
        return unclear("memory.taken")
    # Only the open card, or "kettő és kettő" in one breath.
    twice = len(opened) == 1 and (waiting or any(len(cards_said(part, len(game.cards)) or ()) > 1 for part in re.split(r"[.,!?;:…]+", text)))
    said = _named_cards(game, opened[len(waiting):])
    if twice:  # Named once, it is open now and waits for another one.
        return humor.RiddleMove("game_unclear", _join(said, say("memory.same")), replace(game, shown=opened, unclear=0))
    if len(opened) == 1:
        return humor.RiddleMove("game_move", _join(said, _cue(game, "memory.first.teach", "memory.first", "memory.first.teach")),
                                replace(game, shown=opened, unclear=0))
    return _turn_up(game, opened, waiting)


def _named_cards(game, cards):
    named = [f"{_CARDS[i + 1]} {PICTURES[game.cards[i]]}" for i in cards]
    return " ".join(s[:1].upper() + s[1:] + "." for s in named)


def _turn_up(game, opened, waiting=(), going_on=False):
    """The move with two cards. going_on: the next pair is turned up in the same breath, so nothing is said about what is left."""
    say, said = game.lines.say, _named_cards(game, opened[len(waiting):])
    before, game = game, replace(game, tries=game.tries + 1, unclear=0, seen=game.seen | set(opened))
    if game.cards[opened[0]] != game.cards[opened[1]]:
        return humor.RiddleMove("game_move", _join(said, _miss(before, opened)), replace(game, shown=opened, streak=0))
    game = replace(game, found=game.found | set(opened), shown=(), streak=game.streak + 1)
    pairs, left = len(game.cards) // 2, (len(game.cards) - len(game.found)) // 2
    if not left:
        won = say("memory.won.quick") if game.tries <= pairs + 1 else say("memory.won", tries=quiz.count(game.tries))
        return humor.RiddleMove("game_won", _join(said, won, say("game.again")), replace(game, over=True))
    recalled = before.seen.issuperset(opened[len(waiting):])  # Both cards of one move, or the one said to an open card.
    praise = say("memory.streak" if game.streak > 1 else "memory.recall" if recalled else "memory.pair")
    if going_on:
        return humor.RiddleMove("game_move", _join(said, praise), game)
    first = not before.found
    ahead = say("memory.last") if left == 1 else f"Még {quiz.count(left)} pár van hátra." if not first and random.random() < 0.3 else ""
    return humor.RiddleMove("game_move", _join(said, praise, say("memory.done") if first else "", ahead), game)


def _miss(game, opened):
    """What to say about two different cards. game is the state before them."""
    say, pairs, misses = game.lines.say, len(game.cards) // 2, game.tries + 1 - len(game.found) // 2
    if game.lines.teach("memory.miss.teach"):
        return say("memory.miss.teach")
    partners = {i for i, card in enumerate(game.cards) if i not in opened and card in {game.cards[o] for o in opened}}
    if game.tries + 1 > 2.5 * pairs and misses % 4 == 0:
        text = say("memory.miss.long")
    else:
        text = say("memory.miss.seen" if partners & game.seen else "memory.miss")
    return _join(text, say("memory.remind", **_examples(game)) if humor.paused(game) else "")


def _where_memory(game):
    left = (len(game.cards) - len(game.found)) // 2
    if len(game.shown) == 1:
        return f"Fent van {_CARDS[game.shown[0] + 1]}: {PICTURES[game.cards[game.shown[0]]]}. {game.lines.say('memory.first')}"
    return f"Még {quiz.count(left)} pár van hátra. {game.lines.say('memory.remind', **_examples(game))}"


# --- Word guessing -----------------------------------------------------------------------------------------------------

_DIGRAPHS = re.compile(r"dzs|cs|dz|gy|ly|ny|sz|ty|zs|.")
_LETTER_NAMES = {"bé": "b", "cé": "c", "csé": "cs", "dé": "d", "ef": "f", "gé": "g", "gyé": "gy", "há": "h", "jé": "j", "ká": "k", "el": "l", "em": "m", "en": "n",
                 "eny": "ny", "pé": "p", "er": "r", "es": "s", "eszt": "sz", "esz": "sz", "té": "t", "tyé": "ty", "vé": "v", "iksz": "x", "zé": "z", "zsé": "zs"}
_LETTER_TOKEN = r"([a-záéíóöőúüű]{1,4})"
_ASKS_LETTER = (re.compile(rf"(?:van|szerepel)(?:-e| e)? (?:benne|a szóban)(?: egy)? {_LETTER_TOKEN}(?:[- ]?betű)?"),
                re.compile(rf"{_LETTER_TOKEN}(?:[- ]?betű) (?:van|szerepel)(?:-e| e)? (?:benne|a szóban)"),
                re.compile(rf"{_LETTER_TOKEN} (?:van|szerepel)(?:-e| e)? benne"), re.compile(rf"(?:és )?{_LETTER_TOKEN}[- ]betű"))
_ORDINALS = ("", "első", "második", "harmadik", "negyedik", "ötödik", "hatodik", "hetedik", "nyolcadik", "kilencedik", "tizedik", "tizenegyedik", "tizenkettedik")


@dataclass(frozen=True)
class WordGame(Live):
    word: dict = field(default_factory=dict, repr=False)
    riddle: humor.Riddle | None = field(default=None, repr=False)  # the same rules for guesses, hints and giving up
    letters: frozenset = frozenset()

    kind = WORD

    @property
    def item(self):
        return self.word


def split(word):
    """Hungarian letters of a prepared word. By syllable, so "egész-ség" has no "zs"."""
    return [letter for part in word["syllables"] for letter in _DIGRAPHS.findall(part.lower())]


def _word_riddle(word, band, lines):
    letters, reads = split(word), band["id"] != "4-6"
    size = f"{quiz.count(len(letters))} betűs" if reads else f"{quiz._NUMBERS[len(word['syllables'])]} szótagú"
    start_ = f"Az első betűje: {letters[0].upper()}." if reads else f"Így kezdődik: {word['syllables'][0]}." if len(word["syllables"]) > 1 \
        else f"Ezzel a hanggal kezdődik: {letters[0]}."
    first, *others = word["clues"]
    return humor.Riddle(dict(id=word["id"], question=f"Gondoltam egy szóra: {word['category']}, {size}. {first} Mi az?", answer=word["word"],
                             accept=word["accept"], hints=[*others, start_], explanation=f"Ez volt a szó: {word['word']}."), time.monotonic(), lines=lines)


def letter_asked(text):
    said = re.sub(r"[^\w\s-]", " ", text.lower())
    said = " ".join(re.sub(r"^(?:és|na|akkor|robi|hát)\s", "", " ".join(said.split())).split())
    for pattern in _ASKS_LETTER:
        if m := pattern.fullmatch(said):
            token = m[1]
            letter = _LETTER_NAMES.get(token) or (token if _DIGRAPHS.fullmatch(token) else None)
            return letter or next((v for k, v in _LETTER_NAMES.items() if fold(k) == token), None)
    return None


def _word_reminder(game):
    return humor.riddle_reminder(game.riddle) if game.riddle.hints_given == len(game.riddle.item["hints"]) else game.lines.say("word.remind")


def guess(game, text):
    """A guess that the model has understood as one."""
    return _word_move(game, text, sure=True)


def _word_move(game, text, sure=False):
    move, letters, say = humor.RiddleMove, split(game.word), game.lines.say
    small = (game.band or {}).get("id") == "4-6"  # They do not spell yet.
    solved = lambda action, said: move(action, _join(said, say("game.again")), replace(game, over=True))  # noqa: E731
    if letter := letter_asked(text):
        at = [n for n, own in enumerate(letters, 1) if own == letter]
        if not at:
            return move("game_letter", say("word.letter.no", letter=letter.upper()), replace(game, unclear=0))
        game = replace(game, letters=game.letters | {letter}, unclear=0)
        if game.letters >= set(letters):
            return solved("game_won", f"Megvan az összes betű! {game.riddle.item['explanation']}")
        if small:
            return move("game_letter", say("word.letter.yes.small", letter=letter.upper()), game)
        places = _listed([_ORDINALS[n] for n in at])
        return move("game_letter", f"{say('word.letter.yes', letter=letter.upper())} {'Az' if at[0] in (1, 5) else 'A'} {places} betű.", game)
    step = humor.route_riddle(game.riddle, text, numbers=False, sure=sure)
    if step.action == "correct":
        return solved("game_won", say("word.right"))
    if step.action == "reveal":
        return solved("game_reveal", f"{say('word.reveal')} {game.riddle.item['explanation']}")
    if step.game is None:
        return move(step.action, step.text, talk=step.talk)
    remind = game.lines.teach("word.remind") if step.action == "wrong" else False
    remind = remind or humor.paused(game)
    game = replace(game, riddle=step.game)
    if step.action == "wrong":  # Every miss brings the next clue.
        hints, given = step.game.item["hints"], step.game.hints_given
        if given == len(hints):
            return solved("game_reveal", f"{say('word.reveal')} {step.game.item['explanation']}")
        game = replace(game, riddle=replace(step.game, hints_given=given + 1))
        return move("game_hint", _join(say("word.miss"), hints[given], _word_reminder(game) if remind else ""), game)
    if step.action == "wait":
        return move("game_wait", say("game.wait"), game)
    if step.action == "unclear":
        return move("game_unclear", step.text if step.game.asked_hint else f"{say('game.unclear')} {_word_reminder(game)}", game, step.talk)
    return move({"hint": "game_hint", "repeat": "game_repeat"}.get(step.action, "game_wait"), step.text, game)


# --- All games ---------------------------------------------------------------------------------------------------------

def start(conn, wanted, viewer, *, rng=random):
    """(move, PickCommit) for a Request. Without a viewer the board games become an offer of the word game."""
    from core.kids import board_offer, languages  # They build on this module.

    if languages.is_request(wanted.wanted):
        return languages.start(conn, wanted, rng=rng)
    band, kind = wanted.band or kids.band_for(None), wanted.wanted
    remember, item, lines = (lambda: None), dict(id=kind), lines_of(conn)
    if board_offer.required(kind) and not viewer:
        return board_offer.game_needs(conn, wanted), None
    if kind == TICTACTOE:
        cells = (None,) * 9
        game = TicTacToe(band=band, age_unknown=wanted.age_unknown, lines=lines, cells=cells, robot_first=wanted.robot_first,
                         warmed_up=wanted.warmed_up)
        if wanted.robot_first:
            first = reply(cells, band, rng)
            game = replace(game, cells=_put(cells, first, ROBOT))
            text = _join(lines.say("ttt.start.robot"), lines.say(_line(game, "ttt.put"), cell=_on(game, first)), _cue(game, _line(game, "ttt.turn.teach"), "ttt.turn", _line(game, "ttt.remind")))
        else:
            text = lines.say(_line(game, "ttt.start"))
    elif kind == MEMORY:
        cards = rng.sample(list(PICTURES), _PAIRS.get(band["id"], 6)) * 2
        rng.shuffle(cards)
        game = Memory(band=band, age_unknown=wanted.age_unknown, lines=lines, cards=tuple(cards))
        text = lines.say("memory.start", count=quiz.count(len(cards)), pairs=quiz.count(len(cards) // 2))
    else:
        word, remember = played.draw(conn, WORD, [w for w in library.active(WORD) if w["band"] == band["id"]], rng=rng)
        if not word:
            return humor.RiddleMove("game_menu", "Most nincs hozzád való szavam. Kérsz egy találós kérdést?", Offer()), None
        game = WordGame(band=band, lines=lines, word=word, riddle=_word_riddle(word, band, lines))
        text, item = game.riddle.item["question"], word

    def activate():
        conn.last_humor, conn.story_active = None, False
        now = time.monotonic()
        conn.active_riddle = replace(game, started=now, **(dict(riddle=replace(game.riddle, started=now)) if kind == WORD else {}))
    return humor.RiddleMove("game", text, game), humor.PickCommit(activate, remember, item)


def _chosen(offer, words):
    """The game picked from the offer."""
    if len(words.split()) > 5 or re.search(r"\b(?:ne|nem|se|sem)\b", words):
        return None
    for kind in offer.kinds:
        if _NAMED[kind].search(words):
            return humor.RiddleMove("game", game=Request(wanted=kind))
    if re.search(r"\btalalos\b", words):
        return humor.RiddleMove("get_riddle")
    if re.search(r"\bkviz\w*", words):
        return humor.RiddleMove("quiz")
    if words and set(words.split()) <= quiz._YES | {"az", "a", "legyen"} and set(words.split()) & quiz._YES:
        if len(offer.kinds) == 1:
            return humor.RiddleMove("game", game=Request(wanted=offer.kinds[0]))
        if not offer.kinds:
            return humor.RiddleMove("get_riddle")
    return None


def again(game):
    """The request for another round of a finished game."""
    if game.kind == "language":
        return Request(wanted=f"{game.kind}:{game.lesson['lang']}")
    return Request(wanted=game.kind, robot_first=game.kind == TICTACTOE and not game.robot_first)


def reminder(game):
    """The words that say how to go on, or None when no move is expected."""
    from core.kids import languages

    if not game.kind or game.over:
        return None
    if isinstance(game, languages.Round):
        return languages.reminder(game)
    if game.kind == "chess":
        return lambda: game.lines.say("chess.turn")
    if isinstance(game, WordGame):
        return lambda: _word_reminder(game)
    key = _line(game, "ttt.remind") if game.kind == TICTACTOE else "memory.first.teach" if len(game.shown) == 1 else "memory.remind"
    return lambda: game.lines.say(key, **_examples(game))


def route(game, transcript, *, rng=random):
    """One move from a live game. "ordinary" ends it. No I/O or state changes."""
    from core.kids import languages

    move, text = humor.RiddleMove, humor._transcript(transcript)
    words = humor.request_words(text)
    plain = " ".join(re.sub(r"\b(?:koszonom|koszi)\b", "", words).split())
    said = set(plain.split())
    if kind := requested(text):
        return move("game", game=Request(wanted=kind))
    if quiz.requested(text):
        return move("quiz")
    if other := humor._requested_tool(words):
        return move(other)
    if isinstance(game, (languages.Choose, languages.Round)):
        return languages.route(game, text, rng=rng)
    if isinstance(game, Offer):
        if chosen := _chosen(game, plain):
            return chosen
        if said & quiz._NO and said <= quiz._NO | quiz._TURN_FILLERS:
            return move("game_end", ANOTHER_TIME)
        if len(game.kinds) < 2 and not game.waits and quiz.goes_on(text):  # "Nehezebbet!" is about the game that waits.
            return _chosen(game, "igen")
        return move("ordinary")
    if game.over:
        if said & quiz._NO and said <= quiz._NO | quiz._TURN_FILLERS:
            return move("game_end", game.lines.say("game.end"))
        if quiz.agrees(said, _ONCE_MORE) or plain == "meg" or quiz.goes_on(text, _ONCE_MORE):
            return move("game", game=again(game))
        return move("ordinary")
    if said & quiz.ENOUGH and said <= quiz._NO | quiz._TURN_FILLERS or humor._LEAVES.fullmatch(plain) \
            or _SURRENDER.fullmatch(plain) and not isinstance(game, WordGame):
        return move("game_end", game.lines.say("game.end"))
    if isinstance(game, WordGame):
        return _word_move(game, text)
    step = _place_move(game, text, rng) if isinstance(game, TicTacToe) else _open_cards(game, text)
    if step:
        return step
    game = replace(game, offered=None)
    if humor._REPEAT.fullmatch(words) or _WHERE.fullmatch(words):
        return move("game_repeat", _where_tictactoe(game) if isinstance(game, TicTacToe) else _where_memory(game), game)
    if humor._waits(words):
        return move("game_wait", game.lines.say("game.wait"), game)
    if (not words or words in humor._COMMANDS or humor.ended(words) or game.unclear >= MAX_UNCLEAR
            or humor._leaves_game(_NOTHING, text)):
        return move("ordinary", talk=not humor.ended(words))
    return move("game_unclear", f"{game.lines.say('game.unclear')} {reminder(game)()}", replace(game, unclear=game.unclear + 1), talk=True)


REQUESTS = ("kvíz", "kvízezzünk", "kvízkérdés", "kérek egy kvízkérdést", "találós kérdés", "találós kérdést", "mesélj egy mesét", "szókitalálót",
            "játsszunk amőbát", "játsszunk memóriát", "tanuljunk angolul", "tanuljunk németül", "mossunk fogat", "állíts be időzítőt")
CONTROLS = ("tippelek", "feladom", "következő", "segítség")
# Never a bare "A": in Hungarian that is the commonest word of all.
CHOICES = ("A betű", "B betű", "C betű", "az első", "a második", "a harmadik")


def phrase_hints(game, routine=False):
    """Words the recogniser should expect: how to ask for a mode and steer it, and the choices the child has just heard. Never the answer of a
    riddle or a guessed word: the recogniser would turn wrong guesses into it."""
    from core.kids import languages

    asked = game if isinstance(game, quiz.Quiz) else game.asked if isinstance(game, languages.Round) and not game.backwards else None
    if asked and not asked.solved:
        own = (*asked.options, *CHOICES)
    elif getattr(game, "kind", "") == "chess":
        from core.kids import chess

        own = chess.hints(game)
    elif isinstance(game, TicTacToe) and not game.over:
        own = tuple(cell_name(i) for i, c in enumerate(game.cells) if not c)
    else:
        own = ()
    return (*own, *(("kész", "kész vagyok") if routine else ()), *CONTROLS, *REQUESTS)


def ops(game):
    """The whole picture of a game. A word appears only when it is solved."""
    from core.kids import languages

    if isinstance(game, languages.Round):
        return languages.ops(game)
    if game.kind == "chess":
        return [{"op": "clear"}, {"op": "text", "id": "title", "text": "Sakk"}]
    head = [{"op": "clear"}, {"op": "text", "id": "title", "text": NAMES[game.kind].capitalize()}]
    if isinstance(game, TicTacToe):
        return head + [{"op": "grid", "id": "cells", "columns": 3, "cells": [c or cell_name(i) for i, c in enumerate(game.cells)],
                        "marked": [i for i, c in enumerate(game.cells) if c], "headers": True}]  # A page from before the headers shows the names in the cells.
    if isinstance(game, Memory):
        up = game.found | set(game.shown)
        return head + [{"op": "grid", "id": "cells", "columns": 3 if len(game.cards) == 6 else 4,
                        "cells": [c if i in up else str(i + 1) for i, c in enumerate(game.cards)], "marked": sorted(up)}]
    item, letters = game.riddle.item, split(game.word)
    shown = " ".join(c.upper() if game.over or c in game.letters else "_" for c in letters)
    return head + [{"op": "markdown", "id": "clues", "text": "\n".join([f"**{game.word['category']}**", game.word["clues"][0],
                                                                        *item["hints"][:game.riddle.hints_given]])},
                   {"op": "text", "id": "letters", "text": shown}]
