"""The owner's settings for the end of a turn: limits, precedence, live effect and who can reach them."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import web

from core import turn_settings, turn_stats
from core.admin import turn_end as page
from core.admin.server import create_app
from core.providers.asr.turn_end import WAITS
from tests.test_admin_api import GUARD, Client
from tests.test_azure_stream_turns import load_stream


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    for module in (turn_settings, turn_stats):
        module.reset_cache()
    yield
    for module in (turn_settings, turn_stats):
        module.reset_cache()


def config(**turn_end):
    return {"selected_module": {"ASR": "speech"}, "ASR": {"speech": {"type": "azure_stream", "turn_end": turn_end}}}


def admin(test, cfg=None, house="home"):
    asyncio.run(test(Client(create_app(NS(config=cfg or config(), scope=NS(household=house, legacy=True, device_id="02:00:00:00:00:0a"))))))


def rows(view):
    return {row["name"]: row for group in view["groups"] for row in group["rows"]}


# --- What counts ---------------------------------------------------------------------------------------------------------

def test_the_page_counts_before_the_configuration_and_that_before_the_code():
    params = {"waits": {"talk": 1000, "quiz": 2200}, "repair": True}
    turn_settings.store({"waits": {"talk": 1300}, "repair": False, "adapt": True})
    now = turn_settings.effective(params)
    assert now["waits"] == {**WAITS, "talk": 1300, "quiz": 2200}
    assert (now["repair"], now["adapt"], now["filler"]) == (False, True, 4500)
    turn_settings.store({"waits": {"talk": None}, "repair": None})
    now = turn_settings.effective(params)
    assert now["waits"]["talk"] == 1000 and now["repair"] is True and now["adapt"] is True
    turn_settings.reset()
    assert turn_settings.effective(params) == turn_settings.defaults(params)[0]


def test_nothing_set_changes_nothing():
    assert turn_settings.effective(None) == {"waits": WAITS, "filler": 4500, "overhear": False, "repair": False, "adapt": False, "early": False, "words": True, "doze": True}
    assert not Path(turn_settings.PATH).exists()


def test_it_survives_a_restart():
    turn_settings.store({"waits": {"riddle": 3000}, "filler": 6000, "repair": True})
    turn_settings.reset_cache()
    assert turn_settings.chosen() == {"waits": {"riddle": 3000}, "filler": 6000, "repair": True}


@pytest.mark.parametrize("text", ("", "{", "[]", "null", '{"waits": 3}', '{"waits": {"talk": 50, "quiz": "2", "xx": 900, "game": true}, "filler": 90000, "repair": 1}'))
def test_a_damaged_file_changes_nothing(text):
    Path(turn_settings.PATH).parent.mkdir(parents=True)
    Path(turn_settings.PATH).write_text(text)
    assert turn_settings.effective({}) == turn_settings.defaults({})[0]


@pytest.mark.parametrize("change", (
    {"waits": {"talk": 399}}, {"waits": {"talk": 8001}}, {"waits": {"talk": float("nan")}}, {"waits": {"talk": True}}, {"waits": {"talk": "900"}}, {"waits": {"xx": 900}},
    {"waits": None}, {"filler": 2499}, {"filler": 15001}, {"repair": 1}, {"adapt": "yes"}, {"model": "x"}))
def test_a_wrong_value_is_refused_and_the_others_with_it(change):
    turn_settings.store({"waits": {"quiz": 2000}})
    with pytest.raises(ValueError):
        turn_settings.store({"adapt": True, **change, "waits": {"game": 3000, **change["waits"]} if change.get("waits") else change.get("waits", {})})
    assert turn_settings.chosen() == {"waits": {"quiz": 2000}}


def test_a_failed_write_keeps_the_old_values(monkeypatch):
    turn_settings.store({"waits": {"talk": 1000}})
    monkeypatch.setattr("core.utils.history_store.os.replace", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        turn_settings.store({"waits": {"talk": 2000}})
    assert turn_settings.chosen() == {"waits": {"talk": 1000}}


# --- The next turn -------------------------------------------------------------------------------------------------------

def test_a_change_counts_from_the_next_turn_on():
    stream = load_stream()
    stream.turn_settings = turn_settings
    asr = stream.ASRProvider({"turn_end": {"waits": {"talk": 1000}}}, True)
    asr._start = lambda turn: setattr(turn, "stream", Mock())
    conn = NS(asr=asr, asr_audio=[], client_listen_mode="auto", client_voice_stop=False, stop_event=asyncio.Event(), config={}, headers={}, session_id="s", scope=None,
              websocket=NS(send=AsyncMock()), logger=Mock(), client_is_speaking=False, need_bind=False, device_id="d", last_activity_time=0, client_have_voice=False)
    conn.reset_audio_states = conn.asr_audio.clear

    async def turn():
        await asr.receive_audio(conn, bytes(1280), True)
        found = asr.waits["talk"], asr.repair, asr.adapt
        asr.stop_ws_connection()
        return found

    async def talk():
        first = await turn()
        turn_settings.store({"waits": {"talk": 1700}, "repair": True, "adapt": True})
        assert (asr.waits["talk"], asr.repair) == (1000, False)  # Not in the middle of a turn.
        return first, await turn()

    assert asyncio.run(talk()) == ((1000, False, False), (1700, True, True))


def test_the_waiting_phrase_begins_when_the_owner_wants():
    from tests.test_thinking_filler import thinking_filler as filler

    clock = NS(monotonic=lambda: 100.0)
    conn = NS(turn_t={"speech_end": 99.0})
    with patch.object(filler, "time", clock), patch.object(filler, "turn_settings", turn_settings):
        assert filler._delay(conn) == 3.5
        turn_settings.store({"filler": 7000})
        assert filler._delay(conn) == 6.0
        turn_settings.store({"filler": 2500})
        assert filler._delay(conn) == filler.LEAST_S


# --- The page ------------------------------------------------------------------------------------------------------------

def test_every_wait_is_on_the_page_once():
    names = [row["name"] for group in page.view(config())["groups"] for row in group["rows"]]
    assert sorted(names) == sorted([*WAITS, "filler"])
    assert all(row["label"] and row["note"] for row in rows(page.view(config())).values())


def test_seconds_defaults_and_reset():
    async def check(client):
        before = await client.json("/api/turn-end")
        assert rows(before)["talk"] == {**rows(before)["talk"], "value": 1.0, "default": 1.0, "changed": False, "min": 0.4, "max": 8.0}
        answer = await client.put("/api/turn-end", headers=GUARD, json={"waits": {"talk": 1.35, "filler": 6}, "repair": True})
        assert answer.status == 200 and json.loads(answer.text) == await client.json("/api/turn-end")
        now = await client.json("/api/turn-end")
        assert (rows(now)["talk"]["value"], rows(now)["talk"]["default"], rows(now)["talk"]["changed"], rows(now)["filler"]["value"]) == (1.35, 1.0, True, 6.0)
        assert [(s["name"], s["value"], s["default"]) for s in now["switches"]] == [("overhear", False, False), ("repair", True, False), ("adapt", False, False), ("early", False, False), ("words", True, True), ("doze", True, True)]
        assert (await client.delete("/api/turn-end", headers=GUARD, json={})).status == 200
        assert await client.json("/api/turn-end") == before

    admin(check, config(waits={"talk": 1000}))


@pytest.mark.parametrize("body, message", (
    ({"waits": {"talk": 0.3}}, "„Beszélgetés”: 0,4 és 8 másodperc közötti szám kell."),
    ({"waits": {"talk": 90}}, "„Beszélgetés”: 0,4 és 8 másodperc közötti szám kell."),
    ({"waits": {"quiz": "2"}}, "„Kvíz”: 0,4 és 8 másodperc közötti szám kell."),
    ({"waits": {"filler": 1}}, "„Várakozó mondat kezdete”: 2,5 és 15 másodperc közötti szám kell."),
    ({"waits": {"xx": 1}}, "Ismeretlen beállítás."), ({"model": "x"}, "Ismeretlen beállítás."), ({}, "Ismeretlen beállítás."), ({"waits": []}, "Ismeretlen beállítás."),
    ({"repair": 1}, "A kapcsoló csak be- vagy kikapcsolt lehet.")))
def test_a_typo_is_refused_with_a_clear_message(body, message):
    async def check(client):
        answer = await client.put("/api/turn-end", headers=GUARD, json=body)
        assert (answer.status, json.loads(answer.text)["error"]) == (400, message)
        assert not Path(turn_settings.PATH).exists()

    admin(check)


def test_another_recogniser_has_no_such_settings():
    cfg = {"selected_module": {"ASR": "speech"}, "ASR": {"speech": {"type": "azure"}}}

    async def check(client):
        assert await client.json("/api/turn-end") == {"available": False}
        assert (await client.put("/api/turn-end", headers=GUARD, json={"waits": {"talk": 1}})).status == 400

    admin(check, cfg)


def test_the_numbers_are_those_of_the_household():
    turn_stats.add("home", "talk", "telling", "cut", "joined", pause=1.2)
    turn_stats.add("home", "talk", "telling", "turns")
    turn_stats.add("other", "quiz", "complete", "turns")

    async def check(client):
        data = await client.json("/api/turn-stats")
        assert [(r["situation"], r["kind"], r["turns"], r["cut"], r["joined"], r["pauses"]) for r in data["rows"]] == [
            ("Beszélgetés", "Mesélés, hosszabb mondat", 1, 1, 1, [0, 1, 0, 0, 0])]
        assert (await client.delete("/api/turn-stats", headers=GUARD, json={})).status == 200
        assert (await client.json("/api/turn-stats"))["rows"] == []
        assert turn_stats.read("other")["counts"]

    admin(check)


def test_a_robot_without_a_household_list_has_its_numbers_too(tmp_path):
    from core.device_scope import ScopeRegistry

    scope = ScopeRegistry({"selected_module": {}}, tmp_path / "data", tmp_path / "tmp").resolve_robot("02:00:00:00:00:0a")
    assert scope.household == page.household(NS(scope=None)) == turn_stats.NO_HOUSEHOLD


# --- Who can reach it ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ("/api/turn-end", "/api/turn-stats"))
def test_only_the_superadmin(path):
    async def check(client):
        for headers in ({}, {"X-Robi-Admin": "0"}):
            assert (await client.request("DELETE", path, headers=headers, json={})).status == 403
        client.peer = "192.168.1.20"
        for method in ("GET", "PUT", "DELETE"):
            assert (await client.request(method, path, headers=GUARD, json={"waits": {"talk": 1}})).status == 403
        assert not Path(turn_settings.PATH).exists()

    admin(check)


def test_no_other_site_knows_the_settings():
    root = Path(__file__).resolve().parents[1] / "core"
    users = {str(p.relative_to(root)) for p in root.rglob("*.py") if "turn_settings" in p.read_text(encoding="utf-8")}
    assert users == {"admin/server.py", "admin/turn_end.py", "early_start.py", "providers/asr/azure_stream.py", "providers/asr/turn_end.py", "thinking_filler.py", "thread_adapter.py"}


def test_the_early_start_is_compared_with_and_without_the_switch():
    for seconds in (2.0, 3.0, 2.5):
        turn_stats.early("home", "on", seconds)
    turn_stats.early("home", "off", 4.2)
    turn_stats.early("home", "drafts"), turn_stats.early("home", "drafts"), turn_stats.early("home", "used")
    turn_stats.save(), turn_stats.reset_cache()  # It survives a restart.
    assert page.stats("home")["early"] == {"on": {"turns": 3, "median": 2.5, "slow": 2.5}, "off": {"turns": 1, "median": 4.2, "slow": 4.2}, "drafts": 2, "used": 1}
    assert page.stats("other")["early"] == {"on": {"turns": 0, "median": None, "slow": None}, "off": {"turns": 0, "median": None, "slow": None}, "drafts": 0, "used": 0}
    for _ in range(turn_stats.KEPT + 5):
        turn_stats.early("home", "on", 1)
    assert len(turn_stats.read("home")["early"]["on"]) == turn_stats.KEPT
    turn_stats.reset("home")
    assert page.stats("home")["early"]["on"]["turns"] == 0
