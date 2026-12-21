"""Private Admin MCP. Exercise the SDK HTTP transport even on socketless test runners."""
import asyncio
import json
import logging
import socket
import stat
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from core.admin import audio
from core.admin_mcp import security, serve_admin_mcp, server
from core.admin_mcp.server import Listener, port_for
from core.device_scope import ScopeRegistry
from core.ota.release import BOARD, MAX_BUNDLE
from core.ota.store import BOOTSTRAP_VERSION
from core.utils import humor, story_mode, turn_record
from tests.test_admin_audio import fake_conn
from tests.test_ota_v1 import DEVICE, OTHER, environment, tar  # noqa: F401

URL = "http://127.0.0.1:8098"


@asynccontextmanager
async def sdk(http, base=URL):
    async with streamable_http_client(base + "/mcp", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as session:
            await session.initialize()
            yield session


@asynccontextmanager
async def connected(environment, monkeypatch, tmp_path, **options):
    monkeypatch.setattr(turn_record, "_live", {})
    environment.config["admin_mcp"] = {"enabled": True, **options}
    listener = Listener(environment.config, None, environment.store)
    transport = httpx2.ASGITransport(app=listener)
    async with listener.app.router.lifespan_context(listener.app), httpx2.AsyncClient(
        transport=transport, headers={"Authorization": listener.bearer}, base_url=URL
    ) as http, sdk(http) as session:
        async def call(tool, fail=False, **args):
            reply = await session.call_tool(tool, args)
            assert reply.is_error == fail, tool
            return reply.structured_content

        yield SimpleNamespace(call=call, session=session, http=http, listener=listener, store=environment.store,
                              signed=environment.signed, directory=tmp_path / "admin-mcp")
    environment.store.workers.close()


async def test_default_and_ports(tmp_path, monkeypatch, caplog):
    config = {"log": {"data_dir": str(tmp_path)}}
    await serve_admin_mcp(config, None)
    assert not list(tmp_path.iterdir())
    config.update(admin_mcp={"enabled": True}, server={"port": 8100, "http_port": 8103})
    monkeypatch.setenv("AI_ROBOT_ADMIN_PORT", "8123")
    assert port_for(config) == 8098
    for port in (0, 8000, 8003, 8099, 8100, 8103, 8123, 65536):
        config["admin_mcp"]["port"] = port
        with pytest.raises(ValueError):
            port_for(config)
    await serve_admin_mcp(config, None)
    assert "unavailable" in caplog.text
    assert not list(tmp_path.iterdir())


async def test_tcp_sdk(tmp_path):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Sandbox prohibits loopback bind")
        port = sock.getsockname()[1]
    config = {"log": {"data_dir": str(tmp_path)}, "admin_mcp": {"enabled": True, "port": port}}
    registry = SimpleNamespace(scopes=lambda: {})
    task = asyncio.create_task(serve_admin_mcp(config, registry))
    try:
        for _ in range(100):
            await getattr(asyncio.sleep, "_real_sleep", asyncio.sleep)(.05)
            assert not task.done()
            if getattr(registry, "admin_settings", None):
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                except OSError:
                    continue
                writer.close()
                await writer.wait_closed()
                break
        else:
            pytest.fail("No listener")
        auth = security.credential(tmp_path / "admin-mcp")
        async with httpx2.AsyncClient(headers={"Authorization": auth}, trust_env=False) as http, \
                sdk(http, f"http://127.0.0.1:{port}") as session:
            assert len((await session.list_tools()).tools) == 11
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert registry.admin_settings is None


def test_token(tmp_path):
    directory = tmp_path / "admin-mcp"
    token = directory / "token"
    initial = security.credential(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert security.credential(directory) == initial
    token.chmod(0)
    with pytest.raises((ValueError, PermissionError)):
        security.credential(directory)
    token.chmod(0o600)
    for invalid in ("", "short", " " * 43, "x" * 100):
        token.write_text(invalid)
        with pytest.raises(ValueError):
            security.credential(directory)
        assert token.read_text() == invalid
    token.unlink()
    assert security.credential(directory) != initial


async def test_allowed_hosts(environment, monkeypatch, tmp_path):
    for bad in ("ha-perczel", [None], [""], ["*.example.org"], ["ha:8098"], ["http://ha"],
                ["-ha"], ["ha..local"], ["a" * 64], ["198.51.100.1"]):
        with pytest.raises(ValueError):
            Listener(dict(environment.config, admin_mcp={"allowed_hosts": bad}), None, None)
    async with connected(environment, monkeypatch, tmp_path, allowed_hosts=["HA-Perczel"]) as admin:
        async with sdk(admin.http, "http://ha-perczel:8098") as session:
            assert len((await session.list_tools()).tools) == 11
        for name in ("ha-perczel.example", "other.ha-perczel", "ha-perczel@localhost", "ha-perczel:65536"):
            assert (await admin.http.post("/mcp", headers={"Host": name})).status_code == 403
        for name in ("localhost", "[::1]", "Ha-PerCzel:8098"):
            assert (await admin.http.post("/upload/bad", headers={"Host": name})).status_code == 401


async def test_rejection_log(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        await admin.call("set_robot_settings", device=DEVICE, name="Pip")
        audit = admin.directory / "audit.jsonl"
        before = audit.read_bytes()
        rejected = admin.directory / "rejected.jsonl"
        clock = SimpleNamespace(now=100)
        monkeypatch.setattr(security, "time", SimpleNamespace(monotonic=lambda: clock.now))
        monkeypatch.setattr(security.os, "fsync", lambda fd: pytest.fail("Unexpected fsync"))
        for _ in range(63):
            assert (await admin.http.post("/unknown")).status_code == 404
        assert stat.S_IMODE(rejected.stat().st_mode) == 0o600
        assert len(rejected.read_text().splitlines()) == 60
        clock.now += 60
        assert (await admin.http.post("/upload/bad")).status_code == 401
        last = json.loads(rejected.read_text().splitlines()[-1])
        assert last["suppressed"] == 3 and last["status"] == 401
        monkeypatch.setattr(security, "REJECTED_BYTES", rejected.stat().st_size)
        assert (await admin.http.post("/mcp", headers={"Host": "ha-perczel:8098"})).status_code == 403
        assert rejected.with_suffix(".jsonl.1").exists()
        rejected.unlink()
        rejected.mkdir()
        assert (await admin.http.post("/mcp", headers={"Authorization": "wrong"})).status_code == 401
        assert audit.read_bytes() == before


async def test_security(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        for header in (*server.FORBIDDEN, "host"):
            headers = {header: "public.example.org"}
            path = (await admin.call("ota_upload_begin"))["path"]
            for url in (path, "/mcp"):
                assert (await admin.http.post(url, headers=headers)).status_code == 403
            assert (await admin.http.post(path)).status_code == 401
        for peer, allowed in [("198.51.100.1", False), ("100.64.0.1", True), ("172.17.1.1", True),
                              ("10.0.0.1", True), ("192.168.1.1", True), ("::1", True), ("fd00::b", True),
                              ("fe80::a", True), ("::ffff:198.51.100.1", False)]:
            transport = httpx2.ASGITransport(app=admin.listener, client=(peer, 1))
            async with httpx2.AsyncClient(transport=transport, base_url=URL) as http:
                for path in ("/mcp", "/upload/bad"):
                    assert (await http.post(path)).status_code == (401 if allowed else 403)
        assert (await admin.http.post("/mcp", headers={"Authorization": "Bearer wrong"})).status_code == 401
        admin.listener.networks = ()
        assert (await admin.http.post("/mcp")).status_code == 403
        assert (await admin.http.post("/upload/bad")).status_code == 403
        entries = [json.loads(line) for line in admin.listener.audit.path.read_text().splitlines()]
        assert all(e["tool"] == "ota_upload_begin" for e in entries)


async def test_tools_and_settings(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        tools = (await admin.session.list_tools()).tools
        reads = {"list_robots", "robot_status", "list_releases", "ota_history", "get_settings"}
        assert {t.name for t in tools} == reads | {"set_audio", "set_group_settings", "set_robot_settings",
                                                  "arm_bootstrap", "offer_now", "ota_upload_begin"}
        for t in tools:
            assert t.annotations.read_only_hint == (t.name in reads)
            assert t.annotations.destructive_hint == (t.name not in reads | {"ota_upload_begin"})
            assert t.input_schema["additionalProperties"] is False
        call = admin.call
        assert len((await call("list_robots"))["robots"]) == 2
        for args in ({}, {"device": DEVICE, "group": "default"}, {"group": "unknown"}, {"device": "unknown"}):
            await call("get_settings", fail=True, **args)
        assert (await call("get_settings", group="default"))["content_age"] == {"value": 4, "source": "default"}
        await call("set_group_settings", group="default", features={"humor": False}, content_age=10)
        norm = DEVICE.upper().replace(":", "-")
        assert (await call("get_settings", device=norm))["content_age"] == {"value": 10, "source": "group"}
        await call("set_robot_settings", device=norm, name="Pip", content_age=7, features={"story_mode": False})
        values = await call("get_settings", device=DEVICE)
        assert values["features"]["value"] == {"humor": False, "story_mode": False}
        assert values["content_age"] == {"value": 7, "source": "robot"}
        assert (await call("get_settings", device=OTHER))["content_age"]["value"] == 10
        assert "Pip" in [r["name"] for r in (await call("list_robots"))["robots"]]
        registry = SimpleNamespace(admin_settings=admin.listener.settings)
        conn = SimpleNamespace(scope=SimpleNamespace(device_id=DEVICE, household="default", legacy=True, _registry=registry))
        assert humor.listener_age(conn, None) == 7
        assert humor.current_move(conn, "Viccet").action == "ordinary"
        assert not story_mode.enabled(conn)
        await call("set_robot_settings", device=DEVICE, features=None, content_age=None, name=None)
        assert humor.listener_age(conn, None) == 10 and story_mode.enabled(conn)
        await call("set_group_settings", group="default", features=None, content_age=None)
        assert humor.listener_age(conn, None) == 4
        assert humor.current_move(conn, "Viccet").action == "tell_joke"
        for patch in ({"content_age": 15}, {"content_age": True}, {"content_age": 3}, {"content_age": 4.0},
                      {"features": {"unknown": True}}, {"features": {"humor": 0}}, {"release_channel": "nightly"},
                      {"pinned_version": "2.6.1"}, {"name": " "}, {"updates_enabled": 1}, {"unknown": None}, {}):
            await call("set_robot_settings", device=DEVICE, fail=True, **patch)
        await call("set_group_settings", group="default", name="Pip", fail=True)
        path = admin.directory / "settings.json"
        path.write_text('{"robot": {}, "group": {"default": {"unexpected": true}}}')
        await call("set_robot_settings", device=DEVICE, name="Pip", fail=True)
        await call("ota_upload_begin", fail=True)
        broken = server.Settings(admin.directory, admin.store.config, admin.store)
        assert broken.data is None and broken.override(DEVICE, "default", "content_age", 4) == 4
        with pytest.raises(server.Refused):
            await broken.change("default", DEVICE, [DEVICE], {"name": "Pip"})
        assert "unexpected" in path.read_text()


async def test_policy_merge_partial_and_offer(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        store, call = admin.store, admin.call
        files, sha = admin.signed()
        store.upload(tar(files))
        store.legacy_post(DEVICE, BOARD, "2.6.36", "ota_0")
        store.policy(DEVICE, True, "beta", sha, allow_downgrade=True)
        await call("set_robot_settings", device=DEVICE, name="Pip")
        assert store.view()["devices"][DEVICE]["downgrade_sha"] == sha
        await call("set_group_settings", group="default", release_channel="stable")
        row = store.view()["devices"][DEVICE]
        assert row["enabled"] and row["channel"] == "stable" and row["pin"] == row["downgrade_sha"] == sha
        await call("set_robot_settings", device=DEVICE, release_channel="beta")
        patch = await call("set_group_settings", group="default", release_channel="stable")
        assert "skipped" in patch["policy"][DEVICE]
        assert store.view()["devices"][DEVICE]["channel"] == "beta"
        await call("set_robot_settings", device=DEVICE, release_channel=None, pinned_version=None)
        await call("offer_now", device=DEVICE, fail=True)
        await call("set_robot_settings", device=DEVICE, pinned_version="2.6.37")
        assert not (await call("offer_now", device=DEVICE))["notified"]
        conn = fake_conn(DEVICE)
        conn.ota_verified, conn.ota_store, conn.websocket.send = True, store, AsyncMock()
        turn_record.connected(conn)
        assert (await call("offer_now", device=DEVICE))["notified"]
        assert json.loads(conn.websocket.send.await_args.args[0]) == {"type": "ota", "op": "check"}
        original = store.policy

        def fail_one(device, *args, **kwargs):
            if device == OTHER:
                raise OSError()
            original(device, *args, **kwargs)

        monkeypatch.setattr(store, "policy", fail_one)
        patch = await call("set_group_settings", group="default", updates_enabled=False, fail=True)
        assert patch["saved"] and patch["policy"][OTHER]["error"] == "OSError"
        assert not patch["policy"][DEVICE]["applied"]["updates_enabled"]
        assert store.view()["devices"][DEVICE]["pin"] == sha


async def test_bootstrap_status_history(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        store, call = admin.store, admin.call
        files, sha = admin.signed(BOOTSTRAP_VERSION)
        store.upload(tar(files))
        await call("arm_bootstrap", device=DEVICE, version=BOOTSTRAP_VERSION, fail=True)
        store.legacy_post(DEVICE, BOARD, "2.6.35", "ota_0")
        assert await call("arm_bootstrap", device=DEVICE, version=BOOTSTRAP_VERSION) == {"ok": True}
        assert store.view()["devices"][DEVICE]["bootstrap"]["sha"] == sha
        for device in (DEVICE, OTHER):
            store.report(device, dict(event_id="one", state="healthy", slot="ota_0", running="2.6.35", assignment_id=None))
        status = await call("robot_status", device=DEVICE)
        assert status["version"] == "2.6.35" and status["slot"] == "ota_0" and status["ota_state"] == "healthy"
        assert status["last_seen"] and not status["online"] and "battery" not in status
        assert len((await call("ota_history"))["events"]) == 2
        assert (await call("ota_history", device=DEVICE, limit=1))["events"][0]["device"] == DEVICE
        await call("ota_history", limit=0, fail=True)
        await call("robot_status", device="unknown", fail=True)


async def test_live_audio(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        call = admin.call
        assert "offline" in (await call("set_audio", device=DEVICE, volume=10, fail=True))["error"]
        turn_record.connected(fake_conn(DEVICE))
        assert (await call("robot_status", device=DEVICE))["online"]
        robot = AsyncMock(side_effect=["{}", "true"])
        monkeypatch.setattr(audio, "_call", robot)
        for args in ({"volume": 101}, {"miclevel": 0}, {"volume": True}, {"micpga": 5}, {"wwecho": 1}):
            await call("set_audio", device=DEVICE, fail=True, **args)
        robot.assert_not_called()
        tuning = dict(post_gain_playback_db=9, micpga=12, miclevel=3)
        await call("set_audio", device=DEVICE, volume=24, **tuning)
        assert [c.args[1:] for c in robot.await_args_list] == [(audio.SET_TOOL, tuning),
                                                               ("self.audio_speaker.set_volume", {"volume": 24})]


async def test_upload_and_audit(environment, monkeypatch, tmp_path, caplog):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        caplog.set_level(logging.INFO, logger="core.admin_mcp")
        call = admin.call
        auth = admin.listener.bearer.decode().split()[1]
        grant = await call("ota_upload_begin")
        path = grant["path"]
        assert grant["expires_in"] == 300 and path in grant["curl"]
        files, sha = admin.signed()
        reply = await admin.http.post(path, content=tar(files))
        assert reply.json()["release"]["sha256"] == sha
        assert "signature" not in reply.json()["release"]
        assert (await admin.http.post(path)).status_code == 401
        assert (await call("list_releases"))["releases"][0]["version"] == "2.6.37"

        async def oversize():
            yield bytes(MAX_BUNDLE)
            yield b"x"
            pytest.fail("Read past the limit")

        async def slow():
            await asyncio.Event().wait()
            yield b"x"

        files.pop("release.json")
        files["signature.b64u"] = b"A" * 86
        monkeypatch.setattr(server, "READ_TIMEOUT", .1)
        for content, code in ((tar(files), 400), (oversize(), 413), (slow(), 408)):
            bad = (await call("ota_upload_begin"))["path"]
            assert (await admin.http.post(bad, content=content)).status_code == code
            assert (await admin.http.post(bad)).status_code == 401
        grants = [(await call("ota_upload_begin"))["path"] for _ in range(4)]
        await call("ota_upload_begin", fail=True)
        admin.listener.uploads.pending[grants[0].split("/")[-1]] = 0
        assert (await admin.http.post(grants[0])).status_code == 401
        await call("set_robot_settings", device=DEVICE, name="Bearer " + auth, api_key=auth, fail=True)
        audit = admin.directory / "audit.jsonl"
        assert stat.S_IMODE(audit.stat().st_mode) == 0o600
        text = audit.read_text()
        rejected = (admin.directory / "rejected.jsonl").read_text()
        for secret in (auth, path.split("/")[-1], *[p.split("/")[-1] for p in grants]):
            assert secret not in text and secret not in rejected and secret not in caplog.text
        entries = [json.loads(line) for line in text.splitlines()]
        accepted, = [e for e in entries if e["tool"] == "upload" and e["outcome"] == "success"]
        assert accepted["version"] == "2.6.37" and accepted["sha256"] == sha
        assert sum(e["tool"] == "upload" and e["outcome"] == "failed" for e in entries) == 3
        assert entries[-1]["tool"] == "set_robot_settings" and entries[-1]["outcome"] == "failed"
        assert all(e["peer"] == "127.0.0.1" and e["time"].endswith("+00:00") for e in entries)
        assert all(a["outcome"] == "intent" and a["id"] == b["id"] for a, b in zip(entries[::2], entries[1::2]))
        monkeypatch.setattr(security, "AUDIT_BYTES", len(text))
        await call("set_robot_settings", device=DEVICE, name="Pip")
        assert audit.with_suffix(".jsonl.1").exists()
        audit.unlink()
        audit.mkdir()
        await call("set_robot_settings", device=DEVICE, name="New", fail=True)
        assert (await call("get_settings", device=DEVICE))["name"]["value"] == "Pip"


async def test_real_scopes_and_persistence(environment, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config, store = environment.config, environment.store
    config["admin_mcp"] = {"enabled": True}
    roster = tmp_path / "households.yaml"
    setup = {"households": {"home": {}, "away": {}}, "devices": {DEVICE: {"household": "home", "name": "Original"}}}
    roster.write_text(json.dumps(setup))
    config["server"]["auth"]["households_file"] = str(roster)
    registry = ScopeRegistry(config)
    store.scopes = registry
    setup["devices"][OTHER] = {"household": "away"}
    roster.write_text(json.dumps(setup))
    try:
        listener = Listener(config, registry, store)
        registry.admin_settings = listener.settings
        transport = httpx2.ASGITransport(app=listener)
        async with listener.app.router.lifespan_context(listener.app), httpx2.AsyncClient(
            transport=transport, headers={"Authorization": listener.bearer}
        ) as http, sdk(http) as session:
            owner, other = registry.resolve_robot(DEVICE), registry.resolve_robot(OTHER)
            assert not (await session.call_tool("set_robot_settings", {"device": DEVICE, "name": "New"})).is_error
            assert not (await session.call_tool("set_group_settings", {"group": "away", "content_age": 14})).is_error
            registry.admin_settings = Listener(config, registry, store).settings
            assert humor.listener_age(SimpleNamespace(scope=other), None) == 14
            assert humor.listener_age(SimpleNamespace(scope=owner), None) == 4
            assert registry.services_for(owner).overview()["devices"][DEVICE]["name"] == "New"
            assert store.view()["devices"][DEVICE]["name"] == "New"
            assert json.loads(roster.read_text()) == setup
            assert not (await session.call_tool("robot_status", {"device": OTHER})).is_error
            assert (await session.call_tool("set_audio", {"device": OTHER, "volume": 30})).is_error
    finally:
        registry.close()
        store.workers.close()


async def test_bind_failure_is_contained(tmp_path, monkeypatch, caplog):
    config = {"log": {"data_dir": str(tmp_path)}, "admin_mcp": {"enabled": True}}
    bind = AsyncMock(side_effect=OSError("Port in use"))
    monkeypatch.setattr(asyncio.get_running_loop(), "create_server", bind)
    await serve_admin_mcp(config, SimpleNamespace())
    bind.assert_awaited_once()
    assert "Admin MCP listener unavailable" in caplog.text


async def test_embedded_shutdown(tmp_path, monkeypatch):
    from unittest.mock import Mock

    config = {"log": {"data_dir": str(tmp_path)}, "admin_mcp": {"enabled": True}}
    registry = SimpleNamespace(admin_settings=None)
    bound = asyncio.Event()
    fake = SimpleNamespace(sockets=[], close=Mock(), wait_closed=AsyncMock())

    async def bind(factory, **kwargs):
        assert kwargs["port"] == 8098
        protocol = factory()
        assert not protocol.config.access_log and not protocol.config.proxy_headers
        bound.set()
        return fake

    monkeypatch.setattr(asyncio.get_running_loop(), "create_server", bind)
    task = asyncio.create_task(serve_admin_mcp(config, registry))
    try:
        await asyncio.wait_for(bound.wait(), 5)
        assert registry.admin_settings is not None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    fake.close.assert_called_once()
    assert registry.admin_settings is None


async def test_legacy_http_and_malformed_rpc(environment, monkeypatch, tmp_path):
    async with connected(environment, monkeypatch, tmp_path) as admin:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        req = dict(jsonrpc="2.0", method="tools/call", id=1,
                   params=dict(name="set_robot_settings", arguments=dict(device=DEVICE, content_age=14)))
        reply = await admin.http.post("/mcp", headers=headers, json=req)
        assert reply.status_code == 200 and not reply.json()["result"].get("isError")
        assert admin.listener.settings.override(DEVICE, "default", "content_age", 4) == 14
        req["params"]["arguments"] = "invalid"
        await admin.http.post("/mcp", headers=headers, json=req)
        entries = [json.loads(line) for line in admin.listener.audit.path.read_text().splitlines()]
        assert entries[-1]["outcome"] == "rejected"
