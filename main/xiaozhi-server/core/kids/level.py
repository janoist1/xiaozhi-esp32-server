"""Harder or easier for the rest of the conversation: "Nehezebbet!", "Valami könnyebbet kérek!"."""
import re

from core import kids
from core.utils.stop_phrases import fold

_ASKS = r"(?:legyen|johet|jojjon|kerek|kerunk|szeretnek|akarok|mondj|adj|kerdezz|valami|inkabb|lehetne)"
_WISHES = {step: re.compile(rf"\b(?:{given}|{_ASKS} (?:\w+ ){{0,3}}{plain}|{plain} (?:\w+ ){{0,2}}{_ASKS})\b") for step, given, plain in (
    (1, "nehezebb(?:et|eket)|nehezet", "nehez(?:ebb)?"), (-1, "konnyebb(?:et|eket)|konnyut", "konny(?:u|ebb)"))}
_NOT = re.compile(r"\b(?:ne|nem|se|sem|volt|lett|tul)\b")


def wanted(text):
    """1 for harder, -1 for easier, 0 when the sentence asks for neither, or takes it back."""
    clauses = [fold(clause) for clause in re.split(r"[.,!?;:…]+", text)]
    if {"nem", "vagy", "vagy nem"} & set(clauses):
        return 0
    steps = {step for clause in clauses if not _NOT.search(clause) for step, wish in _WISHES.items() if wish.search(clause)}
    return steps.pop() if len(steps) == 1 else 0


def compares(text):
    """Whether it asks for easier or harder than the last one ("könnyebbet"), not just for something easy ("könnyűt")."""
    return re.search(r"\b(?:konnyebb|nehezebb)", fold(text)) is not None


_BOARD = ("4-6", "7-9", "10-13")  # The board games have only three strengths: 14-16 plays like 10-13.


def from_middle(steps):
    """The band for a board game with somebody whose age nobody has asked: 7-9, or so many steps from there."""
    wanted = _BOARD[max(0, min(len(_BOARD) - 1, _BOARD.index("7-9") + steps))]
    return next(band for band in kids.data()["bands"] if band["id"] == wanted)


def move(band, steps):
    """The band so many places further, within the bands there are."""
    bands = kids.data()["bands"]
    return bands[max(0, min(len(bands) - 1, bands.index(band) + steps))]
