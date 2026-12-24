"""The real chess service, only when CHESS_URL is set: whether it says what the fake one has recorded, and whether a game can be played with it."""
import os
import time

import pytest

from core.kids import chess, chess_service
from tests import chess_fake
from tests.test_kids_chess import begin, has, moves, service, stored, table  # noqa: F401 (fixtures)
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_entry import talk  # noqa: F401 (fixture)
from tests.test_kids_modes import conn, live  # noqa: F401 (fixtures)

URL = os.environ.get("CHESS_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="needs CHESS_URL")


def test_the_recorded_positions_are_the_real_ones():
    for line in chess_fake.POSITIONS:
        real, fake = chess_service.position(URL, line.split()), chess_fake.position(line.split())
        by = lambda found: sorted(tuple(sorted((k, str(v)) for k, v in m.items() if k in chess_fake.position(())["legal"][0])) for m in found["legal"])  # noqa: E731
        assert {k: real[k] for k in ("fen", "turn", "check", "over", "winner", "san")} == {k: fake[k] for k in ("fen", "turn", "check", "over", "winner", "san")}, line
        assert by(real) == by(fake), line


def test_what_is_refused():
    with pytest.raises(chess_service.Illegal):
        chess_service.position(URL, ("e2e5",))
    with pytest.raises(chess_service.Unavailable):
        chess_service.position(URL, ("nonsense",))


def test_a_game_with_the_real_opponent(table):  # noqa: F811
    """The child plays the first legal move each time, by its two squares."""
    begin(table)
    table.real.config["chess"] = {"url": URL}
    slowest = 0
    for _ in range(12):
        game = table.real.active_riddle
        if game.over:
            break
        before, move = game.match.moves, game.position["legal"][0]
        began = time.monotonic()
        table(f"{move['from']} {move['to']}", "-", "-")
        slowest = max(slowest, time.monotonic() - began)
        if table.real.active_riddle.match.asked == "promotion":
            table("vezért")
        after = table.real.active_riddle.match
        assert after.moves[:len(before) + 1] == (*before, move["uci"]) or move["promotion"], table.real.said
    print(f"slowest turn with the judge: {slowest:.2f} s")
    assert has(table("Nézzük át a játszmát!"), "chess.review") and len(table.real.said) == 2 and stored(table)["moves"] == moves(table)
    assert chess_service.judge(URL, table.real.active_riddle.match.moves)["kind"]


def test_the_facts_are_read():
    found = chess_service.facts(URL, tuple("e2e4 e7e5 d1h5 g8f6".split()))
    told = chess._told(found)
    assert found["material"]["ahead"] is None and "equal" in told["material"]
    assert any(line.startswith("white queen h5 by knight f6, in danger") for line in told["attacked"]), told
    assert "queen h5 takes pawn e5" in told["the_child_can_take"] and told["taken_so_far"] == "nothing"


def test_the_names_of_the_views_files():
    import requests

    from core.board import chess_view

    files = {f["name"]: f for f in requests.get(f"{URL}/view/files.json", timeout=5).json()}
    assert files.keys() == chess_view.NAMES.keys()
    for name, about in files.items():
        assert about["type"] == chess_view.NAMES[name] and len(chess_view._fetch(URL, name)) == about["bytes"] < chess_view.MAX_BYTES, name
