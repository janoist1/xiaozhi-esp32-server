"""Drive both aiohttp routers without opening a socket."""
import asyncio
import json
import secrets
import time
from datetime import date
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from core import households
from core.admin.server import create_app
from core.board.links import Links
from core.device_scope import ScopeRegistry
from core.portal import LOGIN_TTL, SESSION_TTL, Sessions, digest
from core.portal import limits, routes
from core.utils import tts_select
from core.utils.history_store import atomic_json
from tests.ai_robot_paths import load_module
from tests.test_admin_api import Client, GUARD

BASE = "https://family.example"
BOARD = "https://board.example"
GUARDS = {"Origin": BASE, "X-Mikrobi-Portal": "1"}
DAY = date.today().isoformat()
API = "/portal/api/"
READS = ("overview", "history", "memories", "children", "usage", "board", "board/qr", "settings")


def run(test):
    """The server image has no asyncio plugin for pytest."""
    @wraps(test)
    def sync(*args, **kwargs):
        asyncio.run(test(*args, **kwargs))
    return sync


def config():
    return dict(portal=dict(enabled=True, public_base_url=BASE + "/"),
                board=dict(public_base_url=BOARD), memories=dict(enabled=False),
                plugins=dict(family_memory=dict(file=str(Path("family.json").absolute()))),
                _households=dict(devices={"unit1": dict(name="Menta", household="first")},
                                 households={"first": {}, "second": {}}, profiles={}))


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    monkeypatch.setattr(routes, "links", Links())
    monkeypatch.setattr(tts_select, "_metrics", {})
    monkeypatch.setattr(tts_select, "_dirty_at", None)
    cfg = config()
    registry = ScopeRegistry(cfg)
    cfg["_households"]["devices"]["unit2"] = dict(name="Bodza", household="second")
    first = registry.resolve_robot("unit1")
    second = registry.resolve_robot("unit2")
    a, b = [registry.services_for(scope) for scope in (first, second)]
    app = web.Application()
    assert routes.register(app, cfg, registry)
    try:
        yield SimpleNamespace(public=Client(app), private=Client(create_app(a, registry)),
                              registry=registry, sessions=registry.portal, a=a, b=b, config=cfg)
    finally:
        registry.close()


async def link(site, svc):
    resp = await site.private.post("/api/portal/link?scope=" + svc.scope.key, json={}, headers=GUARD)
    assert resp.status == 200
    data = json.loads(resp.text)
    assert data["url"].startswith(BASE + "/portal/login#")
    assert data["qr"] is None or "<svg" in data["qr"]
    return data["url"].split("#")[1]


async def login(site, token):
    return await site.public.post(API + "login", headers=GUARDS, json={"token": token})


def opened(site, response):
    """What a page of this new session sends: the browser's cookie, and which session it was opened with."""
    token = response.cookies[routes.COOKIE].value
    return {"Cookie": routes.COOKIE + "=" + token, routes.SESSION: site.sessions.public_id(token)}


async def cookie(site, svc):
    response = await login(site, await link(site, svc))
    assert response.status == 200
    return opened(site, response)


async def request(site, auth, path, method="GET", body=None, status=200):
    kwargs = {} if method == "GET" else {"json": {} if body is None else body}
    resp = await site.public.request(method, API + path, headers={**GUARDS, **auth}, **kwargs)
    assert resp.status == status
    for private in ("unit1", "unit2", "device_id", "session_id", "flags", "latency", "tools",
                    "audio", "score", "margin", "private-data", "household", "digested_days"):
        assert private not in resp.text
    return json.loads(resp.text)


@pytest.mark.parametrize("options", [None, {}, {"enabled": False}, {"enabled": "true"},
                                      {"enabled": True, "public_base_url": "http://family.example"},
                                      {"enabled": True, "public_base_url": BASE + "/path"}])
@run
async def test_disabled(tmp_path, monkeypatch, options):
    monkeypatch.chdir(tmp_path)
    cfg = dict(config(), portal=options)
    registry = ScopeRegistry(cfg)
    app = web.Application()
    assert not routes.register(app, cfg, registry)
    assert not list(app.router.routes())
    assert not any("portal" in r.resource.canonical for r in create_app(None, registry).router.routes())


@run
async def test_private_guard_and_login(site):
    assert (await site.private.json("/api/overview"))["portal_enabled"]
    for path in ("/api/portal/link", "/api/portal/logout-all"):
        assert (await site.private.post(path, json={})).status == 403
        assert (await site.private.post(path, headers=GUARD, data="{}")).status == 415
        assert (await site.public.post(path, json={}, headers=GUARD)).status == 404
    token = await link(site, site.a)
    store = site.sessions.path
    assert token not in store.read_text() and digest(token) in store.read_text()
    for path in ("/portal", "/portal/", "/portal/login", "/portal/static/portal.js", "/portal/static/portal.css"):
        page = await site.public.get(path)
        assert page.status == 200 and not page.cookies
        assert page.headers["Cache-Control"] == "no-store"
        assert page.headers["Referrer-Policy"] == "no-referrer"
        assert page.headers["X-Content-Type-Options"] == "nosniff"
        csp = page.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    html = (routes.STATIC / "index.html").read_text()
    js = (routes.STATIC / "portal.js").read_text()
    assert "<style" not in html and "<script>" not in html and "innerHTML" not in js
    assert js.index("replaceState") < js.index('api("login"')
    for path, status in (("login", 405), ("unknown", 404)):
        response = await site.public.get(API + path)
        assert response.status == status and response.headers["Cache-Control"] == "no-store"
        assert set(json.loads(response.text)) == {"error"}
    assert (await login(site, secrets.token_urlsafe(32))).status == 401
    responses = await asyncio.gather(login(site, token), login(site, token))
    assert sorted(r.status for r in responses) == [200, 401]
    response = next(r for r in responses if r.status == 200)
    assert response.headers["Cache-Control"] == "no-store"
    session = response.cookies["__Host-mikrobi_portal"]
    assert session["secure"] and session["httponly"] and session["samesite"] == "Strict"
    assert session["path"] == "/" and not session["domain"] and int(session["max-age"]) == 86400
    assert session.value not in store.read_text() and digest(session.value) in store.read_text()
    assert token not in response.text and session.value not in response.text
    assert Sessions(site.registry).resolve(session.value) == site.a.scope
    assert (await login(site, session.value)).status == 401


@run
async def test_expiry_and_limit(site):
    token = await link(site, site.a)
    with patch("core.portal.time.time", return_value=time.time() + LOGIN_TTL):
        assert (await login(site, token)).status == 401
    auth = await cookie(site, site.a)
    for _ in range(limits.PER_SOURCE - 2):
        assert (await login(site, "wrong")).status == 401
    limited = await login(site, "wrong")
    assert limited.status == 429 and 0 < int(limited.headers["Retry-After"]) <= limits.WINDOW
    await request(site, auth, "overview")
    with patch("core.portal.time.time", return_value=time.time() + SESSION_TTL):
        await request(site, auth, "overview", status=401)


@run
async def test_oldest_dropped_and_logout(site):
    tokens = [site.sessions.login(site.sessions.issue(site.a.scope)) for _ in range(6)]
    assert not site.sessions.resolve(tokens[0])
    assert all(site.sessions.resolve(t) for t in tokens[1:])
    auth = {"Cookie": routes.COOKIE + "=" + tokens[-1], routes.SESSION: site.sessions.public_id(tokens[-1])}
    await request(site, auth, "logout", "POST")
    await request(site, auth, "overview", status=401)
    assert site.sessions.resolve(tokens[1])


@pytest.mark.parametrize("change", ["removed", "household", "profile"])
@run
async def test_reassignment_and_return(site, change):
    auth = await cookie(site, site.a)
    token = await link(site, site.a)
    old = site.config["_households"]
    changed = json.loads(json.dumps(old))
    if change == "removed":
        del changed["devices"]["unit1"]
    elif change == "household":
        changed["devices"]["unit1"]["household"] = "second"
    else:
        changed["households"]["first"]["profile"] = "changed"
    site.config["_households"] = changed
    site.registry.scopes()
    site.config["_households"] = old
    site.registry.scopes()
    await request(site, auth, "overview", status=401)
    assert (await login(site, token)).status == 401
    assert not json.loads(site.sessions.path.read_text())["rows"]


@pytest.mark.parametrize("bad", ["{", "[]", "row"])
@run
async def test_corrupt_store(site, bad):
    auth = await cookie(site, site.b)
    token = await link(site, site.a)
    path = site.sessions.path
    if bad == "row":
        bad = json.dumps(dict(json.loads(path.read_text()), invalid={}))
    path.write_text(bad)
    assert (await site.public.get(API + "overview", headers=auth)).status == 400
    assert (await login(site, token)).status == 400
    assert (await site.private.post("/api/portal/link", json={}, headers=GUARD)).status == 400
    assert path.read_text() == bad


@run
async def test_access_and_mutation_guards(site):
    for path in READS:
        await request(site, {**GUARD, "device-id": "unit1", "client-id": "demo-reserved",
                             "Authorization": "Bearer demo"}, path, status=401)
    auth = await cookie(site, site.a)
    for method, name in list(routes.content.ACTIONS) + [("POST", n) for n in ("logout", "logout-all", "board/create", "board/rotate")] + [("DELETE", "sessions")]:
        if method != "GET":
            assert (await site.public.request(method, API + name, headers=auth, json={})).status == 403
    for extra in (GUARD, {"Origin": BASE}, {"X-Mikrobi-Portal": "1"}, dict(GUARDS, Origin=BASE + "/"),
                  dict(GUARDS, Origin="https://other.example"), {**GUARDS, "X-Mikrobi-Portal": "0"}):
        assert (await site.public.post(API + "logout", headers={**auth, **extra}, json={})).status == 403
    headers = {**auth, **GUARDS}
    assert (await site.public.post(API + "logout", headers=headers, data="{}")).status == 415
    await request(site, auth, "logout", "POST", {"x": "a" * 16384}, 413)
    await request(site, auth, "logout", "POST", [], 400)
    await request(site, auth, "overview")
    assert (await site.public.post(API + "login", headers=GUARD, json={})).status == 403


def seed(service, name, amount):
    scope = service.scope
    home = scope.household
    service.member("PUT", dict(household=home, name=name + "ka", facts=["private-data"]))
    service.learning.save_child(home, dict(name=name, grade=2))
    service.learning.add_progress(home, name, [dict(topic="rímek", subject="magyar", status="practice")])
    note = dict(id=name, date=DAY, text=name, importance=2, created="private-data")
    atomic_json(service.memories.path, {"households": {home: {"notes": [note], "digested_days": []}}})
    for level in ("sure", "probable", "unknown", "too_short", "unavailable"):
        service.history.append(dict(device_id=scope.device_id, user=name, assistant="Egy negyed",
                                    session_id="private-data", flags={"riddle": True},
                                    latency={"private-data": 1}, audio="private-data",
                                    voice=dict(name=name if level == "sure" else "private-data", level=level,
                                               score=1, margin=1), tools=[dict(name="private-data")]))
    service.history.append(dict(device_id=scope.device_id, user="private-data", flags={"wake": True}))
    service.history.pending.join()
    households.record(service.config, scope.device_id, "asr_seconds", amount * 60)
    households.record(service.config, scope.device_id, "llm_calls", amount)
    tts_select.record(scope.device_id, "engine", chars=amount * 10)


@pytest.mark.parametrize("isolated", [False, True])
@run
async def test_every_endpoint_scoped_and_edits(site, isolated):
    seed(site.a, "Mira", 2)
    seed(site.b, "Palkó", 3)
    svc, other = (site.b, site.a) if isolated else (site.a, site.b)
    name, hidden, amount = ("Palkó", "Mira", 3) if isolated else ("Mira", "Palkó", 2)
    auth, theirs = await cookie(site, svc), await cookie(site, other)
    data = {}
    assert await request(site, auth, "board") == await request(site, auth, "board/qr") == {"url": None}
    made = await request(site, auth, "board/create", "POST")
    other_board = await request(site, theirs, "board/create", "POST")
    assert made == await request(site, auth, "board/create", "POST")
    for path in READS:
        await request(site, auth, path + "?scope=" + other.scope.key, status=400)
        if path == "board/qr":
            qr = await site.public.get(API + path, headers=auth)
            assert qr.status in (200, 404)
            if qr.status == 200:
                assert "<svg" in qr.text and hidden not in qr.text
            continue
        data[path] = await request(site, auth, path)
        assert hidden not in json.dumps(data[path], ensure_ascii=False)
    info = data["overview"]
    assert info["turns"] == 5 and info["minutes"] == amount
    assert info["children"] == [dict(name=name, turns=1)]
    assert info["name"] == ("Bodza" if isolated else "Menta")
    assert data["settings"] == {"voice": False, "recordings": False}
    assert info["activity"]["together"] == 1 and info["activity"]["since"] == DAY and info["memory"]["latest"][0]["text"] == name
    assert len(data["usage"]["days"]) == 14
    for period in (data["usage"]["month"], data["usage"]["days"][0]):
        assert period["turns"] == 5 and period["llm_calls"] == period["minutes"] == amount
        assert "characters" not in period
    assert all(v is None for k, v in data["usage"]["days"][1].items() if k != "date")
    assert data["children"]["names"] == [name + "ka"]
    note, = data["memories"]["notes"]
    assert (note["id"], note["text"], note["used"]) == (name, name, False)  # Memories are switched off here.
    assert [r["person"] for r in data["history"]["items"]].count("Valaki") == 4
    found = await request(site, auth, "history/search", "POST", dict(q="NEGYED", person=name, date=DAY))
    row, = found["items"]
    assert row["user"] == name
    assert data["board"] == made
    assert other_board["url"] != data["board"]["url"]
    url = (await request(site, auth, "board/rotate", "POST"))["url"]
    assert url.startswith(BOARD + "/board/") and url != data["board"]["url"]
    assert await request(site, theirs, "board") == other_board
    for method, path in routes.content.ACTIONS:
        if method != "GET":
            await request(site, auth, path, method, dict(household=other.scope.household), 400)
    await request(site, auth, "memories", "PUT", dict(id=hidden, text=name), 404)
    await request(site, auth, "memories", "PUT", dict(id=name, text="Új emlék"))
    assert (await request(site, auth, "memories"))["notes"][0]["text"] == "Új emlék"
    await request(site, auth, "memories/state", "PUT", dict(id=hidden, action="pin"), 404)
    await request(site, auth, "memories/state", "PUT", dict(id=name, action="fade"), 400)
    await request(site, auth, "memories/state", "PUT", dict(id=name, action="pin"))
    assert (await request(site, auth, "memories"))["notes"][0]["pinned"]
    await request(site, auth, "memories", "DELETE", dict(id=name))
    assert (await request(site, auth, "memories"))["notes"] == []
    profile = dict(name=name + "ka", grade=8, enabled=False, homework="hints", subjects=["angol"])
    await request(site, auth, "children", "PUT", profile)
    await request(site, auth, "children", "PUT", dict(profile, grade=11), 400)
    await request(site, auth, "children", "PUT", dict(profile, original=profile["name"], grade=None))
    assert (await request(site, auth, "children"))["children"][-1] == dict(profile, grade=None)
    await request(site, auth, "children", "DELETE", dict(name=profile["name"]))
    practice = data["children"]["progress"][0]
    await request(site, auth, "progress", "DELETE", dict(id=practice["id"]))
    assert not (await request(site, auth, "children"))["progress"]
    await request(site, auth, "history", "DELETE", dict(id=row["id"], date=DAY))
    assert len((await request(site, auth, "history"))["items"]) == 4
    await request(site, auth, "history", "DELETE", dict(date=DAY))
    assert not (await request(site, auth, "history"))["items"]
    svc.history.append(dict(device_id=svc.scope.device_id, user=name))
    await request(site, auth, "history", "DELETE", dict(confirm="TÖRLÉS"))
    assert not (await request(site, auth, "history"))["items"]
    assert len((await request(site, theirs, "history"))["items"]) == 5
    assert (await request(site, theirs, "children"))["progress"][0]["child"] == hidden
    assert (await request(site, theirs, "memories"))["notes"][0]["text"] == hidden
    second = await cookie(site, svc)
    pending = await link(site, svc)
    await request(site, auth, "logout-all", "POST")
    await request(site, second, "overview", status=401)
    assert (await login(site, pending)).status == 401
    fresh = await cookie(site, svc)
    resp = await site.private.post("/api/portal/logout-all?scope=" + svc.scope.key, headers=GUARD, json={})
    assert resp.status == 200
    await request(site, fresh, "overview", status=401)
    await request(site, theirs, "overview")


@run
async def test_pagination_mixed_legacy_day_and_erase(site):
    auth = await cookie(site, site.a)
    assert "minutes" not in await request(site, auth, "overview")
    store = site.a.history
    for index in range(22):
        store.append(dict(device_id="unit1", user=str(index), ts=DAY + f"T12:00:{index:02}"))
    store.append(dict(device_id="unit1", household="previous", user="private-data", id="old"))
    store.append(dict(device_id="other", household="first", user="private-data"))
    first = await request(site, auth, "history")
    second = await request(site, auth, "history?page=2")
    assert first["more"] and first["items"][0]["user"] == "21"
    assert not second["more"] and [r["user"] for r in second["items"]] == ["1", "0"]
    await request(site, auth, "history", "DELETE", dict(date=DAY, id="old"), 404)
    await request(site, auth, "history", "DELETE", dict(confirm="yes"), 400)
    await request(site, auth, "history", "DELETE", dict(confirm="TÖRLÉS"))
    assert not (await request(site, auth, "history"))["items"]
    assert [r["user"] for r in store.read(DAY)] == ["private-data", "private-data"]


@pytest.mark.parametrize("enabled", [False, True])
@run
async def test_public_listener_and_board_fallback(tmp_path, monkeypatch, enabled):
    monkeypatch.chdir(tmp_path)
    cfg = dict(config(), server={}, portal={"enabled": enabled})
    registry = ScopeRegistry(cfg)
    imports = {"config.logger": SimpleNamespace(setup_logging=Mock),
               "core.api.ota_handler": SimpleNamespace(OTAHandler=Mock()),
               "core.api.vision_handler": SimpleNamespace(VisionHandler=Mock()),
               "core.api.departures_line_handler": SimpleNamespace(DeparturesLineHandler=Mock())}
    with patch.dict("sys.modules", imports):
        http = load_module("http_server", "portal_http")
    server = http.SimpleHttpServer(cfg, registry)
    with patch.object(web, "AppRunner") as runner, patch.object(web, "TCPSite") as listener:
        runner.return_value.setup = AsyncMock()
        listener.return_value.start = AsyncMock(side_effect=asyncio.CancelledError)
        with pytest.raises(asyncio.CancelledError):
            await server.start()
    app = runner.call_args.args[0]
    client = Client(app)
    assert (await client.get("/portal")).status == (200 if enabled else 404)
    if enabled:
        token = registry.portal.issue(registry.resolve_robot("unit1"))
        response = await client.post(API + "login", headers=dict(GUARDS, Origin=BOARD), json={"token": token})
        assert response.status == 200 and response.cookies[routes.COOKIE]["secure"]
        req = make_mocked_request("GET", API + "overview", headers={"device-id": "unit1"}, app=app)
        with patch.object(registry, "resolve_ota") as lookup, patch.object(web.AccessLogger, "log") as log:
            response = await app._handle(req)
            assert response.status == 401
            http.AccessLogger(Mock(), "%r").log(req, response, 0)
            lookup.assert_not_called()
            log.assert_not_called()


@run
async def test_same_household_separate_stores(site):
    site.config["_households"]["devices"]["unit2"]["household"] = "first"
    other = site.registry.services_for(site.registry.resolve_robot("unit2"))
    seed(site.a, "Mira", 7)
    seed(other, "Palkó", 9)
    for service, own, hidden, amount in ((site.a, "Mira", "Palkó", 7), (other, "Palkó", "Mira", 9)):
        auth = await cookie(site, service)
        for path in ("overview", "history", "children", "memories"):
            content = json.dumps(await request(site, auth, path), ensure_ascii=False)
            assert own in content and hidden not in content
        assert (await request(site, auth, "usage"))["month"]["minutes"] == amount


@run
async def test_live_removal_and_no_board(site):
    auth = await cookie(site, site.b)
    app = web.Application()
    assert routes.register(app, dict(site.config, board={}), site.registry)
    client = Client(app)
    assert json.loads((await client.get(API + "board", headers=auth)).text) == {"url": None}
    assert (await client.get(API + "board/qr", headers=auth)).status == 404
    assert (await client.post(API + "board/rotate", json={}, headers={**GUARDS, **auth})).status == 404
    devices = site.config["_households"]["devices"]
    removed = devices.pop("unit2")
    await request(site, auth, "overview", status=401)
    devices["unit2"] = removed
    await request(site, auth, "overview", status=401)


@run
async def test_spoken_identifiers_and_mixed_day_delete(site):
    auth = await cookie(site, site.a)
    store = site.a.history
    address = ":".join(["00"] * 6)
    store.append(dict(device_id="unit1", session_id="private-data", user="unit1", voice={},
                      audio="private-data", assistant="private-data " + address))
    store.append(dict(device_id="unit1", household="previous", user="private-data"))
    row, = (await request(site, auth, "history"))["items"]
    assert row["user"] == "…" and row["assistant"] == "… …"
    await request(site, auth, "overview")
    await request(site, auth, "history", "DELETE", dict(date=DAY))
    assert [r["household"] for r in store.read(DAY)] == ["previous"]
