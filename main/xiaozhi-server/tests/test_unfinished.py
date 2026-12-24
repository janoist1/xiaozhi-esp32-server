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


def test_a_child_of_few_words_gets_an_easy_question():
    assert unfinished.note(*talk("Szia.", "Szia! De jó, hogy itt vagy!", "Aha.")) == unfinished.QUIET
    for texts in (("Szia.", "Szia! Mit szeretsz?", "Rajzolni."), ("Miért esik az eső?", "Mert nehéz a felhő.", "Aha."), ("Szia.", "Szia!", "Miért?"), ("Szia.",)):
        assert unfinished.note(*talk(*texts)) == ""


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


def test_the_model_hears_what_the_servers_own_lines_said_last():
    """A solved riddle was in no history, and the model went on waiting for its solution."""
    conn, said = talk("Kérek egy találós kérdést!", "Rendben!", "Aha.")
    conn._spoken_turn, conn.previous_sentence_id = dict(sid="a", texts=["Igen, a cseresznye", "Ügyesen kitaláltad"]), "a"
    conn.heard_reply = ("a", "Igen, a cseresznye Ügyesen kitaláltad", time.monotonic())
    assert "Igen, a cseresznye. Ügyesen kitaláltad." in state.server_said(conn, said) and "No game or riddle is open" in state.server_said(conn, said)
    assert state.server_said(conn, said + [NS(role="tool", content="true", is_temporary=False)]) == ""
    conn.active_riddle = humor.Riddle(LEGS, time.monotonic())  # Its question is the server's alone.
    assert state.server_said(conn, said) == ""


@pytest.mark.parametrize("spoken, kept", [(["Szia", "De jó"], "🙂 Szia! De jó!"), (["Hmm, gondolkodom", "Szia", "De jó"], "🙂 Szia! De jó!"), ([], "Szia!")])
def test_the_models_own_reply_is_not_told_twice(spoken, kept):
    conn, said = talk("Szia!", kept, "Aha.")
    conn._spoken_turn, conn.previous_sentence_id, conn.heard_reply = dict(sid="a", texts=spoken), "a", ("a", " ".join(spoken), time.monotonic())
    assert state.server_said(conn, said) == ""
