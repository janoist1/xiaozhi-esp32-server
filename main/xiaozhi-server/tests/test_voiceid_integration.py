import asyncio
import sys
import time
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode

import numpy as np
import pytest
import soundfile as sf
from jinja2 import Template

from core import voiceid
from core.admin.services import Services
from core.utils import turn_record
from core.voiceid.engine import Engine
from core.voiceid.store import sample
from tests.ai_robot_paths import load_module, patch_path
from tests.test_admin_api import GUARD, run
from tests.test_llm_guard import make_connection


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_ROBOT_ADMIN_ALLOW_ANY", raising=False)
    monkeypatch.setattr(Engine, "start", lambda self, loaded: loaded("fake:3"))
    cfg = {"voiceprint_local": {"enabled": True, "archive": {"min_free_gb": 0}},
           "plugins": {"family_memory": {"file": str(tmp_path / "family.json")}}}
    services = Services(cfg)
    monkeypatch.setattr(turn_record, "services", services)
    svc = services.voice
    conn = SimpleNamespace(config=cfg, headers={"device-id": "robot"}, device_id="robot",
                           session_id="test", sentence_id="one")
    svc.engine.extractor = True
    try:
        yield services, conn
    finally:
        services.close()


def record(setup, seconds=3, axis=0, history=True, accepted=True):
    services, conn = setup
    voice = services.voice
    job = Future()
    job.set_result((np.eye(3, dtype=np.float32)[axis], time.monotonic()))
    voice.engine.submit = lambda _: job
    pcm = b"\x00\x10" * int(16000*seconds)
    voiceid.feed(conn, pcm, True)
    voiceid.feed(conn, bytes(1920), False)
    conn.asr_audio = [pcm]
    frames = voiceid.capture(conn)
    async def finish():
        return await voiceid.finish(conn, voiceid.begin(conn, frames, pcm), pcm, accepted=accepted)

    turn = asyncio.run(finish())
    voice.archive.pending.join()
    assert turn.audio_ready.is_set()
    if history and accepted:
        turn_record.begin(conn, "one", "Szia", speaker=turn)
        turn_record.finish(conn)
    return turn


def plugins():
    stubs = {"config.logger": Mock(), "plugins_func.register": SimpleNamespace(
        Action=SimpleNamespace(RESPONSE="reply", REQLLM="llm"), ActionResponse=lambda *args: args,
        ToolType=SimpleNamespace(SYSTEM_CTL="ctl"), register_function=lambda *args: lambda f: f)}
    with patch.dict(sys.modules, stubs):
        tool = load_module("voice_profile", "plugins_func.functions.offline_voice")
        family = load_module("family_memory", "plugins_func.functions.offline_family")
    return tool.voice_profile, family.family_memory


@pytest.mark.parametrize("kwargs", [{}, {"about_speaker": False}, {"about_speaker": "false"}])
def test_introducing_someone_else_only_saves_family_member(setup, kwargs):
    svc, conn = setup
    _, family = plugins()
    family(conn, action="remember", source="introduced", name="Anna", _voice=record(setup), **kwargs)
    assert svc.family.members("default")[0]["name"] == "Anna"
    assert not getattr(conn, "voice_enrollment", None)
    assert not svc.voice.profiles.read()


def test_auto_from_family_introduction_and_forget(setup):
    svc, conn = setup
    tool, family = plugins()
    first = record(setup)
    assert first.tag == ""
    family(conn, action="remember", source="introduced", name="Peti", about_speaker=True, _voice=first)
    assert len(conn.voice_enrollment.rows) == 1
    assert not record(setup, axis=1).tag
    assert not record(setup).tag
    assert not svc.voice.profiles.read()
    assert not record(setup).tag
    p = svc.voice.profiles.read()["default"]["peti"]
    assert [s["source"] for s in p["samples"]] == ["auto"]*3
    assert record(setup).tag == "[hang: Peti]"
    assert "Peti" in tool(conn, "status")[1]
    audio = svc.voice.archive.audio_path(first.row["audio"])
    assert audio.exists()
    family(conn, action="forget", name="Peti")
    assert not audio.exists()
    assert not svc.voice.profiles.centroids


def test_enroll_and_conversation_end(setup):
    svc, conn = setup
    tool, _ = plugins()
    first = record(setup, 4)
    assert "mondatot" in tool(conn, "enroll", "Anna", _voice=first)[1]
    assert svc.family.members("default")[0]["source"] == "introduced"
    record(setup, 4)
    assert record(setup).tag == "[hang: Anna] [hangtanulás: kész, Anna hangja mentve]"
    known = record(setup)
    assert known.tag == "[hang: Anna]"
    assert "ki beszél" in tool(conn, "enroll", "Peti", _voice=known)[1]
    assert len(svc.family.members("default")) == 1
    tool(conn, "forget", "Anna")
    assert not svc.voice.profiles.centroids and svc.family.members("default")
    tool(conn, "enroll", "Anna", _voice=record(setup))
    assert conn.voice_enrollment
    turn_record.disconnected(conn, SimpleNamespace())
    assert conn.voice_enrollment is None


def test_first_profile_progress_and_completion(setup):
    svc, conn = setup
    tool, _ = plugins()
    first = record(setup, 2)
    assert not first.tag
    tool(conn, "enroll", "Anna", _voice=first)
    progress = "[hangtanulás: még kb. 4 mp beszéd kell]"
    assert record(setup, 2.25).tag == progress
    assert record(setup, 3, axis=1).tag == progress  # skipped, different voice
    assert record(setup, 3.5).tag == "[hangtanulás: még kb. 1 mp beszéd kell]"
    assert not record(setup, 1).tag
    assert record(setup).tag == "[hang: Anna] [hangtanulás: kész, Anna hangja mentve]"
    assert svc.voice.profiles.centroids["default"].keys() == {"Anna"}


@pytest.mark.parametrize("limit", ["time", "turns"])
def test_expiry_reported_once_on_next_accepted_turn(setup, limit):
    svc, conn = setup
    svc.voice.options["enroll_next_turns"] = 1
    tool, _ = plugins()
    tool(conn, "enroll", "Anna", _voice=record(setup, 2))
    if limit == "time":
        conn.voice_enrollment.start -= 121
    else:
        assert record(setup, 2).tag == "[hangtanulás: még kb. 4 mp beszéd kell]"
    assert not record(setup, accepted=False).tag
    assert record(setup).tag == "[hangtanulás: nem sikerült]"
    assert conn.voice_enrollment is None and not svc.voice.profiles.read()
    assert not record(setup).tag


def test_untagged_stt_history_and_tagged_dialogue(setup):
    svc, conn = setup
    first = record(setup, history=False)
    svc.voice.profiles.add("default", "Anna", [sample(first.row, "admin")])
    tool, _ = plugins()
    tool(conn, "enroll", "Anna", _voice=first)
    turn = record(setup, history=False)
    send = AsyncMock()
    with patch.dict(sys.modules, {
        "core.utils.util": Mock(), "core.utils.output_counter": Mock(), "core.handle.abortHandle": Mock(),
        "core.handle.intentHandler": SimpleNamespace(handle_user_intent=AsyncMock(return_value=False)),
        "core.handle.sendAudioHandle": Mock(send_stt_message=send),
    }):
        receive = load_module("receiveAudioHandle", "voiceid_receive")
    conn.need_bind = conn.client_is_speaking = False
    conn.max_output_size = 0
    conn.executor = Mock()
    module, chat = make_connection()
    chat.config.update(conn.config)
    module.Message = SimpleNamespace
    chat.tts.store_tts_text = Mock()
    chat.features = {"emoji": False}
    chat.system_introduced_speakers = set()
    chat.llm.response.return_value = iter(["Szia!"])
    conn.chat = chat.chat
    asyncio.run(receive.startToChat(conn, "Szia", speaker=turn))
    send.assert_awaited_once_with(conn, "Szia", start=True)
    args, kwargs = conn.executor.submit.call_args
    chat.sentence_id = conn.sentence_id
    args[0](args[1], **kwargs)
    assert chat.dialogue.put.call_args_list[0].args[0].content == (
        "[hang: Anna] [hangtanulás: még kb. 2 mp beszéd kell] Szia"
    )
    assert chat.dialogue.get_llm_dialogue_with_memory.call_args.args[-1] is None
    turn_record.finish(conn)
    row, = svc.history.read(turn.row["ts"][:10])
    assert row["user"] == "Szia" and row["voice"]["name"] == "Anna"
    assert row["id"] == turn.row["id"] and row["audio"] == turn.row["audio"]


def test_prompt_is_static_between_speakers(setup):
    from tests.test_prompt_cache_split import Dialogue, Message
    svc, conn = setup
    template = Template(patch_path("agent_prompt").read_text())
    assert not svc.voice.profiles.centroids
    def capability():
        _, chat = make_connection()
        chat.common_config = conn.config
        chat.config.update(conn.config)
        chat.headers = conn.headers
        chat.config["prompt"] = "test"
        chat.prompt_manager = Mock()
        chat.client_ip, chat.device_id, chat.voice_household = "", "robot", "default"
        chat.features = {}
        chat.change_system_prompt = Mock()
        chat._init_prompt_enhancement()
        return chat.prompt_manager.build_enhanced_prompt.call_args.kwargs["voice_active"]

    active = capability()
    assert active
    dialogue = Dialogue()
    dialogue.update_system_message(template.render(voice_active=active, family="", current_time="{{current_time}}"))
    parts = []
    for tag in ["", "[hangtanulás: még kb. 4 mp beszéd kell]", "[hang: Anna]", "[hang: Peti]"]:
        dialogue.put(Message(role="user", content=f"{tag} Szia!"))
        msgs = dialogue.get_llm_dialogue_with_memory(None, {}, None)
        parts.append(msgs[0]["content"].encode())
        assert "speakers_info" not in str(msgs) and "voice_profile" in msgs[0]["content"]
        assert "You cannot tell voices apart" not in msgs[0]["content"]
        assert "about_speaker=true" in msgs[0]["content"] and "hangtanulás: nem sikerült" in msgs[0]["content"]
    assert len(set(parts)) == 1
    first = record(setup)
    svc.voice.profiles.add("default", "Anna", [sample(first.row, "admin")])
    svc.voice.engine.extractor = None
    assert capability() and not record(setup).tag
    assert "nem áll készen" in plugins()[0](conn, "enroll", "Anna", _voice=first)[1]
    svc.voice.options["enabled"] = False
    assert not capability()
    disabled = template.render(voice_active=False, family="")
    assert "[hang:" not in disabled and "about_speaker" not in disabled


@pytest.mark.parametrize("which", ["turn", "day", "all"])
def test_flac_disk_guard_and_delete(setup, which, caplog):
    svc, _ = setup
    archive = svc.voice.archive
    first = record(setup)
    day = first.row["ts"][:10]
    path = archive.audio_path(first.row["audio"])
    clip, rate = sf.read(path, dtype="int16")
    assert rate == 16000 and clip.shape == (48000,) and np.all(clip == 4096)
    archive.minimum = 10**12
    assert record(setup).row["audio"] is None
    assert record(setup).row["audio"] is None
    assert caplog.text.count("low disk space") == 1
    assert len(archive.read(day)) == 3
    if which == "turn":
        svc.history.delete_turn(day, first.row["id"])
    elif which == "day":
        svc.history.delete_day(day)
    else:
        svc.history.delete_all()
    assert len(archive.read(day)) == (2 if which == "turn" else 0)
    assert not path.exists()


def test_admin_routes_clusters_feedback_and_deletion(setup):
    svc, _ = setup
    archive = svc.voice.archive
    svc.family.remember("default", "Anna", source="introduced")
    svc.family.remember("default", "Peti", source="introduced")
    svc.voice.options["cluster_samples"] = 2
    turns = [record(setup, axis=i//6) for i in range(12)]
    first = turns[0].row
    target = dict(household="default")
    path = "/api/voices"

    async def check(client):
        def post(action, **kw):
            return client.post(path+"/"+action, headers=GUARD, json=dict(target, **kw))
        async def home():
            data = await client.json(path)
            assert "centroid" not in str(data) and "emb" not in str(data)
            return data["homes"]["default"]

        assert (await client.post(path+"/cluster", json=target)).status == 403
        assert (await client.delete(path, headers=GUARD, json=target)).status == 400
        assert (await post("cluster")).status == 200
        a, b = (await home())["clusters"]
        assert a["size"] == b["size"] == 6 and a["texts"] == ["Szia"] * 5
        assert (await post("assign", id=a["id"], name="Anna")).status == 200
        assert (await post("dismiss", id=b["id"])).status == 200
        assert (await post("cluster")).status == 200
        data = await home()
        assert not data["clusters"] and data["people"][0]["sources"] == {"admin": 2}
        assert len(data["recent"]) == 12
        url = path + "/audio?"
        assert (await client.get(url + urlencode({"path": first["audio"]}))).status == 200
        for bad in ["../profiles.json", "/file", "2026-01-01/../../x.flac", first["audio"]+"/.."]:
            assert (await client.get(url + urlencode({"path": bad}))).status == 400
        link = archive.audio_path(first["audio"]).with_name("120000_"+"a"*32+".flac")
        link.symlink_to(svc.voice.profiles.path.absolute())
        assert (await client.get(url + urlencode({"path": first["ts"][:10]+"/"+link.name}))).status == 400
        for t, kind in [(turns[-1], "person"), (turns[1], "correct"), (await asyncio.to_thread(record, setup), "unknown")]:
            assert (await post("feedback", date=t.row["ts"][:10], id=t.row["id"], kind=kind, name="Peti")).status == 200
        assert (await home())["feedback"] == dict(missed=1, correct=1, wrong=1)
        assert (await client.delete(path, headers=GUARD, json=dict(target, name="Peti"))).status == 200
        assert len(svc.family.members("default")) == 2
        assert (await client.delete(path, headers=GUARD, json=dict(target, confirm="TÖRLÉS"))).status == 200
        assert not (await home())["people"]
        # The four unselected members of the assigned cluster cannot resurface.
        assert (await post("cluster")).status == 200
        assert not (await home())["clusters"]
        assert sum(not row["emb"] for row in archive.read(first["ts"][:10])) >= 6
    run(svc, check)


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("event", ["normal", "abort", "listen", "detect", "replacement", "barge_in", "disabled", "absent"])
def test_real_asr_base_preserves_pause_job_and_raw_text(setup, stream, event):
    svc, conn = setup
    seed = record(setup)
    svc.voice.profiles.add("default", "Anna", [sample(seed.row, "admin")])
    disabled = event in ("disabled", "absent")
    if disabled:
        # Even with a live service, a disabled connection keeps upstream ASR behavior.
        conn.config = {} if event == "absent" else {"voiceprint_local": {"enabled": False}}
    chat = AsyncMock()
    report = Mock()
    stubs = {
        "config.logger": Mock(),
        "core.utils.util": Mock(remove_punctuation_and_length=lambda text: (len(text), text)),
        "core.utils.voiceprint_provider": SimpleNamespace(SpeakerIdentification=SimpleNamespace),
        "core.handle.receiveAudioHandle": Mock(startToChat=chat),
        "core.handle.reportHandle": Mock(enqueue_asr_report=report),
    }
    with patch.dict(sys.modules, stubs):
        base = load_module("asr_base", "offline_voice_asr")

    class Provider(base.ASRProviderBase):
        interface_type = base.InterfaceType.STREAM if stream else base.InterfaceType.NON_STREAM

        async def speech_to_text(self, *args):
            if disabled:
                # The original provider calls chat even if output changed during ASR.
                assert bool(conn.asr_audio) == (not stream)
                conn.sentence_id = "announcement"
                await abort(conn)
            return "Szia", None

    module, _ = make_connection()
    conn.client_audio_buffer, conn.client_voice_window = bytearray(), []

    def reset():
        module.ConnectionHandler.reset_audio_states(conn)

    conn.asr = Provider()
    conn.asr.output_dir = "."
    conn.asr_audio = []
    conn.reset_audio_states = reset
    conn.client_listen_mode = "auto"
    conn.client_have_voice = True
    conn.voiceprint_provider = None
    svc.voice.engine.submit = Mock(wraps=svc.voice.engine.submit)

    abort = load_module("abortHandle", "voiceid_abort").handleAbortMessage
    conn.logger, conn.clear_queues, conn.clearSpeakStatus = Mock(), Mock(), Mock()
    conn.websocket = SimpleNamespace(send=AsyncMock())
    conn.client_abort = False
    recognize = svc.voice.recognize

    async def interrupt(*args):
        turn = await recognize(*args)
        if event == "abort":
            await abort(conn)
        elif event == "listen":
            from tests.test_wake_short_reply import mod
            conn.discard_queued_audio = Mock()
            await mod.ListenTextMessageHandler().handle(conn, {"state": "start", "mode": "manual"})
        elif event == "detect":
            from tests.test_wake_short_reply import mod
            with patch.dict(sys.modules, {
                "core.utils.util": Mock(), "core.utils.output_counter": Mock(), "core.handle.abortHandle": Mock(),
                "core.handle.intentHandler": SimpleNamespace(handle_user_intent=AsyncMock(return_value=False)),
                "core.handle.sendAudioHandle": Mock(send_stt_message=AsyncMock()),
            }):
                receive = load_module("receiveAudioHandle", "voiceid_detect")
            conn.need_bind = conn.client_is_speaking = False
            conn.max_output_size, conn.config["wakeup_words"] = 0, []
            conn.executor, conn.chat = Mock(), Mock()
            handler = mod.ListenTextMessageHandler()
            with patch.dict(handler.handle.__globals__, startToChat=receive.startToChat, enqueue_asr_report=Mock()):
                await handler.handle(conn, {"state": "detect", "text": "Mennyi az idő?"})
            assert conn.voice_user_turn == 1
            conn.executor.submit.assert_called_once()
        elif event == "replacement":
            conn.sentence_id = "next"
        return turn

    svc.voice.recognize = interrupt
    if not disabled:
        plugins()[0](conn, "enroll", "Anna", _voice=seed)

    async def speak():
        if event == "barge_in":
            await abort(conn)  # AEC interrupts playback before delivering the triggering speech.
        conn.client_voice_stop = False
        for _ in range(25):
            await conn.asr.receive_audio(conn, b"\x00\x10"*960, True)
        await conn.asr.receive_audio(conn, bytes(1920), False)
        assert svc.voice.engine.submit.call_count == (0 if disabled else 1)
        conn.client_voice_stop = True
        await conn.asr.receive_audio(conn, bytes(1920), False)
        if stream:
            frames = voiceid.capture(conn)
            reset()
            await conn.asr.handle_voice_stop(conn, frames)

    asyncio.run(speak())
    if disabled:
        assert not hasattr(conn, "input_generation") and not conn.asr_audio
        assert conn.client_abort and conn.sentence_id == "announcement"
        conn.clear_queues.assert_called()
        svc.voice.engine.submit.assert_not_called()
        chat.assert_awaited_once_with(conn, "Szia", speaker=None, spoken=True)
        return
    svc.voice.engine.submit.assert_called_once()
    if event in ("abort", "listen", "detect"):
        chat.assert_not_awaited()
        report.assert_not_called()
        assert len(conn.voice_enrollment.rows) == 1
        assert not getattr(conn, "voice_previous", None)
        return
    assert len(conn.voice_enrollment.rows) == 2
    assert chat.await_args.args == (conn, "Szia")
    snapshot = chat.await_args.kwargs["speaker"]
    assert snapshot.tag.startswith("[hang: Anna]") and snapshot.row["speech_s"] == 1.5
    assert report.call_args.args[1] == "Szia"


def test_rebuild_after_model_change_and_family_cascade(setup):
    services, _ = setup
    svc = services.voice
    row = record(setup).row
    svc.profiles.add("default", "Anna", [sample(row, "admin")])
    svc.profiles.read("replacement:3")
    assert not svc.profiles.centroids
    svc.profiles.rebuild("default", "Anna", svc.engine)
    assert svc.profiles.read()["default"]["anna"]["model"] == "replacement:3"
    assert "Anna" in svc.profiles.centroids["default"]
    services.family.remember("default", "Anna", fact="úszik")
    services.family.forget("default", "Anna", fact="úszik")
    assert svc.profiles.centroids
    services.member("DELETE", dict(household="default", name="Anna"))
    assert not svc.profiles.centroids
    assert not svc.archive.audio_path(row["audio"]).exists()


def test_missed_deadline_still_archives_embedding(setup):
    services, conn = setup
    svc = services.voice
    svc.options["wait_budget_ms"] = 10
    late = Future()
    svc.engine.submit = lambda _: late
    pcm = bytes(48000)

    async def run_turn():
        voiceid.feed(conn, pcm, True)
        return await voiceid.finish(conn, voiceid.begin(conn, [pcm], pcm), pcm)

    try:
        turn = asyncio.run(run_turn())
        assert not turn.tag and turn.decision.level == "unavailable"
    finally:
        late.set_result((np.eye(3, dtype=np.float32)[0], time.monotonic()))
    svc.archive.pending.join()
    row, = svc.archive.read(turn.row["ts"][:10])
    assert row["emb"] and row["decision"]["level"] == "unavailable"


def test_household_isolation_and_short_intro(setup, tmp_path):
    svc, conn = setup
    _, family = plugins()
    short = record(setup, seconds=1.2)
    family(conn, action="remember", source="introduced", name="Anna", about_speaker=True, _voice=short)
    assert not getattr(conn, "voice_enrollment", None)
    svc.voice.profiles.add("default", "Anna", [sample(short.row, "admin")])
    assert record(setup).tag == "[hang: Anna]"
    path = tmp_path / "homes.yaml"
    path.write_text("devices: {robot: {household: guest}}")
    svc.config["server"] = {"auth": {"households_file": str(path)}}
    assert record(setup).row["household"] == "default"  # existing socket stays bound
    fresh = SimpleNamespace(device_id="robot", session_id="new", sentence_id="one", config=svc.config)
    guest = record((svc, fresh))
    assert guest.row["household"] == "guest" and not guest.tag
    assert guest.decision.level == "unknown" and not guest.decision.carried


def test_queue_full_is_nonblocking_and_releases_history(caplog):
    from core.voiceid.archive import Archive
    from core.voiceid.decide import VoiceDecision

    queue = Archive({"archive": {"queue_size": 1}})
    turn = voiceid.VoiceTurn({}, VoiceDecision("unknown"), None, 0, "")
    queue.enqueue(None, b"", None)
    queue.enqueue(turn, b"", None)
    assert "queue full" in caplog.text and turn.audio_ready.is_set()
