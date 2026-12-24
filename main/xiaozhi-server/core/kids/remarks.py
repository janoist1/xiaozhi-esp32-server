"""What a child says beside a move: "A kék bálna! Az nagyobb, mint a dinoszauruszok?", "C1! Unom már.", "Az elefánt! Fáj a hasam!"

The server judges a move alone only when it understands everything beside it: the move's own words, fillers and joy. With a real question or a plain
complaint of boredom beside it the move counts, too, and the model speaks the result with an answer (state.py). Anything else (taking it back, a stop,
a wish, pain, another answer) is for the model, and the game stays as it was."""
import re

from core.kids import quiz
from core.utils import humor
from core.utils.stop_phrases import fold

JUDGED = frozenset(("correct", "wrong", "hint", "no_hints", "quiz_right", "quiz_wrong", "quiz_reveal", "game_move", "game_won", "game_lost", "game_draw",
                    "game_hint", "game_letter", "game_right", "game_wrong", "game_missed"))
ALONE, ASKS, OTHER = "alone", "asks", "other"
_BORED = re.compile(r"(?:unom|unalmas\w*|uncsi\w*|unatkoz\w*)")
_ASKS = humor._QUESTION - {"hogy", "ugye"} | frozenset("miert tudsz tudod tudtad szereted szoktal".split())
_SMALL = quiz._FILLERS | quiz._ASIDES | quiz._TURN_FILLERS | humor._GUESS_FILLERS | frozenset("is de mint te en mi vagy varj robot nem hogy ugye".split())
_TURNS = frozenset("nem ne se sem vagy inkabb megis hanem varj varjal".split())  # They may take the move back.
_PLAIN = (quiz._FILLERS | quiz._ASIDES | quiz._JOY | humor._GUESS_FILLERS | frozenset(
    "is de mert na legjobb ugye koszonom koszonjuk koszi kerlek legyszi legyszives remelem szerencset kesz mondtam valasztom valasztok "  # manners
    "jossz jovok kovetkezel most nyerek nyersz nyerj legyozlek figyelek".split())) - _TURNS  # talk about the game
_ABOUT_SPEECH = re.compile(r"\b(?:mond\w*|jelent\w*|ert(?:em|ed)|hall\w*|kerdes\w*|ismet\w*)\b")  # "Mit mondtál?" asks for the words again.
_TROUBLE = re.compile(r"\b(?:elest\w*|leest\w*|verz\w*|tuz|beszorult\w*|megutott\w*|megvag(?!y)\w*|meg(?:eget|harap|csip)\w*|be(?:ut|ver)(?:ott|t)\w*|fullad\w*|hany(?:ok|tam)|eg a \w+|rosszul vagyok|baj(?:ban|om)?|felek)\b")

_BODY = frozenset(  # What may hurt. A list, as "a kedvencem" and "a tippem" have the same ending. Without "szám", which is a number, too.
    "labam labaim labujjam kisujjam kezem kezeim ujjam ujjaim karom konyokom csuklom vallam terdem terdeim bokam talpam sarkam fejem homlokom arcom szemem szemeim fulem fuleim "
    "orrom fogam fogaim nyelvem torkom nyakam hajam hatam derekam mellkasom szivem hasam pocakom gyomrom popsim fenekem".split())
_OUCH = "jaj jajj jajaj aj ajaj au auu juj".split()
_BESIDE_BODY = frozenset("a az en is most bal jobb".split()).union(_OUCH)
_OUCH_BODY = re.compile(rf"\b(?:{'|'.join(_OUCH)}) (?:(?:az?|bal|jobb) )*({'|'.join(_BODY)})\b")


_WINNING = re.compile(r"\b(?:mindj[áa]rt|nehogy)\b(?= (?:\w+ ){0,3}nyer)", re.I)  # "Nehogy nyerj!", but "Nehogy!" takes the move back.
_LOST = re.compile(rf"(?:{humor._UNSURE.pattern}|\bnem jut (?:az )?eszembe(?: semmi)?)")


_REASON = re.compile(r",?\s+mert\b([^.!?…]*)(?=[.!…]|$)", re.I)
_HARMLESS = frozenset(  # All that such a reason may consist of. Any other word may be trouble, another answer or a wish.
    "a az azt ezt ez mi en is mar jol nagyon biztosan tanultuk tanultam lattuk lattam olvastuk olvastam hallottam tudom ismerem emlekszem suliban iskolaban "
    "oviban ovodaban teveben konyvben filmben legnagyobb legkisebb legjobb leggyorsabb legszebb legokosabb legerosebb kozepe".split())


def without_reason(game, text):
    """"A japán, mert azt tanultuk a suliban!" without its reason, which changes nothing. Kept, for the model, when the reason has any word that is not
    known to be harmless."""
    if isinstance(getattr(game, "riddle", game), humor.Riddle) or not (found := _REASON.search(text)) or not fold(text[:found.start()]):
        return text
    why, choices = set(fold(found[1]).split()), getattr(game, "asked", game)
    named = set().union(*quiz.telling(choices)) if isinstance(choices, quiz.Quiz) else set()
    if not why or not why <= _HARMLESS or any(quiz._same(word, name) for word in why for name in named) \
            or _move(game, found[1]) not in (None, _move(game, text[:found.start()])):
        return text
    return text[:found.start()] + text[found.end():]


def parts(text, ends=".!?…"):
    """(words as said, the sign behind them)"""
    return [(said.strip(), mark) for said, mark in re.findall(rf"([^{ends}]+)([{ends}]*)", text) if fold(said)]


def _known(game):
    """Words of the game itself, so that "Az a legnagyobb állat, ugye?" is no question of its own."""
    from core.kids import games

    if asked := game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None):
        texts = (asked.item["question"], *asked.options)
    elif isinstance(riddle := getattr(game, "riddle", game), humor.Riddle):
        size = ("betű betűs szótag szótagú", *quiz._NUMBERS) if riddle is not game else ()
        texts = (riddle.item["question"], *riddle.item["hints"][:riddle.hints_given], *size)
    else:
        return games._PLACE_FILLERS if isinstance(game, games.TicTacToe) else games._CARD_FILLERS
    return {word for said in texts for word in fold(said).split()}


def _move(game, said):
    """The move in these words when they are nothing but a move, else None."""
    from core.kids import games

    if isinstance(game, games.TicTacToe):
        return games.place_in(game, said)
    if isinstance(game, games.Memory):
        return tuple(games.cards_said(said, len(game.cards)) or games._card_or_picture(game, said) or ()) or None
    if asked := game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None):
        own = {word for option in (*asked.options, *asked.item["accept"]) for word in fold(option).split()}  # "A szívem!" may be the answer.
        if any(_about_me(word, _known(game) | _PLAIN) and not any(quiz._same(word, name) for name in own) for word in fold(said).split()):
            return None
        return quiz._choice(asked, said)
    if isinstance(game, games.WordGame) and (letter := games.letter_asked(said)):
        return "letter", letter
    item = getattr(game, "riddle", game).item
    if humor._answers(item, said) or any(humor.sounds_like(form, said) for form in (item["answer"], *item["accept"])):
        return item["answer"]
    core = [word for word in humor._spoken(said) if fold(word) not in _PLAIN]
    if core and (humor._number_guess(item, fold(said)) is not None or humor._short_guess(said)):
        return humor._guess_words(said)
    return fold(core[0]) if len(core) == 1 and humor._short_guess(core[0]) else None  # "Azt mondtam, hogy kacsa"


_ABOUT_ME = re.compile(r"\w+(?:[oe][km]|am|unk)")


def _about_me(word, known):
    """ "Hányok!" and "A lábam!" are no words of the question "Hány lába van a póknak?"."""
    from core.kids import listener

    return word not in known and bool(_ABOUT_ME.fullmatch(word)) and listener.numeral(word) is None


def _is_known(word, known):
    if _about_me(word, known):
        return False
    return word in known or not humor.ended(word) and any(quiz._same(word, own) for own in known if len(own) > 3)  # "Abbahagyom" is no "abban".


def _rest(said, mark, known, plain=_PLAIN):
    """What a part without a move is: ALONE when it says nothing more, ASKS for a real question or boredom, else OTHER."""
    words = fold(quiz._IMPATIENT.sub(" ", said.lower())).split()
    folded = " ".join(words)
    if humor._FEELING.search(folded) or _TROUBLE.search(folded):
        return OTHER
    asks = "?" in mark and bool((humor._QUESTION - {"hogy", "ugye"}).intersection(words))
    if "?" in mark and folded in ("nem", "vagy nem", "ugye nem"):  # "A gepárd! Nem?"
        return ALONE
    new = [word for word in words if word not in plain and (word in _TURNS or not _is_known(word, known))]
    content = [word for word in words if word not in _SMALL | _ASKS]
    if not new or asks and content and not [word for word in content if not _is_known(word, known)]:
        return ALONE if not asks or content else OTHER
    if all(_BORED.fullmatch(word) for word in new):
        return ASKS
    content = " ".join(word for word in content if not _is_known(word, known))
    if "?" not in mark or not content or humor.ended(folded) or _ABOUT_SPEECH.search(folded) or quiz.TAKES_BACK.search(said.lower()) or quiz.asks_else(content):
        return OTHER
    if _ASKS.intersection(words) or words[0] == "hogy":  # "Hogy hívják?"
        return ASKS
    # "Az nagyobb, mint egy busz?" is a question, "Felhívod anyát?" a wish.
    return OTHER if len(content.split()) < 2 or any(word.endswith(("d", "sz", "tok", "tek")) for word in content.split()) else ASKS


def _parts(game, text):
    """Per part of the sentence (what it is, its move or None, the sign behind it)."""
    from core.kids import games

    text, known, corrected = _WINNING.sub(" ", text), _known(game), False
    if asked := game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None):
        corrected = quiz.decided(asked, text) is not None  # "A tüdőd? Nem, várj, a szíved!"
    plain = _PLAIN | _TURNS if corrected else _PLAIN
    found = []
    for said, mark in parts(text):
        whole = _move(game, said)
        # "Csiga! Te szereted a csigát?" asks although it names the answer.
        if whole is not None and not ("?" in mark and _ASKS.intersection(fold(said).split())):
            found.append((ALONE, whole, mark))
            continue
        kind = _rest(said, mark, known, plain)
        pieces = [(piece, _move(game, piece)) for piece in re.split(r"[,;:]+", said) if fold(piece)]
        if len(pieces) < 2 or kind != OTHER and all(step is None for _, step in pieces):
            if kind == ALONE and "?" in mark and isinstance(game, (games.TicTacToe, games.Memory)) and "ugye" not in fold(said).split():
                kind = OTHER  # "C1! Az jó lesz?" is not decided yet.
            found.append((kind, None, mark))
            continue
        for i, (piece, step) in enumerate(pieces):
            unsure = _LOST.fullmatch(fold(piece)) and any(later is not None for _, later in pieces[i + 1:])  # "Nem tudom, talán az elefánt."
            found.append((ALONE if step is not None or unsure else _rest(piece, mark, known, plain), step, mark))
    return found, corrected


def verdict(game, text):
    """ALONE, ASKS or OTHER for a sentence in which the game has found a move."""
    whole, text = text, quiz.left_of(text)
    said = parts(text)
    if not said:  # "Csiga! Mégse!"
        return OTHER
    pieces = parts(text, ".,;:!?…")
    if any(humor._HINT.fullmatch(humor.request_words(one)) for one, _ in pieces):
        return _help(game, pieces)
    if len(said) > 1 and not isinstance(getattr(game, "riddle", game), humor.Riddle) and _move(game, text) is not None:
        return ALONE  # "Talán a hármas? Meg a négyes?", "Bé... kettő!"
    found, corrected = _parts(game, text)
    steps = {step for _, step, _ in found if step is not None}
    kinds = {kind for kind, _, _ in found}
    if text != whole and not steps:  # "Csiga! Jaj, tévedtem, valami más állat lesz!"
        return OTHER
    if len(steps) > 1 and not corrected or OTHER in kinds:
        # One sentence that the game itself understood as a whole: "Szerintem a gepárd lesz az, mert az a legjobb!"
        return ALONE if len(found) == 1 else OTHER
    if ASKS not in kinds:
        return ALONE
    # "A második? Hol lakik?" may still be thinking.
    return OTHER if any(step is not None and "?" in mark for _, step, mark in found) else ASKS


_DENIES = re.compile(r"\b(?:nem|ne|se|sem|vagy|dehogy(?:is)?|megsem?|soha|kizart|lehetetlen|teved\w*|viccel\w*)\b")
_HARD = re.compile(r"\b(?:nehez|konnyu|kunszt|rossz)\w*")  # "Ez se volt nehéz."


def doubts(said):
    """Whether these words deny something or do not know it."""
    words = fold(said)
    return bool(humor._UNSURE.search(words) or _DENIES.search(words) and not _HARD.search(words))


def replaces(said):
    """Whether these words take back or change what was said before: "Nem alulra! Jobbra!", "Inkább jobbra!"."""
    return doubts(said) or bool(quiz.TAKES_BACK.search(said.lower()) or {"inkabb", "hanem", "megis"}.intersection(fold(said).split()))


_NEXT = re.compile(r"\b(?:kovetkezot?|masik(?:at)?|ujabb(?:at)?|tovabb|meg (?:egyet|egy (?:\w+ )?kerdest))\b")
_NEXT_WORDS = quiz._TURN_FILLERS - {"hat", "hogy", "volt", "van", "ennyi", "mara", "aha"} | frozenset("masik masikat ujat ujabb valami kerdezz lehetne lecci".split())
_BEGINS_WISH = frozenset("kerek kerunk mondj mondjal adj adjal johet tegyel szeretnek szeretnenk akarok kerdezz".split())
_NEGATES = frozenset("nem ne se sem".split())


def _wish_in(game, said):
    """What these words plainly ask for and nothing else: "get_riddle", "quiz", or the action that brings the next one of this game. None: no such wish."""
    from core.kids import level

    words = set(humor.request_words(said).split())
    if not words or words & _NEGATES:
        return None
    if quiz.requested(said):
        return "quiz"
    if humor.requested_tool(said) == "get_riddle":
        return "get_riddle"
    nexts = words <= _NEXT_WORDS and _NEXT.search(fold(said)) or level.wanted(said) and humor._only_level(said)
    return own_action(game) if nexts else None


def own_action(game):
    return "quiz" if isinstance(game, quiz.Quiz) else "get_riddle"


def _right(game):
    return game.options.index(game.item["answer"]) if isinstance(game, quiz.Quiz) else game.item["answer"]


def _is_guess(game, said):
    """Whether these words are surely a guess, though a wrong one. An option of the quiz always is. In a riddle "Béka!" is one and "Uncsi!" is not: a bare
    word counts when it is the answer of some riddle, and nobody is called by it."""
    from core.kids import listener

    if isinstance(game, quiz.Quiz):
        return True
    words = [word for word in humor._spoken(said) if fold(word) not in _PLAIN]
    if game.talked or humor.may_wait(said) or listener._called(words, ()) or quiz.asks_else(fold(said)) or humor.route_riddle(game, said).action != "wrong":
        return False
    return bool(humor._ANSWER_TALK.search(fold(said))) or " ".join(map(fold, words)) in humor.riddle_answers()


_CRY = re.compile(r"\b(?:segitseg|segits\w*)\b")  # "Kérek egy segítséget!" is a calm wish for a hint.
_NO_ANSWER = re.compile(rf"\b(?:vicc\w*|segitseg\w*)\b|{_CRY.pattern}")


def _hurt(game, said):
    """Whether these words are nothing but a part of the speaker's own body, "Jaj, a lábam!", or hold one right behind a cry: "nyolc jaj a lábam".
    "A szívem!" may be an answer, so what the game names is none."""
    words = [word for word in fold(said).split() if word not in _BESIDE_BODY]
    hurt = words if len(words) == 1 and words[0] in _BODY else _OUCH_BODY.findall(fold(said))
    asked = (game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None)) or getattr(game, "riddle", game)
    if not hurt:
        return False
    names = {name for form in (*getattr(asked, "options", ()), asked.item.get("answer", ""), *asked.item.get("accept", ()))  # Board games have none.
             for name in fold(form).split() if len(name) > 2}
    return any(not any(name.startswith(word[:-2]) or word[:-2].startswith(name) for name in names) for word in hurt)


def _not_judged(game, said):
    """Whether an answer among these parts must wait: "Nyolc vagyok, mesélj!" tells an age, and "Csiga! Elestem!" needs comfort before praise."""
    from core.kids import listener

    folded = [fold(one) for one in said]
    ages = any(re.search(r"\bvagy(?:ok|unk)\b", one) and re.search(rf"\b{listener._NUMBER}\b", one) for one in folded)
    return ages or any(_hurt(game, one) for one in said) or any(_NO_ANSWER.search(one) or humor._FEELING.search(one) or _TROUBLE.search(one) for one in folded)


def _without_marks(game, said):
    """(answer, wish) of "a csiga kérek még egyet", or None. The answer must be word for word that of the game. A number may belong to the wish
    ("nyolc másikat"), so after one the wish has to begin with its verb."""
    from core.kids import listener

    words = said.split()
    at = next((i for i in range(1, len(words)) if _wish_in(game, " ".join(words[i:]))), None)
    step = at and _move(game, " ".join(words[:at]))
    if step is None or not at:
        return None
    answer = game.options[step] if isinstance(game, quiz.Quiz) else game.item["answer"]
    forms = [answer, *(game.item["accept"] if step == _right(game) else ())]
    own = [word for word in map(fold, words[:at]) if word not in quiz._FILLERS]
    if not any(own == [word for word in fold(form).split() if word not in quiz._FILLERS] for form in forms):
        return None
    if any(listener.numeral(word) is not None for word in own) and fold(words[at]) not in _BEGINS_WISH:
        return None
    return " ".join(words[:at]), " ".join(words[at:])


def with_wish(game, text):
    """(the answer, whether it is right, the wish as an action) of a sentence that is nothing but an answer and a plain wish after it: "A csiga! Másikat!",
    "Panni vagyok, nyolc, nehezebbet!", "a csiga kérek még egyet". None for anything else or when it is not certain."""
    from core.kids import listener

    text = humor.without_hesitation(text) or text
    if "?" in text or humor._QUOTES.search(text) or quiz.TAKES_BACK.search(text.lower()):
        return None
    whole = [one for one, _ in parts(text, ".,;:!…")]
    text = listener.request_only(text, marks=True) or text
    said = [one for one, _ in parts(quiz.together(game, text) if isinstance(game, quiz.Quiz) else text, ".,;:!…")]
    if any(map(doubts, said)) or _not_judged(game, whole):
        return None
    if len(said) == 1:
        said = _without_marks(game, said[0]) or ()
    answer = step = wished = None
    for one in said:
        if wish := _wish_in(game, one):
            if answer is None or wished not in (None, wish):
                return None
            wished = wish
        elif (move := _move(game, one)) is not None:
            if wished or step not in (None, move):
                return None
            answer, step = answer or one, move
        elif _rest(one, "", _known(game)) != ALONE:
            return None
    if not wished:
        return None
    right = step == _right(game)
    return (answer, right, wished) if right or _is_guess(game, answer) else None


def right_beside(game, text):
    """The right answer that stands on its own before a wish: "Nyolc, ez alap. Adsz egy találós kérdést?", else "". A doubt, a second guess, a question
    or a mere mention ("egy másikat egy csigáról") is no answer."""
    if found := with_wish(game, text):
        return found[0] if found[1] else ""
    return _answer_before(game, text, _right(game))


def wrong_beside(game, text, answer=""):
    """The wrong answer that stands on its own before a wish, else "". answer: what the model takes for one, in a sentence that is not plain."""
    if found := with_wish(game, text):
        return "" if found[1] else found[0]
    step = _move(game, answer) if answer else None
    return _answer_before(game, text, step) if step not in (None, _right(game)) and _is_guess(game, answer) else ""


def _answer_before(game, text, answer):
    text = humor.without_hesitation(text) or text
    said = parts(quiz.together(game, text) if isinstance(game, quiz.Quiz) else text, ".,;:!?…")
    if quiz.TAKES_BACK.search(text.lower()) or any(doubts(one) for one, _ in said) or _not_judged(game, [one for one, _ in said]):
        return ""
    moves = [(one, mark, _move(game, one)) for one, mark in said]
    at = next((i for i, (_, _, step) in enumerate(moves) if step is not None), None)
    if at is None or moves[at][2] != answer or "?" in moves[at][1] or any(step not in (None, answer) for _, _, step in moves):
        return ""
    return moves[at][0] if all(_rest(one, "", _known(game)) == ALONE for one, _, _ in moves[:at]) else ""


def _help(game, said):
    """A cry for help is a wish for a hint only beside words about the game: "Az öt betű... Segítség!", not "Elestem! Segítség!" or "Nyolc! Segítség!"."""
    known, guesses = _known(game), isinstance(getattr(game, "riddle", game), humor.Riddle)
    rest = [(one, mark) for one, mark in said if not humor._HINT.fullmatch(humor.request_words(one))]
    explicit = any(re.search(r"\b(?:tippet|segitseget)\b", fold(one)) for one, _ in said)
    for one, mark in rest:
        step = _move(game, one)
        guess = explicit and "?" in mark and step is not None  # "Piac? Kérek egy segítséget!"
        if step is not None and not guess and not guesses:
            return OTHER  # A choice or a place is an answer, although it is a word of the game.
        if not guess and not _LOST.fullmatch(fold(one)) and _rest(one, mark, known) != ALONE:
            return OTHER
    return ALONE


_OBJECTS = re.compile(r"\b(?:mi az hogy|hogy ?hogy|miert (?:nem?|rossz|mas)|de|dehogy ?nem|igenis|pedig|jo (?:valasz|megfejtes|megoldas|volt)|(?:az?|ez) jo|helyes|stimmel|csal(?:sz|tal))\b")


def missed(game):
    """The last answer that was wrong, or ""."""
    if asked := game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None):
        return asked.options[asked.gone] if asked.gone is not None else ""
    return getattr(getattr(game, "riddle", game), "missed", "")


def is_missed(game, said):
    """Whether these words are that answer again and nothing else. After "A kutyám, Bodri" the solution "kutya" is not."""
    riddle = getattr(game, "riddle", game)
    if isinstance(riddle, humor.Riddle) and humor.names_answer(riddle.item, said):
        return False
    own, words = fold(missed(game)).split(), [word for word in fold(said).split() if word not in quiz._FILLERS]
    return bool(words) and all(any(quiz._same(word, name) for name in own) for word in words)


def objects(game, text):
    """Whether they defend the answer that was wrong: "Mi az, hogy más? A burkol a jó válasz, nem?"."""
    return bool(_OBJECTS.search(fold(text)) or re.search(r"\bnem\s*\?", text.lower())) and any(is_missed(game, word) for word in fold(text).split())


def says_nothing(said):
    """Whether these words are only fillers, joy or manners."""
    return _rest(said, "", frozenset()) == ALONE


def beside(game, text):
    """Whether something in the sentence of this move wants an answer: a real question, boredom, or trouble."""
    text = humor.without_hesitation(text) or text
    words = fold(text)
    cries = _CRY.search(words) and _help(game, parts(text, ".,;:!?…")) == OTHER  # "Nem tudom, segíts!" only wants a hint.
    said = parts(text, ".,;:!?…")
    sore = [one for one, mark in said if "?" not in mark and _hurt(game, one)]
    hurts = (sore and any(one not in sore and _move(game, one) is not None for one, _ in said)  # Alone it may be a guess: "A hasam!"
             or any(_OUCH_BODY.search(fold(one)) and _hurt(game, one) for one, mark in parts(text) if "?" not in mark))  # "Jaj, a lábam nyolc"
    return any(kind == ASKS for kind, _, _ in _parts(game, text)[0]) or bool(cries or hurts or humor._FEELING.search(words) or _TROUBLE.search(words))
