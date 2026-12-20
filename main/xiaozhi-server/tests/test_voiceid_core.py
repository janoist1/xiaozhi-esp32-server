import asyncio
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from core import voiceid
from core.voiceid.archive import Archive
from core.voiceid.decide import VoiceDecision, decide, unit
from core.voiceid.engine import Engine, download
from core.voiceid.enrollment import Enrollment
from core.voiceid.store import Profiles, encode
from core.voiceid.tracker import VoiceTracker, trim

A = unit([1, 0, 0])
B = unit([0, 1, 0])


@pytest.mark.parametrize("a,b,seconds,level", [
    (.60, .49, 2, "sure"), (.56, .48, 2, "probable"), (.51, .38, 2, "probable"),
    (.60, .57, 2, "unknown"), (.44, .1, 2, "unknown"), (.8, .2, .8, "too_short"),
])
def test_levels_and_carry(a, b, seconds, level):
    people = {"Anna": A, "Peti": B}
    emb = unit([a, b, (1-a*a-b*b)**.5])
    result = decide(emb, people, seconds, {})
    assert result.level == level
    assert result.margin == pytest.approx(a-b, abs=1e-7)
    carried = decide(emb, people, seconds, {}, ("Anna", 1), 90)
    assert carried.carried == (level in ("unknown", "too_short"))
    assert carried.tag() in ("[hang: Anna]", "[hang: talán Anna]")
    assert decide(emb, people, seconds, {}, ("Anna", 1), 92) == result
    assert decide(B, people, 2, {}, ("Anna", 1), 5).name == "Peti"
    assert not decide(unit([.3, .2, 1]), people, 1, {}, ("Anna", 1), 5).carried


def test_tags_and_echo_filter():
    assert VoiceDecision("unknown").tag() == "[hang: ismeretlen]"
    assert VoiceDecision("too_short").tag() == ""
    assert not decide(A, {}, 2, {}).tag(False)
    tags = voiceid.TagFilter()
    assert "".join(tags.push(s) for s in ("[ha", "ng: An", "na, most ", "mentve]Szia", "!")) == "Szia!"


def test_learning_tags_filtered_across_chunk_boundaries():
    text = "[hang: Anna][hangtanulás: még kb. 4 mp beszéd kell]Szia[HANGTANULÁS: nem sikerült]!"
    for split in range(len(text) + 1):
        tags = voiceid.TagFilter()
        assert tags.push(text[:split]) + tags.push(text[split:]) == "Szia!"
    tags = voiceid.TagFilter()
    assert "".join(tags.push(c) for c in "[hangos] " + text) == "[hangos] Szia!"


def test_verified_download_and_cap(tmp_path):
    import hashlib
    import io

    path = tmp_path / "model"
    with patch("core.voiceid.engine.urlopen", return_value=io.BytesIO(b"bad")), pytest.raises(ValueError):
        download(path, "unused", "wrong")
    assert not list(tmp_path.iterdir())
    with patch("core.voiceid.engine.urlopen", return_value=io.BytesIO(b"ok")):
        download(path, "unused", hashlib.sha256(b"ok").hexdigest())
    assert path.read_bytes() == b"ok"
    engine = Engine({"max_audio_s": 1})
    stream = SimpleNamespace(accept_waveform=lambda rate, pcm: setattr(stream, "pcm", pcm), input_finished=lambda: None)
    engine.extractor = SimpleNamespace(create_stream=lambda: stream, compute=lambda _: [3., 4.])
    vector, _ = engine.submit(bytes(32000) + b"\x00\x40"*16000).result()
    engine.pool.shutdown()
    assert len(stream.pcm) == 16000 and np.all(stream.pcm == .5)
    assert vector.dtype == np.float32
    assert np.linalg.norm(vector) == pytest.approx(1.)


def sample(i, vector=A, source="enroll"):
    return dict(id=str(i), source=source, emb=encode(vector), model="fake:3", speech_s=3,
                ts=f"2026-01-01T10:{i:02d}:00+01:00", audio=None)


def test_profile_cache_fifo_replace_and_atomicity(tmp_path):
    archive = Archive({"dir": tmp_path})
    store = Profiles({"max_adapt": 2}, archive, "fake:3")
    store.add("home", "Anna", [sample(0)])
    store.add("home", "anna", [sample(i, B, "adapt") for i in range(1, 4)])
    assert [s["id"] for s in store.read()["home"]["anna"]["samples"]] == ["0", "2", "3"]
    np.testing.assert_allclose(store.centroids["home"]["Anna"], unit(A+B))
    old = store.path.read_bytes()
    with patch("os.replace", side_effect=OSError), pytest.raises(OSError):
        store.add("home", "Anna", [sample(5)], replace=True)
    assert store.path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [store.path]
    other = Profiles({}, archive, "different:3")
    assert other.read()["home"]["anna"] and not other.centroids
    with pytest.raises(ValueError):
        other.add("home", "Anna", [sample(4)])
    store.add("home", "Anna", [sample(i, B) for i in range(21)], replace=True)
    assert len(store.read()["home"]["anna"]["samples"]) == 20
    np.testing.assert_allclose(store.centroids["home"]["Anna"], B)
    store.add("guest", "Anna", [sample(10)])
    assert store.delete("home", "Ánna")
    assert not other.read()["home"]
    assert store.delete("guest")
    assert not store.centroids


def test_adaptation_rate_and_limits(tmp_path):
    store = Profiles({}, Archive({"dir": tmp_path}), "fake:3")
    store.add("home", "Anna", [sample(0)])
    for i, confidence in [(1, .63), (4, .8), (6, .7), (15, .61)]:
        row = dict(sample(i), household="home",
                   decision=dict(level="sure", score=confidence, name="Anna", margin=.16))
        store.observe(row)
    p = store.read()["home"]["anna"]
    assert [r["id"] for r in p["samples"]] == ["0", "1", "6"]
    assert p["stats"]["sure"] == 4


@pytest.mark.parametrize("extra,expected", [(.2, True), (1., False)])
def test_tracker_budget_coverage_and_supersession(extra, expected):
    def delayed():
        time.sleep(.15)
        return B, time.monotonic()

    with ThreadPoolExecutor(1) as pool:
        first = Future()
        first.set_result((A, time.monotonic()))
        calls = []

        def submit(pcm):
            calls.append(pcm)
            return first if len(calls) == 1 else pool.submit(delayed)

        tracker = VoiceTracker(SimpleNamespace(submit=submit), {"wait_budget_ms": 30})
        tracker.feed(bytes(32000), True)
        tracker.feed(bytes(1920), False)
        tracker.feed(bytes(int(32000 * extra)), True)
        tracker.feed(bytes(1920), False)
        assert len(calls) == 2 and len(calls[1]) > len(calls[0])

        async def run():
            start = time.monotonic()
            emb, wait, ready = await tracker.finish(b"")
            assert time.monotonic() - start <= .050 and 25 <= wait <= 50
            assert (emb is A) == ready == expected
        asyncio.run(run())
        assert tracker.jobs[-1][1].result()[0] is B


def test_tracker_reset_manual_and_early_job():
    calls = []

    def submit(pcm):
        job = Future()
        job.set_result((A, time.monotonic()))
        calls.append(pcm)
        return job

    engine = SimpleNamespace(submit=submit)
    tracker = VoiceTracker(engine, {})
    voice = b"\x00\x10" * 16000
    pcm = bytes(32000) + voice + bytes(32000)
    assert len(trim(pcm)) == 33280
    assert asyncio.run(tracker.finish(pcm))[0] is A and calls == [trim(pcm)]
    tracker = VoiceTracker(engine, {})
    for chunk in [bytes(100)] * 4:
        tracker.feed(chunk, False)
    tracker.feed(voice, True)
    tracker.feed(bytes(100), False)
    assert calls[-1] == bytes(200) + voice + bytes(100)
    conn = SimpleNamespace(config={"voiceprint_local": {"enabled": True}}, voice_tracker=tracker, asr_audio=[pcm])
    frames = voiceid.capture(conn)
    assert conn.voice_tracker is None
    assert asyncio.run(frames.tracker.finish(pcm))[2]


def test_enrollment_rules_and_expiry(tmp_path):
    store = Profiles({}, Archive({"dir": tmp_path}), "fake:3")

    def turn(i, vector, name=""):
        return voiceid.VoiceTurn(dict(sample(i, vector), household="home"),
                                 VoiceDecision("sure" if name else "unknown", name), vector, 0, "")

    assert Enrollment(store, "home", "Anna").add(turn(0, B, "Peti")) == "refused"
    session = Enrollment(store, "home", "Anna")
    for i, v in enumerate([A, B, A]):
        assert session.add(turn(i, v)) == "collecting"
    assert len(session.rows) == 2
    assert session.add(turn(3, A)) == "complete"
    assert session.save(store)
    assert len(store.read()["home"]["anna"]["samples"]) == 3
    store.delete("home", "Anna")
    assert not session.save(store)
    expired = Enrollment(store, "home", "Anna")
    expired.start -= 121
    assert expired.add(turn(0, A)) == "expired"
    expired = Enrollment(store, "home", "Anna")
    for i in range(5):
        assert expired.add(turn(i, A if not i else B)) == "collecting"
    assert expired.add(turn(6, A)) == "expired"


def test_deadline_is_absolute_and_completed_jobs_remain_usable():
    future = Future()
    tracker = VoiceTracker(SimpleNamespace(submit=lambda _: future), {"wait_budget_ms": 150})
    tracker.eot = time.monotonic() - 1
    tracker.feed(bytes(48000), True)
    with patch("asyncio.wait", side_effect=AssertionError("deadline passed")):
        assert asyncio.run(tracker.finish(b""))[0] is None
        future.set_result((A, time.monotonic()))
        assert asyncio.run(tracker.finish(b""))[0] is A


def test_manual_selection_excludes_silence_between_words():
    engine = SimpleNamespace(submit=lambda pcm: sent.append(pcm))
    tracker = VoiceTracker(engine, {})
    tracker.manual = True
    sent = []
    quiet, speech = bytes(64000), b"\x00\x10" * 8000
    tracker.prepare([quiet, speech, quiet, speech, quiet])
    assert tracker.speech_s == 1 and sent == [speech * 2]
    silent = VoiceTracker(engine, {})
    silent.manual = True
    silent.prepare([quiet, quiet])
    assert silent.speech_s == 0 and len(sent) == 1


def test_manual_skips_pending_embedding_but_uses_ready_result():
    pending = Future()
    tracker = VoiceTracker(SimpleNamespace(submit=lambda _: pending), {})
    tracker.manual = True
    pcm = b"\x00\x10" * 16000
    with patch("asyncio.wait", side_effect=AssertionError("manual must not wait")):
        assert asyncio.run(tracker.finish(pcm))[0] is None
        pending.set_result((A, time.monotonic()))
        assert asyncio.run(tracker.finish(pcm))[0] is A


def test_delayed_enrollment_cannot_copy_corrected_sample(tmp_path):
    profiles = Profiles({}, Archive({"dir": tmp_path}), "fake:3")
    first = dict(sample(1), household="home")
    profiles.reassign("home", [first], "Peti")
    session = Enrollment(profiles, "home", "Anna")
    for i in range(1, 4):
        row = dict(sample(i), household="home")
        session.add(voiceid.VoiceTurn(row, VoiceDecision("unknown"), A, 0, ""))
    assert not session.save(profiles)  # two remaining samples are only six seconds
    assert [r["id"] for r in session.rows] == ["2", "3"]
    session.add(voiceid.VoiceTurn(dict(sample(4), household="home"), VoiceDecision("unknown"), A, 0, ""))
    assert session.save(profiles)
    assert [r["id"] for r in profiles.read()["home"]["anna"]["samples"]] == ["2", "3", "4"]
