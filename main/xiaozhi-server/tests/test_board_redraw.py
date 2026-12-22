"""A new drawing replaces the board; an addition and the batches of one reply do not."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from core import board
from core.kids import boards
from tests.test_board_tool import tool  # noqa: F401 (fixture)


def draw(key, *parts, alt="Rajz"):
    return {"op": "draw", "id": key, "back": "meadow", "parts": list(parts), "alt": alt}


CLEAR = {"op": "clear"}
QUIZ = {"op": "quiz", "id": "q", "question": "Hány lába van a póknak?", "choices": ["4", "6", "8"]}


def text(key, words="Cica"):
    return {"op": "text", "id": key, "text": words}


def clock(seconds):
    return {"op": "countdown", "id": "clock", "ends": int((time.time() + seconds) * 1000), "total": 60}


def show(b, turn, *ops, **options):
    b.times.clear()  # Not about the speed limit.
    ops = b.redraw(turn, list(ops), **options)
    assert b.publish(turn, ops) == "queued"
    b.showed()
    return sorted(b.scene.items)


def fresh():
    b = board.Board()
    b.subscribe()
    return b


def test_a_new_subject_replaces_everything():
    b = fresh()
    show(b, 1, {"op": "text", "id": "title", "text": "Ház"}, draw("house", "🏠 50 60 50"))
    assert show(b, 2, draw("cat", "🐱 50 60 50")) == ["cat"]
    show(b, 3, {"op": "text", "id": "title", "text": "Cica"}, draw("cat", "🐱 50 60 50", "🌳 20 60 40"))
    assert show(b, 4, draw("cat", "🚀 50 50 60")) == ["cat"]  # The same ID for something else.


def test_an_addition_keeps_the_board():
    b = fresh()
    show(b, 1, {"op": "text", "id": "title", "text": "Cica"}, draw("cat", "🐱 50 60 50"))
    assert show(b, 2, draw("cat", "🐱 50 60 50", "🌳 20 60 40")) == ["cat", "title"]
    assert show(b, 3, {"op": "text", "id": "note", "text": "Szép!"}) == ["cat", "note", "title"]


def test_the_batches_of_one_reply_stay_together():
    b = fresh()
    show(b, 1, draw("house", "🏠 50 60 50"))
    show(b, 2, draw("seed", "🌰 50 60 20"))
    assert show(b, 2, {"op": "clear"}, draw("flower", "🌷 50 60 40")) == ["flower", "seed"]


def test_bad_operations_reach_the_validation_unchanged():
    b = fresh()
    show(b, 1, draw("house", "🏠 50 60 50"))
    for ops in (None, "x", [], [1], [{"op": "draw"}], [{"op": "draw", "id": ["a"]}]):
        assert b.redraw(2, ops) is ops
    assert b.redraw(2, [{"op": "draw", "id": "house", "parts": 5}])[0] == {"op": "clear"}


def test_words_and_picture_of_one_reply():
    b = fresh()
    show(b, 1, draw("house", "🏠 50 60 50"))
    assert show(b, 2, CLEAR, text("title")) == ["title"]
    assert show(b, 2, draw("cat", "🐱 50 60 50")) == ["cat", "title"]
    assert show(b, 2, CLEAR, text("note", "Szép")) == ["cat", "note", "title"]
    assert show(b, 3, CLEAR, text("step")) == ["step"] and show(b, 3, CLEAR, text("next")) == ["next"]  # An explanation in steps.
    assert show(b, 3, CLEAR) == []


@pytest.mark.parametrize("old", [draw("house", "🏠 50 60 50"), QUIZ])
@pytest.mark.parametrize("new", [(CLEAR, draw("cat", "🐱 50 60 50")), (draw("cat", "🐱 50 60 50"),)])
def test_a_title_sent_first_does_not_save_the_old_board(old, new):
    b = fresh()
    show(b, 1, old)
    show(b, 2, text("title"))
    assert show(b, 2, *new) == ["cat", "title"]


def test_an_addition_and_then_something_new_in_one_reply():
    b = fresh()
    show(b, 1, draw("house", "🏠 50 60 50"))
    show(b, 2, draw("house", "🏠 50 60 50", "🌳 20 60 40"))
    assert show(b, 2, CLEAR, draw("cat", "🐱 50 60 50")) == ["cat"]
    show(b, 3, draw("cat", "🐱 50 60 50", "🌳 20 60 40"))
    assert show(b, 3, draw("dog", "🐶 50 60 50")) == ["cat", "dog"]


@pytest.mark.parametrize("first", [(), (CLEAR,)])
@pytest.mark.parametrize("seconds, left", [(60, ["clock", "dog"]), (-1, ["dog"])])
def test_a_running_clock_stays_and_an_expired_one_goes(first, seconds, left):
    b = fresh()
    show(b, 1, clock(seconds), text("title"))
    assert show(b, 2, *first, draw("dog", "🐶 50 60 50")) == left


def test_a_hint_picture_leaves_the_open_question():
    b = fresh()
    show(b, 1, QUIZ, text("title"))
    assert show(b, 2, draw("spider", "🕷 50 60 50"), keep=True) == ["q", "spider", "title"]
    assert show(b, 3, draw("web", "🕸 50 60 50"), keep=True) == ["q", "title", "web"]  # Only the last hint.
    assert show(b, 4, draw("cat", "🐱 50 60 50")) == ["cat"]


@pytest.mark.parametrize("said, kept", [("Segíts egy kicsit!", True), ("Hat.", True), ("Rajzolj egy cicát!", False), ("Kérek egy rajzot!", False)])
def test_when_the_question_stays(said, kept):
    conn = SimpleNamespace(lesson=SimpleNamespace(teaching=True, ending=False), dialogue=SimpleNamespace(
        dialogue=[SimpleNamespace(role="user", content=said), SimpleNamespace(role="assistant", content="Rajzolok!")]))
    assert boards.keeps(conn) is kept
    conn.lesson = None
    assert not boards.keeps(conn)
    conn.active_riddle = object()
    assert boards.keeps(conn) is kept


def test_a_picture_with_a_highlight_on_the_old_board():
    b = fresh()
    show(b, 1, {"op": "svg", "id": "p", "asset": "pizza4", "alt": "Pizza"}, text("title"))
    assert show(b, 2, draw("cat", "🐱 50 60 50"), {"op": "highlight", "target": "p", "part": 1}) == ["cat", "p"]


def test_one_common_picture_is_no_addition():
    b = fresh()
    show(b, 1, {"op": "text", "id": "title", "text": "Ház"}, draw("pic", "🏠 50 60 50", "🌳 20 60 40"))
    assert show(b, 2, draw("pic", "🚀 50 50 60", "🌳 20 60 40")) == ["pic"]


@pytest.mark.parametrize("voiced", [True, False])
def test_through_the_tool(tool, voiced):  # noqa: F811
    """Full batches, before and after the first sound of a reply."""
    plugin, _ = tool
    b = board.hub.board("a")
    b.subscribe()
    conn = SimpleNamespace(device_id="a", session_id="s", sentence_id="one", voiced_sid="one" if voiced else None, turn_count=1, client_abort=False,
                           _turn_lock=threading.Lock(), _pending_board=None)

    def call(*ops):
        assert "queued" in asyncio.run(plugin.board_show(conn, ops=list(ops))).result

    def turn(number, *batches):
        conn.turn_count, conn.sentence_id, conn.voiced_sid = number, str(number), str(number) if voiced else None
        b.times.clear()
        for ops in batches:
            call(*ops)
        boards.heard(conn, str(number))
        return sorted(b.scene.items)
    notes = [{"op": "text", "id": f"n{i}", "text": str(i)} for i in range(11)]
    assert turn(1, [draw("house", "🏠 50 60 50")]) == ["house"]
    assert len(turn(2, [draw("cat", "🐱 50 60 50"), *notes])) == 12
    assert turn(3, [text("title")], [CLEAR, draw("house", "🏠 50 60 50")]) == ["house", "title"]
    assert turn(4, [text("title", "Kutya")], [draw("dog", "🐶 50 60 50")]) == ["dog", "title"]
    assert turn(5, [{"op": "clear"}, *notes[:7]], [{"op": "clear"}, draw("dog", "🐶 50 60 50"), *notes[5:]]) == sorted(["dog", *(n["id"] for n in notes)])
    assert "invalid" in asyncio.run(plugin.board_show(conn, ops=notes + notes)).result


def test_the_model_knows_the_drawing_it_may_add_to(monkeypatch):
    monkeypatch.setattr(board, "hub", board.Hub())
    assert board.drawing_note("a") == "" and not board.hub.boards  # Asking creates no board.
    b = board.hub.boards["a"] = fresh()
    assert board.drawing_note("a") == ""
    show(b, 1, draw("cat", "🐱 50 60 50", alt="Cica"))
    assert "🐱 50 60 50" in board.drawing_note("a") and json.dumps("cat") in board.drawing_note("a")
    b.binding = ("another", "home", "")
    assert board.drawing_note("a") == ""


def test_a_new_mood_is_the_same_drawing():
    b = fresh()
    show(b, 1, {"op": "text", "id": "title", "text": "Robot"}, draw("robot", "🤖 50 60 50 sad"))
    assert show(b, 2, draw("robot", "🤖 50 60 50 flip happy")) == ["robot", "title"]
