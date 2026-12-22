"""Whether a move that the model passes on (start_mode kind "move") is in the child's own sentence. Without this the model could solve a riddle
for a child who only said "Unom ezt."."""
import re
from difflib import SequenceMatcher

from core.kids import games, languages, quiz
from core.utils import humor
from core.utils.stop_phrases import fold

_IGNORED = humor._GUESS_FILLERS | quiz._FILLERS | {"ezt"}
_LETTER_NAMES = {fold(name): letter for name, letter in games._LETTER_NAMES.items()}
_PLACES = {"elso": "első", "1": "első", "masodik": "második", "2": "második", "harmadik": "harmadik", "3": "harmadik"}


def supported(game, move, sentence):
    sentence = re.sub(r"\bhát\b", " ", sentence.lower())  # Folded, "hát" (well) and "hat" (six) are the same.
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
        if any(quiz.choice(asked, f"a {place}") == picked for word in words for start, place in _PLACES.items() if word.startswith(start)):
            return True
        common = set.intersection(*(set(fold(option).split()) for option in asked.options))
        wanted += fold(asked.options[picked]).split()  # "Kínában", passed on as "a harmadik".
    content = [word for word in wanted if word not in _IGNORED and word not in common]
    if not content:
        return set(fold(move).split()) <= set(words)
    heard = [word for word in (*words, *map("".join, zip(words, words[1:]))) if word not in _IGNORED]
    return any(_alike(a, b) for a in (*content, "".join(content)) for b in heard)


def _cell_said(cell, words):
    """The column and the row in any form: "bé... kettő", "A1-re", "a jobb felsőbe", "középre"."""
    columns, rows = set(), set()
    for word, after in zip(words, (*words[1:], "")):
        if m := re.fullmatch(r"(a|b|c)([123])", word):
            columns.add("abc".index(m[1]))
            rows.add(int(m[2]) - 1)
        if word in ("a", "b", "be", "c", "ce") and not (word == "a" and after in ("egyes", "kettes", "harmas")):  # "a kettes": the article
            columns.add("abc".index(word[0]))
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

    if quiz._same(a, b):
        return True
    if numeral(a) is not None or numeral(b) is not None:
        return False
    a, b = humor._sound([a]), humor._sound([b])
    return min(len(a), len(b)) >= 3 and a[:3] == b[:3] or min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.7
