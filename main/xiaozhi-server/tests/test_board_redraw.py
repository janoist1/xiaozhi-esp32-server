"""A new drawing replaces the board; an addition and the batches of one reply do not."""
import json

from core import board


def draw(key, *parts, alt="Rajz"):
    return {"op": "draw", "id": key, "back": "meadow", "parts": list(parts), "alt": alt}


def show(b, turn, *ops):
    ops = b.redraw(turn, list(ops))
    assert b.publish(turn, ops) == "queued"
    if any(op["op"] == "draw" for op in ops):
        b.drawn = turn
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


def test_the_model_knows_the_drawing_it_may_add_to():
    b = fresh()
    assert board.drawing_note(b) == ""
    show(b, 1, draw("cat", "🐱 50 60 50", alt="Cica"))
    assert "🐱 50 60 50" in board.drawing_note(b) and json.dumps("cat") in board.drawing_note(b)
