"""Loopback HTTP/WS tests, including private link rotation."""
import asyncio
import json
import secrets
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from core.admin.server import create_app
from core.board import UNSCOPED, assignment, hub, routes
from core.board.links import CONFIG_HINT, Links, links, qr_svg
from core.device_scope import ScopeRegistry
from tests.test_admin_api import Client, GUARD
from tools.board_demo import FRAMES


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(links, "path", tmp_path / "tokens.json")
    monkeypatch.setattr(links, "_tokens", None)
    monkeypatch.setattr(links, "_pending_revocations", set())
    monkeypatch.setattr(links, "_lock", asyncio.Lock())
    monkeypatch.setattr(hub, "boards", {})


def test_token_lookup_and_persistence(isolated):
    async def check():
        links.path.write_text(json.dumps({"aa:bb":"unbound"}))
        assert await links.resolve("unbound") is None
        token = await links.token("aa:bb")
        assert len(token) >= 32 and await Links(links.path).token("AA-BB") == token
        await links.token("second")
        with patch("secrets.compare_digest", wraps=secrets.compare_digest) as compare:
            assert await links.resolve(token) == ("aa:bb", UNSCOPED) and compare.call_count == 2
            assert await links.resolve("ő") is None and compare.call_count == 4
    asyncio.run(check())


def test_qr():
    pytest.importorskip("segno")
    assert "<svg" in qr_svg("https://example.org/board/sample")


@pytest.mark.parametrize("data", [
    "[]", "{}", '{"v":1,"ack":1,"resume":2}', '{"v":true,"ack":1}', '{"v":1,"resume":true}',
    '{"v":2,"ack":1}', '{"v":1,"resume":-1}', '{"v":1,"ack":1,"ack":2}', '{"v":1,"ack":4294967296}',
    '{"v":1,"ops":[{"op":"clear"}]}', '{"v":1,"seen":2}', '{"v":1,"seen":true}', '{"v":1,"seen":1,"ack":1}', '{"seen":1}',
])
def test_bad_controls(data):
    assert routes.control(data) is None


async def wait_for_viewer(board):
    # The upgrade can finish before the second bearer check.
    while not board.viewers:
        await asyncio.sleep(0)


def test_page_live_and_admin(isolated):
    async def check():
        app = web.Application()
        routes.register(app)
        config = {"board": {"public_base_url": "https://robot.example/"}}
        services = SimpleNamespace(config=config, history=None, turns=None, overview=lambda: {"devices":{"robot":{"name":"Robi"}}})
        async with TestClient(TestServer(app)) as public, TestClient(TestServer(create_app(services))) as private:
            with patch.dict("sys.modules", {"segno": None}):
                row, = await (await private.get("/api/boards")).json()
            assert row["qr"] is None and row["url"] == "https://robot.example/board/" + await links.token("robot")
            path = "/board/" + await links.token("robot")
            for bad in ("/board/unknown", "/board/unknown/live", "/board/unknown/manifest.webmanifest", "/board/static/manifest.webmanifest", "/board/static/other"):
                response = await public.get(bad)
                assert response.status == 404 and not await response.read()
            assert (await public.get("/api/boards")).status == 404
            page = await public.get(path)
            body = await page.text()
            assert page.status == 200 and "Mikrobi" in body and "<style" not in body
            assert "<script>" not in body and "board.js" in body
            for response in [page, await public.get("/board/static/board.js"), await public.get("/board/static/board.css")]:
                assert response.status == 200
                csp = response.headers["Content-Security-Policy"]
                assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp and "ws://127.0.0.1" in csp
                assert response.headers["Cache-Control"] == "no-store"
                assert response.headers["Referrer-Policy"] == "no-referrer"
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert "microphone=()" in response.headers["Permissions-Policy"]
                await response.read()
            assert (await public.get("/board/static/icon.png")).content_type == "image/png"
            # The manifest names the secret address: only that address has it, and the page does not offer it to every browser.
            manifest = await public.get(path + "/manifest.webmanifest")
            assert manifest.status == 200 and manifest.content_type == "application/manifest+json"
            assert {name: manifest.headers[name] for name in ("Cache-Control", "Referrer-Policy", "Content-Security-Policy")} == {
                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Content-Security-Policy": page.headers["Content-Security-Policy"].replace("frame-src 'self'; ", "")}
            assert "frame-src 'self'" in page.headers["Content-Security-Policy"]  # Also without a chess service: it may come while the page is open.
            assert "manifest-src 'self'" in page.headers["Content-Security-Policy"]
            assert (await manifest.json(content_type=None))["start_url"] == path and "manifest" not in body

            b = hub.board("robot")
            b.session = "lesson_demo"
            async with public.ws_connect(path + "/live") as ws:
                await asyncio.wait_for(wait_for_viewer(b), 1)
                for f in FRAMES:
                    assert b.publish(f["turn"], f["ops"]) == "queued"
                    assert await ws.receive_json(timeout=2) == f
                    await ws.send_json({"v":1, "ack":f["seq"]})
                await ws.send_json({"v":1, "resume":2})
                for f in FRAMES[2:]:
                    assert await ws.receive_json(timeout=2) == f
                assert next(iter(b.viewers)).ack == 4
                await ws.send_json({"v":1, "resume":4})
                assert await ws.receive_json(timeout=2) == FRAMES[-1]
                await ws.send_json({"v":1, "ops":[{"op":"clear"}]})
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                assert b.seq == 4 and b.scene.items
            async with public.ws_connect(path + "/live") as ws:
                await ws.send_json({"v":1, "resume":0})
                for f in FRAMES:
                    assert await ws.receive_json(timeout=2) == f
                data = {"device":"robot"}
                assert (await private.post("/api/boards/rotate", json=data)).status == 403
                response = await private.post("/api/boards/rotate", json=data, headers={"X-Robi-Admin":"1"})
                updated, = await response.json()
                assert updated["url"].startswith("https://robot.example/board/")
                assert updated["url"] != row["url"]
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                assert (await public.get(path)).status == 404
                assert (await public.get(path + "/live")).status == 404
                assert (await public.get(path + "/manifest.webmanifest")).status == 404
    asyncio.run(check())


@pytest.mark.parametrize("base", [None, "http://example.org", "https://", "https://user@host",
                                  "https://host:bad", "https://host/?x=1"])
def test_https_required_even_for_rotation(isolated, base):
    async def check():
        config = {"board": {"public_base_url": base}}
        client = Client(create_app(SimpleNamespace(config=config, overview=lambda: {"devices":{"a":{}}})))
        for response in (await client.get("/api/boards", headers={"Host":"private.invalid"}),
                         await client.post("/api/boards/rotate", json={"device":"a"}, headers=GUARD)):
            assert response.status == 200
            row, = json.loads(response.body)
            assert row["url"] is row["qr"] is None and row["hint"] == CONFIG_HINT
            assert not links.path.exists()
    asyncio.run(check())


@pytest.fixture
def registry(tmp_path, isolated):
    data = {"devices":{"a":{"household":"one"}}, "households":{"one":{}, "two":{}}, "profiles":{}}
    config = {"_households":data, "board":{"public_base_url":"https://robot.example"}}
    scopes = ScopeRegistry(config, tmp_path / "data", tmp_path / "tmp")
    data["devices"]["b"] = {"household":"two"}
    return scopes


def test_selected_robot_only(registry):
    async def check():
        a, b = registry.resolve_robot("a"), registry.resolve_robot("b")
        def service(scope):
            return SimpleNamespace(scope=scope, config={}, overview=lambda: {"devices":{scope.device_id:{}}})
        registry.services_for = service
        client = Client(create_app(service(a), registry))
        first, = await client.json("/api/boards")
        second, = await client.json("/api/boards?scope=" + b.key)
        assert first["device"] == "a" and second["device"] == "b"
        assert second["url"].startswith("https://robot.example/board/")
        assert first["url"] != second["url"]
        rotate = "/api/boards/rotate?scope=" + b.key
        assert (await client.post(rotate, json={"device":"a"}, headers=GUARD)).status == 400
        updated = await client.post(rotate, json={"device":"b"}, headers=GUARD)
        assert json.loads(updated.body)[0]["url"] != second["url"]
        assert (await client.json("/api/boards"))[0]["url"] == first["url"]
    asyncio.run(check())


@pytest.mark.parametrize("suffix", ["", "/live"])
@pytest.mark.parametrize("device", ["a", "b"])
def test_lazy_revocation_before_page_or_upgrade(registry, device, suffix):
    async def check():
        app = web.Application()
        routes.register(app, registry)
        client = Client(app)
        scope = registry.resolve_robot(device)
        token = await links.token(device, scopes=registry, scope=scope)
        board = hub.board(device, assignment(scope))
        viewer = board.subscribe()
        board.publish(1, FRAMES[0]["ops"])
        data = registry.config["_households"]["devices"]
        original = data.pop(device)
        if suffix:
            data[device] = {"household":"one" if device == "b" else "two"}
        response = await client.get("/board/" + token + suffix)
        assert response.status == 404
        assert viewer.closed.is_set() and viewer.queue.empty() and not board.viewers
        assert not board.log and not board.scene.items and not board.log_bytes
        data[device] = original
        assert await Links(links.path).resolve(token, registry) is None
        assert await links.token(device, scopes=registry, scope=scope) != token
    asyncio.run(check())


def test_idle_socket_revoked_on_reload(registry):
    async def check():
        token = await links.token("a", scopes=registry, scope=registry.resolve_robot("a"))
        board = hub.board("a", assignment(registry.resolve_robot("a")))
        viewer = board.subscribe()
        board.publish(1, FRAMES[0]["ops"])
        app = web.Application()
        routes.register(app, registry)
        app.freeze()
        await app.startup()
        try:
            await asyncio.sleep(0)
            data = registry.config["_households"]
            registry.config["_households"] = dict(data, devices={})
            assert not registry.scopes()
            # Restoring the device before the next timer tick must not restore its bearer.
            registry.config["_households"] = data
            assert registry.scopes()
            await asyncio.wait_for(viewer.closed.wait(), .5)
            assert not board.log and not board.scene.items
            assert await links.resolve(token, registry) is None
        finally:
            await app.cleanup()
    asyncio.run(check())


@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize("reload", [False, True])
def test_generation_stops_live_and_replay_before_reconciliation(registry, replay, reload):
    async def check():
        board = hub.board("a", assignment(registry.resolve_robot("a")))
        viewer = board.subscribe()
        other = hub.board("b", assignment(registry.resolve_robot("b"))).subscribe()
        for frame in FRAMES[:2]:
            assert board.publish(frame["turn"], frame["ops"]) == "queued"
        if replay:
            viewer.discard()
            viewer.queue.put_nowait(0)
        sent = []

        async def send_str(message):
            sent.append(json.loads(message)["seq"])
            if reload:
                data = registry.config["_households"]
                registry.config["_households"] = dict(data, devices={**data["devices"], "a": {"household": "two"}})
                registry.resolve_robot("a")
                assert viewer.closed.is_set() and viewer.queue.empty()
                assert not board.scene.items and not board.log
            else:
                # Exercise the generation guard independently of queue cleanup and close.
                board.generation += 1
                assert not viewer.closed.is_set()
            assert viewer.generation != board.generation
            assert board.publish(2, FRAMES[0]["ops"]) == "stale"

        app = web.Application()
        routes.register(app, registry)
        app.freeze()
        await app.startup()
        try:
            async with links._lock:
                await asyncio.wait_for(routes.send(SimpleNamespace(send_str=send_str), viewer, board), 1)
                assert sent == [1]
                assert viewer.closed.is_set() and viewer.close_code == 4001
                assert not other.closed.is_set()
        finally:
            await app.cleanup()
    asyncio.run(check())


def test_reload_fences_returning_assignment_before_watcher_runs(registry):
    async def check():
        scope = registry.resolve_robot("a")
        token = await links.token("a", scopes=registry, scope=scope)
        other = await links.token("b", scopes=registry, scope=registry.resolve_robot("b"))
        board = hub.board("a", assignment(scope))
        viewer = board.subscribe()
        board.publish(1, FRAMES[0]["ops"])
        app = web.Application()
        routes.register(app, registry)
        app.freeze()
        blocked, release = asyncio.Event(), asyncio.Event()

        async def pause(resolve):
            blocked.set()
            await release.wait()

        def reload():
            original = registry.config["_households"]
            registry.config["_households"] = dict(original, devices={"b": original["devices"]["b"]})
            assert registry.resolve_robot("a") is None
            registry.config["_households"] = original
            assert registry.resolve_robot("a") == scope

        with patch.object(links, "reconcile", pause):
            await app.startup()
            try:
                await asyncio.wait_for(blocked.wait(), 1)
                await asyncio.to_thread(reload)
                assert viewer.closed.is_set() and not board.log and not board.scene.items
                assert await links.resolve(token, registry) is None
                assert await Links(links.path).resolve(token, registry) is None
                assert await links.token("a", scopes=registry, scope=scope) != token
                assert await links.resolve(other, registry) == ("b", assignment(registry.resolve_robot("b")))
            finally:
                release.set()
                await app.cleanup()
    asyncio.run(check())


def test_page_and_upgrade_share_initial_lookup_cap(isolated):
    async def check():
        app = web.Application()
        routes.register(app)
        client = Client(app)
        release, full = asyncio.Event(), asyncio.Event()

        async def stall(*args):
            if resolve.await_count == routes.LOOKUP_LIMIT:
                full.set()
            await release.wait()

        paths = ("/board/token", "/board/token/live")
        with patch.object(links, "resolve", side_effect=stall) as resolve:
            tasks = [asyncio.create_task(client.get(paths[i % 2])) for i in range(routes.LOOKUP_LIMIT)]
            try:
                await asyncio.wait_for(full.wait(), 1)
                for path in paths:
                    assert (await client.get(path)).status == 503
                assert resolve.await_count == routes.LOOKUP_LIMIT
                assert not routes.slots
            finally:
                release.set()
                await asyncio.gather(*tasks)
            assert not routes.pending_lookups
            assert (await client.get(paths[0])).status == 404
    asyncio.run(check())


@pytest.mark.parametrize("suffix", ["", "/live"])
def test_initial_lookup_deadline_and_off_loop_scope_io(registry, suffix):
    async def check():
        scope = registry.resolve_robot("a")
        token = await links.token("a", scopes=registry, scope=scope)
        app = web.Application()
        routes.register(app, registry)
        main = threading.get_ident()
        release = threading.Event()

        def slow_scope(device):
            assert threading.get_ident() != main
            assert release.wait(2)
            return scope

        with patch.object(registry, "resolve_robot", side_effect=slow_scope) as resolve, \
                patch.object(routes, "DEADLINE", .05):
            try:
                response = await asyncio.wait_for(Client(app).get("/board/" + token + suffix), 1)
                assert response.status == 503
                resolve.assert_called_once_with("a")
                assert not routes.slots
            finally:
                release.set()
    asyncio.run(check())


def test_serialized_off_loop_persistence_and_rotation(isolated):
    from core.utils.history_store import atomic_json

    async def check():
        main = threading.get_ident()
        def read():
            assert threading.get_ident() != main
            return {}
        def save(path, rows):
            assert threading.get_ident() != main
            atomic_json(path, rows)
        with patch.object(links, "_read", read), patch("core.board.links.atomic_json", save):
            tokens = await asyncio.gather(links.token("a"), links.token("b"))
            assert len(json.loads(links.path.read_text())) == 2
            viewer = hub.board("a").subscribe()
            with patch("core.board.links.atomic_json", side_effect=OSError):
                with pytest.raises(OSError):
                    await links.token("a", rotate=True)
            assert viewer.closed.is_set() and await links.resolve(tokens[0]) is None
            assert await Links(links.path).resolve(tokens[0]) is None
            assert await links.token("a", rotate=True) != tokens[0]
            assert viewer.closed.is_set() and await links.resolve(tokens[0]) is None
    asyncio.run(check())


def test_upgrade_caps_include_pending_sockets(isolated):
    async def check():
        pending = asyncio.Event()
        async def prepare(req):
            await pending.wait()
        ws = Mock(prepare=prepare, close=AsyncMock(), headers={})
        req = SimpleNamespace(host="host", app={routes.SCOPES:None}, match_info={"token":"bad"})
        with patch.object(web, "WebSocketResponse", return_value=ws), patch.object(routes, "GLOBAL_LIMIT", 4):
            tasks = [asyncio.create_task(routes.live(req, d, UNSCOPED)) for d in "aaa"]
            await asyncio.sleep(0)
            assert (await routes.live(req, "a", UNSCOPED)).status == 429
            tasks.append(asyncio.create_task(routes.live(req, "b", UNSCOPED)))
            await asyncio.sleep(0)
            assert (await routes.live(req, "c", UNSCOPED)).status == 429
            pending.set()
            await asyncio.gather(*tasks)
            assert not routes.slots
    asyncio.run(check())


@pytest.mark.parametrize("mode, code", [("rotate", 4001), ("burst", 4008), ("stall", 1000)])
def test_live_disconnects_and_releases_capacity(isolated, mode, code):
    async def check():
        token = await links.token("a")
        req = SimpleNamespace(host="host", transport=Mock(), app={routes.SCOPES:None}, match_info={"token":token})
        board = hub.board("a")
        sent = asyncio.Queue()
        incoming = asyncio.Queue()

        async def controls():
            while True:
                yield SimpleNamespace(type=WSMsgType.TEXT, data=await incoming.get())

        async def send(frame):
            sent.put_nowait(json.loads(frame))
            if mode == "stall":
                await asyncio.Future()

        ws = MagicMock(prepare=AsyncMock(), close=AsyncMock(), send_str=send, headers={})
        ws.__aiter__.side_effect = controls
        with patch.object(web, "WebSocketResponse", return_value=ws), patch.object(routes, "DEADLINE", .1):
            task = asyncio.create_task(routes.live(req, "a", UNSCOPED))
            await asyncio.wait_for(wait_for_viewer(board), 1)
            assert board.publish(1, FRAMES[0]["ops"]) == "queued"
            frame = await asyncio.wait_for(sent.get(), 1)
            assert frame["ops"] == FRAMES[0]["ops"]
            if mode == "rotate":
                await links.token("a", rotate=True)
            elif mode == "burst":
                for _ in range(2):
                    incoming.put_nowait('{"v":1,"resume":0}')
                    assert await asyncio.wait_for(sent.get(), 1) == frame
                incoming.put_nowait('{"v":1,"resume":0}')
            await asyncio.wait_for(task, 1)
            ws.close.assert_awaited_once_with(code=code)
            if mode == "stall":
                req.transport.abort.assert_called_once()
            assert not routes.slots and not board.viewers
    asyncio.run(check())


def test_close_deadline():
    async def check():
        async def stall(**kwargs):
            await asyncio.Future()
        req = SimpleNamespace(transport=Mock())
        with patch.object(routes, "DEADLINE", .01):
            await routes.close(req, SimpleNamespace(close=stall), 4008)
        req.transport.abort.assert_called_once()
    asyncio.run(check())


def test_cancelled_rotation_waits_for_atomic_write(isolated):
    from core.utils.history_store import atomic_json

    async def check():
        old = await links.token("a")
        viewer = hub.board("a").subscribe()
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()

        def delayed_save(path, rows):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
            atomic_json(path, rows)

        with patch("core.board.links.atomic_json", delayed_save):
            rotation = asyncio.create_task(links.token("a", rotate=True))
            try:
                await asyncio.wait_for(started.wait(), 1)
                rotation.cancel()
                second = asyncio.create_task(links.token("b"))
                await asyncio.sleep(0)
                assert not second.done() and viewer.closed.is_set()
                assert "a" not in links._tokens
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await rotation
            await second
        assert viewer.closed.is_set() and await links.resolve(old) is None
        assert json.loads(links.path.read_text()) == links._tokens
    asyncio.run(check())


@pytest.mark.parametrize("lazy", [False, True])
def test_failed_revocation_survives_assignment_return_and_restart(registry, lazy):
    async def check():
        scope = registry.resolve_robot("a")
        token = await links.token("a", scopes=registry, scope=scope)
        original = links.path.read_bytes()
        board = hub.board("a", assignment(scope))
        viewer = board.subscribe()
        board.publish(1, FRAMES[0]["ops"])
        devices = registry.config["_households"]["devices"]
        removed = devices.pop("a")

        def fail(path, rows):
            assert viewer.closed.is_set() and viewer.queue.empty()
            assert not board.log and not board.scene.items
            assert "a" not in links._tokens
            raise OSError("write failed")

        with patch("core.board.links.atomic_json", fail), pytest.raises(OSError):
            if lazy:
                await links.resolve(token, registry)
            else:
                await links.reconcile(registry.resolve_robot)
        devices["a"] = removed
        assert links.path.read_bytes() == original
        assert await links.resolve(token, registry) is None
        restarted = Links(links.path)
        assert await restarted.resolve(token, registry) is None
        assert await restarted.token("a", scopes=registry, scope=scope) != token
        assert json.loads(links.path.read_text())["a"]["generation"] > json.loads(original)["a"]["generation"]
        links.path.write_bytes(original)
        assert await Links(links.path).resolve(token, registry) is None
    asyncio.run(check())


@pytest.mark.parametrize("retry", ["resolve", "token", "reconcile"])
def test_pending_revocation_fences_device_until_durable(registry, retry):
    async def check():
        scope = registry.resolve_robot("a")
        token = await links.token("a", scopes=registry, scope=scope)
        devices = registry.config["_households"]["devices"]
        original = devices.pop("a")
        with patch("core.board.links.os.fsync", side_effect=OSError), \
                patch("core.board.links.atomic_json", side_effect=OSError) as fallback:
            with pytest.raises(OSError):
                await links.reconcile(registry.resolve_robot)
            devices["a"] = original
            assert await links.resolve(token, registry) is None
            with patch("secrets.token_urlsafe") as mint:
                assert await links.token("a", rotate=True, scopes=registry, scope=scope) is None
                service = SimpleNamespace(scope=scope, config={}, overview=lambda: {"devices":{"a":{}}})
                registry.services_for = lambda scope: service
                row, = await Client(create_app(service, registry)).json("/api/boards")
                assert row["url"] is row["qr"] is None
                mint.assert_not_called()
            assert fallback.call_count >= 4
            assert json.loads(links.path.read_text())["a"]["token"] == token

        if retry == "resolve":
            assert await links.resolve(token, registry) is None
        elif retry == "token":
            assert await links.token("a", scopes=registry, scope=scope) not in (None, token)
        else:
            await links.reconcile(registry.resolve_robot)
        assert await Links(links.path).resolve(token, registry) is None
    asyncio.run(check())


@pytest.mark.parametrize("corrupt", ["syntax", "row", "unreadable"])
def test_corrupt_store_disables_all_links_and_offers_recovery(isolated, corrupt):
    async def check():
        token = await links.token("a")
        rows = json.loads(links.path.read_text())
        if corrupt == "syntax":
            links.path.write_text("{")
        elif corrupt == "row":
            links.path.write_text(json.dumps({**rows, "b": {"token": "bad"}}))
        else:
            links.path.unlink()
            links.path.mkdir()
        links._tokens = None
        assert await links.resolve(token) is None
        config = {"board": {"public_base_url": "https://robot.example"}}
        client = Client(create_app(SimpleNamespace(config=config, overview=lambda: {"devices":{"a":{}}})))
        row, = await client.json("/api/boards")
        assert row["url"] is row["qr"] is None and "new links" in row["hint"] and row["rotate"]
        if corrupt == "unreadable":
            links.path.rmdir()
        response = await client.post("/api/boards/rotate", json={"device":"a"}, headers=GUARD)
        assert response.status == 200 and token not in json.loads(response.body)[0]["url"]
        assert await Links(links.path).resolve(token) is None
        links.path.write_text(json.dumps({"a":rows["a"]}))
        assert await Links(links.path).resolve(token) is None
    asyncio.run(check())


@pytest.mark.parametrize("stalled", ["prepare", "resolve", "ping", "pong"])
def test_socket_deadlines_abort_and_release_slot(isolated, stalled):
    async def check():
        token = await links.token("a")
        req = SimpleNamespace(host="host", transport=Mock(), app={routes.SCOPES:None}, match_info={"token":token})
        release = asyncio.Event()
        async def stall(*args):
            try:
                await asyncio.Future()
            finally:
                if stalled == "resolve":
                    # Links can await a pending writer even after cancellation.
                    await release.wait()
        async def controls():
            if stalled == "pong":
                yield SimpleNamespace(type=WSMsgType.PING, data=b"ping")
            await asyncio.Future()
        ws = MagicMock(prepare=AsyncMock(), close=AsyncMock(), headers={}, closed=False)
        ws.__aiter__.side_effect = controls
        with patch.object(links if stalled == "resolve" else ws, stalled, AsyncMock(side_effect=stall)) as blocked, \
                patch.object(web, "WebSocketResponse", return_value=ws) as factory, \
                patch.object(routes, "DEADLINE", .01), patch.object(routes, "HEARTBEAT", .01):
            try:
                await asyncio.wait_for(routes.live(req, "a", UNSCOPED), 1)
            finally:
                release.set()
        assert not factory.call_args.kwargs["autoping"] and not factory.call_args.kwargs["autoclose"]
        blocked.assert_awaited_once()
        req.transport.abort.assert_called_once()
        assert not routes.slots and not hub.board("a").viewers
    asyncio.run(check())


def test_resume_limit_survives_reconnects(isolated):
    async def check():
        token = await links.token("a")
        req = SimpleNamespace(host="host", app={routes.SCOPES:None}, match_info={"token":token})
        async def controls():
            yield SimpleNamespace(type=WSMsgType.TEXT, data='{"v":1,"resume":0}')
        async def reconnect(code):
            ws = MagicMock(prepare=AsyncMock(), close=AsyncMock(), headers={})
            ws.__aiter__.side_effect = controls
            with patch.object(web, "WebSocketResponse", return_value=ws):
                await routes.live(req, "a", UNSCOPED)
            ws.close.assert_awaited_once_with(code=code)
        with patch("core.board.time") as clock:
            clock.monotonic.return_value = 0
            for _ in range(10):
                await reconnect(1000)
            hub.board("a").reset("new-session")
            await reconnect(4008)
            clock.monotonic.return_value = 60
            await reconnect(1000)
        req.match_info["token"] = await links.token("a", rotate=True)
        await reconnect(1000)
    asyncio.run(check())


def test_a_page_says_whether_it_can_be_seen(isolated):
    async def check():
        app = web.Application()
        routes.register(app)
        async with TestClient(TestServer(app)) as http:
            path = "/board/" + await links.token("robot")
            assert ' data-seen="1">' in await (await http.get(path)).text()
            b = hub.board("robot")
            async with http.ws_connect(path + "/live") as ws:
                await asyncio.wait_for(wait_for_viewer(b), 1)
                assert hub.connected("robot")
                await ws.send_json({"v": 1, "seen": 0})
                while hub.connected("robot"):
                    await asyncio.sleep(0.01)
                assert b.publish(1, [{"op": "clear"}]) == "queued" and (await ws.receive_json(timeout=2))["seq"] == 1
                await ws.send_json({"v": 1, "seen": 1})
                while not hub.connected("robot"):
                    await asyncio.sleep(0.01)
                for _ in range(5):
                    await ws.send_json({"v": 1, "seen": 1})
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE and ws.close_code == 4008
    asyncio.run(asyncio.wait_for(check(), 10))
