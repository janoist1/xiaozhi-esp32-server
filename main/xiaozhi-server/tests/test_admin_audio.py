"""Admin remote audio tuning: live connection registry, validation, device MCP calls (faked)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.admin import audio
from core.utils import turn_record
from tests.test_admin_api import GUARD, run, services  # noqa: F401  (fixture)


class FakeClient:
    def __init__(self, tools):
        self.tools = set(tools)
        self.is_ready = AsyncMock(return_value=True)

    def has_tool(self, name):
        return name in self.tools


def fake_conn(device="aa:bb", tools=("self_audio_get_tuning", "self_audio_set_tuning"), state="OPEN"):
    return SimpleNamespace(device_id=device, mcp_client=FakeClient(tools),
                           websocket=SimpleNamespace(state=SimpleNamespace(name=state)))


@pytest.fixture(autouse=True)
def clean_live():
    turn_record._live.clear()
    yield
    turn_record._live.clear()


def test_live_registry_lifecycle():
    conn = fake_conn("AA:BB")
    turn_record.connected(conn)
    assert turn_record.live_connection("aa:bb") is conn
    conn.websocket.state.name = "CLOSED"
    assert turn_record.live_connection("aa:bb") is None
    conn.websocket.state.name = "OPEN"
    other = fake_conn("aa:bb")
    turn_record.connected(other)  # a reconnect replaces the old handler
    assert turn_record.live_connection("aa:bb") is other


def test_validate():
    assert audio.validate({"micpga": 12, "aeclead": 0, "device": "x"}) == {"micpga": 12, "aeclead": 0}
    for bad in [{}, {"micpga": 25}, {"miclevel": 0}, {"wwecho": -2}, {"aeclead": 4801}, {"micpga": "3"},
                {"micpga": True}, {"micpga": 1.5}]:
        with pytest.raises(ValueError):
            audio.validate(bad)


def test_read_and_write(monkeypatch):
    calls = []

    async def fake_call(conn, tool, args):
        calls.append((tool, args))
        return json.dumps({"micpga": 18, "miclevel": 3, "wwecho": 40, "aeclead": 960,
                           "stats": {"mic_rms": 0.12, "token": "x" * 40}})

    monkeypatch.setattr(audio, "_call", fake_call)
    assert asyncio.run(audio.read("aa:bb")) == {"connected": False}
    turn_record.connected(fake_conn(tools=()))
    assert asyncio.run(audio.read("aa:bb")) == {"connected": True, "supported": False}
    turn_record.connected(fake_conn())
    data = asyncio.run(audio.read("aa:bb"))
    assert data["supported"] and data["tuning"]["micpga"] == 18
    assert "x" * 40 not in json.dumps(data)  # opaque values masked
    data = asyncio.run(audio.write("aa:bb", {"device": "aa:bb", "micpga": 20}))
    assert ("self.audio.set_tuning", {"micpga": 20}) in calls and data["tuning"]["miclevel"] == 3


def test_api(services, monkeypatch):  # noqa: F811
    async def check(client):
        url = "/api/audio"
        assert await client.json(url + "?device=aa:bb") == {"connected": False}
        assert (await client.request("PUT", url, json={"device": "aa:bb", "micpga": 3})).status == 403
        assert (await client.request("PUT", url, headers=GUARD, json={"device": "aa:bb", "micpga": 99})).status == 400
        assert (await client.request("GET", url)).status == 400
        turn_record.connected(fake_conn())
        monkeypatch.setattr(audio, "_call", AsyncMock(side_effect=TimeoutError()))
        assert (await client.request("GET", url + "?device=aa:bb")).status == 504
    run(services, check)
