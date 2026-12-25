"""Routines and timers. No provider, robot or network; time is set by the test."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from core.admin import kids as admin
from core.board.validation import Invalid, Scene
from core.kids import boards, games, library, lines, routines
from core.utils import follow_up
from tests.test_board_tool import robot, tool  # noqa: F401 (fixtures)
from tests.test_kids_modes import ask, checked, conn, live, play, shown  # noqa: F401 (fixtures)

ALL = library._load(library.KINDS["routine"])["items"]


@pytest.fixture(autouse=True)
def clock(monkeypatch, checked):  # noqa: F811
    checked("routine", ALL)
    monkeypatch.setattr(routines, "_desks", {})
    time = NS(t=1_000_000.0)
    monkeypatch.setattr(routines, "now", lambda: time.t)
    return time


@pytest.fixture
def viewer():
    with patch.object(boards, "connected", return_value=True):
        yield


def say(conn, text):  # noqa: F811
    """The child speaks, and the robot starts to say the answer."""
    plan = ask(conn, text)
    if plan.routine and plan.routine.apply:
        plan.routine.apply()
    return plan.move.text if plan.routine else None


def listen(conn, heard=True, **state):  # noqa: F811
    """One silent microphone frame. What the robot says by itself, if anything. heard=False: no sound of it got out."""
    vars(conn).update(dict(dict(tts=Mock(), sentence_id=getattr(conn, "sentence_id", ""), client_abort=False, client_is_speaking=False, _history_turn=None, _pending_riddle=None, last_activity_time=0,
                                _turn_lock=Mock(__enter__=Mock(), __exit__=Mock())), **state))
    said = []

    async def speak(_, text, prepare):
        said.append(text)
        conn.sentence_id = "x"
        prepare("x")
        conn._pending_riddle, apply = None, conn._pending_riddle
        if heard:
            apply()
    with patch.object(follow_up, "speak", speak):
        asyncio.run(routines.check(conn, False))
    return said[0] if said else None


@pytest.mark.parametrize("text, seconds, label", [
    ("Állíts be egy ötperces időzítőt!", 300, ""), ("Indíts két perces időzítőt", 120, ""), ("Szólj tíz perc múlva!", 600, ""), ("Mérj másfél percet!", 90, ""), ("Mérj nekem két percet, légy szíves!", 120, ""), ("Mérj nekem öt percet!", 300, ""),
    ("Légyszi, mérj két percet nekünk!", 120, ""), ("Mérd a két percet, kérlek!", 120, ""),
    ("Tartsunk tíz perc szünetet!", 600, "szünet"), ("Szólj negyed óra múlva, hogy vegyem ki a sütit!", 900, ""), ("Indíts időzítőt!", 0, ""),
    ("Kérek egy 25 perces időzítőt.", 1500, ""), ("Számolj vissza harminc másodpercet!", 30, ""), ("Kérek egy fél órás időzítőt!", 1800, "")])
def test_timer_requests(text, seconds, label):
    timer = routines.timer_requested(text)
    assert (timer.seconds, timer.label) == (seconds, label)


@pytest.mark.parametrize("text", ["Öt perc múlva indulunk.", "Mi az az időzítő?", "Ne indíts időzítőt!", "Tíz perc szünet volt a suliban.", "Hány perc egy óra?",
                                  "Mikor jön a busz öt perc múlva?", "Mesélj egy ötperces mesét!", "Öt éves vagyok."])
def test_no_timer(text):
    assert routines.timer_requested(text) is None


@pytest.mark.parametrize("text, kind", [
    ("Mossunk fogat!", "teeth"), ("Megyek fogat mosni.", "teeth"), ("Kezdjük a reggeli rutint!", "morning"), ("Segíts az esti készülődésben!", "evening"),
    ("Rakjunk rendet!", "tidy"), ("Pakoljuk be az iskolatáskát!", "bag"), ("Jöhet az esti rutin!", "evening"), ("Nem akarok fogat mosni!", None),
    ("Már mostam fogat.", None), ("Miért kell fogat mosni?", None), ("Tegnap rendrakás volt az oviban.", None)])
def test_routine_requests(text, kind):
    assert routines.requested(text) == kind


def test_routine_is_ticked_off_and_survives_sleep(conn, clock):  # noqa: F811
    assert "mondd: kész" in say(conn, "Kezdjük a reggeli rutint!")
    item = routines.desk_of(conn).item
    assert item["band"] == "4-6" and say(conn, "Még nem vagyok kész") == "Rendben, ráérünk. Szólj, ha kész!"
    assert item["steps"][1]["say"] in say(conn, "Kész vagyok!")
    assert say(conn, "Mennyi az idő?") is None and say(conn, "Van egy kész rajzom") is None  # Talk goes on as usual.
    clock.t += 600
    conn.session_id = "t"
    assert item["steps"][1]["say"] in say(conn, "Hol tartunk?")
    for step in item["steps"][2:]:
        assert step["say"] in say(conn, "Megvan!")
    assert item["end"] in say(conn, "Kész") and routines.desk_of(conn) is None and say(conn, "Kész") is None
    say(conn, "Kezdjük a reggeli rutint!")
    clock.t += routines.KEEP + 1
    assert say(conn, "Kész") is None


def test_teeth_run_alone_and_return_to_the_morning(conn, clock):  # noqa: F811
    say(conn, "Kezdjük a reggeli rutint!")
    morning = routines.desk_of(conn).item
    while morning["steps"][routines.desk_of(conn).index]["short"] != "Fogmosás":
        say(conn, "Kész")
    say(conn, "Mossunk fogat!")
    teeth = routines.desk_of(conn).item
    say(conn, "Kész")
    timed = sum("seconds" in step for step in teeth["steps"])
    assert timed == 4
    for step in teeth["steps"][2:2 + timed]:
        assert listen(conn) is None
        clock.t += 30
        assert listen(conn, client_is_speaking=True) is None and listen(conn, _history_turn={"sid": "a"}) is None
        assert listen(conn) == step["say"]
    clock.t += 300
    assert listen(conn) is None  # The last steps wait for the child again.
    for _ in teeth["steps"][2 + timed:]:
        say(conn, "Kész")
    said = say(conn, "Kész")
    assert teeth["end"] in said and morning["steps"][4]["say"] in said and routines.desk_of(conn).item is morning


def test_a_timed_step_does_not_go_on_after_sleep(conn, clock):  # noqa: F811
    say(conn, "Mossunk fogat!"), say(conn, "Kész")
    clock.t += 300
    assert listen(conn) is None and routines.desk_of(conn).index == 1
    say(conn, "Kész")
    assert routines.desk_of(conn).index == 2


def test_short_timer_keeps_the_robot_awake_and_speaks(conn, clock):  # noqa: F811
    assert say(conn, "Állíts be két perces időzítőt!") == "Rendben, két perc. Szólok, ha letelt."
    assert listen(conn) is None and conn.last_activity_time == clock.t * 1000
    clock.t += 60
    assert listen(conn) == "Még egy perc." and listen(conn) is None
    assert "hátra" in say(conn, "Mennyi idő van még hátra?")
    clock.t += 60
    assert listen(conn) == "Letelt a két perc!" and listen(conn) is None
    say(conn, "Állíts be egyperces időzítőt!")
    clock.t += 200
    assert listen(conn) == "Közben letelt az egy perc."
    say(conn, "Állíts be egyperces időzítőt!")
    assert "leállítottam" in say(conn, "Állítsd le az időzítőt!") and routines.desk_of(conn) is None


@pytest.mark.parametrize("cut", [dict(client_abort=True), dict(sentence_id="the child's next turn")])
def test_a_cut_off_announcement_is_not_repeated(conn, clock, cut):  # noqa: F811
    say(conn, "Állíts be egyperces időzítőt!")
    clock.t += 60
    assert listen(conn, heard=False) == "Letelt az egy perc!"
    assert listen(conn, **cut) is None and routines.desk_of(conn) is None
    say(conn, "Mossunk fogat!"), say(conn, "Kész")
    clock.t += 30
    assert listen(conn, heard=False)
    clock.t += 11
    assert listen(conn, **cut) is None and routines.desk_of(conn).index == 1 and routines.desk_of(conn).ends == 0


def test_a_silent_voice_cannot_keep_the_robot_awake(conn, clock):  # noqa: F811
    say(conn, "Állíts be egyperces időzítőt!")
    clock.t += 60
    said = []
    for _ in range(60):
        said.append(listen(conn, heard=False))
        assert conn.last_activity_time == 0 or clock.t < 1_000_000 + 60 + routines.LATE
        clock.t += 5
    assert sum(map(bool, said)) == 2 and routines.desk_of(conn) is None


def test_stuck_speaking_state_does_not_keep_the_line_open(conn, clock):  # noqa: F811
    say(conn, "Állíts be egyperces időzítőt!")
    clock.t += 60 + routines.LATE
    assert listen(conn, client_is_speaking=True) is None and conn.last_activity_time == 0


def test_forgotten_robots_are_dropped(conn, clock):  # noqa: F811
    say(conn, "Mossunk fogat!")
    clock.t += routines.KEEP + 1
    say(NS(**dict(vars(conn), device_id="b")), "Mossunk fogat!")
    assert len(routines._desks) == 1


def test_long_timer_needs_a_board(conn, clock):  # noqa: F811
    said = say(conn, "Tartsunk tíz perc szünetet!")
    assert any(line in said for line in lines.catalog()["board.instead.timer"]) and routines.desk_of(conn) is None
    assert "ötperces" in say(conn, "Indíts időzítőt!") and "egy órát" in say(conn, "Állíts be 90 perces időzítőt!")
    with patch.object(boards, "connected", return_value=True), patch.object(boards, "attached", return_value=True), patch.object(boards, "publish") as publish:
        said = say(conn, "Tartsunk tíz perc szünetet!")
        assert "azt is, ha letelt" in said and "alszom" not in said
        listen(conn)
        assert not publish.called and conn.last_activity_time == 0  # The robot may fall asleep.
        routines.leaving(conn)
        assert publish.call_args.args[1][-1] == dict(op="countdown", id="clock", ends=int((clock.t + 600) * 1000), total=600)
        conn.session_id = "after waking"
        listen(conn)
        listen(conn)
        assert publish.call_count == 2


def test_other_robots_and_open_games_are_left_alone(conn, clock):  # noqa: F811
    say(conn, "Kezdjük a reggeli rutint!")
    other = NS(**dict(vars(conn), device_id="b"))
    assert say(other, "Kész") is None and listen(other) is None
    conn.active_riddle = games.TicTacToe()
    assert say(conn, "Kész") is None and "két perc" in say(conn, "Indíts két perces időzítőt!")
    conn.device_id = None
    assert say(conn, "Mossunk fogat!") is None


def test_a_failure_never_stops_the_hearing(conn):  # noqa: F811
    say(conn, "Rakjunk rendet!")
    with patch.object(routines, "_show", side_effect=OSError):
        assert listen(conn) is None


def test_a_routine_ends_an_open_game_and_lesson(conn, clock):  # noqa: F811
    conn.active_riddle, conn.lesson = games.TicTacToe(), NS(ending=True)
    say(conn, "Rakjunk rendet!")
    assert conn.active_riddle is None and conn.lesson is None
    assert routines.desk_of(conn).item["steps"][1]["say"] in say(conn, "Kész")


def test_every_picture_is_valid(clock):
    for item in ALL:
        for index in range(len(item["steps"])):
            desk = routines.Desk(item=item, index=index, ends=clock.t + 5 if "seconds" in item["steps"][index] else 0)
            assert Scene().apply(routines.ops(desk))
        assert Scene().apply(routines._finished(item))
    assert Scene().apply(routines._ended(routines.Timer(60, "", clock.t)))
    for bad in (dict(ends=1.5, total=5), dict(ends=5, total=0), dict(ends="5", total=5)):
        with pytest.raises(Invalid):
            Scene().apply([dict(op="countdown", id="c", **bad)])


def test_reply_shows_the_board_and_keeps_an_open_riddle(live, clock):  # noqa: F811
    real, b = live
    b.subscribe()
    real.active_riddle = riddle = games.TicTacToe()
    real.chat("Állíts be két perces időzítőt!")
    assert "clock" not in b.scene.items and routines.desk_of(real) is None  # Not before it is heard.
    play(real)
    assert b.scene.items["clock"]["ends"] == int((clock.t + 120) * 1000) and real.active_riddle is riddle
    real.active_riddle = None
    real.chat("Rakjunk rendet!")
    play(real)
    assert "👉 Építőjátékok" in shown(b)


def test_admin_lists_routines():
    rows = admin.items(None, dict(mode="routine", band="4-6"))
    assert {r["title"] for r in rows} == {"Reggeli készülődés", "Fogmosás", "Esti készülődés", "Rendrakás"}
    assert any("(30 mp)" in s for r in rows for s in r["steps"])
