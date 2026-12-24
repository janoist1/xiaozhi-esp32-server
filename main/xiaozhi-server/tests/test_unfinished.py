"""A short reaction while the child may still be telling something."""
import time
from types import SimpleNamespace as NS

import pytest

from core.kids import state
from core.utils import humor, unfinished
from tests.test_kids_modes import LEGS


def talk(*texts, **known):
    roles = ("user", "assistant")
    return NS(active_riddle=None, **known), [NS(role=roles[i % 2], content=text, is_temporary=False) for i, text in enumerate(texts)]


@pytest.mark.parametrize("text, doubt", [
    ("Képzeld, ma az oviban a", "cut"), ("És akkor elvette, mert", "cut"), ("Volt ott egy nagy...", "cut"),
    ("Ma az oviban építettünk egy várat.", "telling"), ("Az Olivér elvette a piros vödrömet.", "telling"),
    ("Rajzolni szeretek.", ""), ("Igen.", ""), ("Nem tudom.", ""), ("Miért esik az eső?", ""), ("Kapcsold fel a lámpát!", ""),
    ("Mesélj nekem egy mesét a sárkányról!", ""), ("Köszönöm szépen, Robi!", ""), ("", "")])
def test_which_sentences_leave_a_doubt(text, doubt):
    assert unfinished.doubt(text) == doubt


def test_the_next_sentence_may_be_the_rest():
    conn, said = talk("Képzeld, ma az oviban a", "Igen? Mondd csak!", "Miért kék az ég?")
    assert unfinished.note(conn, said) == unfinished.GOES_ON
    conn, said = talk("Képzeld, ma az oviban a", "Igen? Mondd csak!", "Olivér elvette a piros vödrömet.")
    assert unfinished.note(conn, said) == f"{unfinished.GOES_ON} {unfinished.TELLING}"


def test_no_hint_in_games_lessons_tales_or_behind_a_tool():
    text = "Ma az oviban építettünk egy várat."
    assert unfinished.note(*talk(text)) == unfinished.TELLING
    for known in (dict(lesson=NS()), dict(story_active=True), dict(kids_question=NS())):
        assert unfinished.note(*talk(text, **known)) == ""
    conn, said = talk(text)
    conn.active_riddle = humor.Riddle(LEGS, time.monotonic())
    assert state.open_game(conn) and unfinished.note(conn, said) == ""
    conn, said = talk(text)
    assert unfinished.note(conn, said + [NS(role="tool", content="true", is_temporary=False)]) == ""
