import gzip
import json
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from core.utils import turn_record, turn_timing
from core.utils.history_store import HistoryStore


@pytest.fixture
def store(tmp_path):
    history = HistoryStore({"history": {"dir": tmp_path}})
    yield history
    history.close()


def turn(day="2026-12-01", **kw):
    return dict(ts=day + "T12:00:00+01:00", device_id="robi", **kw)


def test_append_redact_delete(store):
    sample = uuid.uuid4().hex[:12]
    store.append(turn(user="Bearer " + sample, assistant="api_key=" + sample, audio=b"discard",
                      tools=[dict(name="home_control", arguments={"password": sample},
                                  result=json.dumps({"token": sample}))]))
    store.append(turn(user="Szia!"))
    store.append(turn("2026-12-02"))
    assert [d["count"] for d in store.days()] == [1, 2]
    first, second = store.read("2026-12-01")
    assert sample not in json.dumps(first) and "audio" not in first
    assert first["household"] == "default"
    assert first["id"] != second["id"]
    store.delete_turn("2026-12-01", first["id"])
    assert store.read("2026-12-01") == [second]
    store.delete_day("2026-12-01")
    assert store.read("2026-12-01") == []
    store.delete_all()
    assert store.days() == []
    with pytest.raises(ValueError):
        store.delete_day("../2026-12-02")


def test_archive_rewrite_and_retention(store):
    store.append(turn(user="első"))
    store.append(turn(user="második"))
    store.append(turn("2026-12-02"))
    store.housekeeping(date(2026, 12, 5))
    assert [d["archived"] for d in store.days()] == [False, True]
    path = store.root / "archive/2026-12-01.jsonl.gz"
    assert path.is_file() and not (store.root / "2026-12-01.jsonl").exists()
    first, second = store.read("2026-12-01")
    store.delete_turn("2026-12-01", first["id"])
    with gzip.open(path, "rt", encoding="utf-8") as f:
        assert json.load(f) == second
    store.housekeeping(date(2027, 12, 1))
    assert len(store.days()) == 2
    store.delete_day("2026-12-01")
    assert not path.exists()
    store.max_days = 7
    store.housekeeping(date(2027, 12, 1))
    assert store.days() == []


def test_background_errors_do_not_kill_writer(store, tmp_path, caplog):
    store.root = tmp_path / "file"
    store.root.touch()
    store.append(turn())
    store.pending.join()
    assert "History write failed" in caplog.text
    store.root = tmp_path
    store.append(turn())
    assert len(store.days()) == 1
    store.enabled = False
    store.append(turn())
    assert store.days()[0]["count"] == 1


def test_turn_ownership_playback_and_timing(monkeypatch, store):
    monkeypatch.setattr(turn_record, "services", SimpleNamespace(history=store))
    conn = SimpleNamespace(sentence_id="a", session_id="session", device_id="robi")
    turn_record.begin(conn, "a", '{"content":"mikor?"}')
    turn_record.spoken(conn, "a", "Hmm…")
    call = turn_record.tool_start(conn, "a", {"name": "get_departures"}, {})
    turn_record.tool_end(conn, "a", call, "két perc")
    conn.turn_t = dict(sid="a", speech_end=0, eot=.2, asr_final=.4, llm_start=.5,
                       llm_first=.6, seg_first=.7, pcm_first=.9, opus_first=1, filler=.8)
    latency = turn_timing.report(conn, sid="a")
    conn.sentence_id = "b"
    turn_record.begin(conn, "b", "Robi", wake=True)
    turn_record.spoken(conn, "a", "late")
    turn_record.finish(conn, "a")
    turn_record.spoken(conn, "b", "Igen?")
    turn_record.finish(conn, "b")
    first, second = store.read(store.days()[0]["date"])
    assert first["user"] == "mikor?" and first["assistant"] == "Hmm…"
    assert first["flags"]["aborted"] and first["flags"]["filler"]
    assert first["tools"][0]["result"] == "két perc"
    assert first["latency"] == latency and latency["total"] == 1 and latency["asr"] == .2
    assert second["flags"]["wake"] and second["assistant"] == "Igen?"


def test_playback_stop_and_abort_hooks(monkeypatch, store):
    import asyncio
    import sys
    from unittest.mock import AsyncMock, Mock, patch

    from tests.ai_robot_paths import load_module

    with patch.dict(sys.modules, {"core.utils.util": Mock(), "core.utils.audioRateController": Mock(),
                                  "core.providers.tts.dto.dto": Mock(), "opuslib_next": Mock()}):
        audio = load_module("sendAudioHandle", "offline_history_audio")
        abort = load_module("abortHandle", "offline_history_abort")
    monkeypatch.setattr(audio, "textUtils", SimpleNamespace(check_emoji=lambda text: text))
    monkeypatch.setattr(turn_record, "services", SimpleNamespace(history=store))
    ended = []
    monkeypatch.setattr(audio, "occasions", SimpleNamespace(finished=lambda conn, sid: ended.append(sid)))
    monkeypatch.setattr(abort, "occasions", SimpleNamespace(cut=lambda conn: ended.append("cut")))
    conn = SimpleNamespace(sentence_id="one", session_id="session", device_id="robi", config={},
                           clearSpeakStatus=Mock(), clear_queues=Mock(), logger=Mock(),
                           websocket=SimpleNamespace(send=AsyncMock()))

    async def simulate():
        turn_record.begin(conn, "one", "Kérdés")
        await audio.send_tts_message(conn, "sentence_start", "Első.")
        await audio.send_tts_message(conn, "sentence_start", "Második.")
        await audio.send_tts_message(conn, "stop")
        assert conn.heard_reply[:2] == ("one", "Első. Második.")  # A yes may count now.
        conn.sentence_id = "two"
        turn_record.begin(conn, "two", "Még egy")
        await audio.send_tts_message(conn, "sentence_start", "Biztosan?")
        await abort.handleAbortMessage(conn)
        await audio.send_tts_message(conn, "stop")
        assert conn.heard_reply is None  # Cut off.

    asyncio.run(simulate())
    assert ended[:2] == ["one", "cut"]
    first, second = store.read(store.days()[0]["date"])
    assert first["assistant"] == "Első. Második." and not first["flags"]["aborted"]
    assert second["flags"]["aborted"] and second["assistant"] == "Biztosan?"
