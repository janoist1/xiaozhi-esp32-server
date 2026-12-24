"""Sign-in with the family code and the spoken number: the web side. The robot's side is in test_portal_voice.py."""
import asyncio
import json
import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from multidict import CIMultiDict
from aiohttp import web

from core import portal
from core.device_scope import ScopeRegistry
from core.portal import Sessions, limits, routes
from tests.test_admin_api import Client, GUARD
from tests.test_portal import API, BASE, BOARD, GUARDS, config, cookie, link, login, opened, request, run, seed, site  # noqa: F401

PROXY = "192.0.2.7"
WRONG = json.dumps({"error": routes.FAILED})
PROTECTED = [("DELETE", "history"), ("PUT", "memories"), ("DELETE", "memories"), ("PUT", "children"), ("DELETE", "children"),
             ("DELETE", "progress"), ("GET", "board"), ("GET", "board/qr"), ("POST", "board/create"), ("POST", "board/rotate")]


@pytest.fixture
def home(site):  # noqa: F811
    """The same site behind a trusted proxy, with a family code for both robots."""
    return mount(site)


def mount(site, **options):
    cfg = dict(site.config, portal=dict(site.config["portal"], trusted_proxies=["192.0.2.0/24"], **options))
    site.registry.config = cfg
    site.sessions = site.registry.portal = Sessions(site.registry)
    app = web.Application()
    assert routes.register(app, cfg, site.registry)
    site.public = Client(app)
    site.public.peer = PROXY
    from core.admin.server import create_app
    site.private = Client(create_app(site.a, site.registry))
    site.codes = [site.sessions.status(svc.scope)["code"] for svc in (site.a, site.b)]
    return site


def number(home, svc=None):
    return home.sessions.number((svc or home.a).scope)[0]


async def post(home, path, body, source="198.51.100.1", auth=None):
    return await home.public.post(API + path, json=body, headers={**GUARDS, "CF-Connecting-IP": source, "User-Agent": "Mozilla/5.0 (Linux; Android 15) Chrome/140 Mobile Safari", **(auth or {})})


async def signin(home, svc=None, **extra):
    live = number(home, svc)
    response = await post(home, "signin", dict(code=home.codes[svc is home.b], number=live.digits, **extra))
    assert response.status == 200, response.text
    return opened(home, response)


async def admin(home, path, body=None, svc=None, status=200):
    where = f"/api/portal/{path}?scope={(svc or home.a).scope.key}"
    response = await (home.private.get(where) if body is None else home.private.post(where, json=body, headers=GUARD))
    assert response.status == status
    return json.loads(response.text)


def later(seconds):
    now, wall = time.monotonic(), time.time()
    return patch.multiple("core.portal.time", monotonic=lambda: now + seconds, time=lambda: wall + seconds)


def stored(home):
    return json.loads(home.sessions.path.read_text())


# --- The sign-in itself ----------------------------------------------------------------------------------------------------

@run
async def test_signin_and_what_is_stored(home):
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}", home.codes[0]) and home.codes[0] != home.codes[1]
    assert json.loads((await home.public.get(API + "signin")).text) == {"enabled": True, "pin": False}
    live = number(home)
    assert re.fullmatch(r"[1-9][0-9]" * 5, live.digits) and live.digits not in repr(live) and number(home) is live
    spoken = ", ".join(re.findall("..", live.digits))
    response = await post(home, "signin", dict(code=f" {home.codes[0].lower().replace('-', ' ')} ", number=spoken))
    assert response.status == 200 and json.loads(response.text) == {"ok": True}
    session = response.cookies[routes.COOKIE]
    assert session["secure"] and session["httponly"] and session["samesite"] == "Strict" and session["path"] == "/" and int(session["max-age"]) == 86400
    text = home.sessions.path.read_text()
    assert live.digits not in text and session.value not in text and "Android" not in text and "198.51.100" not in text
    row, = stored(home)["rows"].values()
    assert row["name"] == "Telefon, Chrome" and row["device"] == "unit1"
    assert stored(home)["robots"]["unit1"]["notices"] == ["signin"]
    auth = opened(home, response)
    assert (await request(home, auth, "overview"))["name"] == "Menta"
    listed = await request(home, auth, "sessions")
    assert listed["sessions"] == [dict(id=row["id"], name="Telefon, Chrome", started=row["issued"], last_used=row["used"], current=True)]
    assert listed["approved_until"] == row["approved"] + 600


@run
async def test_every_failure_has_the_same_answer_and_costs_nothing(home):
    live, other = number(home), number(home, home.b)
    before = home.sessions.path.stat().st_mtime_ns
    tries = [dict(code=home.codes[0], number="1" * 10), dict(code="ABCD-EFGH", number=live.digits), dict(code=home.codes[1], number=live.digits),
             dict(code=home.codes[0], number=other.digits), {}, dict(code=None, number=5), dict(code=home.codes[0], number="٣" * 10), dict(code="é", number="")]
    with patch.object(routes.asyncio, "to_thread", side_effect=AssertionError("a worker")), home.sessions.lock:
        for index, body in enumerate(tries * 8):
            response = await post(home, "signin", body, source=f"198.51.100.{index}")
            assert (response.status, response.text) == (401, WRONG) and not response.cookies
        with later(181):
            response = await post(home, "signin", dict(code=home.codes[0], number=live.digits))
            assert (response.status, response.text) == (401, WRONG)
    assert home.sessions.path.stat().st_mtime_ns == before
    assert home.sessions.live("unit1") is live  # Nobody can lock the family out.
    assert (await post(home, "signin", dict(code=home.codes[0], number=live.digits))).status == 200


@run
async def test_only_the_portals_own_cookie_counts(home):
    auth, theirs = await cookie(home, home.a), await cookie(home, home.b)
    ours, foreign = auth["Cookie"], theirs["Cookie"]

    async def seen(value):
        response = await home.public.get(API + "overview", headers={"Cookie": value})
        return response.headers.get(routes.SESSION) if response.status == 200 else response.status
    for look_alike in ("\u2000" + foreign, "\x85" + foreign, foreign.replace("=", "\xa0=", 1)):
        assert await seen(look_alike) == 401 and await seen(f"{ours}; {look_alike}") == auth[routes.SESSION]
    assert await seen(f"a=b; {ours}; c=d") == auth[routes.SESSION]
    assert await seen(f"{ours}; {foreign}") == await seen(f"{ours}; {ours}") == 401
    # The permission for a deletion looks at the cookie before anything else does: a wrong number, not another session.
    response = await post(home, "approve", {"number": "0000000000"}, auth={**auth, "Cookie": f"{ours}; \u2000{foreign}"})
    assert response.status == 401 and json.loads(response.text)["reason"] == "number"


@run
async def test_invented_cookies_and_links_cost_nothing(home):
    await asyncio.to_thread(home.sessions.reconcile)
    fake = "A" * 43
    with patch.object(routes.asyncio, "to_thread", side_effect=AssertionError("a worker")), home.sessions.lock:
        for value in (fake, "x", ""):
            auth = {"Cookie": f"{routes.COOKIE}={value}"}
            for name in ("overview", "history", "sessions", "board"):
                assert (await home.public.get(API + name, headers=auth)).status == 401
            assert (await post(home, "logout", {}, auth=auth)).status == 401
            assert (await post(home, "login", dict(token=value))).status == 401


@run
async def test_busy_workers_tell_nothing_and_use_up_no_try(site):  # noqa: F811
    home = mount(site, parent_pin=True)
    await admin(home, "pin", {"pin": "246810"})
    live = number(home)
    good = dict(code=home.codes[0], number=live.digits, pin="246810")
    with patch.object(routes, "WORKERS", 0):
        answers = [await post(home, "signin", body, source=f"198.51.100.{i}") for i, body in enumerate([good, dict(good, number="1" * 10)] * 4)]
    assert {(r.status, r.text) for r in answers} == {(503, answers[0].text)}
    assert (await post(home, "signin", good)).status == 200


@run
async def test_a_page_of_one_family_never_acts_on_another(home):
    first, second = await signin(home), await signin(home, home.b)
    answer = await home.public.get(API + "overview", headers={"Cookie": first["Cookie"]})  # The first read is the only one without the session.
    page = {routes.SESSION: answer.headers[routes.SESSION]}
    assert page[routes.SESSION] == first[routes.SESSION] == (await request(home, first, "sessions"))["sessions"][0]["id"]
    before = home.sessions.path.read_bytes()
    # The cookie is the browser's, and a sign-in in another tab has replaced it while a question was open.
    live = number(home, home.b)
    approve = dict(number=live.digits)
    others = {name for _, name in routes.content.ACTIONS} | {"sessions", "board", "board/qr"}
    for wrong in (page, {routes.SESSION: ""}, None):
        headers = {**GUARDS, **second, **(wrong or {})}
        if wrong is None:
            del headers[routes.SESSION]
        for method, name, body in [*((m, n, {"confirm": "TÖRLÉS"}) for m, n in PROTECTED if m != "GET"), ("POST", "logout", {}), ("POST", "logout-all", {}),
                                   ("DELETE", "sessions", {"id": "x"}), ("POST", "history/search", {}), ("POST", "approve", approve)]:
            assert (await home.public.request(method, API + name, json=body, headers=headers)).status == 409, (name, wrong)
        for name in others - {"overview", "history/search", "progress"}:
            assert (await home.public.get(API + name, headers=headers)).status == 409, (name, wrong)
        assert (await home.public.get(API + "overview", headers=headers)).status == (200 if wrong is None else 409)
    assert home.sessions.path.read_bytes() == before
    assert (await post(home, "approve", approve, auth=second)).status == 200  # The number was not used up.
    assert (await request(home, {**first, **page}, "overview"))["name"] == "Menta"
    await request(home, second, "overview")


@run
async def test_a_body_that_never_comes(home):
    async def nothing():
        await asyncio.Event().wait()

    stream = SimpleNamespace(content_length=100, content_type="application/json", headers=CIMultiDict({**GUARDS, "Content-Type": "application/json"}),
                             content=SimpleNamespace(readany=nothing))
    with patch.object(routes, "BODY_WAIT", .01), pytest.raises(web.HTTPRequestTimeout):
        await routes.read_body(stream, GUARDS["Origin"])
    with patch.object(routes, "read_body", side_effect=AssertionError("read")):  # Without a session nothing is read.
        for path in ("logout", "logout-all", "approve", "board/create"):
            assert (await post(home, path, {})).status == 401


@run
async def test_no_number_before_there_is_a_code(site):  # noqa: F811
    home = mount(site)
    assert home.sessions.ready(home.a.scope)
    home.sessions.robots.pop("unit1")
    assert not home.sessions.ready(home.a.scope)


@run
async def test_number_works_once_under_parallel_requests(home):
    live = number(home)
    body = dict(code=home.codes[0], number=live.digits)
    results = await asyncio.gather(*(post(home, "signin", body, source=f"198.51.100.{i}") for i in range(6)))
    assert sorted(r.status for r in results) == [200] + [401] * 5
    assert {r.text for r in results if r.status == 401} == {WRONG}
    assert len(stored(home)["rows"]) == 1
    assert number(home) is not live


@run
async def test_number_repeats_expires_and_is_limited(home):
    seen = set()
    for minute in range(10):
        with later(minute * 181):
            live = number(home)
            assert number(home) is live and live.digits not in seen
            seen.add(live.digits)
    with later(10 * 181):
        live, wait = home.sessions.number(home.a.scope)
        assert live is None and 0 < wait <= 3600 - 10 * 181 + 1
        assert (await admin(home, "status"))["numbers_blocked_until"] == pytest.approx(time.time() + wait, abs=2)
        assert number(home, home.b)  # The other robot has its own count.
        await admin(home, "unblock", {})
        assert number(home) and (await admin(home, "status"))["numbers_blocked_until"] is None


@run
async def test_guessing_is_reported(home):
    for index in range(portal.GUESSING):
        assert (await admin(home, "status"))["guessing"] is False
        await post(home, "signin", dict(code=home.codes[0], number="1" * 10), source=f"198.51.100.{index}")
    assert (await admin(home, "status"))["guessing"] is True
    assert (await admin(home, "status", svc=home.b))["guessing"] is False
    with later(3601):
        assert (await admin(home, "status"))["guessing"] is False


# --- Limits ------------------------------------------------------------------------------------------------------------------

@run
async def test_limit_per_source_for_all_three(home):
    live = number(home)
    for index in range(10):
        path = ("signin", "approve", "login")[index % 3]
        assert (await post(home, path, {}, source="203.0.113.5")).status == 401
    body = dict(code=home.codes[0], number=live.digits)
    for path in ("signin", "approve", "login"):
        response = await post(home, path, body, source="203.0.113.5")
        assert response.status == 429 and 0 < int(response.headers["Retry-After"]) <= 600
    assert (await post(home, "signin", body, source="203.0.113.6")).status == 200


def test_ipv6_sites_and_eviction():
    limiter = limits.Limiter()
    for index in range(60):
        assert not limiter.wait(f"2001:db8:1:{index // 10:x}::{index:x}")
    size = len(limiter.tries)
    assert size == 7 and limiter.wait("2001:db8:1:ffff::1") and len(limiter.tries) == size  # A refused site adds no row.
    assert not limiter.wait("2001:db8:2::1")
    single = limits.Limiter()
    assert [bool(single.wait(f"2001:db8:1:1::{index:x}")) for index in range(11)] == [False] * 10 + [True]
    full = limits.Limiter()
    with patch.object(limits, "SIZE", 3):
        for index in range(5):
            assert not full.wait(f"192.0.2.{index}")  # The oldest goes, a new source is never refused.
    assert [str(key) for key in full.tries] == ["192.0.2.2", "192.0.2.3", "192.0.2.4"]
    with patch.object(limits.time, "monotonic", return_value=time.monotonic() + 600):
        assert not single.wait("2001:db8:1:1::1")


@run
async def test_forwarded_address_counts_only_from_the_proxy(home):
    home.public.peer = "203.0.113.9"  # Not the proxy: what it claims does not matter.
    statuses = [(await post(home, "signin", {}, source=f"198.51.100.{i}")).status for i in range(11)]
    assert statuses == [401] * 10 + [429]


@pytest.mark.parametrize("proxies", [None, [], "192.0.2.7", ["nonsense"], [5]])
@run
async def test_off_without_trusted_proxies(home, proxies):
    home.config["portal"]["trusted_proxies"] = proxies
    home.registry.config = home.config
    sessions = Sessions(home.registry)
    sessions.reconcile()
    assert not sessions.trusted and not sessions.ready(home.a.scope) and sessions.status(home.a.scope)["signin_ready"] is False
    home.registry.portal = sessions
    app = web.Application()
    assert routes.register(app, home.config, home.registry)
    client = Client(app)
    assert json.loads((await client.get(API + "signin")).text) == {"enabled": False, "pin": False}
    live = sessions.number(home.a.scope)[0]
    response = await client.post(API + "signin", headers=GUARDS, json=dict(code=home.codes[0], number=live.digits))
    assert (response.status, response.text) == (401, WRONG)


# --- Fresh approval ---------------------------------------------------------------------------------------------------------

@run
async def test_fresh_approval_per_protected_action(home):
    seed(home.a, "Mira", 1)
    auth = await signin(home)
    actions = {(method, name) for method, name in routes.content.ACTIONS if method != "GET"} - {("POST", "history/search")}
    assert actions <= set(PROTECTED)
    with later(599):
        await request(home, auth, "board")
    with later(601):
        for method, path in PROTECTED:
            answer = await request(home, auth, path, method, status=403)
            assert answer["reason"] == "approval"
        for path in ("overview", "history", "memories", "children", "usage", "settings", "sessions"):
            await request(home, auth, path)
        assert (await request(home, auth, "sessions"))["approved_until"] is None
        await request(home, auth, "history/search", "POST", {})
        assert home.a.history.read(home.a.history.dates()[0])
        live = number(home)
        answer = json.loads((await post(home, "approve", dict(number=live.digits), auth=auth)).text)
        assert answer == {"ok": True, "approved_until": pytest.approx(time.time() + 600, abs=2)}
        await request(home, auth, "board")
        await request(home, auth, "logout-all", "POST")
    assert stored(home)["robots"]["unit1"]["notices"] == ["signin", "approval"]


@run
async def test_approve_only_this_session_and_only_the_own_number(home):
    first, second, theirs = await signin(home), await signin(home), await signin(home, home.b)
    with later(700):
        other, live = number(home, home.b), number(home)
        for auth, digits in ((first, other.digits), (first, "1" * 10), (theirs, live.digits)):
            response = await post(home, "approve", dict(number=digits), auth=auth)
            assert response.status == 401 and json.loads(response.text) == {"error": routes.FAILED, "reason": "number"}
        ended = await post(home, "approve", dict(number=live.digits))
        assert ended.status == 401 and "reason" not in json.loads(ended.text)
        assert home.sessions.live("unit1") is live
        results = await asyncio.gather(*(post(home, "approve", dict(number=live.digits), auth=first) for _ in range(4)))
        assert sorted(r.status for r in results) == [200, 401, 401, 401]
        await request(home, first, "board")
        await request(home, second, "board", status=403)


@run
async def test_get_changes_nothing(home):
    auth = await cookie(home, home.a)
    before = {p: p.read_bytes() for p in home.registry.data.rglob("*") if p.is_file()}
    assert await request(home, auth, "board") == await request(home, auth, "board/qr") == {"url": None}
    await request(home, auth, "sessions")
    assert {p: p.read_bytes() for p in home.registry.data.rglob("*") if p.is_file()} == before
    url = (await request(home, auth, "board/create", "POST"))["url"]
    assert url.startswith(BOARD) and (await request(home, auth, "board"))["url"] == url
    assert (await home.public.post(API + "board/create", json={}, headers=auth)).status == 403


@run
async def test_no_board_address(home):
    app = web.Application()
    assert routes.register(app, dict(home.registry.config, board={}), home.registry)
    auth, client = await cookie(home, home.a), Client(app)
    for path in ("board/create", "board/rotate"):
        response = await client.post(API + path, json={}, headers={**GUARDS, **auth})
        assert response.status == 404 and json.loads(response.text) == {"error": "Ezen a szerveren nincs beállítva a tábla címe."}


# --- Sessions ----------------------------------------------------------------------------------------------------------------

@run
async def test_session_ends_unused_and_after_a_day(home):
    auth = await signin(home)
    with later(7100):
        await request(home, auth, "overview")
    used = stored(home)["rows"]
    with later(7130):
        await request(home, auth, "overview")
    assert stored(home)["rows"] == used  # At most once a minute.
    with later(7100 + 7190):
        await request(home, auth, "overview")
    with later(7100 + 7190 + 7201):
        await request(home, auth, "overview", status=401)
    auth = await signin(home)
    for hour in range(1, 24):
        with later(hour * 3600):
            await request(home, auth, "overview")
    with later(86401):
        await request(home, auth, "overview", status=401)


@run
async def test_list_and_end_sessions(home):
    mine, second, theirs = await signin(home), await signin(home), await signin(home, home.b)
    rows = (await request(home, mine, "sessions"))["sessions"]
    assert [r["current"] for r in rows] == [True, False] and len({r["id"] for r in rows}) == 2
    other, = (await request(home, theirs, "sessions"))["sessions"]
    await request(home, mine, "sessions", "DELETE", dict(id=other["id"]), 404)
    with later(700):  # Signing out never needs an approval.
        await request(home, mine, "sessions", "DELETE", dict(id=rows[1]["id"]))
        await request(home, second, "overview", status=401)
        await request(home, mine, "overview")
        await request(home, theirs, "overview")
    await request(home, mine, "sessions", "DELETE", dict(id=rows[1]["id"]), 404)


@pytest.mark.parametrize("agent,name", [
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile/15E Safari/604.1", "Telefon, Safari"),
    ("Mozilla/5.0 (iPad; CPU OS 17_0) CriOS/120 Mobile Safari", "Táblagép, Chrome"),
    ("Mozilla/5.0 (Linux; Android 14; SM-X200) Chrome/130 Safari", "Táblagép, Chrome"),
    ("Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537 Edg/130", "Számítógép, Edge"),
    ("Mozilla/5.0 (X11; Linux) Firefox/130", "Számítógép, Firefox"), ("", "Számítógép, böngésző")])
def test_coarse_name(agent, name):
    assert routes.browser_name(agent) == name


@pytest.mark.parametrize("old", ["{}", None])
@run
async def test_old_file_means_nobody_is_signed_in(home, old):
    auth = await signin(home)
    old = old or json.dumps({"a" * 64: dict(kind="session", device="unit1", binding=["legacy", "first", "default"], issued=int(time.time()))})
    home.sessions.path.write_text(old)
    fresh = Sessions(home.registry)
    fresh.reconcile()
    assert fresh.rows == {} and not fresh.resolve(auth["Cookie"].split("=")[1])
    assert fresh.status(home.a.scope)["sessions"] == 0


# --- Sign-out, reassignment, failed writes --------------------------------------------------------------------------------------

def held(home, during):
    """Run `during` when a sign-in has passed the check in memory and before it reaches the file."""
    original = home.sessions._pin_right

    def pause(*args):
        during()
        return original(*args)
    return patch.object(home.sessions, "_pin_right", pause)


@pytest.mark.parametrize("change", ["logout", "code", "pin", "household"])
@run
async def test_nothing_overtakes_a_signin_in_flight(home, change):
    pending = await link(home, home.a)
    setup = home.registry.config["_households"]

    def during():
        if change == "logout":
            home.sessions.logout_all(home.a.scope)
        elif change == "code":
            home.sessions.new_code(home.a.scope)
        elif change == "pin":
            home.sessions.set_pin(home.a.scope, "123456")
        else:
            moved = json.loads(json.dumps(setup))
            moved["devices"]["unit1"]["household"] = "second"
            for data in (moved, setup):  # There and back again at once.
                home.registry.config["_households"] = data
                home.registry.scopes()

    live = number(home)
    with held(home, during):
        response = await post(home, "signin", dict(code=home.codes[0], number=live.digits))
    assert (response.status, response.text) == (401, WRONG)
    assert not [r for r in stored(home)["rows"].values() if r["kind"] == "session"]
    assert home.sessions.live("unit1") is None
    assert (await login(home, pending)).status == (200 if change == "code" else 401)


@run
async def test_signout_waits_behind_a_signin_that_is_being_written(home):
    """The sign-in passed every check. The sign-out comes while its file is written, and still ends it."""
    live, writing, go = number(home), threading.Event(), threading.Event()
    original = portal.atomic_json

    def slow(*args):
        writing.set()
        assert go.wait(5)
        original(*args)

    with patch.object(portal, "atomic_json", slow):
        entering = asyncio.create_task(post(home, "signin", dict(code=home.codes[0], number=live.digits)))
        await asyncio.to_thread(writing.wait, 5)
        leaving = asyncio.create_task(asyncio.to_thread(home.sessions.logout_all, home.a.scope))
        while "unit1" not in home.sessions.closed:
            await asyncio.sleep(0.005)
        go.set()
        response, _ = await asyncio.gather(entering, leaving)
    assert response.status == 200 and not stored(home)["rows"] and not home.sessions.closed
    await request(home, {"Cookie": routes.COOKIE + "=" + response.cookies[routes.COOKIE].value}, "overview", status=401)


@run
async def test_failed_writes(home):
    auth, theirs = await signin(home), await signin(home, home.b)
    live = number(home)
    with patch.object(portal, "atomic_json", side_effect=OSError):
        response = await post(home, "signin", dict(code=home.codes[0], number=live.digits))
        assert response.status == 503 and not response.cookies
        assert home.sessions.live("unit1") is None  # Used up, and no session.
        with pytest.raises(OSError):
            home.sessions.logout_all(home.a.scope)
        assert (await home.public.get(API + "overview", headers=auth)).status in (401, 503)  # Refused until it can be written.
    assert len(stored(home)["rows"]) == 2
    home.sessions.reconcile()  # Comes every second.
    assert [r["device"] for r in stored(home)["rows"].values()] == ["unit2"] and not home.sessions.closed
    await request(home, auth, "overview", status=401)
    await request(home, theirs, "overview")


@run
async def test_another_household_gets_another_code(home):
    auth, code = await signin(home), home.codes[0]
    home.registry.config["_households"]["devices"]["unit1"]["household"] = "second"
    await request(home, auth, "overview", status=401)
    moved = home.registry.resolve_robot("unit1")
    assert home.sessions.status(moved)["code"] != code
    assert home.sessions.status(moved)["sessions"] == 0


@run
async def test_restart(home):
    auth, live = await signin(home), number(home)
    again = Sessions(home.registry)
    again.reconcile()
    assert again.resolve(auth["Cookie"].split("=")[1]) == home.a.scope
    assert again.status(home.a.scope)["code"] == home.codes[0] and again.live("unit1") is None
    assert not again.check(live.digits, code=home.codes[0])
    assert again.notices("unit1") == ("signin",)
    again.told(home.a.scope, ("signin",))
    assert again.notices("unit1") == () and Sessions(home.registry)._read()["robots"]["unit1"]["notices"] == []


# --- The PIN -----------------------------------------------------------------------------------------------------------------------

@run
async def test_pin(site):  # noqa: F811
    home = mount(site)
    old = await signin(home)
    mount(site, parent_pin=True)
    home.sessions.reconcile()
    await request(home, old, "overview", status=401)  # Turning it on ends all sessions.
    status = await admin(home, "status")
    assert status["pin_required"] and not status["pin_set"] and not home.sessions.ready(home.a.scope)
    assert json.loads((await home.public.get(API + "signin")).text) == {"enabled": True, "pin": True}
    body = dict(code=home.codes[0], number=number(home).digits, pin="123456")
    assert (await post(home, "signin", body)).status == 401  # Not set: nobody can sign in.
    for bad in ("12345", "1234567890123", "abcdef", 123456, ""):
        await admin(home, "pin", dict(pin=bad), status=400)
    await admin(home, "pin", dict(pin="123456"))
    assert (await admin(home, "status"))["pin_set"] and home.sessions.ready(home.a.scope) and "123456" not in home.sessions.path.read_text()
    auth = await signin(home, pin="123456")
    with later(700):
        for pin, status in (("000000", 401), (None, 401), ("123456", 200)):
            response = await post(home, "approve", dict(number=number(home).digits, pin=pin), auth=auth)
            assert response.status == status
    await admin(home, "pin", dict(pin="654321"))
    await request(home, auth, "overview", status=401)  # So does changing it.
    await admin(home, "pin", dict(pin=None))
    assert not home.sessions.ready(home.a.scope)


@run
async def test_three_pin_tries_under_parallel_requests(site):  # noqa: F811
    home = mount(site, parent_pin=True)
    home.sessions.set_pin(home.a.scope, "123456")
    live, original = number(home), portal._scrypt
    with patch.object(portal, "_scrypt", side_effect=original) as scrypt:
        def body(pin="999999", digits=live.digits):
            return dict(code=home.codes[0], number=digits, pin=pin)
        wrong = await asyncio.gather(*(post(home, "signin", body(digits="1" * 10), source=f"198.51.100.{i}") for i in range(20)))
        assert not scrypt.called and live.tries == 0  # A wrong number costs no scrypt and no try.
        results = await asyncio.gather(*(post(home, "signin", body(), source=f"203.0.113.{i}") for i in range(20)))
        assert scrypt.call_count == 3
        assert {(r.status, r.text) for r in wrong + results} == {(401, WRONG)}
        assert home.sessions.live("unit1") is None
        assert (await post(home, "signin", body("123456"))).status == 401
    await signin(home, pin="123456")


@run
async def test_private_admin(home):
    auth = await signin(home)
    number(home)
    status = await admin(home, "status")
    assert status == dict(code=home.codes[0], sessions=1, pin_required=False, pin_set=False, numbers_blocked_until=None, guessing=False, signin_ready=True)
    for path in ("code", "unblock", "pin"):
        assert (await home.private.post("/api/portal/" + path, json={"pin": None})).status == 403
        assert (await home.public.post("/api/portal/" + path, json={}, headers=GUARD)).status == 404
    await admin(home, "code", {})
    assert (await admin(home, "status"))["code"] != home.codes[0]
    assert home.sessions.live("unit1") is None
    await request(home, auth, "overview")  # A new code ends the number, not the sessions.
    assert (await admin(home, "status", svc=home.b))["code"] == home.codes[1]
