"""Contract, atomic validation and bounded per-device delivery."""
import asyncio
import json
import re
from unittest.mock import patch

import pytest

from core.board import Board, Hub, Invalid, Scene, arguments
from core.board.validation import ASSETS
from tools.board_demo import EXTRA, FRAMES

CLEAR = {"op": "clear"}
TEXT = {"op": "text", "id": "t", "text": "Árvíztűrő"}
PIZZA = FRAMES[0]["ops"][2]
MARK = FRAMES[2]["ops"][0]
QUIZ = FRAMES[3]["ops"][0]
MATH = EXTRA[0][2]
SHAPE = EXTRA[1][0]
GRAPH = EXTRA[2][2]


def test_fixture_and_fanout():
    async def check():
        hub = Hub()
        b = hub.board("AA-BB")
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", b.session)
        b.session = "lesson_demo"
        a, c = b.subscribe(), b.subscribe()
        assert hub.connected("aa:bb") and not hub.connected("other")
        for frame in FRAMES:
            assert b.publish(frame["turn"], frame["ops"]) == "queued"
            left, right = await a.queue.get(), await c.queue.get()
            assert left == right and json.loads(left) == frame
        assert list(b.scene.items) == ["title", "pizza", "explain", "number", "quiz"]
        assert b.scene.highlights == {"pizza": MARK}
        assert list(map(json.loads, b.replay(0))) == FRAMES
        assert list(map(json.loads, b.replay(2))) == FRAMES[2:]
        assert not b.replay(4)
    asyncio.run(check())


def test_all_operations():
    scene = Scene()
    for ops in EXTRA:
        scene = scene.apply(ops)
    for asset, count in ASSETS["svg"].items():
        scene = scene.apply([dict(PIZZA, asset=asset), dict(MARK, part=count)])
        assert scene.highlights["pizza"]["part"] == count
    with patch.dict(ASSETS["image"], {"test": 2}):
        scene = scene.apply([CLEAR, dict(PIZZA, op="image", asset="test"), MARK])
        assert scene.highlights["pizza"] == MARK
    scene.apply([dict(SHAPE, kind="ellipse", tone="ink"), dict(TEXT, op="markdown", text="**Egy**\nkettő"),
                 dict(MATH, tex=r"x^{2} + [3,5 · (2.0 × 4)] ÷ 5 \times 3 \cdot 2 \div \frac{2}{\frac{3}{4}}")])


@pytest.mark.parametrize("ops", [
    [], {}, [None], [CLEAR]*13, [dict(CLEAR, id="a")], [{"op": "exec"}], [{"op": []}],
    [TEXT, CLEAR], [TEXT, dict(TEXT, op="markdown")], [{"op": "text", "id": "t"}],
    [dict(TEXT, id="")],
    [dict(TEXT, id="ö")], [dict(TEXT, id="a"*33)], [dict(TEXT, text="x"*161)],
    [dict(TEXT, text="\x00")], [dict(TEXT, text="https://example.org")], [dict(TEXT, text="<script>")],
    [dict(TEXT, op="markdown", text="**x")], [dict(TEXT, op="markdown", text="*x*")],
    [dict(TEXT, op="markdown", text="x"*601)], [dict(TEXT, op="markdown", text="[x](y)")],
    [dict(MATH, tex=r"\href{x}{y}")], [dict(MATH, tex="2$")], [dict(MATH, tex=r"\frac{1}")],
    [dict(MATH, tex="1"*121)], [dict(MATH, alt="")], [dict(MATH, alt="x"*181)],
    [dict(SHAPE, kind="path")], [dict(SHAPE, x=-1)], [dict(SHAPE, tone="red")],
    [dict(SHAPE, y=1.5)], [dict(SHAPE, h=True)], [dict(SHAPE, w=0)], [dict(SHAPE, y=800)],
    [dict(SHAPE, x=float("inf"))], [dict(SHAPE, x=float("nan"))],
    [dict(GRAPH, nodes=GRAPH["nodes"]*2)], [dict(GRAPH, edges=[{"from":"a", "to":"z"}])],
    [dict(GRAPH, nodes=[dict(id="a", label="a"*41)])], [dict(GRAPH, edges=GRAPH["edges"]*7)],
    [dict(GRAPH, nodes=[dict(id=str(n), label="a") for n in range(9)])],
    [dict(GRAPH, nodes=[dict(id="a", label="A", extra=True)])],
    [dict(GRAPH, edges=[dict(GRAPH["edges"][0], label="x")])],
    [dict(QUIZ, choices=["a", "a", "b"])], [dict(QUIZ, choices=["a", "b"])],
    [dict(QUIZ, choices=["a", "b", "c"*49])], [dict(QUIZ, question="x"*181)], [dict(QUIZ, answer=2)],
    [dict(PIZZA, asset="https://example.org")], [dict(PIZZA, asset="data:image/svg+xml,...")],
    [dict(PIZZA, asset="<svg>")], [dict(PIZZA, asset="other")], [dict(PIZZA, op="image")],
    [MARK], [TEXT, dict(MARK, target="t")], [PIZZA, dict(MARK, part=5)], [PIZZA, dict(MARK, part=0)],
    [PIZZA, dict(MARK, part=True)], [PIZZA, dict(MARK, part=2.0)],
    [dict(TEXT, op="markdown", id=str(i), text="ő"*600) for i in range(7)],
    [dict(TEXT, text=[[[[[]]]]])],
])
def test_rejection_is_atomic(ops):
    b = Board()
    viewer = b.subscribe()
    b.publish(1, [dict(TEXT, id="original")])
    before = b.scene
    with pytest.raises(Invalid):
        b.publish(2, ops)
    assert b.scene is before and list(before.items) == ["original"]
    assert b.turn == b.seq == len(b.log) == viewer.queue.qsize() == 1
    assert b.publish(1, [TEXT]) == "queued" and b.seq == 2


def test_strict_json_and_scene_limits():
    for raw in ('{"ops":[{"op":"clear","op":"clear"}]}', '{"ops":[],"turn":1}', "[]", "{"):
        with pytest.raises(Invalid):
            arguments(raw)
    scene = Scene()
    for n in range(32):
        scene = scene.apply([dict(TEXT, id=str(n))])
    with pytest.raises(Invalid, match="32 items"):
        scene.apply([TEXT])
    scene = Scene()
    large = dict(TEXT, op="markdown", text="🐣"*600)
    with pytest.raises(Invalid, match="64 KiB"):
        for n in range(32):
            scene = scene.apply([dict(large, id=str(n))])


def test_session_rate_retries_and_overflow():
    b = Board()
    assert b.publish(1, [CLEAR]) == "no_viewer"
    slow, fast = b.subscribe(), b.subscribe()
    with patch("core.board.time.monotonic", return_value=0) as clock:
        for i in range(120):
            clock.return_value = i//4
            ops = [CLEAR, TEXT] if i == 115 else [TEXT]
            assert b.publish(i+1, ops, call_id="same") == "queued"
            assert b.publish(i+1, ops, call_id="same") == "queued"
            fast.queue.get_nowait()
            if i == 3:
                assert b.publish(5, [CLEAR]) == "busy"
            if i == 8:
                assert slow.closed.is_set() and slow not in b.viewers and not fast.closed.is_set()
        clock.return_value = 40
        assert b.publish(121, [CLEAR]) == "busy" and b.seq == 120
        assert [json.loads(m)["seq"] for m in b.replay(0)] == list(range(116, 121))
    previous = b.session
    b.reset("new")
    assert b.session != previous and b.seq == b.turn == 1
    reset = {"v":1, "session":b.session, "seq":1, "turn":1, "ops":[CLEAR]}
    assert json.loads(fast.queue.get_nowait()) == reset
    assert list(map(json.loads, b.replay(0))) == [reset]
    assert b.publish(1, [CLEAR], owner="old") == "stale"
    assert b.publish(2, [CLEAR], owner="new") == "queued"
    for turn in (1, 0, True, 2**32):
        with pytest.raises(Invalid):
            b.publish(turn, [CLEAR], owner="new")


def test_headers_of_a_grid_are_optional():
    grid = dict(op="grid", id="g", columns=3, cells=["X", "B1", "C1"], marked=[0])
    for op in (grid, dict(grid, headers=True), dict(grid, headers=False)):
        assert Scene().apply([op]).items["g"] == op
    for wrong in (dict(grid, headers=1), dict(grid, headers="ABC"), dict(grid, headers=None), dict(grid, header=True), dict(TEXT, headers=True)):
        with pytest.raises(Invalid):
            Scene().apply([wrong])


def test_eviction_rebuilds_bounded_scene():
    b = Board()
    v = b.subscribe()
    with patch("core.board.time.monotonic", side_effect=range(120)):
        b.publish(1, [CLEAR, PIZZA, MARK])
        v.discard()
        for i in range(100):
            batch = [dict(TEXT, op="markdown", id=str(i%4*6+j), text="ő"*600) for j in range(6)]
            b.publish(i+2, batch)
            v.discard()
    assert b.log_bytes <= 512*1024 and b.log[0][0] > 2
    for after in (0, 1):
        scene = Scene()
        frames = list(map(json.loads, b.replay(after)))
        assert frames[0]["ops"][0] == CLEAR
        assert [f["seq"] for f in frames] == list(range(frames[0]["seq"], b.seq+1))
        for frame in frames:
            scene = scene.apply(frame["ops"])
        assert b.scene == scene


def test_interrupted_backlog_is_fenced():
    from types import SimpleNamespace
    hub = Hub()
    conn = SimpleNamespace(device_id="a", session_id="a1", turn_count=1)
    b = hub.board("a")
    b.reset(conn.session_id)
    viewer = b.subscribe()
    b.publish(1, [TEXT], owner="a1")
    assert json.loads(b.replay(0)[0])["ops"] == [CLEAR, TEXT]
    session = b.session
    hub.interrupt(conn)
    assert viewer.closed.is_set() and viewer.queue.empty() and viewer.close_code == 4001
    assert b.session != session and not b.replay(0)
