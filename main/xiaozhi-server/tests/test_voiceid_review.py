"""Cross-component regressions for enrollment ownership, correction, and deletion."""
import asyncio
import json
import os
import sys
import threading
import time
from concurrent.futures import Future
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core import voiceid
from core.admin.voices import feedback
from core.utils import turn_record
from core.voiceid.archive import Archive, append, lines
from core.voiceid.store import sample
from tests.ai_robot_paths import load_module
from tests.test_barge_in import chat, tool, turn
from tests.test_llm_guard import make_connection
from tests.test_voiceid_integration import plugins, record, setup


def test_feedback_moves_adaptation_atomically_and_unknown_removes_it(setup):
    svc, _ = setup
    voice = svc.voice
    profiles = voice.profiles
    seed = record(setup).row
    profiles.add("default", "Anna", [sample(seed, "enroll")])
    row = record(setup).row
    assert profiles.read()["default"]["anna"]["samples"][-1]["source"] == "adapt"
    body = dict(date=row["ts"][:10], id=row["id"], kind="person", name="Peti")
    with patch.object(profiles, "_save", wraps=profiles._save) as save:
        feedback(voice, "default", body)
        save.assert_called_once()
    people = profiles.read()["default"]
    assert [s["id"] for s in people["anna"]["samples"]] == [seed["id"]]
    assert people["peti"]["samples"] == [sample(row, "admin")]
    # Legacy duplicate references must survive deletion of one person.
    profiles.add("default", "Anna", [sample(row, "adapt")])
    profiles.delete("default", "Anna")
    assert voice.archive.audio_path(row["audio"]).exists()
    feedback(voice, "default", dict(body, kind="unknown"))
    assert not profiles.centroids
    assert voice.archive.audio_path(row["audio"]).exists()


@pytest.mark.parametrize("scope", ["turn", "day", "all"])
def test_deletion_clears_all_votes_dismissals_and_unindexed_audio(setup, scope):
    svc, _ = setup
    archive = svc.voice.archive
    row = record(setup).row
    day, key = row["ts"][:10], row["id"]
    path = archive.audio_path(row["audio"])
    other = path.with_name("123456_" + "b"*32 + ".flac")
    other.write_bytes(path.read_bytes())
    unrelated = path.with_name("unrelated.flac")
    unrelated.touch()
    (archive.turns / (day + ".jsonl")).unlink()
    votes = archive.root / "feedback.jsonl"
    dismissed = archive.root / "dismissed.json"
    dismissed.write_text(json.dumps([key, "keep"]))
    for item in (key, "keep", key):
        append(votes, {"id": item})
    if scope == "turn":
        svc.history.delete_turn(day, key)
    elif scope == "day":
        svc.history.delete_day(day)
    else:
        svc.history.delete_all()
    assert not path.exists() and unrelated.exists()
    assert other.exists() == (scope == "turn")
    assert list(lines(votes)) == ([] if scope == "all" else [{"id": "keep"}])
    assert (json.loads(dismissed.read_text()) == ["keep"] if scope != "all" else not dismissed.exists())


def test_flac_atomic_publish_and_recovery(setup):
    svc, _ = setup
    archive = svc.voice.archive
    row = record(setup).row
    day = row["ts"][:10]
    path = archive.audio_path(row["audio"])
    original = path.read_bytes()
    with patch("soundfile.write", side_effect=OSError("interrupted")):
        with pytest.raises(OSError):
            archive._flac(row, bytes(640))
    assert path.read_bytes() == original and list(path.parent.iterdir()) == [path]
    (archive.turns / (day + ".jsonl")).unlink()
    archive.reconcile()
    assert not archive.read(day)
    (archive.turns / (day + ".jsonl")).write_bytes(b'{"name":"\xc3')
    old = time.time() - 3700
    os.utime(path, (old, old))
    archive.reconcile()
    archive.reconcile()
    recovered, = archive.read(day)
    assert recovered["audio"] == row["audio"] and recovered["household"] == "unknown"


def test_archive_shutdown_has_finite_inference_wait(tmp_path):
    archive = Archive({"dir": tmp_path, "archive": {"enabled": False}})
    stalled = Future()
    turn = SimpleNamespace(row=dict(ts="2026-01-01", emb=None), latest=stalled, audio_ready=threading.Event())
    archive.start()
    archive.enqueue(turn, b"", lambda row: None)
    worker = threading.Thread(target=archive.close, daemon=True)
    worker.start()
    try:
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert archive.read("2026-01-01")[0]["emb"] is None
    finally:
        stalled.cancel()


def test_unresolved_device_cannot_use_default_profiles(setup, tmp_path):
    svc, conn = setup
    seed = record(setup)
    svc.voice.profiles.add("default", "Anna", [sample(seed.row, "admin")])
    svc.config["server"] = {"auth": {"households_file": str(tmp_path / "missing.yaml")}}
    fresh = SimpleNamespace(device_id="guest", config=conn.config, headers={})
    voiceid.feed(fresh, bytes(16000), True)
    assert fresh.voice_household is None and not hasattr(fresh, "voice_tracker")
    assert voiceid.begin(fresh, [], b"") is None
    profile, family = plugins()
    for action in ("status", "enroll", "forget"):
        result = profile(fresh, action, "Anna", _voice=seed)[1]
        assert "háztartást" in result and "Anna" not in result
    family(fresh, action="forget", name="Anna")
    assert "Anna" in svc.voice.profiles.centroids["default"]


@pytest.mark.parametrize("event", ["forget", "delete_all", "abort", "disconnect", "replacement"])
def test_delayed_enrollment_cannot_reclaim_connection(setup, event):
    svc, conn = setup
    first = record(setup)
    conn.loop = Mock()
    profile, _ = plugins()
    profile(conn, "enroll", "Anna", _voice=first)
    install = conn.loop.call_soon_threadsafe.call_args.args[0]
    if event == "forget":
        svc.family.forget("default", "Anna")
    elif event == "delete_all":
        svc.voice.profiles.delete("default")
    elif event == "disconnect":
        voiceid.disconnect(conn)
    elif event == "abort":
        voiceid.invalidate(conn)
    else:
        conn.sentence_id = "next"
    install()
    assert not getattr(conn, "voice_enrollment", None)
    conn.loop = None
    profile(conn, "enroll", "Anna", _voice=first)
    assert not getattr(conn, "voice_enrollment", None)


@pytest.mark.parametrize("limit", ["time", "turns", "delete"])
def test_auto_enrollment_stops_silently(setup, limit):
    svc, conn = setup
    _, family = plugins()
    family(conn, name="Peti", source="introduced", about_speaker=True, _voice=record(setup))
    if limit == "time":
        conn.voice_enrollment.start -= 601
    elif limit == "turns":
        for _ in range(10):
            assert not record(setup, axis=1).tag
        assert conn.voice_enrollment
    else:
        svc.voice.profiles.delete("default", "Peti")
        assert conn.voice_enrollment is None
    assert not record(setup).tag and not conn.voice_enrollment
    assert not svc.voice.profiles.centroids


def test_family_rename_moves_profile_and_active_session_with_rollback(setup):
    svc, conn = setup
    first = record(setup, 4)
    profiles = svc.voice.profiles
    profiles.add("default", "Anna", [sample(first.row, "enroll")])
    plugins()[0](conn, "enroll", "Anna", _voice=first)
    change = dict(household="default", original="Anna", name="Peti")
    with patch.object(svc.family, "_save", side_effect=OSError("disk")):
        with pytest.raises(OSError):
            svc.member("PUT", change)
        assert "Anna" in profiles.centroids["default"] and conn.voice_enrollment.name == "Anna"
    svc.member("PUT", change)
    assert conn.voice_enrollment.name == "Peti"
    assert record(setup, 4).tag == "[hang: Peti]"
    assert list(profiles.read()["default"]) == ["peti"]
    assert len(profiles.read()["default"]["peti"]["samples"]) == 2
    svc.family.remember("default", "PETI", source="introduced")
    assert list(profiles.centroids["default"]) == ["PETI"]
    svc.family.forget("default", "Peti")
    assert not profiles.centroids and not conn.voice_saved


def test_queue_full_saves_and_notifies_separately_from_speaker(setup):
    svc, conn = setup
    other = record(setup, axis=1)
    svc.voice.profiles.add("default", "Peti", [sample(other.row, "admin")])
    plugins()[0](conn, "enroll", "Anna", _voice=record(setup, 4))

    def full(turn, pcm, callback):
        turn.audio_ready.set()
        return False

    with patch.object(svc.voice.archive, "enqueue", full):
        record(setup, 4)
    assert not conn.voice_enrollment
    assert record(setup, axis=1).tag == "[hang: Peti] [hangtanulás: kész, Anna hangja mentve]"
    assert record(setup, axis=1).tag == "[hang: Peti]"


def test_pending_save_retries_and_publishes_only_to_owner(setup):
    svc, conn = setup
    plugins()[0](conn, "enroll", "Anna", _voice=record(setup, 4))
    with patch.object(svc.voice.profiles, "add", side_effect=OSError("disk")):
        record(setup, 4)
    assert conn.voice_enrollment.retry and not getattr(conn, "voice_saved", None)
    conn.loop = Mock()
    record(setup)
    assert conn.voice_enrollment.pending and "Anna" in svc.voice.profiles.centroids["default"]
    publish = conn.loop.call_soon_threadsafe.call_args.args[0]
    voiceid.disconnect(conn)
    publish()
    assert not conn.voice_saved


def test_cached_greeting_keeps_turn_and_audio(setup):
    svc, conn = setup
    snapshot = record(setup, history=False)
    conn.tts = conn.dialogue = conn.logger = Mock()
    conn.config.update(enable_wakeup_words_response_cache=True, wakeup_words=["Szia"])
    with patch.dict(sys.modules, {
        "config.logger": Mock(), "core.utils.dialogue": Mock(), "core.utils.wakeup_word": Mock(),
        "core.handle.sendAudioHandle": Mock(sendAudioMessage=AsyncMock(), send_tts_message=AsyncMock()),
        "core.handle.reportHandle": Mock(), "core.providers.tools.device_mcp": Mock(),
        "core.utils.util": Mock(remove_punctuation_and_length=lambda text: (4, text), audio_to_conn_data=AsyncMock()),
    }):
        hello = load_module("helloHandle", "voiceid_hello")
    hello.wakeup_words_config.get_wakeup_response.return_value = dict(file_path="fake", text="Szia", time=time.time())
    assert asyncio.run(hello.checkWakeupWords(conn, "Szia", speaker=snapshot))
    turn_record.finish(conn)
    day = snapshot.row["ts"][:10]
    row, = svc.history.read(day)
    assert row["flags"]["wake"] and row["id"] == snapshot.row["id"] and row["audio"] == snapshot.row["audio"]
    svc.history.delete_turn(day, row["id"])
    assert not svc.voice.archive.audio_path(row["audio"]).exists()


def test_pending_flush_owns_buffer_on_loop():
    _, conn = make_connection()
    conn.asr_audio_queue = Queue()
    conn.asr = SimpleNamespace(interface_type="rest", handle_voice_stop=AsyncMock())
    conn._pending_voice_stop = True
    conn.asr_audio = [b"old"]
    owner = threading.get_ident()

    def reset():
        assert threading.get_ident() == owner
        voiceid.invalidate(conn)
        conn.asr_audio.clear()

    conn.reset_audio_states = reset

    async def run():
        conn.loop = asyncio.get_running_loop()
        worker = threading.Thread(target=conn.flush_pending_voice_stop)
        worker.start()
        worker.join()
        assert conn.asr_audio == [b"old"]
        conn._pending_voice_stop = False  # listen/start beat the scheduled flush
        conn.asr_audio = [b"new"]
        await asyncio.sleep(0)
        assert not conn.asr.handle_voice_stop.called and conn.asr_audio == [b"new"]
        conn._pending_voice_stop = True
        await asyncio.to_thread(conn.flush_pending_voice_stop)
        await asyncio.sleep(0)
        conn.asr.handle_voice_stop.assert_awaited_once_with(conn, [b"new"])
        assert conn.asr_audio == []

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["stream", "partial", "direct", "escaped", "tool"])
def test_tags_never_reach_provider_subtitles_or_assistant_history(turn, kind):
    module, conn = turn

    def chunks():
        if kind == "direct":
            yield None, [tool("direct_answer", '{"response": "Szia [han')]
            yield None, [tool("", 'g: Anna][hangtanulás: még kb. 5 mp beszéd kell]Peti!"}')]
        elif kind == "escaped":
            yield None, [tool("direct_answer", r'{"response": "Szia [hangtanul\u00e1s: nem siker')]
            yield None, [tool("", 'ült]Peti!"}')]
        elif kind == "tool":
            conn.func_handler.handle_llm_function_call.return_value.response = "[hang: Anna]Szia Peti!"
            yield None, [tool()]
        else:
            yield "Szia [han", None
            yield "g: Anna][hangtanu", None
            if kind == "partial":
                conn.client_abort = True
                return
            yield "lás: nem sikerült]Peti!", None

    conn.llm.response_with_functions.return_value = chunks()
    asyncio.run(chat(conn))
    queued = "".join(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue)
    if kind == "tool":
        queued = conn.tts.tts_one_sentence.call_args.kwargs["content_detail"]
    subtitle = conn.tts.store_tts_text.call_args.args[1]
    assistant = conn.dialogue.put.call_args.args[0]
    assert assistant.role == "assistant"
    for text in (queued, subtitle, assistant.content):
        assert "Szia" in text and "[" not in text and "Anna" not in text
        if kind != "partial":
            assert "Peti" in text


def test_memory_export_is_detached_and_has_no_tags():
    messages = [SimpleNamespace(role="user", content="[hang: Anna] [hangtanulás: nem sikerült] Szia"),
                SimpleNamespace(role="assistant", content=None, tool_calls=[{"arguments": "[hang: Anna]ok"}]),
                {"role": "user", "content": "[hang: Peti] Szia"}]
    exported = voiceid.memory_messages(messages)
    assert "[hang" not in str(exported)
    assert exported[0].content.strip() == "Szia" and exported[1].tool_calls[0]["arguments"] == "ok"
    assert "[hang:" in messages[0].content and "[hang:" in messages[1].tool_calls[0]["arguments"]


@pytest.mark.parametrize("event", ["forget", "disconnect", "new_session"])
def test_queued_enrollment_save_rechecks_owner(setup, event):
    svc, conn = setup
    profile, _ = plugins()
    profile(conn, "enroll", "Anna", _voice=record(setup, 4))
    pending = []

    def queue(turn, pcm, callback):
        turn.audio_ready.set()
        pending.append(lambda: callback(turn.row))
        return True

    with patch.object(svc.voice.archive, "enqueue", queue):
        record(setup, 4)
    assert conn.voice_enrollment.pending
    if event == "forget":
        svc.voice.profiles.delete("default", "Anna")
        assert conn.voice_enrollment is None
    elif event == "disconnect":
        voiceid.disconnect(conn)
    else:
        conn.session_id = "another"
    pending[0]()
    assert not svc.voice.profiles.centroids and not getattr(conn, "voice_saved", None)
