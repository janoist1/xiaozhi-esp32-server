"""What a child says beside a move: "A kék bálna! Az nagyobb, mint a dinoszauruszok?", "C1! Unom már." The move is judged as always; a real
question or a complaint then gets an answer from the model, which knows the result (state.py)."""
import re

from core.kids import quiz
from core.utils import humor
from core.utils.stop_phrases import fold

_BORED = re.compile(r"\b(?<!nem )(?:unom|unalmas\w*|uncsi\w*|unatkoz\w*)\b")
# No question to answer: the result says it, or the child is only impatient.
_ANSWERED = re.compile(r"\b(?:nem (?:erted|hallod|latod|jo|az)|miert nem erted|mondtam|eltalaltam|nyer\w*|gyoztem|jo (?:lesz|volt|lett|lepes|valasz)|igazam|helyes|kerdez\w*"
                       r"|jon|johet|mehet\w*|kovetkezo|vagy nem)\b")
_ASKS = humor._QUESTION | frozenset("miert tudsz tudod tudtad szereted szoktal hogy".split())
_SMALL = quiz._FILLERS | quiz._ASIDES | quiz._TURN_FILLERS | humor._GUESS_FILLERS | frozenset("is de mint te en mi vagy varj robot nem".split())


def parts(text, ends=".!?…"):
    """(words as said, the sign behind them)"""
    return [(said.strip(), mark) for said, mark in re.findall(rf"([^{ends}]+)([{ends}]*)", text) if fold(said)]


def is_remark(said, mark, known=frozenset()):
    """known: words of the game itself, so that "Ugye a Merkúr?" is no question of its own."""
    words = fold(said)
    if _BORED.search(words):
        return True
    if "?" not in mark or _ANSWERED.search(words):
        return False
    content = {word for word in words.split() if word not in _SMALL | _ASKS and not any(quiz._same(word, own) for own in known)}
    return len(content) >= (1 if _ASKS.intersection(words.split()) else 2)


def beside(game, text):
    """Whether a real question or a complaint stands in the sentence of this move."""
    known = set()
    if isinstance(game, quiz.Quiz):
        known = {word for said in (game.item["question"], *game.options) for word in fold(said).split()}
    return any(is_remark(said, mark, known) for said, mark in parts(text))
