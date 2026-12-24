"""Pairing a tablet with the board, the spoken part: the real voice pipeline with a fake voice service, the public routes and a simulated robot."""
import asyncio
import json
import logging
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from loguru import logger

from core.board import hub, pairing, voice
from core.board.links import links
from core import kids
from core.kids import listener, quiz, routines
from core.learning.lesson import Lesson
from core.ota import consent
from core.portal import digest, voice as portal_voice
from core.utils import humor
from tests.test_board_pairing import STORE, code, home, live, move, paired, pausing, post, restarted, robot, server, state, stored, viewers  # noqa: F401
from tests.test_board_routes import isolated  # noqa: F401
from tests.test_portal import run
from tests.test_portal_voice import Conn, FakeSSML, handlers, intent, listen  # noqa: F401
from tests.test_tts_multi import _import

SHOW = ["Mutasd a táblán!", "Mikrobi, mutasd meg a táblán!", "Na, mutasd ezt a táblán, kérlek!", "Mutasd a táblán, köszönöm!"]
WISH = ["Kérek kódot a táblához!", "Csatlakoztasd a táblát!", "Csatlakoztatnám a tabletet", "Mutasd a QR-kódot!", "Szia Mikrobi! Mutasd a QR kódot, légy szíves!", "Mutasd újra a QR-kódot!",
        "Mutasd meg a QR-kódot még egyszer!", "Mutasd a kódot a táblához!", "Mutasd a tábla kódját!", "Kérek egy QR-kódot!", "Kérünk egy új kódot a táblagéphez!", "Kérek új kódot!",
        "Kérek egy új kódot, köszi!", "QR-kódot kérek!", "Kódot kérek a táblához!", "A táblához kérek egy kódot.", "Csatlakoztasd a táblagépünket!", "Csatlakoztass egy új táblát!",
        "Szeretném csatlakoztatni a táblát.", "Szeretnék csatlakoztatni egy tabletet!", "A tabletet szeretném csatlakoztatni.", "Csatlakoztatni szeretném a tabletemet.", "Csatlakozz a tablethez!",
        "Párosítsd a tabletet!", "Akkor csatlakoztassuk a táblát most!", "Új kódot kérek!", "Adj új kódot!"]
REMOVE = ["Válaszd le a táblákat!", "Válassz le minden táblát!", "Válaszd le a táblát!", "Kapcsold le a táblákat!", "Mikrobi, válaszd le a táblákat, kérlek!", "Válassza le a táblákat!",
          "Válaszd le az összes táblát!", "A táblákat válaszd le!", "Válaszd le a tableteket!", "Válaszd le mindenkit a tábláról!", "Nem mi voltunk, válaszd le!", "Nem mi voltunk! Válaszd le a táblákat!",
          "Jaj, nem én voltam, válaszd le gyorsan!", "Nem, válaszd le a táblát most azonnal!", "Nem ismerem, válaszd le mindet!", "Nem mi voltunk, válassz le mindenkit!",
          "Válaszd le a csatlakoztatott táblákat!", "Válasszátok le a táblákat!", "Válaszd le mindegyik táblát!", "Nem tudom, ki volt. Válaszd le a táblákat!",
          "Leválasztanád a táblákat?"]
ORDINARY = ["Mutasd a táblán a cicát!", "Mutasd a cicát a táblán!", "Mutasd a tábláról a cicát!", "Mutasd!", "Mit mutatsz a táblán?", "Ne mutasd a táblán!", "Mutasd a kódot!", "Kérek kódot!",
            "Kérek egy új mesét!", "Kérek egy táblát!", "Kérjük a táblát!", "Kérek egy tábla csokit!", "Mi az a QR-kód?", "Rajzolj egy QR-kódot a táblára!", "Ne csatlakoztasd a táblát!",
            "Csatlakoztasd a hangszórót!", "Csatlakoztasd a táblát az internethez!", "Apa azt mondta: „Csatlakoztasd a táblát!”", "Táblás játék", "A tábla közepe", "Nyisd ki a táblát!",
            "Töröld le a táblát!", "Ne válaszd le a táblákat!", "Válaszd le!", "Válaszd le mindet!", "Kapcsold le a villanyt!", "Kapcsold le!", "Válaszd ki a táblákat!", "Nem mi voltunk.",
            "Nem mi voltunk, kapcsold le!", "Nem jó, válaszd le azt!", "Nem, válaszd le!", "Adj kódot!", "Hogy kell leválasztani a táblát?", "A király azt mondta: válaszd le a táblákat!", "Léptess ki mindenkit!", ""]
SHOWN = "Olvasd be a kódot a képernyőmről"


async def connect(home, device="unit1", section=None, **changes):  # noqa: F811
    conn = Conn(home, home.registry.services_for(home.registry.resolve_robot(device)), {"azure": FakeSSML("azure", {})}, **section or {})
    conn.features[pairing.FEATURE] = True
    vars(conn).update(changes)
    await conn.tts.open_audio_channels(conn)
    return conn


def sent(conn, kind="board_qr"):
    messages = [json.loads(c.args[0]) for c in conn.websocket.send.await_args_list if isinstance(c.args[0], str)]
    return [m for m in messages if m["type"] == kind]


async def frame(conn, voiced=False):
    await portal_voice.check(conn, voiced)
    await voice.check(conn, voiced)


async def silence(conn):
    """Long enough for a notice."""
    await frame(conn)
    conn.board_quiet = getattr(conn, "board_quiet", None) and conn.board_quiet - portal_voice.QUIET
    await frame(conn)


async def written(conn):
    """The frame after the announcement."""
    await frame(conn)
    await conn.board_task


async def ask(home, conn, text):  # noqa: F811
    """What the robot answers, or None when it goes on as today."""
    home.pairings.made.clear()
    with patch.object(listen, "_speak_once") as said:
        handled = await voice.handle(conn, text)
    assert handled == bool(said.called)
    return said.call_args.args[1] if handled else None


# --- Which sentences ---------------------------------------------------------------------------------------------------------

@run
async def test_which_sentences(home):  # noqa: F811
    conn = await connect(home)
    for expected, texts in (("code", SHOW + WISH), ("remove", REMOVE), (None, ORDINARY)):
        for text in texts:
            assert voice._wanted(conn, text) == expected, text
            assert portal_voice._OUT.fullmatch(humor.request_words(text)) is None or text == "Léptess ki mindenkit!"
    conn.board_telling = conn.sentence_id, ()  # Right after the announcement.
    for text in ("Válaszd le!", "Válaszd le őket!", "Válassz le mindenkit!"):
        assert voice._wanted(conn, text) == "remove"
    assert voice._wanted(conn, "Kapcsold le!") is None
    conn.sentence_id = "newer"
    assert voice._wanted(conn, "Válaszd le!") is None
    started = time.monotonic()
    for text in ("nem " * 500, "mutasd a tablan " * 200, "valaszd le " * 200):
        assert voice._wanted(conn, text) is None
    assert time.monotonic() - started < .2
    conn.stop_event.set()


@run
async def test_open_board_needs_an_explicit_wish(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        key = await paired(home, client)
        async with live(client, key):
            await viewers("unit1", 1)
            assert all(voice._wanted(conn, text) is None for text in SHOW) and all(voice._wanted(conn, text) == "code" for text in WISH)
        await viewers("unit1", 0)
        assert voice._wanted(conn, SHOW[0]) == "code"
    conn.stop_event.set()


# --- Nothing without the feature ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("why", ["off", "key", "demo", "firmware"])
@run
async def test_without_it_everything_is_as_before(home, why):  # noqa: F811
    conn = await connect(home)
    await home.pairings.reconcile()
    async with server(home) as client:
        await paired(home, client)
    if why == "off":
        home.registry.pairings = None
    elif why == "key":
        conn.device_key_verified = False
    elif why == "demo":
        conn.scope = None
    else:
        del conn.features[pairing.FEATURE]
    before = set(vars(conn))
    for text in SHOW + WISH + ([] if why == "firmware" else REMOVE):
        assert not await voice.handle(conn, text), text
    if why != "firmware":  # That one still warns, see below.
        await silence(conn)
    assert not conn.websocket.send.await_count and conn.tts.tts_text_queue.empty() and set(vars(conn)) - before <= {"board_quiet"}
    assert len(home.pairings.rows) == 1 and not home.pairings.codes
    if why == "firmware":
        assert await ask(home, conn, REMOVE[0]) == voice.REMOVED and not home.pairings.rows and not sent(conn)
    conn.stop_event.set()


# --- The wish ----------------------------------------------------------------------------------------------------------------

@run
async def test_shown_then_said(home):  # noqa: F811
    conn = await connect(home)
    game, conn.story_active = conn.active_riddle, True
    assert await intent.handle_user_intent(conn, SHOW[0])
    await conn.played()
    order = [m["type"] + (m.get("text") or "")[:3] for m in map(json.loads, (c.args[0] for c in conn.websocket.send.await_args_list if isinstance(c.args[0], str)))
             if m["type"] == "board_qr" or m.get("state") == "sentence_start"]
    assert order[:2] == ["board_qrhtt", "ttsOlv"] and SHOWN in conn.shown and "Három percig jó" in conn.shown
    assert conn.active_riddle is game and conn.story_active and not conn.dialogue.dialogue
    with patch.object(intent, "checkWakeupWords", AsyncMock(return_value=False)):
        assert not await intent.handle_user_intent(conn, "Mutasd a táblán a cicát!") and len(sent(conn)) == 1
    conn.stop_event.set()


@run
async def test_refusals(home):  # noqa: F811
    conn = await connect(home)
    assert (await ask(home, conn, WISH[0])).startswith(SHOWN)
    with patch.object(listen, "_speak_once") as said:
        assert await voice.handle(conn, WISH[0]) and said.call_args.args[1] == voice.WAIT and len(sent(conn)) == 1
    with patch.object(pairing, "_send", side_effect=ConnectionError):
        assert await ask(home, conn, WISH[0]) == voice.NOT_NOW and not home.pairings.codes
    old = home.config["_households"]
    move(home)
    assert await ask(home, conn, WISH[0]) == voice.NOT_NOW and await ask(home, conn, REMOVE[0]) is None  # It is another family's robot now.
    home.config["_households"] = old
    conn.stop_event.set()


@run
async def test_open_question_goes_first(home):  # noqa: F811
    conn = await connect(home)
    question = listener.Question("quiz", "")
    for asked in (dict(kids_question=question), dict(drawing_to_delete=(conn.turn_count, "x"))):
        vars(conn).update(asked)
        assert await ask(home, conn, SHOW[0]) == voice.ASKED and not sent(conn) and not home.pairings.codes
        assert all(getattr(conn, key) is value for key, value in asked.items())
        assert await ask(home, conn, REMOVE[0]) == voice.NONE  # It takes rights away, so it never waits.
        vars(conn).update(dict.fromkeys(asked))
    conn.stop_event.set()


@run
async def test_a_newer_turn_is_not_talked_over(home):  # noqa: F811
    conn = await connect(home)

    async def slow(_):
        conn.sentence_id = "newer"
    with patch.object(pairing, "show", slow), patch.object(listen, "_speak_once") as said:
        assert await voice.handle(conn, SHOW[0])
    said.assert_not_called()
    conn.stop_event.set()


@pytest.mark.parametrize("mode", ["quiz", "tale", "lesson"])
@run
async def test_what_is_open_stays_as_it_is(home, mode):  # noqa: F811
    conn = await connect(home, active_riddle=None)
    item = quiz.pool(kids.band_for(None))[0]
    conn.active_riddle = quiz.Quiz(item, (item["answer"], *item["wrong"]), time.monotonic()) if mode == "quiz" else None
    conn.story_active, conn.lesson = mode == "tale", Lesson("first", turns=2) if mode == "lesson" else None
    known = lambda: [repr((getattr(conn, key), id(getattr(conn, key)))) for key in ("active_riddle", "story_active", "lesson", "kids_question")] + conn.dialogue.dialogue  # noqa: E731
    before = known()
    async with server(home) as client:
        for times, text in enumerate((WISH[0], REMOVE[0]), 1):
            assert await intent.handle_user_intent(conn, text)
            await conn.played(times)
            assert known() == before
        await paired(home, client)
        await silence(conn)
        await conn.played(3)
        await written(conn)
        assert "Csatlakozott" in conn.shown and known() == before
    conn.stop_event.set()


@run
async def test_open_riddle_can_still_be_solved(home):  # noqa: F811
    conn = await connect(home)
    item = humor._catalog("riddles")[0]
    game = conn.active_riddle = humor.Riddle(item, time.monotonic())
    for text in (SHOW[0], REMOVE[0]):
        await ask(home, conn, text)
    assert conn.active_riddle is game and humor.current_move(conn, item["answer"]).action == "correct"
    conn.stop_event.set()


@run
async def test_robot_stays_awake_as_long_as_the_code_lives(home):  # noqa: F811
    conn = await connect(home)
    await ask(home, conn, SHOW[0])
    conn.client_is_speaking, conn._history_turn, conn.last_activity_time = False, None, (time.time() - 100) * 1000
    await frame(conn)
    assert time.time() * 1000 - conn.last_activity_time < 1000 and not sent(conn, "llm")
    conn.board_nudged -= routines.KEEP_AWAKE / 1000 + 1
    await frame(conn)
    await frame(conn)
    assert len(sent(conn, "llm")) == 1  # Otherwise the robot itself would hang up.
    next(iter(home.pairings.codes.values())).ends = time.monotonic()
    conn.last_activity_time = before = (time.time() - 100) * 1000
    await frame(conn)
    assert conn.last_activity_time == before
    conn.stop_event.set()


# --- The announcement --------------------------------------------------------------------------------------------------------

@run
async def test_announced_in_quiet_and_once(home):  # noqa: F811
    conn, other = await connect(home), await connect(home, "unit2")
    game = conn.active_riddle
    async with server(home) as client:
        await paired(home, client)
        for busy in (dict(client_have_voice=True), dict(client_is_speaking=True), dict(_history_turn={"sid": 1}), dict(asr=NS(_turn=NS(finishing=True))),
                     dict(kids_question=listener.Question("quiz", ""))):
            before = {k: getattr(conn, k, None) for k in busy}
            vars(conn).update(busy)
            await silence(conn)
            vars(conn).update(before)
        with patch.object(consent, "blocked", return_value=True):
            await silence(conn)
        await frame(conn)
        await silence(other)
        assert not conn.websocket.send.await_count and not other.websocket.send.await_count
        await silence(conn)
        await conn.played()
        assert "Csatlakozott egy új tábla" in conn.shown and "Válaszd le a táblákat" in conn.shown and "Chrome" not in conn.shown
        assert [r["told"] for r in stored(home).values()] == [False]
        await written(conn)
        assert [r["told"] for r in stored(home).values()] == [True] and conn.active_riddle is game and not conn.dialogue.dialogue
        await silence(conn)
        assert sum(m["state"] == "start" for m in sent(conn, "tts")) == 1
        assert voice._wanted(conn, "Válaszd le!") == "remove"
        for _ in range(2):
            await paired(home, client)
        with patch.object(portal_voice.follow_up, "speak", AsyncMock()) as speak:
            await silence(conn)
        assert speak.await_args.args[1] == voice.SEVERAL
    for c in (conn, other):
        c.stop_event.set()


@run
async def test_news_that_nobody_heard_comes_again(home):  # noqa: F811
    conn = await connect(home)
    engine = conn.tts.engines["azure"]
    async with server(home) as client:
        await paired(home, client)
        engine.mode = "error"
        await silence(conn)
        await conn.played()
        await frame(conn)
        assert "Válaszd le a táblákat" not in conn.shown and [r["told"] for r in stored(home).values()] == [False]
        engine.mode = "ok"
        await silence(conn)
        await conn.played(2)
        await written(conn)
        assert "Válaszd le a táblákat" in conn.shown and [r["told"] for r in stored(home).values()] == [True]
    conn.stop_event.set()


@run
async def test_firmware_without_the_code_still_warns(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        await paired(home, client)
        del conn.features[pairing.FEATURE]  # An older firmware came back.
        await silence(conn)
        await conn.played()
        assert "Válaszd le a táblákat" in conn.shown
    conn.stop_event.set()


@run
async def test_cut_off_comes_again_and_survives_a_restart(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        await paired(home, client)
        with patch.object(portal_voice.follow_up, "speak", AsyncMock()) as speak:
            for _ in range(4):
                await silence(conn)
            assert speak.await_count == portal_voice.TIMES
    home.pairings = home.registry.pairings = restarted(home)
    fresh = await connect(home)
    await silence(fresh)  # The file is not read yet.
    async with server(home):
        await silence(fresh)
        await fresh.played()
        with patch(STORE, side_effect=OSError):
            await written(fresh)
        assert "Csatlakozott" in fresh.shown and not home.pairings.notices(fresh.scope)
        await home.pairings.save()  # The watcher tries again.
        again = restarted(home)
        await again.reconcile()
        assert again.rows and not again.notices(fresh.scope)
    for c in (conn, fresh):
        c.stop_event.set()


@pytest.mark.parametrize("restart", [False, True])
@run
async def test_robot_without_power_announces_it_when_it_is_back(home, restart):  # noqa: F811
    """Nobody pings the robot, so its connection counts as open for minutes, and a browser can join."""
    dead = await connect(home)
    await ask(home, dead, SHOW[0])
    text = sent(dead)[0]["text"].split("#")[1]

    async def never(_):
        await asyncio.Event().wait()
    dead.websocket.send = never
    async with server(home) as client:
        assert (await post(client, text)).status == 200
    pairing.closed(dead)
    if restart:
        home.pairings = home.registry.pairings = restarted(home)
    back = await connect(home)
    async with server(home):
        await silence(back)
        await back.played()
        await written(back)
    assert "Csatlakozott egy új tábla" in back.shown and not home.pairings.notices(back.scope)
    for c in (dead, back):
        c.stop_event.set()


@run
async def test_nothing_to_say_about_what_failed_or_is_gone(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        text = await code(home)
        await home.pairings.reconcile()

        def fail(*_):
            assert home.pairings.rows and not home.pairings.notices(conn.scope)  # Not before it is certain.
            raise OSError
        with patch(STORE, fail):
            assert (await post(client, text)).status == 503
        assert not home.pairings.notices(conn.scope)
        key = await paired(home, client)
        assert home.pairings.notices(conn.scope)
        await home.pairings.remove("unit1", home.pairings.rows[digest(key)]["id"])
        await silence(conn)
        await paired(home, client)
        move(home)
        assert home.pairings.notices(home.registry.resolve_robot("unit1")) == ()  # Not even before the next look at the households.
        assert not sent(conn, "tts")
    conn.stop_event.set()


@run
async def test_portal_and_board_one_after_the_other(home):  # noqa: F811
    conn = await connect(home)
    sessions = home.registry.portal = Mock(notices=Mock(return_value=("signin",)))
    sessions.told.side_effect = lambda *_: setattr(sessions.notices, "return_value", ())
    async with server(home) as client:
        await paired(home, client)
        await frame(conn)
        conn.portal_quiet -= portal_voice.QUIET
        conn.board_quiet -= portal_voice.QUIET
        await frame(conn)
        await conn.played()
        assert "Valaki belépett" in conn.shown and "Csatlakozott" not in conn.shown
        await frame(conn)
        await conn.portal_task
        await silence(conn)
        await conn.played(2)
        await written(conn)
        assert "Csatlakozott" in conn.shown and conn.shown.count("Valaki belépett") == 1
        assert sessions.told.call_count == 1 and not home.pairings.notices(conn.scope)
    conn.stop_event.set()


# --- Removing ----------------------------------------------------------------------------------------------------------------

@run
async def test_removing_by_voice(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        assert await ask(home, conn, REMOVE[0]) == voice.NONE and not sent(conn)
        keys = [await paired(home, client) for _ in range(2)]
        other = await paired(home, client, robot(home, "unit2"))
        await ask(home, conn, WISH[0])
        text = sent(conn)[-1]["text"].split("#")[1]
        assert await ask(home, conn, REMOVE[0]) == voice.REMOVED
        assert sent(conn)[-1] == {"type": "board_qr", "state": "hide"} and (await post(client, text)).status == 401
        assert [(await state(client, key))["paired"] for key in (*keys, other)] == [False, False, True] and list(stored(home)) == [digest(other)]
        assert not home.pairings.notices(conn.scope)  # Nobody is left to announce.
        await paired(home, client)
        with patch(STORE, side_effect=OSError):
            assert await ask(home, conn, REMOVE[0]) == voice.NOT_SAVED and len(home.pairings.rows) == 1
        assert await ask(home, conn, REMOVE[0]) == voice.NONE and list(stored(home)) == [digest(other)]
    conn.stop_event.set()


@run
async def test_removing_while_somebody_joins(home):  # noqa: F811
    conn = await connect(home)
    async with server(home) as client:
        text, answers = await code(home), []

        async def meanwhile():
            answers.append(asyncio.create_task(ask(home, conn, REMOVE[0])))
            while home.pairings.rows:
                await asyncio.sleep(.001)
        with pausing(home, meanwhile):
            assert (await post(client, text)).status == 401
        assert await answers[0] == voice.REMOVED and not stored(home)
    conn.stop_event.set()


# --- From the wish to the removal ----------------------------------------------------------------------------------------------

@run
async def test_from_the_wish_to_the_removal(home, caplog):  # noqa: F811
    receive = _import("core.handle.receiveAudioHandle")
    caplog.set_level(logging.DEBUG)
    lines, voiced = [], Mock(return_value=False)
    sink = logger.add(lambda message: lines.append(str(message)), level=0)
    conn = await connect(home, vad=NS(is_vad=voiced), asr=NS(receive_audio=AsyncMock()))
    conn.services.history.enabled = True

    async def listening():
        for _ in range(2):
            await receive.handleAudioMessage(conn, b"\0" * 1920)
            if getattr(conn, "board_quiet", None):
                conn.board_quiet -= portal_voice.QUIET
    try:
        async with server(home) as client:
            token = await links.token("unit1", scopes=home.registry, scope=conn.scope)
            async with client.ws_connect(f"/board/{token}/live") as private:
                await viewers("unit1", 1)
                assert await intent.handle_user_intent(conn, WISH[0]) and sent(conn)[0]["state"] == "show"
                await conn.played()
                text = sent(conn)[0]["text"].split("#")[1]
                key = (await post(client, text)).cookies["__Host-mikrobi_board"].value
                assert sent(conn)[1] == {"type": "board_qr", "state": "hide"}
                async with live(client, key) as ws:
                    await viewers("unit1", 2)
                    await listening()
                    await conn.played(2)
                    await listening()
                    await conn.board_task
                    await listening()
                    assert conn.shown.count("Csatlakozott egy új tábla") == 1 and not home.pairings.notices(conn.scope)
                    assert await intent.handle_user_intent(conn, "Nem mi voltunk, válaszd le!")
                    assert (await ws.receive(timeout=2)).data == 4001
                    await conn.played(3)
                    assert "leválasztottam" in conn.shown
                await viewers("unit1", 1)
                assert not private.closed and hub.board("unit1").publish(1, [{"op": "clear"}]) == "queued"
                assert (await private.receive_json(timeout=2))["ops"] == [{"op": "clear"}]
        conn.services.history.pending.join()
        rows = conn.services.history.read(conn.services.history.dates()[0])
        assert [r["user"] for r in rows] == [WISH[0], "Nem mi voltunk, válaszd le!"] and SHOWN in rows[0]["assistant"]
    finally:
        logger.remove(sink)
        conn.stop_event.set()
    spoken = [str(call) for engine in conn.tts.engines.values() for call in engine.calls]
    assert spoken and lines
    files = [p.read_bytes().decode("utf-8", "replace") for p in home.registry.data.parent.rglob("*") if p.is_file()]
    kept = [repr(v) for k, v in vars(conn).items() if k not in ("websocket", "tts", "scope", "services", "loop", "logger")]
    everything = "\n".join([*lines, *(r.getMessage() for r in caplog.records), *spoken, *files, *kept])
    assert text not in everything and "tabla#" not in everything and key not in everything
