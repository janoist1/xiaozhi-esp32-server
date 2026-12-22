"""The quiz: prepared questions with three choices, judged here. The model never sees a question or an answer."""
import random
import re
import time
from dataclasses import dataclass, field, replace

from core import kids
from core.kids import library, played
from core.kids.lines import Lines, of as lines_of
from core.utils import humor
from core.utils.stop_phrases import fold

_ASK = r"(?:kerek|kerunk|szeretnek|szeretnenk|mondj|adj|tegyel fel|johet|legyen|csinaljunk|jatsszunk|inditsd el)"
_QUIZ = r"kviz(?:t|est)?(?: ?(?:kerdes(?:t|eket)?|jatekot))?"  # The recogniser often writes "kvíz kérdést".
_REQUEST = re.compile(
    rf"(?:(?:na|jo|akkor|most|gyere) )*(?:(?:kvizezzunk|kvizezhetnenk|kvizezunk)(?: (?:egyet|egy kicsit|egy jot))?"
    rf"|(?:szeretnek|szeretnenk|akarok|akarunk) kvizezni|{_ASK} (?:(?:egy|a|uj|rovid|kis|valami|par|nehany|nekem|nekunk) )*{_QUIZ}"
    rf"|(?:(?:egy|uj) )?{_QUIZ}(?: (?:kerek|kerunk|johet|legyen|szeretnek|szeretnenk|akarok))?)")
_YES = frozenset("igen jo johet mehet mehetunk persze kerek kerem aha nana hogyne oke ok tovabb folytassuk egyet egy kovetkezo kovetkezot van nezzunk nezzuk "
                 "feltehetsz tegyel".split())
_NO = frozenset("nem ne nincs eleg hagyjuk abba abbahagyjuk vege befejeztuk fejezzuk be".split())
ENOUGH = _NO - {"nem", "ne", "nincs", "be"}  # These also end an open question.
_TURN_FILLERS = _YES | frozenset("a az meg most akkor na hat hogy egy kerdes kerdest volt lesz ennyi mara mar inkabb tobbet tobb akarok ezt mondj adj fel egyhez "
                                 "kedvem ujabb ujabbat uj".split())
_FILLERS = frozenset("a az egy ez azt szerintem talan biztos biztosan na jo legyen valasz valaszom tipp tippem betu lesz lehet mondjuk robi mikrobi "
                     "mondom hogy es persze gondolom hiszem tuti tutira vagyok benne van volt biztosra en asszem akkor hoppa ja jaj o oh".split())
_LETTERS = {"a": 0, "b": 1, "be": 1, "c": 2, "ce": 2, "elso": 0, "elsot": 0, "masodik": 1, "masodikat": 1, "harmadik": 2, "harmadikat": 2}
_LETTER = re.compile(r"(?:(?:szerintem|a valasz|valaszom|legyen|hat|na|jo|az|a|tippem|talan) )*"
                     r"(b|be|c|ce|elsot?|masodik(?:at)?|harmadik(?:at)?|a(?= betus?\b))(?: (?:betu|betus|valasz|szerintem|lesz|az))*|(a)")  # "Szerintem a…" is unfinished.
# The recogniser writes "a második" as "A 2." The dot also ends "Kettő.", so with number options it can mean either.
_NTH = re.compile(r"((?:(?:szerintem|legyen|hát|na|jó|talán|tippem|válaszom)[ ,]+)*)(az? )?([123])(?:\.|-?(?:es|as)\b)?(?: (?:válasz|lesz|szerintem|az))*[.!]?", re.I)
_GIVE_UP = re.compile(r"(?:(?:(?:hat|ezt|sajnos|de|akkor|inkabb|na|jo|en|te|kerlek|legyszi|robi|mikrobi) )*(?:nem tudom|fogalmam sincs|passz|feladom"
                      r"|mi (?:volt )?a (?:helyes )?(?:valasz|megfejtes|megoldas)|(?:mondd meg|aruld el)(?: (?:nekem|te))?"
                      r"(?: (?:a |az )?(?:helyes )?(?:valaszt|megfejtest|megoldast)| mi az| mi a (?:helyes )?valasz)?)"
                      r"(?: (?:sajnos|kerlek|legyszi|robi|mikrobi|sem))*(?: |$))+")
_ENDINGS = frozenset("t at et ot ra re rol tol ba be ban ben bol nak nek on en an nal nel val vel e".split())
_NUMBERS = ("nulla", "egy", "két", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc", "tíz")
MODE = "quiz"


@dataclass(frozen=True)
class Quiz:
    """A live question, or a solved one waiting for "jöhet". Lives in conn.active_riddle like a riddle."""
    item: dict = field(repr=False)
    options: tuple
    started: float
    gone: int | None = None  # the option already tried
    solved: bool = False
    unclear: bool = False
    asked: int = 1
    right: int = 0
    streak: int = 0  # right answers in a row
    last_move: float | None = None
    hesitated: bool = False
    talked: bool = field(default=False, compare=False)
    lines: Lines = field(default_factory=Lines, compare=False, repr=False)

    @property
    def expired(self):
        return self.expired_at(time.monotonic())

    def expired_at(self, now):
        return now >= (self.started if self.last_move is None else self.last_move) + humor._RIDDLE_IDLE_SECONDS


def for_another(game):
    """The running question for somebody who takes over: the score starts again."""
    return replace(game, asked=int(not game.solved), right=0, streak=0)


def requested(text):
    """A plain request for a quiz. With a subject or topic ("kvízezzünk matekból") it is a lesson."""
    return bool(_REQUEST.fullmatch(humor.request_words(humor._transcript(text))))


def pool(band):
    return [item for item in library.active("quiz") if item["band"] == band["id"]]


def _listed(options):
    if any("," in option for option in options):
        return " ".join(f"{n}: {option}." for n, option in zip(("Az első", "A második", "A harmadik"), options))
    said = ", ".join(options[:-1]) + f" vagy {options[-1]}?"
    return said[0].upper() + said[1:]


def _open(game):
    return _listed([o for i, o in enumerate(game.options) if i != game.gone])


def spoken(game):
    return f'{game.item["question"]} {_open(game)}'


def reminder(game):
    return None if game.solved else lambda: _open(game)


def count(n):
    return _NUMBERS[n] if n < len(_NUMBERS) else str(n)


def praise(game):
    return game.lines.say("quiz.right.streak" if game.streak > 1 else "quiz.right")


def start(conn, band, previous=None, *, rng=random):
    """(text, PickCommit) of a new question. The game starts when its first sound is played."""
    item, remember = played.draw(conn, MODE, pool(band or kids.band_for(None)), rng=rng)
    if not item:
        return "Most nincs hozzád való kvízkérdésem.", None
    if previous and previous.expired:
        previous = None
    options = [item["answer"], *item["wrong"]]
    rng.shuffle(options)
    game = Quiz(item, tuple(options), time.monotonic(), asked=previous.asked + 1 if previous else 1, right=previous.right if previous else 0,
                streak=previous.streak if previous else 0, lines=lines_of(conn))

    def activate():
        conn.last_humor, conn.story_active = MODE, False
        conn.active_riddle = replace(game, started=time.monotonic())
    return spoken(game), humor.PickCommit(activate, remember, dict(item, options=options))


def _same(said, word):
    from core.kids.listener import numeral

    if said == word or (numeral(said) is not None and numeral(said) == numeral(word)):
        return True
    if numeral(said) is not None or numeral(word) is not None:
        return False
    if said.startswith(word) and said[len(word):] in _ENDINGS or word.startswith(said) and word[len(said):] in _ENDINGS:
        return True
    short = min(len(said), len(word))
    return short >= 4 and said[:max(4, short - 2)] == word[:max(4, short - 2)] and abs(len(said) - len(word)) <= 5


def _names(phrase, common=frozenset()):
    return [w for w in fold(phrase).split() if w not in _FILLERS and w not in common]


def choice(game, text):
    """The index of the chosen option, None when it is not clear."""
    said = _choice(game, text)
    if nth := _NTH.fullmatch(text.strip()):
        place = _choice(game, f"a {('első', 'második', 'harmadik')[int(nth[3]) - 1]}")
        if said is None:
            return place
        if nth[2] and said != place:
            return None
    return said


def _choice(game, text):
    """The index of the chosen option, None when it is not clear. Only an answer counts, not a sentence that mentions an option."""
    words = fold(text)
    if re.search(r"\b(?:nem|se|sem)\b", words):
        return None
    fillers = _FILLERS | {"hat"} if "hát" in text.lower() else _FILLERS  # Folded, "hát" (well) and "hat" (six) are the same.
    said = [w for w in words.split() if w not in fillers]
    exact = [i for i, option in enumerate(game.options) if humor.sounds_like(option, text) or said and said == _names(option)]  # "piros, fehér, zöld": the order counts
    if exact:
        return exact[0]
    if letter := _LETTER.fullmatch(words):
        word = letter[1] or letter[2]
        if len(word) <= 2:
            return _LETTERS[word]
        spoken_order = [i for i in range(len(game.options)) if i != game.gone]  # Ordinals follow what was said last.
        return spoken_order[_LETTERS[word]] if _LETTERS[word] < len(spoken_order) else _LETTERS[word]
    common = set.intersection(*(set(fold(o).split()) for o in game.options))
    asked, found = fold(game.item["question"]).split(), set()
    for index, option in enumerate(game.options):
        forms = [option, *(game.item["accept"] if option == game.item["answer"] else ())]
        for form in forms:
            names, every = _names(form, common) or _names(form), fold(form).split()
            if names and all(any(_same(s, name) for s in said) for name in names):
                found.add((index, all(any(_same(s, known) for known in (*every, *asked)) for s in said)))
    if len({index for index, _ in found}) == 1 and any(whole for _, whole in found):
        return next(iter(found))[0]
    return None


def _solution(game, lead):
    return f'{lead} {game.item["explanation"]} {game.lines.say("quiz.next")}'


def _reveal(game, key):
    text = _solution(game, f'{game.lines.say(key)} A helyes válasz: {game.item["answer"]}.')
    return humor.RiddleMove("quiz_reveal", text, replace(game, solved=True, streak=0))


def _score(game):
    if game.asked <= 1:
        return game.lines.say("game.end")
    asked = count(game.asked)
    if not game.right:
        return f"Rendben! {asked.capitalize()} kérdést néztünk meg, és mindből tanultunk valamit."
    return f"Rendben! {asked.capitalize()} kérdésből {count(game.right) if game.right != 2 else 'kettő'} jó válaszod volt. Köszönöm a játékot!"


def route(game, transcript):
    """One move from a live quiz. "ordinary" ends it. No I/O or state changes."""
    move, text = humor.RiddleMove, humor._transcript(transcript)
    words = humor.request_words(text)
    plain = " ".join(re.sub(r"\b(?:koszonom|koszi)\b", "", words).split())
    said = set(plain.split())
    if requested(text):
        return move("quiz")
    if other := humor._requested_tool(words):
        return move(other)
    if game.solved:
        if said & _NO and said <= _NO | _TURN_FILLERS:
            return move("quiz_end", _score(game))
        if said & _YES and said <= _TURN_FILLERS or plain == "meg":
            return move("quiz")
        return move("ordinary")
    if humor._REPEAT.fullmatch(words):
        return move("quiz_repeat", spoken(game), game)
    if said & ENOUGH and said <= _NO | _TURN_FILLERS:
        return move("quiz_end", _score(replace(game, asked=max(1, game.asked - 1))))
    if humor._waits(words):
        return move("quiz_wait", game.lines.say("game.wait"), game)
    picked = choice(game, text)
    if picked is None and (not words or words in humor._COMMANDS or humor.ended(words)):
        return move("ordinary", talk=not humor.ended(words))
    if picked is None and not _GIVE_UP.fullmatch(plain) and humor._leaves_game(dict(game.item, hints=[]), text):
        return move("ordinary", talk=True)
    if picked is None and (unsure := re.match(r"(?:hat |ezt )*(?:nem tudom|fogalmam sincs)(?: de)? (.+)", plain)):
        picked = choice(game, unsure[1])  # "Nem tudom, talán a kacsa" is a guess.
    if picked is None and _GIVE_UP.fullmatch(plain):
        return _reveal(game, "quiz.giveup")
    if picked is None:
        if game.unclear:
            return move("ordinary", talk=True)
        return move("quiz_unclear", f'{game.lines.say("quiz.unclear")} {_open(game)}', replace(game, unclear=True), talk=True)
    if game.options[picked] == game.item["answer"]:
        game = replace(game, solved=True, right=game.right + 1, streak=game.streak + 1)
        return move("quiz_right", _solution(game, praise(game)), game)
    if game.gone is not None:
        if picked == game.gone:
            return move("quiz_unclear", f'{game.lines.say("quiz.tried")} {_open(game)}', game)
        return _reveal(game, "quiz.out")
    game = replace(game, gone=picked, unclear=False, streak=0)
    return move("quiz_wrong", f'{game.lines.say("quiz.wrong")} {_open(game)}', game)
