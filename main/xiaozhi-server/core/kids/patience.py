"""How much time the one who speaks needs: the situation of the conversation, and whether what was said is already all of it.

The streaming recogniser asks on the event loop whenever its text changes (azure_stream._judge), so everything here only reads: no line is
picked, no state changes, no file is read. The waits are in core/providers/asr/turn_end.py."""
import re

from core.kids import chess, games, languages, listener, quiz, remarks, state
from core.utils import humor, spoken_history
from core.utils.exit_phrases import is_exit_phrase, is_greeting_only
from core.utils.stop_phrases import fold

_LONG = 12  # words; no settled answer is longer
_ASKS_OPEN = re.compile(  # Folded. "ki" may be a preverb and "mi" may be "we": then it is only taken for ordinary talk.
    r"\b(?:ki(?:k|t|ket|nek|vel|rol|hez|tol|e|ert)?|mi(?:k|t|ket|nek|vel|rol|hez|tol|bol|be|ben|re|n|ert|kor|ota|lyen\w*|fele)?|hany\w*|mennyi\w*|mely\w*|mekkora\w*"
    r"|hol|hova|honnan|merre|merrol|meddig|hogyan)\b|^(?:(?:es|na|de|te) )*hogy\b|\bvagy (?=\w)")  # "Kék vagy zöld?", but "Fáradt vagy?"
_ASKS_SETTING = re.compile(r"\b(?:ki(?=\s+\w)|ki(?:k|t|vel|nel|nek|hez|tol|rol)|mikor|hol|hova|honnan|merre|meddig|melyik)\b")
_UNFINISHED = re.compile(r"[?]|(?:[,…–—-]|\.\.)\s*$")
_DOUBT = re.compile(r"\b(?:talan|lehet\w*|esetleg|hatha|de)\b")
_ASKS_NUMBER = re.compile(r"\b(?:hany\w*|mennyi\w*)\b")
_AROUND = humor._GUESS_FILLERS - {"hat"}  # Words around a guess. Folded, "hát" (well) and "hat" (six) are the same.
_ANEW = re.compile(r"^.*\b(?:várj(?:ál|atok|unk)?|jaj)\b[\s,.!…–—-]*", re.I | re.S)  # "Nem... várj, a kutya!": only what comes after it is the answer.


def _lesson(conn):
    lesson = getattr(conn, "lesson", None)
    return bool(lesson and lesson.teaching and not lesson.ending and not getattr(conn, "story_active", False))


def situation(conn):
    """A key of turn_end.WAITS, worked out anew from what the connection knows."""
    if (game := state.open_game(conn)) and not chess.rests(conn, game):
        if isinstance(game, (quiz.Quiz, languages.Round)):
            return "quiz"
        return "riddle" if isinstance(game, (humor.Riddle, games.WordGame)) else "game"
    if state.finished(getattr(conn, "active_riddle", None)):
        return "yes_no"  # "Játsszunk még egyet?"
    said = spoken_history.captions(conn)
    if _lesson(conn):
        return "lesson" if "?" in said else "talk"
    last = re.findall(r"[^.!?…]+[.!?…]*", said)[-1:]
    if last and last[0].rstrip().endswith("?") and not _ASKS_OPEN.search(fold(last[0])):
        return "yes_no"
    return "tale" if getattr(conn, "story_active", False) and "?" in said else "talk"


def settled(conn, text):
    """"answer": the right answer without any doubt, giving up, stop, "menj aludni" in any situation, a wish for help or a yes to our offer. "move": a complete move on the board.
    "guess": a whole answer by its form that is not the right one, or in a lesson not known to be. "begun": a chess move that is
    not finished: the child looks for the square. "asked": in ordinary talk the robot has asked when, where or who, so "Tegnap." is a whole answer. Else ""."""
    if is_exit_phrase(text or "") and not is_greeting_only(text) and not _UNFINISHED.search(text):
        return "answer"
    game = state.open_game(conn)
    if not game and not _lesson(conn):
        last = re.findall(r"[^.!?…]+[.!?…]*", spoken_history.captions(conn))[-1:]
        return "asked" if last and last[0].rstrip().endswith("?") and _ASKS_SETTING.search(fold(last[0])) else ""
    if isinstance(game, chess.Chess):
        return chess.settled(game, text)
    text = humor.without_hesitation(text)
    if not text or _UNFINISHED.search(text) or len(text.split()) > _LONG:
        return ""
    words = humor.request_words(text)
    if (any(pattern.fullmatch(words) for pattern in (humor._GIVE_UP, quiz._GIVE_UP, games._SURRENDER, humor._HINT))
            or humor._asks_help(text) or humor.ended(words)):
        return "answer"
    if game and _agrees(game, words):
        return "answer"
    text = _ANEW.sub("", text)
    if not text or remarks.replaces(text) or _DOUBT.search(fold(text)):
        return ""
    if not game:
        return "guess" if _ASKS_NUMBER.search(fold(spoken_history.captions(conn))) and _one_number(text) else ""
    if isinstance(game, games.TicTacToe):
        return "move" if _whole_place(game, text) else ""
    if isinstance(game, games.Memory):
        return "move" if _two_cards(game, text) else ""
    if asked := game if isinstance(game, quiz.Quiz) else getattr(game, "asked", None):
        picked = quiz.choice(asked, text)
        return "" if picked is None else "answer" if asked.options[picked] == asked.item["answer"] else "guess"
    return "answer" if humor._answers(getattr(game, "riddle", game).item, text) else "guess" if _lone_guess(text) else ""


def _content(text):
    return [word for word in fold(re.sub(r"\bhát\b", " ", text.lower())).split() if word not in _AROUND]


def _one_number(text):
    said = _content(text)
    return len(said) == 1 and listener.numeral(said[0]) is not None


_NO_THING = frozenset(fold(word) for word in "hú hű jé jéé aha húha hűha azta ejha juj jaj haha hihi nahát nehéz könnyű jó rossz szuper vicces unalmas uncsi".split())


def _lone_guess(text):
    """One word that may be the thing itself: "szerintem a macska". Not "piros", "láttam" or "az erdőben", which tell something about it."""
    said = _content(text)
    return len(said) == 1 and said[0] not in humor._NON_GUESS_WORDS | _NO_THING and not humor._ADJECTIVE.fullmatch(said[0]) and not humor._STATEMENT.search(said[0])


def _agrees(game, words):
    """A yes to our own offer in an open game: a hint, the solution, or a card to look at. A bare "nem" may go on."""
    if isinstance(game, games.Memory):
        return game.offered is not None and bool(words) and set(words.split()) <= games._AGREES
    riddle = getattr(game, "riddle", game)
    return bool(getattr(riddle, "asked_hint", False) or getattr(riddle, "asked_give_up", False)) and words in humor.OFFER_YES


def _whole_place(game, text):
    """A cell by its name or by both of its axes. One axis is enough only when the robot has just asked for it."""
    if games.place_in(game, text) is None:
        return False
    words = games.by_the_middle(fold(text))
    if cell := games._CELL.search(words):
        return not (cell[1] == "a" and cell[2] in ("ketto", "ket", "harom"))  # "A három" may be just the number.
    return len(games._directions(words) or ()) > 1 or bool(game.offered)


def _two_cards(game, text):
    """Exactly two different cards, each in a word of its own: "25" may be a number that was not finished."""
    cards = games.cards_said(text, len(game.cards)) or ()
    named = [word for word in fold(text).split() if word not in games._CARD_FILLERS]
    return len(cards) == len(set(cards)) == 2 and len(named) > 1 and all(1 <= card <= len(game.cards) for card in cards)
