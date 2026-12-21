"""Loopback HTTP/WS tests, including private link rotation."""
import asyncio
import secrets
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from core.admin.server import create_app
from core.board import hub, routes
from core.board.links import Links, links, qr_svg
from tools.board_demo import FRAMES


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(links, "path", tmp_path / "tokens.json")
    monkeypatch.setattr(links, "_tokens", None)
    monkeypatch.setattr(hub, "boards", {})


def test_token_lookup_and_persistence(isolated):
    token = links.token("aa:bb")
    assert len(token) >= 32 and Links(links.path).token("AA-BB") == token
    links.token("second")
    with patch("secrets.compare_digest", wraps=secrets.compare_digest) as compare:
        assert links.resolve(token) == "aa:bb" and compare.call_count == 2
        assert links.resolve("ő") is None and compare.call_count == 4


def test_qr():
    pytest.importorskip("segno")
    assert "<svg" in qr_svg("https://example.org/board/sample")


@pytest.mark.parametrize("data", [
    "[]", "{}", '{"v":1,"ack":1,"resume":2}', '{"v":true,"ack":1}', '{"v":1,"resume":true}',
    '{"v":2,"ack":1}', '{"v":1,"resume":-1}', '{"v":1,"ack":1,"ack":2}', '{"v":1,"ack":4294967296}',
    '{"v":1,"ops":[{"op":"clear"}]}',
])
def test_bad_controls(data):
    assert routes.control(data) is None


def test_page_live_and_admin(isolated):
    async def check():
        app = web.Application()
        routes.register(app)
        config = {"board": {"public_base_url": "https://robot.example/"}}
        services = SimpleNamespace(config=config, history=None, turns=None, overview=lambda: {"devices":{"robot":{"name":"Robi"}}})
        async with TestClient(TestServer(app)) as public, TestClient(TestServer(create_app(services))) as private:
            with patch.dict("sys.modules", {"segno": None}):
                row, = await (await private.get("/api/boards")).json()
            assert row["qr"] is None and row["url"] == "https://robot.example/board/" + links.token("robot")
            path = "/board/" + links.token("robot")
            for bad in ("/board/unknown", "/board/unknown/live", "/board/static/other"):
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

            b = hub.board("robot")
            b.session = "lesson_demo"
            async with public.ws_connect(path + "/live") as ws:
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
                config.clear()
                response = await private.post("/api/boards/rotate", json=data, headers={"X-Robi-Admin":"1"})
                updated, = await response.json()
                assert updated["url"].startswith(str(private.make_url("/board/")))
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                assert (await public.get(path)).status == 404
                assert (await public.get(path + "/live")).status == 404
    asyncio.run(check())
