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
    """The robot side: answers tools/call like the firmware (user-only tools are not in tools/list)."""
    def __init__(self, ready=True, reply=None):
        self.is_ready = AsyncMock(return_value=ready)
        self.call_results, self.next_id, self.reply = {}, 10, reply

    async def get_next_id(self):
        self.next_id += 1
        return self.next_id

    async def register_call_result_future(self, call_id, future):
        self.call_results[call_id] = future

    async def cleanup_call_result(self, call_id):
        self.call_results.pop(call_id, None)


STATE = {"micpga": 6, "micpga_default": 6, "post_gain_db": 18, "miclevel": 3, "wwecho": 40, "wwecho_default": 40,
         "aeclead_pending": 0, "post_gain_playback_db": 6, "post_gain_playback_default": 6,
         "uplink": {"enc_complexity": 0, "ns": 1}, "uplink_defaults": {"enc_complexity": 0, "ns": 0},
         "uplink_pending_reboot": ["ns", "post_gain_playback_db"], "soft_ref": {"queue_avg": 447, "dropped": 0, "echo_delay_ms": 55, "echo_delay_corr": 0.72},
         "echo_input": {"age_s": 12, "mic_peak": 15000, "mic_mean": 2100, "clipped_pct": 0.0,
                        "ref_peak": 17000, "ref_mean": 2000}}


def fake_conn(device="aa:bb", ready=True, state="OPEN"):
    return SimpleNamespace(device_id=device, mcp_client=FakeClient(ready), features={"mcp": True},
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
    assert audio.validate({"wwecho": -1}) == {"wwecho": -1}  # back to the firmware default
    assert audio.validate({"aeclead": -2400}) == {"aeclead": -2400}  # delay the reference
    assert audio.validate({"post_gain_playback_db": 3}) == {"post_gain_playback_db": 3}
    with pytest.raises(ValueError):  # r34 dropped aec_listen: never forwarded
        audio.validate({"aec_listen": 0})
    assert audio.validate({"enc_bitrate_kbps": 0, "agc": -1, "afe_gain_x10": 100, "vad_mode": 4}) == \
        {"enc_bitrate_kbps": 0, "agc": -1, "afe_gain_x10": 100, "vad_mode": 4}
    for bad in [{"enc_bitrate_kbps": 5}, {"enc_bitrate_kbps": 65}, {"enc_dtx": 2}, {"afe_gain_x10": 0},
                {"agc_gain_db": 91}, {"vad_mode": -2}, {"ns": True}]:
        with pytest.raises(ValueError):
            audio.validate(bad)
    for bad in [{}, {"micpga": 25}, {"micpga": 7}, {"miclevel": 0}, {"wwecho": -2}, {"aeclead": 4801},
                {"micpga": "3"}, {"micpga": True}, {"micpga": 1.5}, {"aeclead": -2401}, {"post_gain_playback_db": 25}, {"post_gain_playback_db": -1}]:
        with pytest.raises(ValueError):
            audio.validate(bad)


def test_read_and_write(monkeypatch):
    sent = []

    async def robot(conn, payload):
        """Firmware behaviour: tools/call works for the user-only tools; result as JSON text."""
        sent.append(payload)
        name, args = payload["params"]["name"], payload["params"]["arguments"]
        future = conn.mcp_client.call_results[payload["id"]]
        if name not in (audio.GET_TOOL, audio.SET_TOOL):
            future.set_exception(Exception("MCP错误: Unknown tool"))
            return
        state = dict(STATE, stats_token="x" * 40)
        if args.get("micpga") == 21:
            state = {"error": "micpga: 0-24"}
        elif name == audio.SET_TOOL:
            state.update(args)
        future.set_result({"content": [{"type": "text", "text": json.dumps(state)}], "isError": False})

    monkeypatch.setattr(audio, "_send", robot)
    assert asyncio.run(audio.read("aa:bb")) == {"connected": False}
    turn_record.connected(fake_conn(ready=False))
    assert asyncio.run(audio.read("aa:bb")) == {"connected": True, "supported": False}
    turn_record.connected(fake_conn())
    data = asyncio.run(audio.read("aa:bb"))
    assert data["supported"] and data["tuning"]["micpga"] == 6 and data["tuning"]["echo_input"]["mic_peak"] == 15000
    assert data["tuning"]["soft_ref"]["echo_delay_corr"] == 0.72
    assert data["tuning"]["uplink"]["ns"] == 1 and data["tuning"]["uplink_pending_reboot"] == ["ns", "post_gain_playback_db"]
    assert audio._clean(["x" * 40, "afe_gain_x10", "uplink_pending_reboot"]) == ["***", "afe_gain_x10", "uplink_pending_reboot"]
    assert sent[-1]["method"] == "tools/call" and sent[-1]["params"] == {"name": "self.audio.get_tuning", "arguments": {}}
    assert "x" * 40 not in json.dumps(data)  # opaque values masked
    data = asyncio.run(audio.write("aa:bb", {"device": "aa:bb", "micpga": 12, "aeclead": 480}))
    assert sent[-1]["params"]["arguments"] == {"micpga": 12, "aeclead": 480}
    assert data["tuning"]["micpga"] == 12 and len(sent) == 2  # set answers with the new state
    assert asyncio.run(audio.write("aa:bb", {"micpga": 21})) == {"connected": True, "supported": True,
                                                                  "error": "micpga: 0-24"}
    assert not turn_record.live_connection("aa:bb").mcp_client.call_results  # futures cleaned up


def test_old_firmware_and_timeout(monkeypatch):
    async def unknown(conn, payload):
        conn.mcp_client.call_results[payload["id"]].set_exception(Exception("MCP错误: Unknown tool"))

    async def silent(conn, payload):
        pass

    turn_record.connected(fake_conn())
    monkeypatch.setattr(audio, "_send", unknown)
    assert asyncio.run(audio.read("aa:bb")) == {"connected": True, "supported": False}
    monkeypatch.setattr(audio, "_send", silent)
    monkeypatch.setattr(audio, "TIMEOUT", 0.05)
    with pytest.raises(TimeoutError):
        asyncio.run(audio.read("aa:bb"))
    assert not turn_record.live_connection("aa:bb").mcp_client.call_results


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
