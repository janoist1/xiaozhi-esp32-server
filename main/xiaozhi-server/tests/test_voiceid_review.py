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


@pytest.mark.parametrize("event", ["forget", "delete_all", "disconnect", "new_session"])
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
    else:
        conn.session_id = "next"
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

    session = conn.voice_enrollment
    commit = session.commit
    workers = []

    def save():
        workers.append(threading.get_ident())
        commit()

    with patch.object(svc.voice.archive, "enqueue", full), patch.object(session, "commit", save):
        record(setup, 4)
    assert len(workers) == 1 and workers[0] != threading.get_ident()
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


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("enabled", [True, False])
def test_pending_stop_checks_queue_before_consumer_dequeues_last_frame(stream, enabled):
    module, conn = make_connection()
    conn.config["voiceprint_local"] = {"enabled": enabled}
    conn.asr_audio_queue = Queue()
    conn.asr_audio_queue.put(b"last")
    conn.asr_audio = [b"first"]
    conn._pending_voice_stop = True
    conn.reset_audio_states = conn.asr_audio.clear
    delivered = []

    async def stop():
        delivered.append(conn.asr_audio.copy())

    async def handle(_, frames):
        delivered.append(list(frames))

    conn.asr = SimpleNamespace(interface_type=module.InterfaceType.STREAM if stream else "rest",
                               handle_voice_stop=handle, _send_stop_request=stop)

    async def run():
        conn.loop = asyncio.get_running_loop()
        # Dequeueing the last frame must not cause an earlier queued flush to fire.
        def consume():
            conn.flush_pending_voice_stop()
            return conn.asr_audio_queue.get_nowait()

        last = await asyncio.to_thread(consume)
        await asyncio.sleep(0)
        assert conn._pending_voice_stop and not delivered
        conn.asr_audio.append(last)
        await asyncio.to_thread(conn.flush_pending_voice_stop)
        await asyncio.sleep(0)
        assert delivered == [[b"first", b"last"]] and not conn._pending_voice_stop

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["stream", "partial", "direct", "escaped", "tool"])
def test_tags_never_reach_provider_subtitles_or_assistant_history(turn, kind):
    _, conn = turn
    conn.config["voiceprint_local"] = {"enabled": True}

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
    conn = SimpleNamespace(config={"voiceprint_local": {"enabled": True}})
    exported = voiceid.memory_messages(conn, messages)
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


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("kind", ["stream", "tool", "direct"])
def test_disabled_output_preserves_literal_brackets_and_memory(turn, configured, kind):
    from core.utils import follow_up

    _, conn = turn
    if configured:
        conn.config["voiceprint_local"] = {"enabled": False}
    voiceid.new_user_turn(conn)
    assert not hasattr(conn, "voice_user_turn")
    literal = "[hang: Anna][hangtanulás: kész]Szia Peti!["
    if kind == "stream":
        chunks = [("[han", None), (literal[4:], None)]
    elif kind == "direct":
        chunks = [(None, [tool("direct_answer", json.dumps({"response": literal}, ensure_ascii=False))])]
    else:
        conn.func_handler.handle_llm_function_call.return_value.response = literal
        chunks = [(None, [tool()])]
    conn.llm.response_with_functions.return_value = iter(chunks)
    with patch.object(voiceid, "TagFilter", side_effect=AssertionError("filter disabled")):
        asyncio.run(chat(conn))
        if kind == "tool":
            assert conn.tts.tts_one_sentence.call_args.kwargs["content_detail"] == literal
        else:
            assert "".join(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue) == literal
        assert conn.tts.store_tts_text.call_args.args[1] == literal
        assert conn.dialogue.put.call_args.args[0].content == literal
        messages = [SimpleNamespace(role="user", content=literal)]
        assert voiceid.memory_messages(conn, messages) is messages
        assert follow_up.arm(conn, literal) and conn.ai_follow_up["text"] == literal


def test_direct_answer_chunk_ending_in_escape_does_not_advance_sent(turn):
    _, conn = turn
    conn.config["voiceprint_local"] = {"enabled": True}
    args = json.dumps({"response": "[hangtanulás: kész, Anna hangja mentve]Szia Peti!"})
    split = args.index("u00e1")
    assert args[split - 1] == "\\"

    def chunks():
        yield None, [tool("direct_answer", args[:split])]
        assert not any(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue)
        yield None, [tool("", args[split:])]

    conn.llm.response_with_functions.return_value = chunks()
    asyncio.run(chat(conn))
    queued = "".join(getattr(m, "content_detail", "") for m in conn.tts.tts_text_queue.queue)
    assert queued == conn.tts.store_tts_text.call_args.args[1] == "Szia Peti!"
    assert conn.dialogue.put.call_args.args[0].content == queued


@pytest.mark.parametrize("enabled", [False, True])
def test_asr_opens_even_if_memory_init_raises(enabled):
    module, conn = make_connection()
    conn.config.update(voiceprint_local={"enabled": enabled}, selected_module={})
    conn.need_bind = False
    conn.loop = Mock()
    conn.vad = object()
    conn.tts.open_audio_channels = Mock(return_value="tts")
    conn.asr = Mock(open_audio_channels=Mock(return_value="asr"))
    conn._initialize_voiceprint = Mock()
    conn._mark_asr_ready = Mock()
    conn._initialize_memory = Mock(side_effect=OSError("bad memory file"))
    with patch.object(module.asyncio, "run_coroutine_threadsafe") as schedule:
        conn._initialize_components()
        assert [call.args[0] for call in schedule.call_args_list] == ["tts", "asr"]
    conn._mark_asr_ready.assert_called_once()
    conn._initialize_memory.assert_called_once()


@pytest.mark.parametrize("auto", [False, True])
def test_provider_cleanup_and_output_change_do_not_reject_enrollment(setup, auto):
    _, conn = setup
    profile, family = plugins()
    first = record(setup)
    module, _ = make_connection()
    conn.logger = Mock()
    conn.client_audio_buffer, conn.client_voice_window = bytearray(), []
    module.ConnectionHandler.reset_audio_states(conn)
    assert not hasattr(conn, "input_generation")
    voiceid.invalidate(conn)
    conn.sentence_id = "follow-up"
    if auto:
        family(conn, name="Anna", source="introduced", about_speaker=True, _voice=first)
    else:
        profile(conn, "enroll", "Anna", _voice=first)
    assert conn.voice_enrollment.rows == [first.row]


def test_disabled_recognition_can_still_forget(setup):
    svc, conn = setup
    first = record(setup)
    svc.voice.profiles.add("default", "Anna", [sample(first.row, "admin")])
    svc.voice.enabled = svc.voice.options["enabled"] = False
    profile, _ = plugins()
    assert "nincs bekapcsolva" in profile(conn, "status")[1]
    assert "nincs bekapcsolva" in profile(conn, "enroll", "Anna", _voice=first)[1]
    assert "Töröltem" in profile(conn, "forget", "Anna")[1]
    assert not svc.voice.profiles.centroids


@pytest.mark.parametrize("stage", ["collecting", "queued", "retry"])
def test_corrected_sample_cannot_return_from_enrollment(setup, stage):
    svc, conn = setup
    profiles = svc.voice.profiles
    first = record(setup, 4)
    plugins()[0](conn, "enroll", "Anna", _voice=first)
    session = conn.voice_enrollment
    queued = []

    def queue(turn, pcm, callback):
        turn.audio_ready.set()
        queued.append(lambda: callback(turn.row))
        return True

    if stage == "queued":
        with patch.object(svc.voice.archive, "enqueue", queue):
            record(setup, 4)
    elif stage == "retry":
        with patch.object(profiles, "add", side_effect=OSError("disk")):
            record(setup, 4)
        assert session.retry
    profiles.reassign("default", [first.row], "Peti")
    assert first.row not in session.rows and not session.retry
    if queued:
        queued[0]()
    assert list(profiles.read()["default"]) == ["peti"]
    assert session.total == (0 if stage == "collecting" else 4)
    if stage == "collecting":
        assert conn.voice_enrollment is None
    else:
        profiles.delete("default", "Peti")
        record(setup, 4)
        samples = profiles.read()["default"]["anna"]["samples"]
        assert len(samples) == 2 and first.row["id"] not in {s["id"] for s in samples}


@pytest.mark.parametrize("limit", ["time", "attempts", "replace"])
def test_failed_persistence_cannot_extend_or_block_enrollment(setup, limit):
    svc, conn = setup
    profile, _ = plugins()
    svc.voice.options["enroll_next_turns"] = 1 if limit == "attempts" else 4
    profile(conn, "enroll", "Anna", _voice=record(setup, 4))
    with patch.object(svc.voice.profiles, "add", side_effect=OSError("disk")):
        record(setup, 4)
        assert conn.voice_enrollment.retry
        if limit == "replace":
            next_turn = record(setup, 2)
            profile(conn, "enroll", "Peti", _voice=next_turn)
            assert conn.voice_enrollment.name == "Peti"
            return
    if limit == "time":
        conn.voice_enrollment.start -= 5000
    assert record(setup).tag == "[hangtanulás: nem sikerült]"
    assert not conn.voice_enrollment and not svc.voice.profiles.centroids


@pytest.mark.parametrize("scope", ["day", "all", "reconcile"])
def test_temp_cleanup_skips_active_writer_and_symlinks(setup, scope):
    svc, _ = setup
    archive = svc.voice.archive
    day = "2026-01-03"
    folder = archive.audio.resolve() / day
    folder.mkdir(parents=True)
    old, fresh = folder / ".voice-old.tmp", folder / ".voice-new.tmp"
    old.touch()
    fresh.touch()
    os.utime(old, (time.time() - 601,) * 2)
    link = folder / ".voice-link.tmp"
    link.symlink_to(fresh)

    def during_write(busy, *args, **kwargs):
        with busy.open("wb"):
            os.utime(busy, (time.time() - 601,) * 2)
            if scope == "reconcile":
                archive.reconcile()
            elif scope == "day":
                svc.history.delete_day(day)
            else:
                svc.history.delete_all()
            assert not old.exists() and busy.exists() and link.is_symlink()
            assert fresh.exists() == (scope == "reconcile")

    with patch("soundfile.write", side_effect=during_write) as write:
        archive._flac(dict(ts=day + "T12:00:00", id="a" * 32), bytes(640))
        write.assert_called_once()


def test_reconcile_runs_at_startup_and_each_hour(setup):
    svc, _ = setup
    with patch.object(svc, "stop") as stop, patch.object(svc.voice.archive, "reconcile") as reconcile, \
            patch.object(svc.history, "housekeeping"), patch.object(svc.memories, "run"):
        stop.is_set.side_effect = [False, False, True]
        svc._hourly()
        assert reconcile.call_count == 2
        assert [call.args for call in stop.wait.call_args_list] == [(3600,), (3600,)]


def test_disabled_tools_hide_voice_profile_and_self_introduction_parameter():
    profile, family = plugins()
    registry = {"family_memory": SimpleNamespace(description=family.__globals__["DESC"]),
                "voice_profile": SimpleNamespace(description=profile.__globals__["DESC"])}
    with patch.dict(sys.modules, {
        "offline_voice_tools.base": SimpleNamespace(ToolType=Mock(), ToolDefinition=SimpleNamespace,
                                                    ToolExecutor=object),
        "plugins_func.register": SimpleNamespace(all_function_registry=registry, module_func_map={},
                                                Action=Mock(), ActionResponse=Mock()),
    }):
        executor = load_module("plugin_executor", "offline_voice_tools.plugins.executor")
    cfg = {"Intent": {"test": {"functions": list(registry)}}, "selected_module": {"Intent": "test"}}
    tools = executor.ServerPluginExecutor(SimpleNamespace(config=cfg))

    def properties():
        return tools.get_tools()["family_memory"].description["function"]["parameters"]["properties"]

    assert "voice_profile" not in tools.get_tools() and "about_speaker" not in properties()
    cfg["voiceprint_local"] = {"enabled": True}
    assert "voice_profile" in tools.get_tools() and "about_speaker" in properties()


def test_fallback_enrollment_links_late_flac_before_forget(setup):
    svc, conn = setup
    voice = svc.voice
    queue = []
    profile, _ = plugins()

    def delayed(turn, pcm, callback):
        turn.audio_ready.set()
        if queue:
            return False
        queue.append((turn, pcm, callback))
        return True

    with patch.object(voice.archive, "enqueue", delayed):
        first = record(setup, 4, history=False)
        profile(conn, "enroll", "Anna", _voice=first)
        record(setup, 4, history=False)
    assert voice.profiles.read()["default"]["anna"]["samples"][0]["audio"] is None
    voice.archive.enqueue(*queue[0])
    voice.archive.pending.join()
    assert voice.profiles.read()["default"]["anna"]["samples"][0]["audio"] == first.row["audio"]
    path = voice.archive.audio_path(first.row["audio"])
    assert path.is_file()
    profile(conn, "forget", "Anna")
    assert not path.exists()


@pytest.mark.parametrize("route", ["profile", "family", "admin", "admin_audio"])
def test_person_erasure_is_household_scoped_and_audio_is_opt_in(setup, route):
    from tests.test_admin_api import GUARD, run

    svc, conn = setup
    voice = svc.voice
    archive = voice.archive
    svc.family.remember("default", "Anna", source="introduced")
    seed = record(setup).row
    voice.profiles.add("default", "Anna", [sample(seed, "enroll")])
    voice.options["adapt_threshold"] = 2
    sure = record(setup).row
    voice.options["sure_threshold"] = 2
    probable = record(setup).row
    assert [r["decision"]["level"] for r in (sure, probable)] == ["sure", "probable"]
    day = seed["ts"][:10]
    guest = dict(sure, id="guest", household="guest", audio=None)
    append(archive.turns / (day + ".jsonl"), guest)
    votes = archive.root / "feedback.jsonl"
    for home in ("default", "guest"):
        append(votes, dict(id=sure["id"], household=home, predicted="Anna", actual="Peti"))
    clusters = archive.root / "clusters.json"
    clusters.write_text(json.dumps([dict(household=h, turn_ids=[seed["id"]]) for h in ("default", "guest")]))
    if route.startswith("admin"):
        async def erase(client):
            body = dict(household="default", name="Anna")
            if route == "admin_audio":
                body["delete_audio"] = True
            assert (await client.delete("/api/voices", headers=GUARD, json=body)).status == 200
        run(svc, erase)
    else:
        plugins()[int(route == "family")](conn, action="forget", name="Anna")
    rows = {r["id"]: r for r in archive.read(day)}
    assert rows["guest"] == guest
    assert not archive.audio_path(seed["audio"]).exists()
    for row in (seed, sure, probable):
        clean = rows[row["id"]]
        assert clean["emb"] is None and not clean["decision"]["name"]
        assert archive.audio_path(row["audio"]).exists() == (row is not seed and route != "admin_audio")
    assert [r["predicted"] for r in lines(votes)] == ["", "Anna"]
    assert [r["actual"] for r in lines(votes)] == ["Peti", "Peti"]
    assert [r["household"] for r in voice.clusters.read()] == ["guest"]


@pytest.mark.parametrize("active", [True, False])
def test_escaped_nested_tool_arguments_and_memory(turn, active):
    module, conn = turn
    conn.config["voiceprint_local"] = {"enabled": active}
    raw = json.dumps({"nested": [{"value": "[hangtanulás: kész]Szia"}]})
    assert r"\u00e1" in raw
    call = dict(id="one", name="family_memory", arguments=raw)
    result = SimpleNamespace(action=module.Action.RECORD, response="Ok", result=raw)
    conn._handle_function_result([(result, call)], 0, current_sentence_id=conn.sentence_id)
    assistant, tool_msg, _ = [c.args[0] for c in conn.dialogue.put.call_args_list]
    messages = [dict(tool_calls=[dict(function=call)]), SimpleNamespace(content=raw)]
    exported = voiceid.memory_messages(conn, messages)
    for value in (assistant.tool_calls[0]["function"]["arguments"], tool_msg.content,
                  exported[0]["tool_calls"][0]["function"]["arguments"], exported[1].content):
        assert json.loads(value)["nested"][0]["value"] == ("Szia" if active else "[hangtanulás: kész]Szia")
    assert call["arguments"] == raw


@pytest.mark.parametrize("active", [True, False])
def test_legacy_intent_filters_tool_history_only_when_enabled(setup, active):
    _, conn = setup
    conn.config["voiceprint_local"]["enabled"] = active
    action = SimpleNamespace(RESPONSE="reply", REQLLM="ask", NOTFOUND="none", ERROR="error")
    report = Mock()
    with patch.dict(sys.modules, {
        "core.utils.dialogue": SimpleNamespace(Message=SimpleNamespace),
        "core.handle.helloHandle": Mock(), "plugins_func.register": Mock(Action=action),
        "core.handle.sendAudioHandle": Mock(send_stt_message=AsyncMock()),
        "core.handle.reportHandle": Mock(enqueue_tool_report=report), "core.utils.util": Mock(),
    }):
        intent = load_module("intentHandler", "voiceid_legacy_intent")
    intent.speak_txt = Mock()
    conn.logger, conn.executor, conn.dialogue = Mock(), Mock(), Mock()
    conn.intent = Mock(replyResult=AsyncMock(return_value="OK"))
    raw = json.dumps({"key": ["[hangtanulás: kész]Szia"]})
    result = SimpleNamespace(action=action.REQLLM, result=raw)
    conn.func_handler = Mock(handle_llm_function_call=AsyncMock(return_value=result))
    request = json.dumps(dict(function_call=dict(name="family_memory", arguments=raw)))

    async def run():
        conn.loop = asyncio.get_running_loop()
        assert await intent.process_intent_result(conn, request, "Szia")
        await asyncio.to_thread(conn.executor.submit.call_args.args[0])

    asyncio.run(run())
    expected = {"key": ["Szia"]} if active else json.loads(raw)
    call, = conn._history_turn["tools"]
    assert call["arguments"] == report.call_args.args[2] == expected
    assert json.loads(call["result"]) == json.loads(report.call_args.args[3]) == expected
    assert json.loads(conn.dialogue.put.call_args.args[0].content) == expected
    assert conn.func_handler.handle_llm_function_call.call_args.args[1]["arguments"] == raw
