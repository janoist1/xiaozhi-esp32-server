import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from core.admin.server import create_app
from core.admin.services import Services
from core.utils import turn_record
from core.utils.history_store import HistoryStore
from tests.test_admin_api import Client

RULES, TOOLS = "Szabály. " * 400, [{"type": "function", "function": {"name": "show_anim", "description": "Leírás. " * 300}}]
DAY = "2026-12-25"


def turn(name, note, rules=RULES):
    messages = [dict(role="system", content=rules), dict(role="system", content=note), dict(role="user", content="Szia!")]
    return dict(id=name, ts=DAY + "T10:00:00+01:00", user="Szia!", prompts=[dict(at="x", messages=messages, tools=TOOLS)])


@pytest.fixture
def store(tmp_path):
    made = []

    def build(**options):
        made.append(HistoryStore({"history": {"dir": str(tmp_path / "history"), **options}}))
        return made[-1]
    yield build
    for one in made:
        one.close()


def lines(store):
    return store.prompts._lines(DAY)


def test_a_request_is_read_back_whole_and_its_long_texts_are_stored_once(store):
    one = store()
    one.append(turn("a", "első"))
    one.append(turn("b", "második"))
    assert one.prompt(DAY, "b") == turn("b", "második")["prompts"]
    assert sum("part" in line for line in lines(one)) == 2  # The rules and the tools.
    assert [t["id"] for t in one.prompt_turns(DAY)] == ["b", "a"]
    assert "prompts" not in one.read(DAY)[0]
    again = store()  # After a restart of the server.
    again.append(turn("c", "harmadik"))
    assert again.prompt(DAY, "a") and again.prompt(DAY, "c") == turn("c", "harmadik")["prompts"]


def test_it_goes_with_the_turn_the_day_and_everything(store):
    one = store()
    one.append(turn("a", "első", rules="Titok. " * 500))
    one.append(turn("b", "második"))
    one.delete_turn(DAY, "a")
    assert one.prompt(DAY, "a") is None and one.prompt(DAY, "b") == turn("b", "második")["prompts"]
    assert "Titok" not in json.dumps(lines(one), ensure_ascii=False)
    one.append(turn("c", "harmadik"))
    assert one.prompt(DAY, "c") == turn("c", "harmadik")["prompts"]
    one.delete_day(DAY)
    assert not one.prompts.days()
    one.append(turn("d", "negyedik"))
    one.delete_all()
    assert not one.prompts.days() and one.prompt(DAY, "d") is None


def test_it_is_kept_for_two_weeks_or_not_at_all(store):
    one = store()
    one.append(turn("a", "első"))
    one.housekeeping(date.fromisoformat(DAY) + timedelta(days=13))
    assert one.prompt(DAY, "a")
    one.housekeeping(date.fromisoformat(DAY) + timedelta(days=14))
    assert one.prompt(DAY, "a") is None and one.read(DAY)
    off = store(prompt_days=0)
    off.append(turn("b", "második"))
    assert off.prompt(DAY, "b") is None and len(off.read(DAY)) == 2


def test_a_damaged_file_does_not_stop_the_history(store):
    one = store()
    one.append(turn("a", "első"))
    one.pending.join()
    path = one.prompts.path(DAY)
    path.write_bytes(path.read_bytes() + b"\x1f\x8bbroken")
    assert one.prompt(DAY, "a") and len(one.read(DAY)) == 1


def test_only_the_running_turn_notes_its_requests():
    kept = []
    conn = SimpleNamespace(sentence_id="s", session_id="x", device_id="d", services=SimpleNamespace(history=SimpleNamespace(append=kept.append)))
    turn_record.begin(conn, "s", "Szia!")
    messages = [dict(role="user", content="Szia!")]
    turn_record.asked(conn, "s", messages, TOOLS)
    turn_record.asked(conn, "older", messages, None)
    turn_record.asked(conn, "s", messages, None)
    turn_record.finish(conn)
    assert [call["tools"] for call in kept[0]["prompts"]] == [TOOLS, []]


async def test_the_admin_lists_and_shows_them(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    services = Services({})
    try:
        client = Client(create_app(services))
        assert (await client.json("/api/prompts"))["turns"] == []
        services.history.append(turn("a", "első"))
        data = await client.json("/api/prompts")
        assert data["date"] == DAY and [t["user"] for t in data["turns"]] == ["Szia!"]
        assert (await client.json(f"/api/prompts?date={DAY}&id=a"))["calls"][0]["messages"][1]["content"] == "első"
        assert (await client.json(f"/api/prompts?date={DAY}&id=nincs"))["calls"] is None
        assert (await client.get("/api/prompts?date=../x&id=a")).status == 400
    finally:
        services.close()
