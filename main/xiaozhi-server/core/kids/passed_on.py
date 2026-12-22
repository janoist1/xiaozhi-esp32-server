"""Whether a move that the model passes on (start_mode kind "move") is in the child's own sentence. Without this the model could solve a riddle
for a child who only said "Unom ezt."."""
import re
from difflib import SequenceMatcher

from core.kids import games, languages, quiz
from core.utils import humor
from core.utils.stop_phrases import fold

_IGNORED = (humor._GUESS_FILLERS | quiz._FILLERS | humor._QUESTION | {"ezt"}) - {"hat"}
# Everyday words that only resemble an answer: "csinálni" is no "csiga", "hallod" no "hal".
_COMMON = re.compile(r"(?:csinal|kell|tud|hall|mond|ert|un[ok]|unal|akar|szeret|jatsz|jatek|kerdes|valasz|nehez|konnyu|gondol|lehet|kerek|kerem|segit|varj|"
                     r"nezd|latt|lattam|voltam|megy|menj|jon|gyere|legy|nincs|vannak|nekem|neked|ilyen|olyan|minden|valami|nagyon|megint|mar|meg|csak|de|mert|sem|is)\w*")
_OWN = ("m", "am", "em", "om", "im", "aim", "eim", "nk", "unk", "ink")  # "kutyám is van" talks about the child's own dog.
_LETTER_NAMES = {fold(name): letter for name, letter in games._LETTER_NAMES.items()}
_PLACES = {"elso": "első", "1": "első", "masodik": "második", "2": "második", "harmadik": "harmadik", "3": "harmadik"}


def supported(game, move, sentence):
    move, sentence = (re.sub(r"\bhát\b", " ", said.lower()) for said in (move, sentence))  # Folded, "hát" (well) and "hat" (six) are the same.
    words = fold(sentence).split()
    if isinstance(game, games.TicTacToe) and (cell := games.place(move)) is not None:
        return _cell_said(cell, words)
    if isinstance(game, games.Memory) and (numbers := games.cards_said(move, len(game.cards))):
        return set(numbers) <= {n for word in words for n in games.card_numbers(word, len(game.cards))}
    secret = game.riddle.item if isinstance(game, games.WordGame) else game.item if isinstance(game, humor.Riddle) else None
    if secret and humor._HINT.fullmatch(humor.request_words(move)):  # "Ez nehéz" asks for one, too, but an answer must be judged.
        return not humor.names_answer(secret, sentence)
    if isinstance(game, games.WordGame) and (letter := games.letter_asked(move)):
        return any(letter in (said, _LETTER_NAMES.get(fold(said))) for said in re.findall(r"[^\W\d_]+", sentence))
    asked = game if isinstance(game, quiz.Quiz) else game.asked if isinstance(game, languages.Round) else None
    wanted, common = fold(move).split(), frozenset()
    if asked and (picked := quiz.choice(asked, move)) is not None:
        places = {quiz.choice(asked, f"a {place}") for word in words for start, place in _PLACES.items() if word in (start, start + "at", start + "ra")}
        options = [set(fold(option).split()) for option in asked.options]
        others = {word for i, option in enumerate(options) if i not in (picked, asked.gone) for word in option - options[picked]}
        if places - {picked, asked.gone} or _named(others - _IGNORED, words):
            return False  # More than one is named: the child has to say which.
        if picked in places:
            return True
        common = set.intersection(*options)
        wanted += options[picked]  # "Kínában", passed on as "a harmadik".
    content = [word for word in wanted if word not in _IGNORED and word not in common]
    if not content:
        return set(fold(move).split()) <= set(words) - humor._QUESTION
    return _named((*content, "".join(content)), words)


def name(said, sentence):
    """The word of the sentence that the name means (Hanna, though the model wrote Anna), without its ending, else "". A denied one is refused."""
    from core.kids import listener as who

    wanted = str(said or "").split()[-1:]
    key = fold(wanted[0]) if wanted else ""
    spoken = [(word, clause) for clause in re.split(r"[.,!?;:]+", sentence) for word in re.findall(r"[^\W\d_]+", clause)]
    same = re.compile(rf"{re.escape(key)}(?:[aeo]?t|n[ae]k|(?:v|(\w))[ae]l)?")
    found = next((pair for pair in spoken if key and same.fullmatch(fold(pair[0]))), None) \
        or next((pair for pair in spoken if key and any(_alike(key, fold(form)) for form in (pair[0], who.nominative(pair[0]) if who.inflected(pair[0]) else pair[0]))), None)
    if not found or re.search(rf"\b(?:nem|sem|dehogy)(?: (?:vagyok|en|az?))* {fold(found[0])}\b|\b{fold(found[0])} (?:nem|sem)\b", fold(found[1])):
        return ""
    name = wanted[0][:20] if same.fullmatch(fold(found[0])) else who.nominative(found[0]) if who.inflected(found[0]) else found[0]
    return name[:1].upper() + name[1:]


def age(value, sentence):
    """The age when it is in the sentence as a number and not denied ("nem hat, hanem hét"), else None."""
    from core.kids.listener import numeral

    words = fold(re.sub(r"\bhát\b", " ", sentence.lower())).split()
    words = re.sub(r"\b(?:nem|sem)(?: (?:vagyok|meg|mar|en|is))* \w+", " ", " ".join(words)).split()
    said = {numeral(re.sub(r"eves\w*$", "", word)) for word in words}
    return value if isinstance(value, int) and not isinstance(value, bool) and 2 <= value <= 99 and value in said else None


def _named(wanted, words):
    """Whether one of the wanted words was said, perhaps in two parts."""
    said = [word for word in words if word not in _IGNORED]
    telling = [word for word in said if not _COMMON.fullmatch(word)]
    return any(a in said or any(_alike(a, b) for b in (*telling, *map("".join, zip(telling, telling[1:])))) for a in wanted)


def _cell_said(cell, words):
    """The column and the row in any form: "bé... kettő", "A1-re", "a jobb felsőbe", "középre"."""
    if any(games._COLUMN[m[1]] + 3 * games._ROW[m[2]] == cell for m in games._CELL.finditer(" ".join(words))):
        return True
    columns, rows = set(), set()
    for word, after in zip(words, (*words[1:], "")):
        if word in games._COLUMN and not (word == "a" and after in ("egyes", "kettes", "harmas")):  # "a kettes": the article
            columns.add(games._COLUMN[word])
        stem = re.sub(r"(?:ra|re|ba|be|t)$", "", word)
        rows |= {games._ROW[form] for form in (word, stem) if form in games._ROW}
        if side := games._SIDE.get(word) or games._SIDE.get(stem):
            (columns if side[0] == "col" else rows).add(side[1])
        if games._MIDDLE.fullmatch(word):
            columns.add(1)
            rows.add(1)
    return cell % 3 in columns and cell // 3 in rows


def _alike(a, b):
    """Loosely the same word, so that a slightly misheard answer still counts."""
    from core.kids.listener import numeral

    if a == b:
        return True
    if numeral(a) is not None or numeral(b) is not None:
        return numeral(a) == numeral(b)
    a, b = sorted((humor._sound([a]), humor._sound([b])), key=len)
    if b.startswith(a):
        return b[len(a):] in quiz._ENDINGS or b[len(a):] not in _OWN and len(b) - len(a) <= (2 if len(a) == 3 else 5) and len(a) >= 3
    return len(a) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8
