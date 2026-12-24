"""Pairing a browser with a robot's board by a code: the store, the public routes and the robot's messages."""
import asyncio
import json
import logging
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from core.admin.server import create_app
from core.board import hub, pairing, routes, tabla
from core.board.links import links
from core.device_scope import ScopeRegistry
from core.log_privacy import private_logs
from core.portal import ALPHABET, digest
from tests.ai_robot_paths import load_module
from tests.test_admin_api import Client
from tests.test_board_routes import isolated  # noqa: F401
from tests.test_portal import run

BASE = "https://tabla.example"
AGENT = "Mozilla/5.0 (Linux; Android 15; Tablet) Chrome/140 Safari"
GONE = {"error": tabla.GONE}
STORE = "core.board.pairing.atomic_json"


def config(**options):
    return dict(board=dict(public_base_url="https://robot.example", pairing=dict(
                    dict(enabled=True, public_base_url=BASE, trusted_proxies=["127.0.0.1", "192.0.2.0/24"]), **options)),
                _households=dict(devices={"unit1": dict(name="Menta", household="first")},
                                 households={"first": {}, "second": {}}, profiles={}))


@pytest.fixture
def home(tmp_path, monkeypatch, isolated):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    monkeypatch.setattr(routes, "slots", routes.Counter())
    # With the shortened sleep of conftest.py the watcher runs all the time and hides a check that a request misses.
    monkeypatch.setattr(asyncio, "sleep", getattr(asyncio.sleep, "_real_sleep", asyncio.sleep))
    cfg = config()
    registry = ScopeRegistry(cfg)
    cfg["_households"]["devices"]["unit2"] = dict(name="Bodza", household="second")
    return SimpleNamespace(registry=registry, pairings=registry.pairings, config=cfg)


def robot(home, device="unit1", **changes):
    sent = []

    async def send(text):
        sent.append(json.loads(text))

    return SimpleNamespace(**{**dict(scope=home.registry.resolve_robot(device), device_key_verified=True, sent=sent,
                                     features={pairing.FEATURE: True}, websocket=SimpleNamespace(send=send)), **changes})


async def code(home, conn=None):
    """The text of a new code, without waiting for the limits."""
    home.pairings.made.clear()
    conn = conn or robot(home)
    assert await pairing.show(conn) is None
    return conn.sent[-1]["text"].split("#")[1]


@asynccontextmanager
async def server(home):
    app = web.Application()
    routes.register(app, home.registry)
    assert tabla.register(app, home.registry)
    async with TestClient(TestServer(app)) as client:
        yield client


def post(client, text, *, source="198.51.100.1", key=None, **headers):
    headers = {"Origin": BASE, "CF-Connecting-IP": source, "User-Agent": AGENT, **headers}
    if key:
        headers["Cookie"] = f"{tabla.COOKIE}={key}"
    return client.post("/tabla/pair", json={"code": text}, headers=headers)


async def paired(home, client, conn=None, **options):
    response = await post(client, await code(home, conn), **options)
    assert response.status == 200, await response.text()
    return response.cookies[tabla.COOKIE].value


async def state(client, key=None, **headers):
    cookie = {"Cookie": f"{tabla.COOKIE}={key}"} if key else {}
    response = await client.get("/tabla/api/state", headers={tabla.ASKING: "1", **cookie, **headers})
    return await response.json()


def live(client, key, origin=BASE):
    return client.ws_connect("/tabla/live", headers={"Origin": origin, "Cookie": f"{tabla.COOKIE}={key}"})


async def viewers(device, count):
    async def wait():
        while len(hub.board(device).viewers) != count:
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 2)


def stored(home):
    return json.loads(home.pairings.path.read_text())


def restarted(home):
    return pairing.Pairings(home.registry, BASE, home.pairings.trusted)


def move(home, household="second", device="unit1"):
    """Another household list, as a reload of the file gives it. Returns the old one."""
    old = home.config["_households"]
    home.config["_households"] = dict(old, devices={**old["devices"], device: dict(old["devices"][device], household=household)})
    home.registry.resolve_robot(device)
    return old


def back(home, old):
    home.config["_households"] = old
    home.registry.resolve_robot("unit1")


def age(home, key, days):
    home.pairings.rows[digest(key)]["used"] = (date.today() - timedelta(days=days)).isoformat()


# --- Off -------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("options", [
    None, {}, {"enabled": False}, {"enabled": "true"}, {"public_base_url": "http://tabla.example"}, {"public_base_url": BASE + "/path"},
    {"trusted_proxies": None}, {"trusted_proxies": []}, {"trusted_proxies": ["nonsense"]}, {"trusted_proxies": "127.0.0.1"}, "no households", "no scopes"])
@run
async def test_off_is_as_before(tmp_path, monkeypatch, options):
    monkeypatch.chdir(tmp_path)
    cfg = config(**options) if isinstance(options, dict) and options else config()
    if options == {}:
        cfg["board"]["pairing"] = {}
    elif options is None:
        del cfg["board"]["pairing"]
    elif options == "no households":
        del cfg["_households"]
    scopes = None if options == "no scopes" else ScopeRegistry(cfg)
    before = sorted(Path(".").rglob("*"))
    app = web.Application()
    assert not getattr(scopes, "pairings", None) and not tabla.register(app, scopes)
    assert not list(app.router.routes()) and not app.middlewares and not app.cleanup_ctx
    assert not any("unpair" in r.resource.canonical for r in create_app(None, scopes).router.routes())
    conn = SimpleNamespace(scope=scopes and scopes.resolve_robot("unit1"), device_key_verified=True, features={pairing.FEATURE: True}, websocket=Mock())
    assert await pairing.show(conn) == "off" and not conn.websocket.mock_calls
    pairing.closed(conn)
    assert sorted(Path(".").rglob("*")) == before


def test_address_of_the_board_is_the_fallback(tmp_path):
    cfg = config(public_base_url=None)
    assert ScopeRegistry(cfg, tmp_path).pairings.base == "https://robot.example"


# --- Who gets a code -------------------------------------------------------------------------------------------------------

@run
async def test_only_a_robot_with_its_own_key_gets_a_code(home):
    for changes, reason in (({"device_key_verified": False}, "unverified"), ({"device_key_verified": 1}, "unverified"),
                            ({"features": None}, "unsupported"), ({"features": {pairing.FEATURE: "yes"}}, "unsupported"),
                            ({"scope": None}, "off")):  # The demo has no household scope.
        conn = robot(home, **changes)
        assert await pairing.show(conn) == reason and not conn.sent and not home.pairings.codes
    conn = robot(home)
    old = move(home)
    assert await pairing.show(conn) == "unavailable" and not conn.sent and not home.pairings.codes
    back(home, old)


@run
async def test_message_to_the_robot(home):
    conn = robot(home)
    assert await pairing.show(conn) is None
    message, = conn.sent
    assert re.fullmatch(rf"{BASE}/tabla#[{ALPHABET}]{{10}}", message.pop("text"))
    assert message == {"type": "board_qr", "state": "show", "ttl": 180}
    text, = [json.dumps([list(home.pairings.codes), repr(list(home.pairings.codes.values()))])]
    assert await code(home, conn) not in text and conn.sent[0] == message


@run
async def test_limits_for_new_codes(home):
    conn, now = robot(home), time.monotonic()
    with patch.object(pairing, "time") as clock:
        clock.time.return_value = time.time()
        for index in range(10):
            clock.monotonic.return_value = now + index * 20
            assert await pairing.show(conn) is None
            clock.monotonic.return_value += 19
            assert await pairing.show(conn) == "wait"
        clock.monotonic.return_value = now + 3599
        assert await pairing.show(conn) == "wait" and await pairing.show(robot(home, "unit2")) is None
        clock.monotonic.return_value = now + 3600
        assert await pairing.show(conn) is None
    assert len(conn.sent) == 11 and len(home.pairings.codes) == 2  # One per robot.


@run
async def test_failed_send_leaves_no_code(home):
    conn = robot(home, websocket=SimpleNamespace(send=AsyncMock(side_effect=ConnectionError)))
    assert await pairing.show(conn) == "unavailable" and not home.pairings.codes


@run
async def test_a_dead_connection_holds_nobody_up(home):
    async def never(_):
        await asyncio.Event().wait()
    conn = robot(home, websocket=SimpleNamespace(send=never))
    started = time.monotonic()
    assert await asyncio.wait_for(pairing.show(conn), 3) == "unavailable" and not home.pairings.codes
    await asyncio.wait_for(pairing.hide(conn), 3)
    assert time.monotonic() - started < 3


# --- A code is good for one browser ----------------------------------------------------------------------------------------

@run
async def test_pairing_and_what_is_stored(home):
    conn = robot(home)
    async with server(home) as client:
        assert await state(client) == {"paired": False}
        text = await code(home, conn)
        response = await post(client, text)
        assert response.status == 200 and await response.json() == {"ok": True}
        cookie = response.cookies[tabla.COOKIE]
        assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Strict" and cookie["path"] == "/"
        assert int(cookie["max-age"]) == 90 * 86400 and not cookie["domain"] and len(cookie.value) == 43
        assert conn.sent[-1] == {"type": "board_qr", "state": "hide"} and len(conn.sent) == 2
        assert await state(client, cookie.value) == {"paired": True, "robot": "Menta"}
    row, = stored(home).values()
    today = date.today().isoformat()
    assert row == dict(device="unit1", binding=["legacy", "first", "default"], name="Táblagép, Chrome", paired=today, used=today, id=row["id"], told=False,
                       generation=json.loads(home.pairings._generation_path.read_text())["unit1"])
    files = home.pairings.path.read_text() + home.pairings._generation_path.read_text()
    assert cookie.value not in files and text not in files and AGENT not in files
    again = await restarted(home).resolve(cookie.value)
    assert again["id"] == row["id"]


@run
async def test_dead_codes_have_one_answer(home):
    async with server(home) as client:
        used = await code(home)
        assert (await post(client, used)).status == 200
        replaced = await code(home)
        await code(home)
        expired = await code(home, robot(home, "unit2"))
        next(c for c in home.pairings.codes.values() if c.device == "unit2").ends = time.monotonic()
        conn = robot(home)
        cancelled = await code(home, conn)
        pairing.closed(conn)
        old_household = await code(home)
        back(home, move(home))
        answers = []
        for index, text in enumerate((used, replaced, expired, cancelled, old_household, "A" * 10, "a" * 10, "", None, 5, ["x"], "ő" * 10)):
            response = await post(client, text, source=f"198.51.100.{index + 10}")
            answers.append((response.status, await response.text(), sorted(set(response.headers) - {"Date"}), len(response.cookies)))
        assert len({str(a) for a in answers}) == 1 and answers[0][0] == 401 and json.loads(answers[0][1]) == GONE
        assert not home.pairings.rows  # The change of household ended the one pairing, and nobody came in.


@run
async def test_parallel_use_has_one_winner(home):
    async with server(home) as client:
        text = await code(home)
        answers = await asyncio.gather(*(post(client, text, source=f"198.51.100.{i}") for i in range(12)))
        assert sorted(a.status for a in answers) == [200] + [401] * 11
        assert sum(bool(a.cookies) for a in answers) == 1 and len(stored(home)) == 1


@run
async def test_code_of_another_connection_survives_a_closing_one(home):
    old, new = robot(home), robot(home)
    async with server(home) as client:
        await code(home, old)
        text = await code(home, new)
        pairing.closed(old)
        assert (await post(client, text)).status == 200


def pausing(home, meanwhile, fail=False):
    """The write of the browsers waits until `meanwhile` has run on the loop."""
    from core.utils.history_store import atomic_json
    loop = asyncio.get_running_loop()

    def save(path, rows):
        if rows and not getattr(home, "paused", False):
            home.paused = True
            asyncio.run_coroutine_threadsafe(meanwhile(), loop).result(2)
            if fail:
                raise OSError("disk")
        atomic_json(path, rows)
    return patch(STORE, save)


@pytest.mark.parametrize("change", ["moved", "brief", "closed", "removed"])
@run
async def test_what_ends_a_pairing_during_its_write(home, change):
    conn = robot(home)
    async with server(home) as client:
        text = await code(home, conn)

        async def meanwhile():
            if change == "closed":
                pairing.closed(conn)
            elif change == "removed":
                asyncio.create_task(home.pairings.remove("unit1"))
                while home.pairings.rows:
                    await asyncio.sleep(.001)
            else:
                old = move(home)
                if change == "brief":
                    back(home, old)

        with pausing(home, meanwhile):
            response = await post(client, text)
        assert response.status == 401 and await response.json() == GONE and not response.cookies
        assert not home.pairings.notices(conn.scope) and not home.pairings.rows and not stored(home) and (await post(client, text)).status == 401


@run
async def test_failed_write_gives_no_cookie_and_uses_the_code_up(home):
    async with server(home) as client:
        text = await code(home)
        with patch(STORE, side_effect=OSError):
            response = await post(client, text)
        assert response.status == 503 and not response.cookies and not home.pairings.rows
        assert (await post(client, text)).status == 401 and not home.pairings.joining
        await paired(home, client)


@run
async def test_client_that_leaves_during_the_write_leaves_no_lock(home):
    async with server(home) as client:
        text, started, release = await code(home), asyncio.Event(), asyncio.Event()

        async def meanwhile():
            started.set()
            await release.wait()

        with pausing(home, meanwhile):
            request = asyncio.create_task(post(client, text))
            await asyncio.wait_for(started.wait(), 2)
            request.cancel()
            release.set()
            await asyncio.gather(request, return_exceptions=True)
        await paired(home, client)
        assert not home.pairings.joining


@run
async def test_cancelled_request_goes_on_and_keeps_its_place(home, monkeypatch):
    monkeypatch.setattr(tabla, "WORKERS", 1)
    app = web.Application()
    tabla.register(app, home.registry)
    client, conn = Client(app), robot(home)
    await home.pairings.reconcile()
    first, second = await code(home, conn), await code(home, robot(home, "unit2"))
    started, release = asyncio.Event(), asyncio.Event()

    async def meanwhile():
        started.set()
        await release.wait()

    def pair(text):
        return client.post("/tabla/pair", json={"code": text}, headers={"Origin": BASE, "CF-Connecting-IP": "198.51.100.1"})

    with pausing(home, meanwhile):
        request = asyncio.create_task(pair(first))
        await asyncio.wait_for(started.wait(), 2)
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        assert request.cancelled() and (await pair(second)).status == 503  # Its writer still runs.
        release.set()
        for _ in range(200):
            if not home.pairings.joining:
                break
            await asyncio.sleep(.005)
    assert len(stored(home)) == 1 and home.pairings.notices(conn.scope)
    await asyncio.sleep(.01)
    assert (await pair(second)).status == 200  # The place is free again, and the code was not used up.


@run
async def test_cancelled_save_keeps_the_next_writer_out(home):
    await home.pairings.reconcile()
    started, release, running, most = threading.Event(), threading.Event(), [], []

    def persist(*_):
        running.append(1)
        most.append(len(running))
        started.set()
        release.wait(2)
        running.pop()
    with patch.object(home.pairings, "_persist", persist):
        home.pairings.dirty = True
        first = asyncio.create_task(home.pairings.save())
        await asyncio.to_thread(started.wait, 2)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        home.pairings.dirty = True
        second = asyncio.create_task(home.pairings.save())
        await asyncio.sleep(.05)
        release.set()
        await second
    assert most == [1, 1]


# --- The request -----------------------------------------------------------------------------------------------------------

@run
async def test_origin_content_type_and_size(home):
    async with server(home) as client:
        text = await code(home)
        good, body = {"Origin": BASE, "Content-Type": "application/json"}, json.dumps({"code": text})

        async def send(headers, data=body):
            response = await client.post("/tabla/pair", data=data, headers=headers)
            assert not response.cookies and response.headers["Cache-Control"] == "no-store"
            return response.status

        for origin in ([], ["https://mikrobi.example"], ["null"], [BASE + "/"], ["http://tabla.example"], [BASE, BASE], [BASE, "https://x.example"]):
            assert await send([("Content-Type", "application/json"), *(("Origin", o) for o in origin)]) == 403
        for kind in ("text/plain", "application/json; charset=utf-8", "application/x-www-form-urlencoded"):
            assert await send({**good, "Content-Type": kind}) == 415
        assert await send(good, body + " " * 256) == 413

        async def chunks():
            for _ in range(30):
                yield b" " * 10
        assert await send(good, chunks()) == 413
        for broken in ("", "[]", "{", '{"code":"x","code":"y"}', b"\xff", "[" * 250):
            assert await send(good, broken) == 400

        with patch.object(tabla, "BODY_WAIT", .05):  # By hand: the client library holds small pieces back.
            reader, writer = await asyncio.open_connection(client.host, client.port)
            writer.write(f"POST /tabla/pair HTTP/1.1\r\nHost: x\r\nOrigin: {BASE}\r\nContent-Type: application/json\r\nContent-Length: 25\r\n\r\n{{".encode())
            assert b" 408 " in await asyncio.wait_for(reader.readline(), 2)
            writer.close()
        assert (await client.get("/tabla/pair")).status == 405
        assert (await post(client, text)).status == 200  # None of this used it up or counted as a wrong try.


@run
async def test_only_wrong_tries_count_per_address(home):
    async with server(home) as client:
        for _ in range(10):
            await paired(home, client, source="198.51.100.1")
            await home.pairings.remove("unit1")
        assert [(await post(client, "A" * 10, source="198.51.100.1")).status for _ in range(11)] == [401] * 10 + [429]
        text = await code(home)
        response = await post(client, text, source="198.51.100.1")
        assert response.status == 429 and 0 < int(response.headers["Retry-After"]) <= 600 and not response.cookies
        # One IPv6 customer has a whole /64.
        assert [(await post(client, "A" * 10, source=f"2001:db8:1:2::{i}")).status for i in range(11)] == [401] * 10 + [429]
        assert (await post(client, "A" * 10, source="2001:db8:1:3::1")).status == 401
        assert (await post(client, "A" * 10, source="::ffff:198.51.100.1")).status == 429
        # No limit for the whole server: strangers cannot turn pairing off.
        for index in range(150):
            assert (await post(client, "A" * 10, source=f"203.0.113.{index}")).status == 401
        assert (await post(client, text, source="198.51.100.2")).status == 200


@run
async def test_address_header_counts_only_from_the_proxy(home):
    app = web.Application()
    tabla.register(app, home.registry)
    client = Client(app)
    await home.pairings.reconcile()

    async def wrong(peer, source):
        client.peer = peer
        return (await client.post("/tabla/pair", json={"code": "A" * 10}, headers={"Origin": BASE, "CF-Connecting-IP": source})).status
    assert [await wrong("203.0.113.9", f"198.51.100.{i}") for i in range(11)] == [401] * 10 + [429]
    assert [await wrong("192.0.2.7", f"198.51.100.{i}") for i in range(11)] == [401] * 11


@run
async def test_at_most_sixteen_in_work_and_the_code_stays_usable(home):
    async with server(home) as client:
        text = await code(home)
        with patch.object(tabla, "WORKERS", 0):
            assert (await post(client, text)).status == 503
        assert (await post(client, text)).status == 200


@run
async def test_wrong_tries_and_invented_keys_cost_nothing(home):
    async with server(home) as client:
        await paired(home, client)
        home.pairings.dirty = False
        await asyncio.sleep(0)
        with patch.object(home.pairings, "reconcile", side_effect=AssertionError), patch.object(home.pairings, "_persist", side_effect=AssertionError):
            assert (await post(client, "A" * 10)).status == 401
            for key in ("A" * 43, "x", "ő"):
                assert await state(client, key.encode().decode("latin-1")) == {"paired": False}
                assert (await client.get("/tabla/live", headers={"Origin": BASE, "Cookie": f"{tabla.COOKIE}={'A' * 43}"})).status == 401


# --- The page and the state ------------------------------------------------------------------------------------------------

@run
async def test_page_is_the_same_for_everybody_and_every_answer_is_protected(home):
    async with server(home) as client:
        key = await paired(home, client)
        with patch.object(home.pairings, "resolve", side_effect=AssertionError):
            pages = [await (await client.get("/tabla", headers=h)).read() for h in ({}, {"Cookie": f"{tabla.COOKIE}={key}"}, {"Cookie": "x=y"})]
        assert len(set(pages)) == 1 and b"Menta" not in pages[0]
        for method, path, status in (("GET", "/tabla", 200), ("GET", "/tabla/static/tabla.js", 200), ("GET", "/tabla/static/other", 404), ("GET", "/tabla/", 404),
                                     ("GET", "/tabla/api/state", 403), ("GET", "/tabla/live", 403), ("DELETE", "/tabla", 405), ("POST", "/tabla/pair", 415)):
            response = await client.request(method, path)
            assert response.status == status, path
            assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"] and response.headers["Referrer-Policy"] == "no-referrer"
            assert response.headers["X-Content-Type-Options"] == "nosniff" and response.headers["Cache-Control"] == "no-store"
        with patch.object(home.pairings, "resolve", side_effect=OSError):
            response = await client.get("/tabla/api/state", headers={tabla.ASKING: "1", "Cookie": f"{tabla.COOKIE}={key}"})
            assert response.status == 503 and "Content-Security-Policy" in response.headers


@run
async def test_state_needs_our_own_page(home):
    async with server(home) as client:
        key = await paired(home, client)
        cookie = {"Cookie": f"{tabla.COOKIE}={key}"}
        assert (await client.get("/tabla/api/state", headers=cookie)).status == 403
        assert (await client.get("/tabla/api/state", headers={**cookie, tabla.ASKING: "1", "Origin": "https://x.example"})).status == 403
        response = await client.get("/tabla/api/state", headers={**cookie, tabla.ASKING: "1", "Origin": BASE})
        assert response.cookies[tabla.COOKIE].value == key and int(response.cookies[tabla.COOKIE]["max-age"]) == 90 * 86400
        assert "Access-Control-Allow-Origin" not in response.headers


# U+2000, U+0085 and U+00A0 are white space for aiohttp, but not for the browser that protects a __Host- name.
FOREIGN = ["\u2000{}=x", "\x85{}=x", "{}\xa0=x"]


@run
async def test_only_our_own_cookie_counts(home):
    async with server(home) as client:
        key, theirs = await paired(home, client), await paired(home, client, robot(home, "unit2"))
        ours = f"{tabla.COOKIE}={key}"

        async def seen(*cookies):
            headers = [("Cookie", line) for line in cookies]
            answer = await (await client.get("/tabla/api/state", headers=[*headers, (tabla.ASKING, "1")])).json()
            upgrade = [("Origin", BASE), ("Connection", "Upgrade"), ("Upgrade", "websocket")]  # Without a key it is a bad request, but after the cookie.
            assert (await client.get("/tabla/live", headers=[*headers, *upgrade])).status == (400 if answer["paired"] else 401)
            return answer.get("robot")

        for foreign in (f.format(tabla.COOKIE).replace("=x", "=" + theirs) for f in FOREIGN):
            assert await seen(foreign) is None and await seen(f"{ours}; {foreign}") == await seen(f"{foreign}; {ours}") == "Menta"
        assert await seen(f"a=b; \t{ours} ; c=d; e") == await seen("a=b", ours) == "Menta"
        for doubled in (f"{ours}; {tabla.COOKIE}={theirs}", f"{ours}; {ours}"):
            assert await seen(doubled) is None
        assert await seen(ours, ours) is None and await seen(ours.lower()) is None
        # Pairing again gives up only the browser's own earlier key.
        response = await post(client, await code(home), Cookie=f"{ours}; \u2000{tabla.COOKIE}={theirs}")
        assert response.status == 200 and digest(key) not in home.pairings.rows and digest(theirs) in home.pairings.rows


@run
async def test_four_look_ups_at_once_for_one_browser(home):
    async with server(home) as client:
        key, other = await paired(home, client), await paired(home, client, robot(home, "unit2"))
        release, resolve, begun = asyncio.Event(), home.pairings.resolve, []

        async def slow(token):
            begun.append(token)
            if token == key:
                await release.wait()
                raise OSError
            return await resolve(token)
        ask = lambda: client.get("/tabla/api/state", headers={tabla.ASKING: "1", "Cookie": f"{tabla.COOKIE}={key}"})  # noqa: E731
        upgrade = {"Origin": BASE, "Cookie": f"{tabla.COOKIE}={key}"}
        with patch.object(home.pairings, "resolve", slow):
            requests = [asyncio.create_task(ask()) for _ in range(3)] + [asyncio.create_task(client.get("/tabla/live", headers=upgrade))]
            while len(begun) < 4:
                await asyncio.sleep(.005)
            requests[0].cancel()
            await asyncio.gather(requests[0], return_exceptions=True)
            assert (await ask()).status == (await client.get("/tabla/live", headers=upgrade)).status == 503 and len(begun) == 4
            assert (await state(client, other))["paired"] and await state(client, "A" * 43) == {"paired": False}
            assert begun[4:] == [other]  # The invented key was not looked up.
            release.set()
            assert [r.status for r in await asyncio.gather(*requests[1:])] == [503] * 3
        assert [(await state(client, key))["paired"] for _ in range(6)] == [True] * 6


@run
async def test_requests_are_marked_private_for_the_logs(home):
    seen = []

    async def resolve(_):
        seen.append(private_logs.get())
    async with server(home) as client:
        key = await paired(home, client)
        with patch.object(home.pairings, "resolve", resolve):
            await state(client, key)
        assert seen == [True] and not private_logs.get()


# --- The live board --------------------------------------------------------------------------------------------------------

@run
async def test_live_needs_exactly_our_origin_and_a_key(home):
    async with server(home) as client:
        key = await paired(home, client)
        upgrade = [("Connection", "Upgrade"), ("Upgrade", "websocket"), ("Sec-WebSocket-Version", "13"), ("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ==")]
        cookie = ("Cookie", f"{tabla.COOKIE}={key}")
        for origin in ([], ["https://mikrobi.example"], [BASE, BASE], [BASE + "."]):
            assert (await client.get("/tabla/live", headers=[*upgrade, cookie, *(("Origin", o) for o in origin)])).status == 403
        assert (await client.get("/tabla/live", headers=[*upgrade, ("Origin", BASE)])).status == 401
        assert (await client.get("/tabla/live", headers=[cookie, ("Origin", BASE)])).status == 400
        assert not routes.slots
        async with live(client, key) as ws:
            await viewers("unit1", 1)
            assert hub.connected("unit1", home.registry.resolve_robot("unit1")) and not hub.board("unit2").viewers
            assert hub.board("unit1").publish(1, [{"op": "clear"}]) == "queued"
            assert (await ws.receive_json(timeout=2))["ops"] == [{"op": "clear"}]


@run
async def test_slots_are_shared_with_the_private_link(home):
    async with server(home) as client:
        key = await paired(home, client)
        token = await links.token("unit1", scopes=home.registry, scope=home.registry.resolve_robot("unit1"))
        async with client.ws_connect(f"/board/{token}/live"), live(client, key), live(client, key):
            await viewers("unit1", 3)
            assert (await client.get("/tabla/live", headers={"Origin": BASE, "Cookie": f"{tabla.COOKIE}={key}", "Connection": "Upgrade", "Upgrade": "websocket",
                                                             "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})).status == 429


@pytest.mark.parametrize("everybody", [False, True])
@pytest.mark.parametrize("failing", [False, True])
@run
async def test_removal_closes_only_that_browser(home, everybody, failing):
    async with server(home) as client:
        first, second, other = await paired(home, client), await paired(home, client), await paired(home, client, robot(home, "unit2"))
        token = await links.token("unit1", scopes=home.registry, scope=home.registry.resolve_robot("unit1"))
        before = home.pairings.path.read_bytes()
        async with live(client, first) as a, live(client, second) as b, client.ws_connect(f"/board/{token}/live") as private, live(client, other) as c:
            await viewers("unit1", 3)
            await viewers("unit2", 1)
            board = hub.board("unit1")
            board.publish(1, [{"op": "clear"}])
            scene = board.log[-1]
            victim = home.pairings.rows[digest(first)]["id"]
            left = [v for v in board.viewers if everybody and v.pairing or v.pairing == victim]

            def write(path, rows):
                assert all(v.closed.is_set() and v.close_code == 4001 and v.queue.empty() for v in left)  # Before the file.
                raise OSError("disk")

            with patch(STORE, write if failing else pairing.atomic_json):
                removal = home.pairings.remove("unit1", None if everybody else victim)
                if failing:
                    with pytest.raises(OSError):
                        await removal
                else:
                    await removal
                assert await state(client, first) == {"paired": False}
                message = await a.receive(timeout=2)
                while message.type == WSMsgType.TEXT:
                    message = await a.receive(timeout=2)
                assert message.type == WSMsgType.CLOSE and message.data == 4001
            await viewers("unit1", 1 if everybody else 2)
            assert board.log[-1] is scene and not board.revoked  # The drawing stays for the others.
            assert board.publish(1, [{"op": "clear"}]) == "queued"
            for ws in (private, c) if everybody else (private, b, c):
                assert not ws.closed
            assert (await private.receive_json(timeout=2))["ops"] == [{"op": "clear"}]
            assert (await client.get(f"/board/{token}")).status == 200
            assert (await state(client, second))["paired"] is not everybody and (await state(client, other))["paired"]
        # The watcher has written it by now, and the old file brings nobody back.
        await home.pairings.save()
        assert len(stored(home)) == (1 if everybody else 2) and digest(first) not in stored(home)
        assert await restarted(home).resolve(first) is None and await restarted(home).resolve(other)
        home.pairings.path.write_bytes(before)
        assert await restarted(home).resolve(first) is None and await restarted(home).resolve(second) is None


@run
async def test_removing_everybody_cancels_a_shown_code(home):
    async with server(home) as client:
        text, other = await code(home), await code(home, robot(home, "unit2"))
        await home.pairings.remove("unit1")
        assert (await post(client, text)).status == 401 and (await post(client, other)).status == 200


@run
async def test_orderly_stop_writes_a_removal_that_had_failed(home, caplog):
    async with server(home) as client:
        key = await paired(home, client)
        with patch(STORE, side_effect=OSError), pytest.raises(OSError):
            await home.pairings.remove("unit1")
        assert digest(key) in stored(home)
        await client.server.app.shutdown()  # Before the wait for open connections, which app.py cuts off after three seconds.
        assert not stored(home)
    with patch(STORE, side_effect=OSError("private-path")):
        async with server(home):
            home.pairings.dirty = True
    assert "OSError" in caplog.text and "private-path" not in caplog.text


@run
async def test_nobody_comes_back_when_neither_file_can_be_written(home):
    async with server(home) as client:
        first, second = await paired(home, client), await paired(home, client)
        victim = home.pairings.rows[digest(first)]["id"]
        with patch(STORE, side_effect=OSError), patch.object(pairing, "durable_json", side_effect=OSError):
            with pytest.raises(OSError):
                await home.pairings.remove("unit1", victim)
            assert not home.pairings.path.exists()
            again = restarted(home)
            assert await again.resolve(first) is None and await again.resolve(second) is None
        assert (await state(client, second))["paired"]
        await home.pairings.save()  # The retry.
        assert list(stored(home)) == [digest(second)] and await restarted(home).resolve(second)


@run
async def test_counters_are_written_first(home):
    order = []
    with patch.object(pairing, "durable_json", lambda *_: order.append("counters")), patch(STORE, lambda *_: order.append("browsers")):
        home.pairings._persist({}, {})
    assert order == ["counters", "browsers"]


@run
async def test_removal_during_the_upgrade(home):
    async with server(home) as client:
        key = await paired(home, client)
        prepare = web.WebSocketResponse.prepare

        async def slow(self, request):
            result = await prepare(self, request)
            await home.pairings.remove("unit1")
            return result
        with patch.object(web.WebSocketResponse, "prepare", slow):
            async with live(client, key) as ws:
                message = await ws.receive(timeout=2)
                assert message.type == WSMsgType.CLOSE and message.data == 4001
        assert not hub.board("unit1").viewers


@run
async def test_new_private_link_leaves_paired_browsers(home):
    async with server(home) as client:
        key, scope = await paired(home, client), home.registry.resolve_robot("unit1")
        token = await links.token("unit1", scopes=home.registry, scope=scope)
        assert await links.token("unit1", True, scopes=home.registry, scope=scope) != token
        assert (await state(client, key))["paired"]
        async with live(client, key):
            await viewers("unit1", 1)


@pytest.mark.parametrize("brief", [False, True])
@run
async def test_household_change_ends_pairings_and_codes(home, brief):
    async with server(home) as client:
        key, other = await paired(home, client), await paired(home, client, robot(home, "unit2"))
        text = await code(home)
        async with live(client, key) as ws:
            await viewers("unit1", 1)
            old = move(home)
            if brief:
                back(home, old)
            assert (await ws.receive(timeout=2)).data == 4001
        assert await state(client, key) == {"paired": False} and (await post(client, text)).status == 401
        back(home, old)
        assert await state(client, key) == {"paired": False} and (await state(client, other))["paired"]
        await home.pairings.save()
        assert list(stored(home)) == [digest(other)]


@run
async def test_change_seen_while_looking_reaches_a_new_code(home):
    """The look at the households runs in a worker. A code made meanwhile must not miss the changes it takes away."""
    await code(home, robot(home, "unit2"))
    started, release, resolve = threading.Event(), threading.Event(), home.registry.resolve_robot

    def slow(device):
        started.set()
        release.wait(2)
        return resolve(device)
    home.registry.resolve_robot = slow
    look = asyncio.create_task(home.pairings.reconcile())
    await asyncio.to_thread(started.wait, 2)
    home.registry.resolve_robot = resolve
    text = await code(home)
    back(home, move(home))
    release.set()
    await look
    assert home.pairings.take(text) is None


# --- The file --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("damage", ["syntax", "duplicate", "field", "key", "day", "binding", "told", "untold", "row", "directory", "counters", "no counters"])
@run
async def test_unreadable_file_means_nobody(home, damage):
    async with server(home) as client:
        key = await paired(home, client)
    path, counters = home.pairings.path, home.pairings._generation_path
    original, (hashed, row) = path.read_bytes(), next(iter(stored(home).items()))
    broken = {"field": {hashed: dict(row, extra=1)}, "key": {"x": row}, "day": {hashed: dict(row, used="20261224")}, "binding": {hashed: dict(row, binding=["a", "b"])},
              "told": {hashed: dict(row, told=1)}, "untold": {hashed: {k: v for k, v in row.items() if k != "told"}}, "row": {hashed: 5}}
    if damage in broken:
        path.write_text(json.dumps(broken[damage]))
    elif damage == "counters":
        counters.write_text('{"unit1": true}')
    elif damage == "no counters":
        counters.unlink()
    elif damage == "directory":
        path.unlink()
        path.mkdir()
    else:
        path.write_text("{" if damage == "syntax" else f'{{"{hashed}": {json.dumps(row)}, "{hashed}": {json.dumps(row)}}}')
    home.pairings = home.registry.pairings = restarted(home)
    async with server(home) as client:
        assert await state(client, key) == {"paired": False}
        if damage == "directory":
            path.rmdir()
        with patch.object(pairing, "time", Mock(time=lambda: time.time() + 5, monotonic=time.monotonic)):
            new = await paired(home, client)  # Works again, and the backup stays worthless.
        assert (await state(client, new))["paired"]
    if damage in ("counters", "no counters"):
        path.write_bytes(original)
        assert await restarted(home).resolve(key) is None


@run
async def test_unreadable_file_is_logged_without_its_content(home, caplog):
    with patch.object(home.pairings, "_parse", side_effect=ValueError("private-content")):
        await home.pairings.reconcile()
    assert "ValueError" in caplog.text and "private-content" not in caplog.text


@run
async def test_five_browsers_and_the_idle_one_gives_way(home):
    async with server(home) as client:
        keys = [await paired(home, client) for _ in range(5)]
        age(home, keys[2], 29)
        text = await code(home)
        response = await post(client, text)
        assert response.status == 409 and (await response.json())["error"] == tabla.FULL and not response.cookies
        assert (await post(client, text)).status == 401 and (await post(client, "A" * 10)).status == 401  # A stranger learns nothing.
        assert await paired(home, client, robot(home, "unit2"))
        again = await paired(home, client, key=keys[0])  # The same browser does not fill another place.
        assert await state(client, keys[0]) == {"paired": False} and (await state(client, again))["paired"]
        age(home, keys[1], 31)
        age(home, keys[2], 30)
        await paired(home, client)
        assert await state(client, keys[1]) == {"paired": False} and (await state(client, keys[2]))["paired"]
        assert sum(r["device"] == "unit1" for r in home.pairings.rows.values()) == 5


@run
async def test_last_use_is_written_once_a_day_and_ninety_days_end_it(home):
    async with server(home) as client:
        key, idle = await paired(home, client), await paired(home, client)
        await home.pairings.save()
        with patch.object(home.pairings, "_persist", side_effect=AssertionError):
            for _ in range(5):
                assert (await state(client, key))["paired"]
            await home.pairings.save()
        age(home, key, 89)
        age(home, idle, 90)
        assert (await state(client, key))["paired"] and await state(client, idle) == {"paired": False}
        await home.pairings.save()
        row, = stored(home).values()
        assert row["used"] == date.today().isoformat()
        async with live(client, key):  # A board that stays open for months is in use.
            await viewers("unit1", 1)
            age(home, key, 95)
            await home.pairings.reconcile()
            assert home.pairings.rows[digest(key)]["used"] == date.today().isoformat()


# --- Secrets ---------------------------------------------------------------------------------------------------------------

@run
async def test_no_code_key_or_address_in_the_logs(home, caplog):
    from loguru import logger
    caplog.set_level(logging.DEBUG)
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE")
    try:
        conn = robot(home)
        async with server(home) as client:
            texts = [await code(home, conn)]
            with patch(STORE, side_effect=OSError("disk")):
                await post(client, texts[0])
            texts.append(await code(home, conn))
            key = (await post(client, texts[1])).cookies[tabla.COOKIE].value
            await post(client, texts[1])
            await state(client, key)
            async with live(client, key):
                await viewers("unit1", 1)
            await home.pairings.remove("unit1")
            loud = robot(home, websocket=SimpleNamespace(send=AsyncMock(side_effect=lambda text: (_ for _ in ()).throw(OSError(text)))))
            home.pairings.made.clear()
            assert await pairing.show(loud) == "unavailable"
            texts.append(json.loads(loud.websocket.send.call_args.args[0])["text"].split("#")[1])
    finally:
        logger.remove(sink)
    text = "\n".join([*lines, *(r.getMessage() + str(r.exc_info or "") for r in caplog.records)])
    for secret in (*texts, key, digest(key), "tabla#", "Menta"):
        assert secret not in text



@run
async def test_public_listener_registers_the_page_and_logs_none_of_it(home):
    names = ("config.logger", "core.api.ota_handler", "core.api.vision_handler", "core.api.departures_line_handler")
    handler = Mock(return_value=Mock(**{f"handle_{name}": AsyncMock() for name in ("get", "post", "options", "download")}))
    imports = dict(zip(names, (SimpleNamespace(setup_logging=Mock), SimpleNamespace(OTAHandler=handler), SimpleNamespace(VisionHandler=handler),
                               SimpleNamespace(DeparturesLineHandler=handler))))
    with patch.dict(sys.modules, imports):
        http = load_module("http_server", "pairing_http")
    home.config["server"] = {"auth": {}}

    async def app():
        with patch.object(web, "AppRunner") as runner, patch.object(web, "TCPSite") as site:
            runner.return_value.setup, runner.return_value.cleanup = AsyncMock(), AsyncMock()
            site.return_value.start = AsyncMock(side_effect=asyncio.CancelledError)
            with pytest.raises(asyncio.CancelledError):
                await http.SimpleHttpServer(home.config, scopes=home.registry).start()
        assert runner.return_value.cleanup.await_count == bool(home.registry.pairings)  # The last chance to write a removal.
        return runner.call_args.args[0], runner.call_args.kwargs["access_log_class"](Mock(), "%r")

    def tabla_routes(app):
        return [r for r in app.router.routes() if r.resource.canonical.startswith("/tabla")]

    on, access = await app()
    on.freeze()
    assert tabla_routes(on)
    with patch.object(web.AccessLogger, "log") as shared:
        for path in ("/tabla", "/tabla/live", "/tabla/pair", "/tabla/unknown"):
            request = make_mocked_request("GET", path, app=on)
            access.log(request, await on._handle(request), 0)
        shared.assert_not_called()
        home.registry.pairings = None
        off, access = await app()
        off.freeze()
        request = make_mocked_request("GET", "/tablak", app=off)
        assert not tabla_routes(off)
        access.log(request, Mock(), 0)
        shared.assert_called_once()
