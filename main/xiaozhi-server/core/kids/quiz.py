"""The quiz: prepared questions with three choices, judged here. The model never sees a question or an answer."""
import random
import re
import time
from dataclasses import dataclass, field, replace

from core import kids
from core.kids import library, played
from core.utils import humor
from core.utils.exit_phrases import is_exit_phrase
from core.utils.stop_phrases import fold

_ASK = r"(?:kerek|kerunk|szeretnek|szeretnenk|mondj|adj|tegyel fel|johet|legyen|csinaljunk|jatsszunk|inditsd el)"
_REQUEST = re.compile(
    rf"(?:(?:na|jo|akkor|most|gyere) )*(?:(?:kvizezzunk|kvizezhetnenk|kvizezunk)(?: (?:egyet|egy kicsit|egy jot))?"
    rf"|(?:szeretnek|szeretnenk|akarok|akarunk) kvizezni|{_ASK} (?:(?:egy|a|uj|rovid|kis|valami) )*kviz(?:t|jatekot|kerdest|est)?"
    rf"|(?:egy )?kviz(?:t|kerdest|jatekot)?(?: (?:kerek|kerunk|johet|legyen))?)")
_YES = humor.OFFER_YES | {"johet", "mehet", "igen johet", "igen kerek", "a kovetkezo", "kovetkezo", "johet a kovetkezo", "kerem a kovetkezot",
                          "meg egyet", "kerek meg egyet", "kerek meg", "meg", "tovabb", "aha", "naná", "nana", "igen igen", "hogyne"}
_NO = {"nem", "nem kerek", "nem kerek tobbet", "ne", "eleg", "eleg volt", "eleg lesz", "eleg ennyi", "ennyi eleg", "hagyjuk", "hagyjuk abba", "mara eleg",
       "befejeztuk", "fejezzuk be", "nem akarok tobbet", "nem most", "vege"}
_FILLERS = frozenset("a az egy ez szerintem talan biztos biztosan na jo legyen valasz valaszom tipp tippem betu lesz lehet mondjuk robi mikrobi "
                     "azt mondom hogy es".split())
_LETTERS = {"a": 0, "b": 1, "be": 1, "c": 2, "ce": 2, "elso": 0, "elsot": 0, "masodik": 1, "masodikat": 1, "harmadik": 2, "harmadikat": 2}
_LETTER = re.compile(r"(?:(?:szerintem|a valasz|valaszom|legyen|hat|na|jo|az|a|tippem|talan) )*"
                     r"(a|b|be|c|ce|elsot?|masodik(?:at)?|harmadik(?:at)?)(?: (?:betu|betus|valasz|szerintem|lesz|az))*")
_GIVE_UP = re.compile(r"(?:(?:hat|ezt|sajnos) )*(?:nem tudom|fogalmam sincs|passz|feladom|mi a (?:helyes )?valasz|mondd meg|aruld el)(?: .*)?")
_ENDINGS = frozenset("t at et ot ra re rol tol ba be ban ben bol nak nek on en an nal nel val vel e".split())
_NEXT = "Jöhet a következő?"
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
    last_move: float | None = None

    @property
    def expired(self):
        return self.expired_at(time.monotonic())

    def expired_at(self, now):
        return now >= (self.started if self.last_move is None else self.last_move) + humor._RIDDLE_IDLE_SECONDS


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


def spoken(game):
    options = [o for i, o in enumerate(game.options) if i != game.gone]
    return f'{game.item["question"]} {_listed(options)}'


def start(conn, band, previous=None, *, rng=random):
    """(text, PickCommit) of a new question. The game starts when its first sound is played."""
    item, remember = played.draw(conn, MODE, pool(band or kids.band_for(None)), rng=rng)
    if not item:
        return "Most nincs hozzád való kvízkérdésem.", None
    options = [item["answer"], *item["wrong"]]
    rng.shuffle(options)
    game = Quiz(item, tuple(options), time.monotonic(), asked=previous.asked + 1 if previous else 1, right=previous.right if previous else 0)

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
    words = fold(text)
    if re.search(r"\b(?:nem|se|sem)\b", words):
        return None
    fillers = _FILLERS | {"hat"} if "hát" in text.lower() else _FILLERS  # Folded, "hát" (well) and "hat" (six) are the same.
    said = [w for w in words.split() if w not in fillers]
    exact = [i for i, option in enumerate(game.options) if said and said == _names(option)]  # "piros, fehér, zöld": the order counts
    if exact:
        return exact[0]
    common = set.intersection(*(set(fold(o).split()) for o in game.options))
    found = set()
    for index, option in enumerate(game.options):
        forms = [option, *(game.item["accept"] if option == game.item["answer"] else ())]
        for form in forms:
            names = _names(form, common) or _names(form)
            if names and all(any(_same(s, name) for s in said) for name in names):
                found.add(index)
    if len(found) == 1:
        return found.pop()
    letter = _LETTER.fullmatch(words)
    return _LETTERS[letter[1]] if letter and not found else None


def _solution(game, lead):
    answer = game.item["answer"]
    return f'{lead} {game.item["explanation"]} {_NEXT}' if lead.endswith("!") else f'{lead} {answer}. {game.item["explanation"]} {_NEXT}'


def _score(game):
    if game.asked == 1:
        return "Rendben, köszönöm a játékot!"
    count = lambda n: _NUMBERS[n] if n < len(_NUMBERS) else str(n)  # noqa: E731
    asked = count(game.asked)
    if not game.right:
        return f"Rendben! {asked.capitalize()} kérdést néztünk meg, és mindből tanultunk valamit."
    return f"Rendben! {asked.capitalize()} kérdésből {count(game.right) if game.right != 2 else 'kettő'} jó válaszod volt. Köszönöm a játékot!"


def route(game, transcript):
    """One move from a live quiz. "ordinary" ends it. No I/O or state changes."""
    move, text = humor.RiddleMove, humor._transcript(transcript)
    words = humor.request_words(text)
    plain = " ".join(re.sub(r"\b(?:koszonom|koszi)\b", "", words).split())
    if game.solved:
        if plain in _YES or requested(text):
            return move("quiz")
        if plain in _NO:
            return move("quiz_end", _score(game))
        return move("ordinary")
    if requested(text):
        return move("quiz")
    if humor._REPEAT.fullmatch(words):
        return move("quiz_repeat", spoken(game), game)
    if plain in _NO - {"nem", "ne"}:
        return move("quiz_end", _score(replace(game, asked=game.asked - 1)) if game.asked > 1 else "Rendben, abbahagyjuk.")
    if humor._waits(words):
        return move("quiz_wait", "Rendben, gondolkodj csak!", game)
    picked = choice(game, text)
    if picked is None and (not words or words in humor._COMMANDS or is_exit_phrase(words)):
        return move("ordinary")
    if _GIVE_UP.fullmatch(plain):
        return move("quiz_reveal", _solution(game, "Semmi baj! A helyes válasz:"), replace(game, solved=True))
    if picked is None:
        if game.unclear or humor._requested_tool(words) or humor._leaves_game(dict(game.item, hints=[]), text):
            return move("ordinary")
        return move("quiz_unclear", f"Ezt nem értettem. {_listed([o for i, o in enumerate(game.options) if i != game.gone])}",
                    replace(game, unclear=True))
    if game.options[picked] == game.item["answer"]:
        lead = ("Eltaláltad!", "Úgy van!", "Ügyes vagy!")[game.asked % 3]
        return move("quiz_right", _solution(game, lead), replace(game, solved=True, right=game.right + 1))
    if game.gone is not None:
        if picked == game.gone:
            return move("quiz_unclear", f"Azt már próbáltad. {_listed([o for i, o in enumerate(game.options) if i != picked])}", game)
        return move("quiz_reveal", _solution(game, "Most nem sikerült. A helyes válasz:"), replace(game, solved=True))
    game = replace(game, gone=picked, unclear=False)
    return move("quiz_wrong", f"Nem ez az, de kapsz még egy esélyt. {_listed([o for i, o in enumerate(game.options) if i != picked])}", game)
