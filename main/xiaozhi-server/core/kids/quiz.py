"""The quiz: prepared questions with three choices, judged here. The model never sees a question or an answer."""
import random
import re
import time
from dataclasses import dataclass, field, replace

from core import kids
from core.kids import level, library, played, wish
from core.kids.lines import Lines, of as lines_of
from core.utils import humor
from core.utils.stop_phrases import fold

_ASK = r"(?:kerek|kerunk|szeretnek|szeretnenk|mondj|adj|tegyel fel|johet|legyen|csinalj(?:al|unk)?|jatsszunk|inditsd el)"
_QUIZ = r"kviz(?:t|est)?(?: ?(?:kerdes(?:t|eket)?|jatekot))?"  # The recogniser often writes "kvíz kérdést".
_REQUEST = re.compile(
    rf"(?:(?:na|jo|akkor|most|gyere) )*(?:(?:kvizezzunk|kvizezhetnenk|kvizezunk)(?: (?:egyet|egy kicsit|egy jot))?"
    rf"|(?:szeretnek|szeretnenk|akarok|akarunk) kvizezni|{_ASK} (?:(?:egy|a|uj|rovid|kis|valami|par|nehany|nekem|nekunk) )*{_QUIZ}"
    rf"|(?:(?:egy|uj) )?{_QUIZ}(?: (?:kerek|kerunk|johet|legyen|szeretnek|szeretnenk|akarok))?)")
_YES = frozenset("igen jo johet mehet mehetunk persze kerek kerunk kerem aha nana hogyne oke ok tovabb folytassuk egyet egy kovetkezo kovetkezot van nezzunk nezzuk "
                 "feltehetsz tegyel mondj mondjal".split())
_NO = frozenset("nem ne nincs eleg hagyjuk abba abbahagyjuk vege befejeztuk fejezzuk be".split())
ENOUGH = _NO - {"nem", "ne", "nincs", "be"}  # These also end an open question.
_TURN_FILLERS = _YES | frozenset("a az meg most akkor na hat hogy egy kerdes kerdest volt lesz ennyi mara mar inkabb tobbet tobb akarok ezt mondj adj fel egyhez "
                                 "kedvem ujabb ujabbat uj szepen szeretnek szeretnenk kor kort".split())
_FILLERS = frozenset("a az egy ez azt ugye szerintem talan biztos biztosan na jo legyen valasz valaszom tipp tippem betu lesz lehet mondjuk robi mikrobi "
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
_ASIDES = frozenset("konnyu egyszeru nehez megvan tudom ezt igen hu hihi jee hmm hm".split())  # Beside an answer these change nothing.
# "A tüdőd? Nem, várj, a szíved!": what comes after one of these replaces what was said before.
_CORRECTS = re.compile(r"\b(varj|varjal|inkabb|megis|hanem|jaj|vagy nem)\b")
_UNFINISHED = re.compile(r" (?:varj|varjal|inkabb|megis|hanem|jaj|vagy nem)$")  # "A Gellért-hegy? Jaj," was cut off before the correction.
_IMPATIENT = re.compile(r"\bnem (?:érted|hallod|látod|tudtad)\b")
_BARE_NO = re.compile(r"(?:(?:de|ja|vagy|o|nem) )*nem(?: (?:jo|az|is))?")
_SMALL = frozenset("csak is mert hogy nem ne se sem".split())  # In an option these do not name it.
_NOT = frozenset("nem ne se sem".split())
# Going on, with a remark: "Jee, eltaláltam! Igen, mehet!"
_GO = _YES - {"jo", "van", "egy", "oke", "ok"}
_DONE = frozenset(("ennyi", "mara"))
_KEEP_ASKING = frozenset("kerdezz kerdezzel".split())
_OTHER_WISH = re.compile(
    r"\b(?:nem|ne|nincs|se|sem|eleg|vege|hagyjuk|inkabb|elobb|elotte|varj\w*|kepzeld\w*|tud(?:od|tad|sz|nal)|hallod|legyen|szeretne\w*|akar(?:ok|om|unk)|kerek|kell"
    r"|kviz\w*|amoba\w*|memoria\w*|memory\w*|parkereso\w*|szokitalal\w*|akasztofa\w*|mese\w*|talalos|rajzol\w*|jatsz\w*|jatek\w*|tanul\w*|idozito\w*|enekel\w*"
    r"|de (?!jo\b|gyors|szep|ugyes|klassz|szuper))\b")
# "Csak ne legyen nagyon nehéz!": the age decides that, so the next one can come at once.
_HARD = frozenset("nehez nehezet nehezebb nehezebbet konnyu konnyut konnyebb konnyebbet".split())
_HOW_HARD = _HARD | frozenset("csak ne legyen de ez tul nagyon kicsit ugye remelem valami is".split())
# What may stand beside a yes: joy, "let us begin", praise. Anything else may be another wish ("Igen, majd később!"), and the model decides.
_JOY = frozenset("jaj jee je juhu hurra hihi haha hehe hu huha wow yes ez az annyira nagyon olyan tok de szuper klassz meno kiraly izgi izgalmas vicces imadom szeretem gyerunk rajta "
                 "hajra kezdjuk kezdodjon gyere gyorsan siess eltalaltam kitalaltam tudtam nyertem gyoztem sikerult okos ugyes en te is vagyok vagy robi mikrobi jott ugye "
                 "tetszik tetszett joo juj".split())
_PRAISED = frozenset("okos ugyes szuper klassz kiraly meno vicces jo".split())
# "B2! Mégse!", "Bocsi, tévedtem": what was said before it no longer counts. "Mégse B2" denies what comes after.
TAKES_BACK = re.compile(r"(?:\b(?:bocs\w*|jaj|ja|hoppá)[\s,.!]+)*\b(?:mégsem?(?=\s*(?:[.,!?;:…]|$))|vissza(?:vonom)?(?=\s*(?:[.,!?;:…]|$))|(?:el)?tévedtem|elrontottam|elszóltam magam|meggondoltam magam|rosszul mondtam)")
_NUMBERS = ("nulla", "egy", "két", "három", "négy", "öt", "hat", "hét", "nyolc", "kilenc", "tíz")
_I_KNOW = re.compile(r"(?<!nem )(?<!sem )\btudom\b", re.I)  # Folded it is "a tüdőm", too.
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
    talked_at: float | None = field(default=None, compare=False)
    lines: Lines = field(default_factory=Lines, compare=False, repr=False)

    @property
    def expired(self):
        return self.expired_at(time.monotonic())

    def expired_at(self, now):
        return humor.idle(self, now) >= humor._RIDDLE_IDLE_SECONDS


def for_another(game):
    """The running question for somebody who takes over: the score starts again."""
    return replace(game, asked=int(not game.solved), right=0, streak=0)


def requested(text):
    """A plain request for a quiz. With a subject or topic ("kvízezzünk matekból") it is a lesson."""
    words = level.without_small(re.sub(r"^(?:(?:na|jo|szia|hello|hali) )*robot ", "", humor.request_words(humor._transcript(text))))
    return bool(_REQUEST.fullmatch(words)) or wish.asks(words, wish.NAMES[wish.QUIZ])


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


def start(conn, band, previous=None, *, hard=None, rng=random):
    """(text, PickCommit) of a new question. The game starts when its first sound is played. hard: only the hard ones, or none of them; None: any."""
    items = pool(band or kids.band_for(None))
    if hard is not None:
        items = [item for item in items if bool(item.get("hard")) == hard] or items
    item, remember = played.draw(conn, MODE, items, rng=rng)
    if not item:
        return "Most nincs hozzád való kvízkérdésem.", None
    if previous and previous.expired:
        previous = None
    options = [item["answer"], *item["wrong"]]
    rng.shuffle(options)
    game = Quiz(item, tuple(options), time.monotonic(), asked=previous.asked + previous.solved if previous else 1, right=previous.right if previous else 0,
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


def left_of(text):
    """What still counts after "Mégse!" and the like."""
    return TAKES_BACK.split(text.lower())[-1] if TAKES_BACK.search(text.lower()) else text


def together(game, text):
    """Without the commas inside an option: "Nem fényre, vízre és levegőre!" denies all of it."""
    listed = [set(fold(option).split()) for option in game.options if "," in option]

    def one(comma):
        before, after = fold(text[:comma.start()]).split()[-1:], fold(text[comma.end():]).split()[:1]
        return " " if any({*before, *after} <= words for words in listed) else comma[0]
    return re.sub(r",", one, text) if listed else text


def choice(game, text):
    """The index of the chosen option, None when it is not clear."""
    text = re.sub(r",\s*nem\s*\?\s*$", "?", left_of(_I_KNOW.sub(" ", text)))  # "A gepárd, nem?"
    if (last := decided(game, text)) is not None:
        return last
    if _UNFINISHED.search(fold(text)):
        return None
    said = _choice(game, text)
    if said is None:
        said = _choice_beside(game, text)
    if nth := _NTH.fullmatch(text.strip()):
        place = _choice(game, f"a {('első', 'második', 'harmadik')[int(nth[3]) - 1]}")
        if said is None:
            return place
        if nth[2] and said != place:
            return None
    return said


def _choice_beside(game, text):
    """The option that is a sentence of its own, or stands between commas, when nothing else denies it, corrects it or names another one."""
    own = telling(game)
    for said in (re.split(r"[.!?;:…]+", text), re.split(r"[.,!?;:…]+", together(game, text))):
        if any(_choice(game, part) is not None for part in said if fold(part)):
            return _only_choice(game, own, said, text)
    return None


def _only_choice(game, own, said, text):
    found = set()
    for part in said:
        words = fold(re.sub(r"\bmint (?:az? )?\w+", " ", _IMPATIENT.sub(" ", part.lower())))
        if not words:
            continue
        if (picked := _choice(game, part)) is not None:
            found.add(picked)
            continue
        if _NOT.intersection(words.split()) or _CORRECTS.search(words) and "?" not in text or "vagy" in words.split()[:1] and len(words.split()) < 3:
            return None
        found |= {i for i, names in enumerate(own) if any(_same(word, name) for word in words.split() for name in names)}
    return found.pop() if len(found) == 1 else None


def telling(game):
    """Per option the words that name it alone: not "király", when it is also in the question or in another option."""
    options, asked = [set(fold(option).split()) for option in game.options], set(fold(game.item["question"]).split())
    return [{word for word in option - _FILLERS - _SMALL - asked if sum(word in other for other in options) == 1} for option in options]


def decided(game, text, *, loose=False):
    """The option that is left after "nem", "várj", "inkább" and the like, None without such a word or when it stays open. Only plain words may stand
    beside it; loose: any words may, but another option was named, too."""
    if len({frozenset(fold(option).split()) for option in game.options}) < len(game.options):
        return None  # The colours of the flag: only their order differs, and here words are compared without it.
    text = _I_KNOW.sub(" ", text)
    words_of, asked = telling(game), fold(game.item["question"]).split()
    order = [i for i in range(len(game.options)) if i != game.gone]
    places = {word: order[n] if n < len(order) else n for word, n in _LETTERS.items() if len(word) > 2 and word not in asked}
    known = [{*fold(option).split(), *asked} for option in game.options]
    for i, option in enumerate(game.options):
        if option == game.item["answer"]:
            known[i] |= {word for form in game.item["accept"] for word in fold(form).split()}
    last, plain, open_, marked, seen = None, False, False, False, set()
    for part in re.split(r"[.,!?;:…]+", together(game, re.sub(r"\bhát\b", " ", left_of(text).lower()))):
        for n, piece in enumerate(_CORRECTS.split(fold(part))):
            words = piece.split()
            if n % 2 or _BARE_NO.fullmatch(piece.strip()):
                marked = open_ = True
                continue
            named = {i for i, own in enumerate(words_of) if any(_same(word, name) for word in words for name in own)} | {places[w] for w in words if w in places}
            named |= {i for i, option in enumerate(game.options) if option == game.item["answer"] and any(
                (form := _names(accepted)) and all(any(_same(word, name) for word in words) for name in form) for accepted in game.item["accept"])}
            seen |= named
            if _NOT.intersection(words):  # "Nem a ló, a gepárd"
                if named:
                    marked = True
                if not named or last in named:
                    last = None
            elif len(named) > 1 or named and last not in (None, *named) and not open_:
                last, open_ = -1, False  # Two of them: only a correction can decide.
            elif named:
                last, open_ = next(iter(named)), False
                plain = all(w in _FILLERS | _ASIDES or w in places or any(_same(w, k) for k in known[last]) for w in words)
            elif "vagy" in words:
                open_ = True
    if last in (None, -1) or not marked or open_ or not (len(seen) > 1 if loose else plain and not humor._QUESTION.intersection(fold(text).split())):
        return None
    return last


def agrees(said, more=frozenset()):
    """Whether the words are only a yes, not "igen, ennyi mára"."""
    return bool(said & (_YES | more)) and said <= (_TURN_FILLERS | more) - _DONE


def goes_on(text, more=frozenset()):
    """Whether "Kérsz még egyet?" got a yes, perhaps beside a few words of joy: "Jee, eltaláltam! Igen, mehet!" Anything else is for the model."""
    agreed, allowed = False, _TURN_FILLERS | _JOY | more
    for said in re.split(r"[.,!?;:…]+", text):
        words = set(humor.request_words(said).split())
        if not words <= (allowed | _HOW_HARD if _HARD & words else allowed | {"valamit"} if _KEEP_ASKING & words & more else allowed):
            return False
        if _DONE & words or "vagy" in words and not _PRAISED & words:  # "Igen, ennyi mára!", "Igen... vagy"
            return False
        agreed = agreed or bool(words & (_GO | more) or level.wanted(said))
    return agreed


def asks_else(words):
    """Whether folded words beside a move or a yes hold a wish of their own."""
    return any(pattern.search(words) for pattern in (_OTHER_WISH, humor._CONTROL, humor._TOPIC, humor._FEELING, humor._DECLINES))


def _choice(game, text):
    """The index of the chosen option, None when it is not clear. Only an answer counts, not a sentence that mentions an option."""
    text = _I_KNOW.sub(" ", text)
    words = fold(text)
    if re.search(r"\b(?:nem|se|sem)\b", words):
        return None
    fillers = _FILLERS | {"hat"} if "hát" in text.lower() else _FILLERS  # Folded, "hát" (well) and "hat" (six) are the same.
    said = [w for w in words.split() if w not in fillers]
    exact = [i for i, option in enumerate(game.options) if humor.sounds_like(option, text) or said and said == _names(option)]  # "piros, fehér, zöld": the order counts
    if exact:
        return exact[0]
    if humor.may_wait(text):
        return None  # "Pillanat!" is no "pillangó".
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
                found.add((index, all(any(_same(s, known) for known in (*every, *asked)) or s in _ASIDES for s in said)))
    if len({index for index, _ in found}) == 1 and any(whole for _, whole in found):
        return next(iter(found))[0]
    return None


def _solution(game, lead):
    return f'{lead} {game.item["explanation"]} {game.lines.say("quiz.next")}'


def _reveal(game, key):
    text = _solution(game, f'{game.lines.say(key)} A helyes válasz: {game.item["answer"]}.')
    return humor.RiddleMove("quiz_reveal", text, replace(game, solved=True, streak=0))


def told(game):
    """The solution after a wrong answer when the child wants the next question, without the offer of one."""
    step = _reveal(game, "quiz.out")
    return replace(step, text=step.text.removesuffix(game.lines.last("quiz.next")).strip())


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
        if agrees(said) or plain in ("meg", "jatsszunk meg egyet") or goes_on(text, _KEEP_ASKING):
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
