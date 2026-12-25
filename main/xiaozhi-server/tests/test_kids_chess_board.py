"""The game of chess on the board page and the moves by tapping, through the real board socket and a fake chess service."""
import asyncio
import importlib
import json
import logging
import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from core import board
from core.board import chess_view, routes
from core.board.links import links
from core.board.validation import Invalid, Scene
from core.device_scope import ScopeRegistry
from core.kids import board_offer, chess, chess_board, routines, state
from tests.chess_fake import FACTS, position
from tests.test_board_routes import isolated  # noqa: F401 (fixture)
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_chess import again, begin, has, moves, play_to, service, stored, table  # noqa: F401 (fixtures)
from tests.test_kids_entry import play, talk  # noqa: F401 (fixture)
from tests.test_kids_modes import conn, live  # noqa: F401 (fixtures)

PROMOTION, REPLY = "a2a4 b7b5 a4b5 a7a6 b5a6 c8b7 a6b7 h7h6", "h6h5"


class Page:
    """A tablet: keeps the scene like board.js."""

    def __init__(self, ws):
        self.ws, self.frames, self.scene, self.session, self.seq = ws, [], Scene(), None, 0

    @property
    def chess(self):
        return self.scene.items.get("chess")

    async def next(self, wait=3):
        """The next frame, or the code of the closed socket."""
        message = await self.ws.receive(timeout=wait)
        if message.type != WSMsgType.TEXT:
            return self.ws.close_code
        frame = json.loads(message.data)
        if frame["session"] != self.session:
            self.session, self.seq, self.scene = frame["session"], 0, Scene()
        if frame["seq"] > self.seq:
            assert frame["ops"][0] == {"op": "clear"} or frame["seq"] == self.seq + 1
            self.seq, self.scene = frame["seq"], self.scene.apply(frame["ops"])
        self.frames.append(frame)
        return frame

    async def until(self, fits):
        async def wait():
            while not fits(self.chess):
                assert isinstance(await self.next(), dict), "closed"
        await asyncio.wait_for(wait(), 5)

    async def quiet(self, wait=0.25):
        """Nothing more comes."""
        with pytest.raises(asyncio.TimeoutError):
            await self.next(wait)

    async def tap(self, uci, n=None, pos=None):
        await self.ws.send_str(json.dumps({"v": 1, "tap": uci, "n": self.chess["n"] if n is None else n, "pos": pos or self.chess["pos"]}, separators=(",", ":")))


class Room:
    def __init__(self, table, http, scopes):  # noqa: F811
        self.table, self.real, self.service, self.http, self.scopes = table, table.real, table.service, http, scopes

    @property
    def board(self):
        return board.hub.boards["robot"]

    async def open(self, resume=0):
        ws = await self.http.ws_connect(f"/board/{await links.token('robot')}/live")
        await ws.send_str(json.dumps({"v": 1, "resume": resume}))
        return Page(ws)

    async def say(self, text, *answers):
        """A spoken turn, like table() but in the loop of the board."""
        real = self.real
        real.loop = asyncio.get_running_loop()
        real.said.clear(), real.queued.clear(), real.llm.response_with_functions.reset_mock()
        real.llm.response_with_functions.side_effect = [iter([(answer, None)]) for answer in answers]
        await asyncio.to_thread(real.chat, text)
        play(real)
        return " ".join(real.said)

    def stored(self):
        return chess.store.peek(self.real.chess_key)


@pytest.fixture
def room(isolated, table, monkeypatch):  # noqa: F811
    """run(body): body(room) with the page's server and the robot in one event loop."""
    for name in ("_robots", "_tables", "_looking", "_taps"):
        monkeypatch.setattr(chess_board, name, {})
    monkeypatch.setattr(chess_board, "_tasks", set())
    monkeypatch.setattr(chess_board, "PAUSE", 0.05)
    monkeypatch.setattr(chess_board, "AGAIN", 0.05)
    monkeypatch.setattr(chess_board, "RETRY", (0.05, 0.1))
    monkeypatch.setattr(chess_view, "_files", {})
    monkeypatch.setattr(chess_view, "_asking", {})
    monkeypatch.setattr(routes, "pending_lookups", set())
    board.hub.boards["robot"] = table.board

    def run(body, *, awake=True, scopes=None, config=None):
        async def main():
            app = web.Application()
            routes.register(app, scopes, table.real.config if config is None else config)
            table.real.loop = asyncio.get_running_loop()
            if awake:
                chess_board.arrived(table.real)
            async with TestClient(TestServer(app)) as http:
                await body(Room(table, http, scopes))
                for task in tuple(chess_board._tasks):
                    task.cancel()
        asyncio.run(main())
    run.table, run.real, run.service = table, table.real, table.service
    return run


async def start(room, *plays, resume=0):
    room.service.plays[:] = plays
    page = await room.open(resume)
    assert has(await room.say("Sakkozzunk!"), "chess.start.white")
    await page.until(lambda op: op and op["n"] == 0)
    return page


# --- The picture ---------------------------------------------------------------------------------------------------------

def test_a_spoken_game_is_seen_and_the_childs_move_comes_first(room):
    async def body(r):
        page = await start(r, "e7e5")
        op = page.chess
        assert op == dict(op="chess", id="chess", n=0, fen=position(())["fen"], pos=chess_board._mark(r.stored(), position(())), last=None, check=False, side="w", legal=[m["uci"] for m in position(())["legal"]], note="")
        assert list(page.scene.items) == ["chess"]
        page.frames.clear()
        assert "e5-re" in await r.say("Gyalog e négy!")
        await page.until(lambda op: op["n"] == 2)
        first, second = (f["ops"][1] for f in page.frames)
        assert (first["n"], first["last"], first["legal"], first["fen"]) == (1, "e2e4", None, position(("e2e4",))["fen"])
        assert (second["last"], second["fen"]) == ("e7e5", position(("e2e4", "e7e5"))["fen"]) and "g1f3" in second["legal"]
        assert has(await r.say("Hagyjuk abba!"), "chess.stop")
        await page.until(lambda op: op is None)
    room(body)


def test_a_drawing_only_on_request_and_the_game_comes_back(room):
    async def body(r):
        page = await start(r)
        drawing = [{"op": "text", "id": "t", "text": "Cica"}]
        assert r.board.publish(r.board.turn, r.board.redraw(r.board.turn, drawing), owner=r.board.owner) == "queued"
        await page.until(lambda op: op is None)
        assert list(page.scene.items) == ["t"]
        await r.say("Hol tartunk?")
        await page.until(lambda op: op and op["n"] == 0)
        assert board_offer.scene(r.real) is None
    room(body)


def test_the_picture_is_checked():
    good = dict(op="chess", id="chess", n=0, fen=position(())["fen"], pos="0123456789ab", last=None, check=False, side="w", legal=["e2e4"], note="")
    Scene().apply([good])
    for wrong in (dict(n=-1), dict(n=True), dict(n=601), dict(fen="x"), dict(pos="0123"), dict(pos=1), dict(last="e9e4"), dict(check=1), dict(side="x"), dict(legal=["e2"]), dict(legal="e2e4"),
                  dict(note="x" * 201), dict(note=None), dict(more=1)):
        with pytest.raises(Invalid):
            Scene().apply([{**good, **wrong}])
    with pytest.raises(Invalid):
        Scene().apply([good, dict(op="text", id="t", text="Szia")])


def test_two_hundred_half_moves_stay_within_the_limits(room):
    """Knights go there and back. The board's own limits stay; only the time between the moves is left out."""
    line = "g1f3 g8f6 f3g1 f6g8".split()

    async def body(r):
        r.service.repeats = 4
        page = await start(r, *line[1::2] * 50)
        for n in range(0, 200, 2):
            r.board.times.clear(), next(iter(r.board.viewers)).taps.clear(), r.board.taps.clear()
            await page.tap(line[n % 4])
            await page.until(lambda op: op["n"] == n + 2)
            assert r.board.seq <= 120 and r.board.log_bytes <= 512 * 1024
        assert len(r.stored().moves) == 200
        assert len({frame["session"] for frame in page.frames}) > 2
        await page.ws.close()
        other = await r.open(resume=r.board.seq)  # A page that comes back.
        await other.until(lambda op: op and op["n"] == 200)
    room(body)


# --- Taps ----------------------------------------------------------------------------------------------------------------

def test_a_tap_is_played_and_only_the_robots_move_is_said(room, monkeypatch, caplog):
    said = []

    async def unasked(conn_, text, heard, scene=None, begins=None):
        said.append(text)
    monkeypatch.setattr(routines, "unasked", unasked)
    caplog.set_level(logging.DEBUG)

    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        page.frames.clear()
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        assert [f["ops"][1]["n"] for f in page.frames] == [1, 2] and page.chess["note"] == ""
        assert r.stored().moves == ("e2e4", "e7e5") and r.stored().heard and moves(r.table) == "e2e4 e7e5"
        for _ in range(50):
            if getattr(r.real, "chess_say", None):
                break
            await asyncio.sleep(0.01)
        r.real.client_is_speaking = True  # What it is saying is not cut off.
        await chess_board.check(r.real, False)
        assert not said
        r.real.client_is_speaking = False
        r.real._pending_riddle = None
        r.real._history_turn = None
        await chess_board.check(r.real, True)  # The child speaks.
        assert not said
        await chess_board.check(r.real, False)
        await chess_board.check(r.real, False)
        assert len(said) == 1 and "e5-re" in said[0] and "e4" not in said[0]
        assert "c6-ra" in await r.say("vezér h öt", "-") and stored(r.table)["moves"] == "e2e4 e7e5 d1h5 b8c6"  # The voice goes on from there.
        token = await links.token("robot")
        await page.ws.close()
        await asyncio.sleep(0.05)
        text = "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("core"))  # aiohttp's own lines leave out /board/ in the server.
        assert "1 taps" in text and token not in text and "e2e4" not in text
    room(body)


def test_what_does_not_fit_is_answered_with_the_stored_game(room):
    async def body(r):
        page = await start(r, "e7e5")
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        await page.quiet()
        before, viewer = r.stored(), next(iter(r.board.viewers))
        for uci, n in (("d2d4", 0), ("e4e6", 2), ("e7e5", 2), ("g1f3", 3), ("g1f3", 600)):  # Stale, illegal, the robot's piece, from the future.
            viewer.taps.clear()
            seen = len(page.frames)
            await page.tap(uci, n)
            await page.next()
            assert len(page.frames) == seen + 1 and page.frames[-1] == page.frames[-2] and page.chess["n"] == 2, uci
        assert r.stored() is before
    room(body)


def test_the_stored_game_decides_and_not_the_picture(room):
    """The picture still offers a move, but the game has gone on: another connection was faster."""
    async def body(r):
        page = await start(r)
        key, before = r.real.chess_key, r.stored()
        chess.store.swap(key, before, chess.replace(before, moves=("e2e4", "e7e5")))
        await page.tap("d2d4")
        await page.until(lambda op: op["n"] == 2)
        assert r.stored().moves == ("e2e4", "e7e5") and not [a for a in r.service.asked if a[0] == "move"]
    room(body)


def test_no_tap_in_the_robots_turn(room):
    async def body(r):
        page = await start(r, "e7e5")
        go = asyncio.Event()
        loop = asyncio.get_running_loop()

        def wait(what):
            if what == "move":
                asyncio.run_coroutine_threadsafe(go.wait(), loop).result(5)
        r.service.before = wait
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 1)
        assert page.chess["legal"] is None
        await page.tap("d2d4", 1)
        await page.next()
        assert page.chess["n"] == 1 and page.frames[-1] == page.frames[-2]
        go.set()
        await page.until(lambda op: op["n"] == 2)
        assert r.stored().moves == ("e2e4", "e7e5")
    room(body)


def test_a_flood_closes_the_socket(room):
    async def body(r):
        page = await start(r)
        for _ in range(3):
            await page.tap("e2e5")
        while isinstance(code := await page.next(), dict):
            pass
        assert code == 4008 and r.stored().moves == ()
    room(body)


async def pause(s):
    await asyncio.to_thread(threading.Event().wait, s)


def test_more_pages_and_new_sockets_get_no_more_taps(room, monkeypatch):
    """The limit belongs to the board. A page that did nothing wrong keeps its socket, and what is refused costs no work."""
    tried = []

    async def tap(place, target, viewer, *rest):  # A move that is refused by the worker, so that the picture stays.
        tried.append(viewer)
        chess_board._taps.pop(place, None)
        chess_board._answer(target, viewer)
    monkeypatch.setattr(chess_board, "_tap", tap)

    async def body(r):
        pages = [await start(r), await r.open(), await r.open()]
        for page in pages[1:]:
            await page.until(lambda op: op and op["n"] == 0)
        for page in pages * 2:
            await page.tap("e2e4")
            await pause(0.02)
        assert len(tried) == 2 and len(r.board.viewers) == 3
        for page in pages[1:]:
            await page.ws.close()
        await pause(0.05)
        asked = len(r.service.asked)
        since = time.monotonic()
        for _ in range(7):  # The board lets ten pages in a minute ask for its picture.
            page = await r.open()
            await page.until(lambda op: op and op["n"] == 0)
            await page.tap("e2e4"), await page.tap("e2e4")
            await pause(0.01)
            await page.ws.close()
        assert len(tried) <= 4 + 2 * (time.monotonic() - since) and len(r.service.asked) - asked <= 7  # Only what each new page asks for itself.
    room(body)


def test_the_next_tap_may_come_as_soon_as_the_answer_is_seen(room, monkeypatch):
    """What the server still does for the last tap, here a slow disk, refuses nothing."""
    save, slow = chess.save, []

    def slowly(conn_):
        slow.append(1), time.sleep(0.4), save(conn_)

    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        monkeypatch.setattr(chess, "save", slowly)
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        await page.tap("g1f3")
        await page.until(lambda op: op["n"] == 4)
        assert r.stored().moves == ("e2e4", "e7e5", "g1f3", "b8c6") and slow
        await pause(0.9)
        assert not chess_board._taps
    room(body)


def test_the_taps_of_a_minute(room, monkeypatch):
    clock, real = [1000.0], time.monotonic
    monkeypatch.setattr(board, "time", NS(monotonic=lambda: clock[0] + real(), time=time.time))
    limit = board.Rate(2, 30)
    assert sum([limit.allow() for _ in range(5)]) == 2
    for _ in range(40):
        clock[0] += 1.1
        limit.allow()
    assert len(limit) == 30 and not limit.allow()
    clock[0] += 30
    assert limit.allow()

    async def body(r):
        page = await start(r)
        while r.board.taps.allow() or len(r.board.taps) < 30:
            clock[0] += 1.1
        r.board.renew(), r.board.reset(r.board.owner)  # A new session gives no new taps.
        await r.say("Hol tartunk?")
        await page.until(lambda op: op is None)
        await page.until(lambda op: op and op["n"] == 0)
        clock[0] += 1.1
        await page.tap("e2e4")
        await page.next()  # Refused, and the board there is free again.
        assert r.stored().moves == () and len(r.board.viewers) == 1
        clock[0] += 60
        r.service.plays[:] = ["e7e5"]
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
    room(body)


def test_what_never_fits_takes_nothing_from_the_others_and_is_not_answered_for_ever(room, monkeypatch):
    clock, real = [1000.0], time.monotonic
    monkeypatch.setattr(board, "time", NS(monotonic=lambda: clock[0] + real(), time=time.time))

    async def body(r):
        page, noisy = await start(r, "e7e5"), await r.open()
        await noisy.until(lambda op: op and op["n"] == 0)
        seen, asked, r.board.answers.minute = len(noisy.frames), len(r.service.asked), 10
        for _ in range(61):
            clock[0] += 0.9
            await noisy.tap("e2e5")
            await pause(0.005)
        while isinstance(code := await noisy.next(), dict):
            pass
        assert code == 4008 and len(noisy.frames) - seen <= 11 and len(r.service.asked) == asked
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
    room(body)


def test_the_same_number_of_moves_but_another_position(room):
    async def body(r):
        page = await start(r, "e7e5")
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        old = page.chess["pos"]
        assert has(await r.say("Visszavonom!"), "chess.undo.two")
        r.service.plays[:] = ["d7d5"]
        await r.say("Gyalog d négy!", "-")
        await page.until(lambda op: op["last"] == "d7d5")
        r.service.plays[:] = ["b8c6"]
        assert "g1f3" in page.chess["legal"] and page.chess["n"] == 2
        await page.tap("g1f3", pos=old)
        await page.next()
        assert r.stored().moves == ("d2d4", "d7d5")
        # The picture is behind the stored game: the worker compares, too.
        r.service.plays[:] = ["b8c6"]
        before = r.stored()
        r.board.taps.clear()
        chess.store.swap(r.real.chess_key, before, chess.replace(before, moves=("e2e4", "e7e5")))
        next(iter(r.board.viewers)).taps.clear()
        await page.tap("g1f3")
        await page.until(lambda op: op["last"] == "e7e5")
        assert r.stored().moves == ("e2e4", "e7e5")
    room(body)


def test_a_socket_without_a_picture_cannot_play(room):
    async def body(r):
        page = await start(r, "e7e5")
        ws = await r.http.ws_connect(f"/board/{await links.token('robot')}/live")  # It never asks for the picture.
        await Page(ws).tap("e2e4", 0, page.chess["pos"])
        await pause(0.2)
        assert r.stored().moves == () and not r.board.taps
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
    room(body)


def test_the_picture_of_a_new_session_or_sent_again_can_be_tapped(room):
    async def body(r):
        page = await start(r, "e7e5", "b8c6")
        await page.tap("e2e5")
        await page.next()  # Sent again.
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        r.board.seq = board.RENEW
        await r.say("Hagyjuk abba!"), await r.say("Folytassuk a sakkot!")
        session = page.session
        await page.until(lambda op: op is None)
        await page.until(lambda op: op and op["n"] == 2)
        assert page.session != session
        r.board.taps.clear(), next(iter(r.board.viewers)).taps.clear()
        await page.tap("d1h5")
        await page.until(lambda op: op["n"] == 4)
    room(body)


def test_a_new_session_of_the_board_waits_for_its_second(room):
    async def body(r):
        page = await start(r, "e7e5")
        session, r.board.seq = r.board.session, 60
        r.board.times.extend([time.monotonic()] * 4)
        await r.say("Hagyjuk abba!")
        await pause(0.2)
        assert r.board.session == session and r.board.scene.items  # It waits.
        r.board.times.clear()
        await page.until(lambda op: op is None)
        assert r.board.session != session and r.board.seq == 1
    room(body)


def test_slow_work_of_others_does_not_hold_up_a_tap(room):
    """Judging and looking run elsewhere, and one household has only its share of the workers that play taps."""
    gate, foreign = threading.Event(), [(f"d{n}", ("key", "other", "p")) for n in range(12)]

    async def body(r):
        page = await start(r, "e7e5")
        slow = [asyncio.create_task(chess_board._in(pool, place, gate.wait, 5)) for place in foreign for pool in (chess_board._players, chess_board._workers)]
        slow += [asyncio.wrap_future(chess_board._judges.submit(gate.wait, 5)) for _ in range(4)]
        try:
            await pause(0.05)
            since = time.monotonic()
            await page.tap("e2e4")
            await page.until(lambda op: op["n"] == 2)
            assert time.monotonic() - since < 1.5
        finally:
            gate.set()
            await asyncio.gather(*slow)
    room(body)


def test_one_look_at_a_time(room, monkeypatch):
    busy, most, times, gate = [0], [0], [0], threading.Event()

    def stored_(place, find):
        busy[0] += 1
        times[0] += 1
        most[0] = max(most[0], busy[0])
        gate.wait(0.1)
        busy[0] -= 1
        return None
    monkeypatch.setattr(chess_board, "_stored", stored_)

    async def body(r):
        await r.open()
        place = chess_board.place_of(r.real)
        for _ in range(20):
            chess_board.look(place, lambda: r.real)
            await asyncio.sleep(0.01)
        await pause(0.4)
        assert most[0] == 1 and 1 < times[0] < 8 and chess_board._looking[place].task.done()
    room(body)


def test_a_promotion(room):
    async def body(r):
        page = await start(r)
        chess.store.swap(r.real.chess_key, r.stored(), chess.replace(r.stored(), moves=tuple(PROMOTION.split())))
        await r.say("Hol tartunk?")
        await page.until(lambda op: op["n"] == 8)
        assert "b7a8q" in page.chess["legal"]
        await page.tap("b7a8", 8)  # Without the piece it is no move.
        await page.next()
        assert page.chess["n"] == 8 and len(r.stored().moves) == 8
        viewer = next(iter(r.board.viewers))
        viewer.taps.clear()
        r.service.plays[:] = [REPLY]
        await page.tap("b7a8n")
        await page.until(lambda op: op["n"] == 10)
        assert r.stored().moves[-2:] == ("b7a8n", REPLY) and page.chess["fen"].startswith("N")
    room(body)


def test_the_mate_is_tapped(room, monkeypatch):
    said = []

    async def unasked(conn_, text, heard, scene=None, begins=None):
        said.append(text)
    monkeypatch.setattr(routines, "unasked", unasked)

    async def body(r):
        page = await start(r)
        chess.store.swap(r.real.chess_key, r.stored(), chess.replace(r.stored(), moves=tuple("e2e4 e7e5 d1h5 b8c6 f1c4 g8f6".split())))
        await r.say("Hol tartunk?")
        await page.until(lambda op: op["n"] == 6)
        await page.tap("h5f7")
        await page.until(lambda op: op["n"] == 7)
        assert page.chess["legal"] is None and page.chess["check"] and r.stored().result == "won"
        await page.quiet()
        r.real._pending_riddle = None
        await chess_board.check(r.real, False)
        assert has(said[0], "chess.won") and has(said[0], "game.again")
        assert has(await r.say("Igen!"), "chess.start.white")
        await page.until(lambda op: op["n"] == 0 and op["legal"])
    room(body)


def test_a_tap_and_a_spoken_move_at_the_same_moment(room):
    async def body(r):
        page = await start(r, "e7e5", "e7e5")
        r.service.before = lambda what: threading.Event().wait(0.3 if what == "move" else 0)
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 1)
        await r.say("Gyalog e négy!", "-")
        await page.until(lambda op: op["n"] == 2)
        assert r.stored().moves == ("e2e4", "e7e5") and len(r.stored().moves) == page.chess["n"]
        assert stored(r.table)["moves"] == "e2e4 e7e5"
    room(body)


def test_two_tablets(room):
    async def body(r):
        page = await start(r, "e7e5", "d7d5")
        other = await r.open()
        await other.until(lambda op: op and op["n"] == 0)
        await asyncio.gather(page.tap("e2e4"), other.tap("d2d4"))
        await asyncio.gather(page.until(lambda op: op["n"] == 2), other.until(lambda op: op["n"] == 2))
        await asyncio.sleep(0.2)
        assert len(r.stored().moves) == 2 and page.chess["fen"] == other.chess["fen"] and page.chess["last"] == r.stored().moves[-1]
    room(body)


@pytest.mark.parametrize("what", ["move", "position"])
def test_the_service_goes_away(room, what):
    async def body(r):
        page = await start(r, "e7e5")
        r.service.down[what] = True
        await page.tap("e2e4")
        if what == "move":
            await page.until(lambda op: op["n"] == 1)  # A position the game was in for a moment; it is taken back.
        await page.until(lambda op: op["n"] == 0 and op["legal"])
        await pause(0.1)  # The picture may come before the claim is given back.
        assert r.stored().moves == () and not chess.store.claimed(r.real.chess_key)
        r.service.down.clear()
        next(iter(r.board.viewers)).taps.clear()
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
    room(body)


def test_a_lesson_or_another_game_is_open(room):
    async def body(r):
        page = await start(r)
        r.real.lesson = NS()
        await chess_board.check(r.real, False)
        await page.until(lambda op: op["legal"] is None)
        await page.tap("e2e4")
        await page.next()
        assert r.stored().moves == ()
        r.real.lesson = None
        await chess_board.check(r.real, False)
        await page.until(lambda op: op["legal"])
    room(body)


# --- Asleep, back again, restarted ---------------------------------------------------------------------------------------

def test_the_robot_sleeps_and_the_game_goes_on(room):
    async def body(r):
        page = await start(r, "e7e5")
        chess_board.gone(r.real)
        r.real.said.clear()
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        assert "e5-re" in page.chess["note"] and stored(r.table)["moves"] == "e2e4 e7e5"
        assert not r.real.said and not getattr(r.real, "chess_say", None)
        # It wakes up: its board is cleared, and the game is there again.
        r.board.reset("new")
        chess_board.arrived(r.real)
        await page.until(lambda op: op is None or op["n"] == 2)
        await page.until(lambda op: op and op["n"] == 2)
    room(body)


def test_after_a_restart_the_page_brings_the_game_back(room):
    async def body(r):
        page = await start(r, "e7e5")
        await page.tap("e2e4")
        await page.until(lambda op: op["n"] == 2)
        await page.ws.close()
        await asyncio.sleep(0.05)
        chess.store = chess.Store()
        chess_board._tables.clear(), chess_board._robots.clear(), board.hub.boards.clear()
        r.service.down["position"] = 3
        other = await r.open()
        await other.until(lambda op: op and op["n"] == 2)
        r.service.plays[:] = ["b8c6"]
        await other.tap("d1h5")
        await other.until(lambda op: op["n"] == 4)
        assert stored(r.table)["moves"] == "e2e4 e7e5 d1h5 b8c6"
    room(body)


def test_a_page_that_comes_back_gets_the_last_position(room):
    async def body(r):
        page = await start(r, "e7e5")
        await page.ws.close()
        await r.say("Gyalog e négy!")
        other = await r.open()
        await other.until(lambda op: op and op["n"] == 2)
        await other.quiet()
    room(body)


# --- Who may tap ---------------------------------------------------------------------------------------------------------

def test_a_changed_link_ends_a_tap_on_its_way(room):
    async def body(r):
        page = await start(r, "e7e5")
        loop = asyncio.get_running_loop()

        async def rotate():
            await links.token("robot", rotate=True)

        def wait(what):
            if what == "move":
                asyncio.run_coroutine_threadsafe(rotate(), loop).result(5)
        r.service.before = wait
        token = await links.token("robot")
        await page.tap("e2e4")
        while isinstance(code := await page.next(), dict):
            pass
        await asyncio.to_thread(chess.store.load, r.real.chess_key)  # Waits for the claim.
        assert code == 4001 and r.stored().moves == () and not chess.store.claimed(r.real.chess_key)
        assert (await r.http.get(f"/board/{token}")).status == 404
    room(body)


def test_robots_of_two_households_never_meet(room, tmp_path):
    """A page plays only in the game of the robot in its link, and not at all after that robot has moved."""
    data = {"devices": {"a": {"household": "one"}}, "households": {"one": {}, "two": {}}, "profiles": {}}
    config = {"_households": data, "chess": {"url": room.service.url}}
    scopes = ScopeRegistry(config, tmp_path / "data", tmp_path / "tmp")
    data["devices"]["b"] = {"household": "two", "grants": ["board_show"]}
    keys = {}
    for device in "ab":
        scope = scopes.resolve_robot(device)
        key = keys[device] = chess._key(NS(device_id=device, scope=scope))
        chess.store.load(key)
        assert chess.store.swap(key, None, chess.Match(moved=time.time()))

    async def body(r):
        async def open_(device):
            token = await links.token(device, scopes=scopes, scope=scopes.resolve_robot(device))
            ws = await r.http.ws_connect(f"/board/{token}/live")
            await ws.send_str('{"v":1,"resume":0}')
            return Page(ws)
        a, b = await open_("a"), await open_("b")
        for page in (a, b):
            await page.until(lambda op: op and op["n"] == 0)
        r.service.plays[:] = ["e7e5"]
        await a.tap("e2e4")
        await a.until(lambda op: op["n"] == 2)
        await b.quiet()
        assert keys["a"][1] != keys["b"][1] and chess.store.peek(keys["b"]).moves == () and b.chess["n"] == 0
        data["devices"]["b"]["household"] = "one"
        await b.tap("e2e4")
        while isinstance(code := await b.next(), dict):
            if len(b.frames) > 6:
                break
        await asyncio.sleep(0.1)
        assert chess.store.peek(keys["b"]).moves == ()
        assert chess_board.seat(("b", ("x", "two", "")), scopes, config) is None and code
    room(body, awake=False, scopes=scopes, config=config)


def test_the_page_may_send_nothing_else(room):
    good = '{"v":1,"tap":"e2e4","n":3,"pos":"0123456789ab"}'
    assert routes.control(good, taps=True) == ("tap", ("e2e4", 3, "0123456789ab")) and routes.control(good) is None
    for old, new in (('"n":3,', ""), (',"pos":"0123456789ab"', ""), (":3", ":-1"), (":3", ":true"), (":3", ":601"), ("e2e4", "e2e4k"), ("e2e4", "e2e4\\n"), ('"e2e4"', '["e2e4"]'),
                     ("}", ',"x":1}'), ('"n":3', '"n":3,"n":3'), ('"v":1', '"v":2'), ("abcd"[:2], "AB"), ("0123456789ab", "0123456789abc"), ('"0123456789ab"', "1")):
        assert old in good and routes.control(good.replace(old, new), taps=True) is None, new
    for bad in ('{"v":1,"undo":1}', '{"v":1,"say":"Szia"}'):
        assert routes.control(bad, taps=True) is None, bad


def test_the_model_cannot_draw_a_position(room):
    plugin = importlib.import_module("plugins_func.functions.board_show")
    ops = [{"op": "clear"}, dict(op="chess", id="chess", n=0, fen=position(())["fen"], pos="0123456789ab", last=None, check=False, side="w", legal=["e2e4"], note="")]

    async def body(r):
        await r.open()
        await asyncio.sleep(0.05)
        r.real.sentence_id = "s"
        answer = plugin.board_show(r.real, ops)
        answer = await answer if asyncio.iscoroutine(answer) else answer
        assert "invalid" in str(answer.result) and "chess" not in r.board.scene.items
        await r.say("Sakkozzunk!")
        await asyncio.sleep(0.1)
        assert chess_board.shown(r.real) and "Call board_show only if" in state.block(r.real)
        r.real.sentence_id = "s2"
        answer = plugin.board_show(r.real, [{"op": "text", "id": "t", "text": "e4"}])
        answer = await answer if asyncio.iscoroutine(answer) else answer
        assert "not shown" in str(answer.result) and list(r.board.scene.items) == ["chess"]
    room(body)


# --- Without a chess service, and the files of the view ------------------------------------------------------------------

def test_without_an_address_the_page_is_as_before(room):
    async def body(r):
        token = await links.token("robot")
        page = await r.http.get(f"/board/{token}")
        assert page.status == 200 and "frame-src 'self'" in page.headers["Content-Security-Policy"]  # Ready for a service that comes later.
        assert (await r.http.get("/board/chess/view.js")).status == 404
        tablet = await r.open()
        await tablet.ws.send_str('{"v":1,"tap":"e2e4","n":0,"pos":"0123456789ab"}')
        while isinstance(code := await tablet.next(), dict):
            pass
        assert code == 1000 and not r.service.asked and not r.service.fetched
    del room.real.config["chess"]
    room(body)


def test_the_view(room):
    async def body(r):
        page = await r.http.get(f"/board/{await links.token('robot')}")
        policy = page.headers["Content-Security-Policy"]
        assert "frame-src 'self'" in policy and "frame-ancestors 'none'" in policy and page.headers["Referrer-Policy"] == "no-referrer"
        for path, kind, asked in (("", "text/html", ""), ("?origin=http://x", "text/html", ""), ("view.js", "text/javascript", "view.js"),
                                  ("pieces/wK.svg", "image/svg+xml", "pieces/wK.svg")):
            for _ in range(2):
                answer = await r.http.get(f"/board/chess/{path}")
                assert answer.status == 200 and answer.content_type == kind and (await answer.read()) == f"view: {asked}".encode()
            policy = answer.headers["Content-Security-Policy"]
            assert policy.startswith("sandbox allow-scripts;") and "frame-ancestors 'self'" in policy and "allow-same-origin" not in policy
            assert "Cross-Origin-Resource-Policy" not in answer.headers and answer.headers["X-Content-Type-Options"] == "nosniff"
        assert r.service.fetched == ["/view/", "/view/view.js", "/view/pieces/wK.svg"]  # Once each, and nothing of the page's address.
        for name in ("files.json", "../position", "%2e%2e/position", "pieces/xx.svg", "index.htm", "view.js/", "//example.org/"):
            assert (await r.http.get(f"/board/chess/{name}")).status == 404, name
        assert len(r.service.fetched) == 3
    room(body)


@pytest.mark.parametrize("answer", [
    (302, {"Location": "/position"}, b""), (200, {}, b"x" * (2 * 1024 * 1024 + 1)), (200, {"Content-Encoding": "gzip"}, b"x"), (500, {}, b"no")])
def test_a_file_that_is_not_passed_on(room, answer):
    async def body(r):
        r.service.files["view.js"] = answer
        assert (await r.http.get("/board/chess/view.js")).status == 503 and r.service.fetched == ["/view/view.js"]
        assert (await r.http.get("/board/chess/view.js")).status == 503 and r.service.fetched == ["/view/view.js"]  # Not asked at once again.
    room(body)


def test_a_file_is_loaded_once_for_all_who_wait(room):
    async def body(r):
        gate, load = threading.Event(), chess_view._fetch

        def slow(*wanted):
            gate.wait(5)
            return load(*wanted)
        with patch.object(chess_view, "_fetch", slow):
            waiting = [asyncio.create_task(chess_view.file(r.service.url, "view.js")) for _ in range(3)]
            await pause(0.05)
            waiting[0].cancel()
            await pause(0.05)
            gate.set()
            assert await asyncio.gather(*waiting[1:]) == [b"view: view.js"] * 2 and waiting[0].cancelled()
        assert r.service.fetched == ["/view/view.js"]
    room(body)


def test_an_old_file_is_better_than_none(room, monkeypatch):
    async def body(r):
        assert (await r.http.get("/board/chess/view.js")).status == 200
        monkeypatch.setattr(chess_view, "FRESH", 0)
        r.service.files.clear()
        assert (await r.http.get("/board/chess/view.js")).status == 200 and len(r.service.fetched) == 2
    room(body)


# --- Facts ---------------------------------------------------------------------------------------------------------------

def test_the_model_gets_facts_only_for_talk(table):  # noqa: F811
    begin(table, "e7e5")
    table("Gyalog e négy!")
    assert not [a for a in table.service.asked if a[0] == "facts"]
    table("Szerinted ki áll jobban?", "Te vagy jobban.")
    sent = json.dumps(table.real.llm.response_with_functions.call_args.args[1], ensure_ascii=False)
    for words in ("white 39, black 36, white is ahead by 3", "white queen h5 by knight f6, in danger", "black pawn e5 by queen h5, defended by knight c6", "queen h5 takes pawn e5"):
        assert words in sent, words
    assert "knight c3" not in sent and "Never read the board yourself" in sent


def test_without_facts_the_model_is_told_so(table):  # noqa: F811
    begin(table)
    table.service.down["facts"] = True
    table("Szerinted ki áll jobban?", "Most nem tudom megnézni a táblát.")
    text = state.block(table.real)
    assert '"facts": null' in text or "'facts': None" in text
    assert "cannot look at the board" in text


def test_facts_of_another_shape_are_no_facts(table):  # noqa: F811
    begin(table)
    table.service.found = {**FACTS, "pieces": [{"piece": "q"}]}
    table("Szerinted ki áll jobban?", "Nem tudom.")
    assert table.real.chess_facts[1] is None


def test_a_game_that_waited_begins_on_the_page_that_opens(room, monkeypatch):
    """The announcement goes through the real unasked(); only the voice is missing."""
    async def speak(real, text, prepare):
        real.sentence_id, real.client_abort = "own", False
        prepare("own")
        real._finish_riddle_start("own", heard=True)
        said.append(text)
    said = []
    monkeypatch.setattr(routines.follow_up, "speak", speak)

    async def body(room):
        await links.token("robot")
        room.service.plays[:] = ["e7e5"]
        assert has(await room.say("Sakkozzunk!"), "board.need.chess") and room.real.active_riddle is None
        await board_offer.check(room.real, False)
        assert not said
        page = await room.open()
        while not board.hub.connected("robot"):
            await asyncio.sleep(0.01)
        room.real.client_have_voice = room.real.client_is_speaking = False
        room.real._history_turn = None
        await board_offer.check(room.real, False)
        assert has(said[0], "chess.start.white")
        await page.until(lambda op: op and op["n"] == 0 and op["legal"])
        await page.ws.send_str('{"v":1,"seen":0}')  # Out of sight, it still follows the game.
        while board.hub.connected("robot"):
            await asyncio.sleep(0.01)
        assert "e5-re" in await room.say("Gyalog e négy!", "-")
        await page.until(lambda op: op and op["n"] == 2)
    room(body)
