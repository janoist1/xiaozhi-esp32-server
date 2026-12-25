"""Per-device TTS router (core/providers/tts/multi.py), engines, selection store, phrase cache, tts_voice tool
and the admin TTS API. Offline: engines are fakes or mocked HTTP."""
import asyncio
import base64
import importlib
import io
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, patch

import pytest

from core.providers.tts import engines as E
from core.utils import story_mode, tts_cache, tts_select
from core.utils.tts_cache import PhraseCache

RATE = 24000
DEV = "AA-BB-CC-DD-EE-01"


def _import(name):
    """multi.py sets up logging from data/.config.yaml at import; work without that file."""
    if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "data", ".config.yaml")):
        return importlib.import_module(name)
    from loguru import logger
    import config.config_loader as config_loader
    import config.logger as config_logger
    real_read = config_loader.read_config

    def read_config(path):
        return {} if path.endswith("data/.config.yaml") and not os.path.exists(path) else real_read(path)

    with patch.object(config_logger, "setup_logging", lambda *a, **k: logger), \
            patch.object(config_loader, "read_config", read_config):
        return importlib.import_module(name)


multi = _import("core.providers.tts.multi")


@pytest.fixture(autouse=True)
def hermetic(tmp_path, monkeypatch):
    monkeypatch.setattr(tts_select, "SELECT_PATH", str(tmp_path / "admin" / "tts_voices.json"))
    monkeypatch.setattr(tts_select, "METRICS_PATH", str(tmp_path / "tts_metrics.json"))
    monkeypatch.setattr(story_mode, "OVERRIDE_PATH", str(tmp_path / "no" / "story.json"))
    monkeypatch.setattr(story_mode, "_override", {})
    tts_select.reset_cache()
    yield
    tts_select.reset_cache()


class Fake(E.Engine):
    """Records calls; behaviour per instance: ok / error / slow / crash."""
    kind = "fake"

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.mode = cfg.get("mode", "ok")
        self.calls = []
        self.native = int(cfg.get("native", RATE))

    def _synth(self, text, voice, style, rate_hz):
        self.calls.append((text, voice, dict(style)))
        if self.mode == "error":
            raise E.EngineError("boom", transient=True)
        if self.mode == "crash":
            raise RuntimeError("bug")

        def gen():
            if self.mode == "slow":
                time.sleep(0.5)
            if self.mode == "empty":
                yield b""
                return
            yield b"\x01\x00" * (self.native // 100)  # 10 ms
            if self.mode == "broken":
                raise E.EngineError("test stream broke")
            yield b"\x02\x00" * (self.native // 100)
        return gen(), self.native


class FakeSSML(Fake):
    ssml = True


def make(engines, **section):
    """A multi provider with fake engines (no Azure key, no network)."""
    section.setdefault("cache", {"enabled": False})
    cfg = {"type": "multi", "engines": {n: {"type": "azure"} for n in engines}, **section}
    with patch.object(multi, "build_engines", lambda s: dict(engines)):
        tts = multi.TTSProvider(cfg, True)
    tts.conn = SimpleNamespace(device_id=DEV, client_abort=False, sentence_id="s1", headers={})
    tts.current_sentence_id = "s1"
    return tts


def pcm(resp):
    with resp as r:
        return b"".join(r.iter_content(1920))


# ---------------------------------------------------------------- chain and fallback
def test_default_then_fallback_order():
    a, p = Fake("azure", {}), Fake("piper", {})
    assert multi.chain_names({"default": "azure", "fallback": ["piper"]}, {"azure": a, "piper": p}) == ["azure", "piper"]
    assert multi.chain_names({"default": "azure", "fallback": "piper"}, {"azure": a, "piper": p}, "piper") == [
        "piper", "azure"]


def test_selected_engine_and_voice_used():
    a, z = Fake("azure", {"voices": {"noemi": "Noémi"}}), Fake("zonos", {"voices": {"liesel": "Liesel", "ginevra": "Ginevra"}})
    tts = make({"azure": a, "zonos": z}, default="azure", fallback=[])
    tts_select.set(DEV, "zonos", "ginevra")
    assert pcm(tts._post("Szia!", RATE))
    assert z.calls[0][1] == "ginevra" and not a.calls


def test_every_voice_speaks_the_squares_of_a_chess_board():
    plain, normal = Fake("azure", {}), Fake("piper", {"normalize": True})
    for name, engine in (("azure", plain), ("piper", normal)):
        assert pcm(make({name: engine}, default=name, fallback=[])._post("Bástyával a6-ra lépek.", RATE))
        assert engine.calls[0][0] == "Bástyával á hatra lépek."


def test_isolated_default_and_fallback_skip_legacy_stores():
    from core.log_privacy import private_logs
    first = Fake("first", {"voice": "default-voice", "mode": "error"})
    second = Fake("second", {"voice": "fallback-voice"})
    tts = make({"first": first, "second": second}, isolated=True, default="first",
               fallback=["second"], cache={"enabled": True})
    tts.conn.device_id = "02:00:00:00:00:02"
    assert not tts.supports_tts_voice and not tts.cache.enabled
    contexts = []
    synth = second._synth

    def observe(*args):
        contexts.append(private_logs.get())
        return synth(*args)

    second._synth = observe
    token = private_logs.set(True)
    try:
        with patch.object(tts_select, "get") as selection, patch.object(tts_select, "record") as record:
            assert pcm(tts._post("Hello", RATE))
            assert first.calls[0][1] == "default-voice"
            assert second.calls[0][1] == "fallback-voice"
            selection.assert_not_called()
            record.assert_not_called()
    finally:
        private_logs.reset(token)
    assert contexts == [True]
    assert not Path(tts_select.METRICS_PATH).exists()
    assert not Path(tts_select.SELECT_PATH).exists()


def test_error_falls_back_and_is_logged_and_counted():
    bad, piper = Fake("zonos", {"mode": "error"}), Fake("piper", {})
    tts = make({"zonos": bad, "piper": piper}, default="zonos", fallback=["piper"])
    with patch.object(multi.logger, "bind") as bind:
        out = pcm(tts._post("Szia!", RATE))
    assert out and piper.calls
    assert any("falling back to piper" in str(c) for c in bind.return_value.warning.call_args_list)
    m = tts_select.summary(1)["devices"]["aa:bb:cc:dd:ee:01"]
    assert m["zonos"]["errors"] == 1 and m["piper"]["fallbacks"] == 1 and m["piper"]["chars"] == len("Szia!")


@pytest.mark.parametrize("status, retries", [(429, True), (503, False)])
def test_http_busy_falls_back_without_outage_cooldown(status, retries):
    zonos, piper = E.ZonosEngine("zonos", {}), Fake("piper", {})
    failed = Mock(status_code=status)
    audio = b"\x03\x00"
    recovered = Mock(status_code=200, headers={"X-Sample-Rate": str(RATE)},
                     iter_content=Mock(return_value=iter([audio])))
    zonos.http.post = Mock(side_effect=[failed, recovered])
    tts = make({"zonos": zonos, "piper": piper}, default="zonos", fallback=["piper"], cooldown_seconds=60)

    with patch.object(multi.logger, "bind") as bind:
        assert pcm(tts._post("Egy.", RATE)) != audio
    failed.close.assert_called_once()
    assert len(piper.calls) == 1
    warning = bind.return_value.warning.call_args.args[0]
    assert f"HTTP {status}" in warning and "falling back to piper" in warning
    if retries:
        assert "busy" in warning
    assert (pcm(tts._post("Kettő.", RATE)) == audio) == retries
    assert zonos.http.post.call_count == (2 if retries else 1)


def test_slow_engine_falls_back():
    slow, piper = Fake("zonos", {"mode": "slow", "first_audio_timeout": 0.1}), Fake("piper", {})
    tts = make({"zonos": slow, "piper": piper}, default="zonos", fallback=["piper"])
    t0 = time.monotonic()
    assert pcm(tts._post("Szia!", RATE))
    assert piper.calls and time.monotonic() - t0 < 0.45


def test_crash_falls_back_and_cooldown_skips_engine():
    bad, piper = Fake("zonos", {"mode": "crash"}), Fake("piper", {})
    tts = make({"zonos": bad, "piper": piper}, default="zonos", fallback=["piper"], cooldown_seconds=60)
    pcm(tts._post("Egy.", RATE))
    pcm(tts._post("Kettő.", RATE))
    assert len(bad.calls) == 1 and len(piper.calls) == 2


def test_all_fail_raises():
    tts = make({"a": Fake("a", {"mode": "error"}), "b": Fake("b", {"mode": "error"})}, default="a", fallback=["b"])
    with pytest.raises(E.EngineError, match="all TTS engines failed"):
        tts._post("Szia!", RATE)


def test_empty_synth_raises_before_story_pause_and_falls_back():
    empty, fallback = Fake("empty", {"mode": "empty"}), Fake("fallback", {})
    with pytest.raises(E.EngineError, match="no audio"):
        next(empty.stream("Szia!", None, {"pause_ms": 1000}, RATE))
    tts = make({"empty": empty, "fallback": fallback}, default="empty", fallback=["fallback"])
    assert pcm(tts._post("Szia!", RATE)) and fallback.calls


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("error", [False, True])
def test_response_close_stops_pump_with_full_queue(monkeypatch, started, error):
    ready = threading.Event()
    drain = threading.Event()
    engine = Fake("fake", {})

    def stream(*args):
        yield b"\x01\x00"
        if not drain.wait(2):
            return
        for _ in range(64):
            yield b"\x01\x00"
        ready.set()
        if error:
            raise E.EngineError("test stream broke")

    monkeypatch.setattr(engine, "stream", stream)
    tts = make({"fake": engine}, default="fake")
    thread_factory = threading.Thread
    workers = []

    def capture(*args, **kwargs):
        thread = thread_factory(*args, **kwargs)
        workers.append(thread)
        return thread

    with patch.object(E.threading, "Thread", capture):
        response = tts._post("Szia!", RATE)
    with response:
        chunks = response.iter_content()
        if started:
            assert next(chunks) == b"\x01\x00"
        drain.set()
        assert ready.wait(1)
        response.close()
        workers[0].join(1)
        assert not workers[0].is_alive()
        assert not list(chunks)
        assert not response.complete


def test_worker_streams_router_audio_into_encoder():
    """The unchanged azure streaming worker drives the router end to end."""
    tts = make({"piper": Fake("piper", {})}, default="piper")
    tts.ensure_encoder = Mock()
    tts.tts_audio_queue = Mock()
    tts._correct_words_pattern = None
    sent = []
    tts.ensure_encoder.return_value.encode_pcm_to_opus_stream.side_effect = (
        lambda data, end_of_stream, callback: sent.append((len(data), end_of_stream)))
    tts.to_tts_stream("Szia, itt vagyok", Mock())
    assert sum(n for n, _ in sent) == 2 * 480 and sent[-1] == (0, True)


# ---------------------------------------------------------------- story mode with every engine
def test_story_pause_is_silence_for_plain_engines_and_ssml_for_azure():
    plain, ssml = Fake("piper", {}), FakeSSML("azure", {})
    tts = make({"piper": plain}, default="piper")
    tts.conn.story_active = True
    tts.conn.config = {"story_mode": {"rate": -20, "pause_ms": 1000}}
    out = pcm(tts._post("Volt egyszer egy sárkány.", RATE, sentence_end=True))
    assert plain.calls[0][2] == {"rate": -20, "pause_ms": 1000}
    assert len(out) == 2 * 480 + RATE * 2  # 20 ms of speech + 1000 ms silence
    out = b"".join(ssml.stream("x", "v", {"rate": -20, "pause_ms": 1000}, RATE))
    assert len(out) == 2 * 480  # SSML engines put the break into the request instead
    # mid-sentence segments have no pause
    pcm(tts._post("Volt egyszer,", RATE, sentence_end=False))
    assert plain.calls[1][2] == {"rate": -20, "pause_ms": 0}


def test_speed_follows_story_rate():
    engine = Fake("piper", {"rate": 8})
    assert engine.speed({"rate": -20}) == pytest.approx(0.88)
    assert engine.speed({}) == pytest.approx(1.08)


def test_azure_ssml_has_story_prosody_and_break():
    azure = E.AzureEngine("azure", {"api_key": "k", "rate": 8})
    ssml = azure.ssml_text("Szia & jó éjt", "hu-HU-NoemiNeural", {"rate": -20, "pause_ms": 1000})
    assert "rate='-12%'" in ssml and "<break time='1000ms'/>" in ssml and "Szia &amp; jó éjt" in ssml


def test_google_body_ssml_for_wavenet_text_for_chirp():
    g = E.GoogleEngine("google", {"api_key": "k"})
    wav = g.request_body("Szia", "hu-HU-Wavenet-B", {"rate": -12, "pause_ms": 1000}, RATE)
    assert wav["input"]["ssml"] == "<speak><prosody rate='88%'>Szia</prosody><break time='1000ms'/></speak>"
    assert wav["voice"] == {"languageCode": "hu-HU", "name": "hu-HU-Wavenet-B"}
    chirp = g.request_body("Szia", "hu-HU-Chirp3-HD-Kore", {"rate": -12, "pause_ms": 1000}, RATE)
    assert chirp["input"] == {"text": "Szia"} and chirp["audioConfig"]["speakingRate"] == 0.88
    assert g.uses_ssml("hu-HU-Wavenet-B") and not g.uses_ssml("hu-HU-Chirp3-HD-Kore")


def test_google_key_goes_in_header_and_wav_header_stripped():
    g = E.GoogleEngine("google", {"api_key": "secret-key"})
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE), w.writeframes(b"\x05\x00" * 240)
    resp = Mock(status_code=200)
    resp.json.return_value = {"audioContent": base64.b64encode(buf.getvalue()).decode()}
    g.http.post = Mock(return_value=resp)
    out = b"".join(g.stream("Szia", "hu-HU-Wavenet-B", {}, RATE))
    url = g.http.post.call_args.args[0]
    assert "secret" not in url and g.http.post.call_args.kwargs["headers"]["X-Goog-Api-Key"] == "secret-key"
    assert out == b"\x05\x00" * 240


def test_service_engine_streams_and_resamples():
    z = E.ZonosEngine("zonos", {"url": "http://mac:8765/", "voices": {"liesel": "Liesel"}})
    resp = Mock(status_code=200, headers={"X-Sample-Rate": "44100"})
    resp.iter_content.return_value = iter([b"\x10\x00" * 4410] * 2)
    z.http.post = Mock(return_value=resp)
    out = b"".join(z.stream("szia", "liesel", {"rate": -12}, RATE))
    body = json.loads(z.http.post.call_args.kwargs["data"])
    assert z.http.post.call_args.args[0] == "http://mac:8765/v1/tts"
    assert body == {"engine": "zonos", "text": "szia", "voice": "liesel", "speed": 0.88, "language": "hu"}
    assert abs(len(out) // 2 - 4800) <= 48  # 200 ms at 44.1 kHz -> ~4800 samples at 24 kHz


def test_http_errors_are_engine_errors():
    z = E.ZonosEngine("zonos", {"url": "http://mac:8765"})
    z.http.post = Mock(return_value=Mock(status_code=503, text="busy"))
    with pytest.raises(E.EngineError) as err:
        list(z.stream("x", None, {}, RATE))
    assert str(err.value) == "zonos HTTP 503" and err.value.transient
    z.http.post.return_value.close.assert_called_once()
    z.http.post = Mock(side_effect=E.requests.ConnectionError("refused"))
    with pytest.raises(E.EngineError):
        list(z.stream("x", None, {}, RATE))


def test_broken_service_stream_is_an_engine_error():
    z = E.ZonosEngine("zonos", {})
    resp = Mock(status_code=200, headers={"X-Sample-Rate": str(RATE)})

    def broken(**kwargs):
        yield b"\x01\x00"
        raise E.requests.exceptions.ChunkedEncodingError()

    resp.iter_content.side_effect = broken
    z.http.post = Mock(return_value=resp)
    stream = z.stream("x", None, {}, RATE)
    assert next(stream) == b"\x01\x00"
    with pytest.raises(E.EngineError, match="ChunkedEncodingError"):
        next(stream)
    resp.close.assert_called_once()


def test_catalog_exposes_only_public_voice_fields():
    engine = Fake("fake", {"voices": [{"id": "test", "name": "Test", "gender": "female",
                                     "price_per_m": 2, "internal": "private config value"}]})
    assert engine.info()["voices"] == [{"id": "test", "name": "Test", "gender": "female", "price_per_m": 2}]


@pytest.mark.parametrize("kind", [None, 0, [], {}])
def test_create_rejects_non_string_type(kind):
    with pytest.raises(ValueError, match="engine type"):
        E.create("azure", {"type": kind})


def test_elevenlabs_validates_and_quotes_voice(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-placeholder")
    voice = "configured/voice ?"
    engine = E.ElevenLabsEngine("elevenlabs", {"voices": [voice]})
    engine.http.post = Mock(return_value=Mock(status_code=200, iter_content=lambda **_: [b"\x01\x00"]))
    with pytest.raises(E.EngineError, match="configured catalog"):
        list(engine.stream("x", "unknown", {}, RATE))
    engine.http.post.assert_not_called()
    list(engine.stream("x", voice, {}, RATE))
    assert "/configured%2Fvoice%20%3F/stream?" in engine.http.post.call_args.args[0]


@pytest.mark.parametrize("path_kind", ["absolute", "relative", "symlink"])
def test_piper_accepts_configured_model_dir(tmp_path, monkeypatch, path_kind):
    monkeypatch.chdir(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    model = outside / "imre.onnx"
    model.touch()
    (outside / "tokens.txt").touch()
    (outside / "espeak-ng-data").mkdir()
    (tmp_path / "models").symlink_to(outside, target_is_directory=True)
    model_dir = {"absolute": str(outside), "relative": "outside", "symlink": "models"}[path_kind]
    sherpa = Mock()
    sherpa.OfflineTts.return_value.generate.return_value = SimpleNamespace(samples=[0.0], sample_rate=RATE)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", sherpa)
    monkeypatch.setattr(E, "_SHERPA", {})
    engine = E.PiperEngine("piper", {"model_dir": model_dir, "voice": "imre"})
    assert engine.available() == (True, "")
    assert b"".join(engine.stream("x", None, {}, RATE)) == b"\x00\x00"
    assert sherpa.OfflineTtsVitsModelConfig.call_args.kwargs["model"] == str(model.resolve())


def test_http_piper_ignores_model_dir():
    engine = E.PiperEngine("piper", {"url": "http://local", "model_dir": ["unused"]})
    response = Mock(status_code=200, headers={"X-Sample-Rate": str(RATE)}, iter_content=Mock(return_value=[b"\x01\x00"]))
    engine.http_engine.http.post = Mock(return_value=response)
    assert engine.available() == (True, "")
    assert b"".join(engine.stream("x", None, {}, RATE)) == b"\x01\x00"


@pytest.mark.parametrize("voice", ["broken..voice", "dir/voice"])
def test_piper_rejects_unsafe_voice(tmp_path, monkeypatch, voice):
    monkeypatch.chdir(tmp_path)
    engine = E.PiperEngine("piper", {"model_dir": "data/models", "voice": voice})
    assert engine.available() == (False, "Piper: invalid voice ID")
    with pytest.raises(E.EngineError, match="invalid voice ID") as err:
        list(engine.stream("x", voice, {}, RATE))
    assert not err.value.transient


def test_piper_rejects_model_file_symlink_outside_model_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = tmp_path / "data" / "models"
    base.mkdir(parents=True)
    outside = tmp_path / "outside.onnx"
    outside.touch()
    (base / "test.onnx").symlink_to(outside)
    engine = E.PiperEngine("piper", {"model_dir": str(base), "voice": "test"})
    assert engine.available() == (False, "Piper model files must stay in model_dir")


# ---------------------------------------------------------------- normalizer per engine, phrase cache
def test_normalizer_only_for_engines_that_need_it():
    plain, ssml = Fake("piper", {"normalize": True}), FakeSSML("azure", {})
    tts = make({"piper": plain, "azure": ssml}, default="azure", fallback=["piper"])
    pcm(tts._post("A 12-es busz", RATE))
    tts_select.set(DEV, "piper")
    pcm(tts._post("A 12-es busz", RATE))
    assert ssml.calls[0][0] == "A 12-es busz" and plain.calls[0][0] == "A tizenkettes busz"


def test_short_phrases_come_from_cache(tmp_path):
    engine = Fake("piper", {})
    tts = make({"piper": engine}, default="piper", cache={"dir": str(tmp_path / "cache"), "max_chars": 20})
    first = pcm(tts._post("Szia!", RATE))
    second = pcm(tts._post("Szia!", RATE))
    assert first == second and len(engine.calls) == 1
    pcm(tts._post("Ez egy jóval hosszabb mondat, nem kerül cache-be.", RATE))
    pcm(tts._post("Ez egy jóval hosszabb mondat, nem kerül cache-be.", RATE))
    assert len(engine.calls) == 3
    assert tts_select.summary(1)["engines"]["piper"]["cache_hits"] == 1


@pytest.mark.parametrize("mode", ["empty", "broken", "ok"])
def test_cache_requires_complete_nonempty_synthesis(tmp_path, mode):
    engine = Fake("piper", {"mode": mode})
    tts = make({"piper": engine}, default="piper", cache={"dir": str(tmp_path / "cache")})
    if mode == "empty":
        with pytest.raises(E.EngineError, match="no audio"):
            tts._post("Szia!", RATE)
    elif mode == "broken":
        response = tts._post("Szia!", RATE)
        with pytest.raises(E.EngineError, match="test stream broke"):
            pcm(response)
        assert not response.complete
        metrics = tts_select.summary(1)["engines"]["piper"]
        assert metrics["errors"] == 1 and metrics["segments"] == 0
    else:
        tts._post("Szia!", RATE).close()
    assert not list(tmp_path.rglob("*.pcm"))


def test_cache_key_depends_on_voice_and_story_style():
    k = PhraseCache.key
    assert k("piper", "imre", {}, RATE, "Szia") != k("piper", "imre", {"pause_ms": 1000}, RATE, "Szia")
    assert k("piper", "imre", {}, RATE, "Szia") != k("azure", "imre", {}, RATE, "Szia")


def test_cache_prunes_oldest(tmp_path):
    for i in range(4):
        cache = PhraseCache({"dir": str(tmp_path), "max_files": 2})
        cache.put(f"{i:02d}" + "0" * 38, b"x")
        time.sleep(0.01)
    left = sorted(name for _, _, names in os.walk(tmp_path) for name in names)
    assert left == ["02" + "0" * 38 + ".pcm", "03" + "0" * 38 + ".pcm"]


def test_cache_uses_unique_temporary_files_in_destination(tmp_path):
    cache = PhraseCache({"dir": str(tmp_path)})
    key = cache.key("piper", "v", {}, RATE, "Szia!")
    with patch.object(tts_cache.os, "replace", wraps=os.replace) as replace:
        cache.put(key, b"\x01\x00")
        cache.put(key, b"\x02\x00")
    (tmp1, dst1), (tmp2, dst2) = [call.args for call in replace.call_args_list]
    assert tmp1 != tmp2 and dst1 == dst2
    assert Path(tmp1).parent == Path(tmp2).parent == Path(dst1).parent
    assert cache.get(key) == b"\x02\x00"
    assert not list(tmp_path.rglob("*.tmp"))


# ---------------------------------------------------------------- selection store and metrics
def test_selection_persists_and_normalizes_device():
    tts_select.set("AA-BB-CC-DD-EE-01", "piper", "hu_HU-imre-medium", by="voice")
    tts_select.reset_cache()
    assert tts_select.get("aa:bb:cc:dd:ee:01")["engine"] == "piper"
    tts_select.clear("aa:bb:cc:dd:ee:01")
    assert tts_select.get(DEV) is None
    with pytest.raises(ValueError):
        tts_select.set("", "piper")


def test_metrics_cost_estimate():
    tts_select.record(DEV, "azure", chars=500_000, ttfa=0.4)
    tts_select.record(DEV, "azure", chars=500_000, ttfa=0.6)
    tts_select.flush()
    s = tts_select.summary(31, {"azure": 15.0})
    row = s["engines"]["azure"]
    assert row["cost_usd"] == 15.0 and row["ttfa_ms_avg"] == 500 and row["ttfa_ms_max"] == 600
    assert json.load(open(tts_select.METRICS_PATH))  # flushed to disk, counts only


def test_unknown_selected_voice_uses_engine_default():
    z = Fake("zonos", {"voices": {"liesel": "Liesel"}})
    tts = make({"zonos": z}, default="zonos")
    tts_select.set(DEV, "zonos", "removed-voice")
    pcm(tts._post("Szia", RATE))
    assert z.calls[0][1] == "liesel"


# ---------------------------------------------------------------- voice catalog and the tts_voice tool
def catalog():
    return {"azure": Fake("azure", {"voices": {"hu-HU-NoemiNeural": "Noémi", "hu-HU-TamasNeural": "Tamás"}}),
            "piper": Fake("piper", {"voices": {"hu_HU-imre-medium": "Imre"}}),
            "edge": type("Dev", (Fake,), {"dev_only": True})("edge", {"voices": {"e1": "Edge Noémi"}})}


def test_find_voice_by_spoken_name():
    eng = catalog()
    assert multi.find_voice(eng, "imre") == ("piper", "hu_HU-imre-medium")
    assert multi.find_voice(eng, "Noemi") == ("azure", "hu-HU-NoemiNeural")
    assert multi.find_voice(eng, "piper") == ("piper", "hu_HU-imre-medium")
    assert multi.find_voice(eng, "Bálint") is None
    assert ("edge", "e1") not in multi.selectable(eng)


def tool(tts, **kwargs):
    return _import("plugins_func.functions.tts_voice").tts_voice(SimpleNamespace(tts=tts), **kwargs)


def test_tool_set_next_default_list():
    tts = make(catalog(), default="azure", fallback=["piper"])
    assert "Imre" in tool(tts, action="set", voice="Imre").result
    assert tts_select.get(DEV) == {**tts_select.get(DEV), "engine": "piper", "voice": "hu_HU-imre-medium",
                                   "by": "voice"}
    tool(tts, action="next")  # Imre is the last selectable voice -> wraps to Noémi
    assert tts_select.get(DEV)["voice"] == "hu-HU-NoemiNeural"
    tool(tts, action="next")
    assert tts_select.get(DEV)["voice"] == "hu-HU-TamasNeural"
    assert "Noémi" in tool(tts, action="default").result and tts_select.get(DEV) is None
    listed = tool(tts, action="list").result
    assert "Noémi, Tamás, Imre" in listed and "Edge" not in listed
    assert "No voice called" in tool(tts, action="set", voice="Edge Noémi").result


def test_tool_without_router():
    assert "not available" in tool(SimpleNamespace()).result


def test_tool_only_registered_with_router():
    _import("plugins_func.functions.tts_voice")  # registers the functions
    _import("plugins_func.functions.story_tempo")
    ServerPluginExecutor = _import("core.providers.tools.server_plugins.plugin_executor").ServerPluginExecutor
    from plugins_func.register import Action, all_function_registry

    def executor(tts_type, provider, functions):
        config = {"selected_module": {"TTS": "T", "Intent": "I"}, "TTS": {"T": {"type": tts_type}},
                  "Intent": {"I": {"functions": functions}}}
        return ServerPluginExecutor(SimpleNamespace(config=config, tts=provider))

    router = make(catalog(), default="azure")
    assert "tts_voice" in executor("multi", router, []).get_tools()
    for kind in ("azure", "multi"):
        disabled = executor(kind, SimpleNamespace(), ["tts_voice"])
        assert not disabled.has_tool("tts_voice") and "tts_voice" not in disabled.get_tools()
        with patch.object(all_function_registry["tts_voice"], "func") as plugin:
            result = asyncio.run(disabled.execute(disabled.conn, "tts_voice", {}))
            assert result.action is Action.NOTFOUND
            plugin.assert_not_called()


def test_prompt_only_renders_voice_rule_when_enabled(monkeypatch):
    from core.utils.prompt_manager import PromptManager

    section = {"type": "azure", "language": "Hungarian"}
    config = {"selected_module": {"TTS": "T"}, "TTS": {"T": section},
              "prompt_template": str(Path(__file__).resolve().parents[1] / "prompts" / "agent-prompt.txt")}
    prompt = PromptManager(config, Mock())
    monkeypatch.setattr(prompt, "_get_current_time_info", lambda: ("", "", ""))
    assert "tts_voice" not in prompt.build_enhanced_prompt("Test", DEV)
    section["type"] = "multi"
    assert "call tts_voice" in prompt.build_enhanced_prompt("Test", DEV)
    assert "tts_voice" not in prompt.build_enhanced_prompt("Test", DEV, tts_voice_enabled=False)


# ---------------------------------------------------------------- admin
def admin_services(section):
    config = {"selected_module": {"TTS": "MultiTTS"}, "TTS": {"MultiTTS": section}}
    return SimpleNamespace(config=config, history=None, turns=Mock(),
                           devices=SimpleNamespace(view=lambda: {DEV.lower().replace("-", ":"): {}}))


def test_admin_view_change_and_masking():
    from core.admin import tts as admin_tts
    section = {"type": "multi", "default": "azure", "fallback": ["piper"],
               "engines": {"azure": {"type": "azure", "api_key": "very-secret"},
                           "piper": {"type": "piper", "model_dir": "/nonexistent"}}}
    services = admin_services(section)
    view = admin_tts.view(services)
    assert view["enabled"] and view["default"] == "azure" and view["fallback"] == ["piper"]
    assert "very-secret" not in json.dumps(view)
    device = next(iter(view["devices"]))
    assert view["devices"][device]["voice_name"] == "Noémi"
    piper = next(e for e in view["engines"] if e["id"] == "piper")
    assert not piper["available"] and piper["license"].startswith("Piper")
    admin_tts.change(services, "PUT", {"device": device, "engine": "azure", "voice": "hu-HU-TamasNeural"})
    assert admin_tts.view(services)["devices"][device]["voice_name"] == "Tamás"
    with pytest.raises(ValueError):
        admin_tts.change(services, "PUT", {"device": device, "engine": "azure", "voice": "nope"})
    with pytest.raises(ValueError):
        admin_tts.change(services, "PUT", {"device": device, "engine": "nope"})
    admin_tts.change(services, "DELETE", {"device": device})
    assert admin_tts.view(services)["devices"][device]["selection"] is None


def test_admin_disabled_without_router():
    from core.admin import tts as admin_tts
    services = admin_services({"type": "azure"})
    assert admin_tts.view(services) == {"enabled": False, "module": "MultiTTS"}
    with pytest.raises(ValueError, match="router not enabled"):
        admin_tts.preview(services, {"engine": "azure"})


def test_admin_rejects_non_null_voice_for_empty_catalog():
    from core.admin import tts as admin_tts

    services = admin_services({"type": "multi", "engines": {"elevenlabs": {"type": "elevenlabs"}}})
    for voice in ("unknown", "", False):
        body = {"device": DEV, "engine": "elevenlabs", "voice": voice}
        with pytest.raises(ValueError, match="voice"):
            admin_tts.change(services, "PUT", body)
        with pytest.raises(ValueError, match="voice"):
            admin_tts.preview(services, body)
    admin_tts.change(services, "PUT", {"device": DEV, "engine": "elevenlabs", "voice": None})
    assert tts_select.get(DEV)["voice"] is None


def test_admin_uses_household_and_device_tts_modules(tmp_path, monkeypatch):
    from core.admin import tts as admin_tts

    devices = ["11:22:33:44:55:01", "11:22:33:44:55:02"]
    path = tmp_path / "households.yaml"
    path.write_text(json.dumps({"devices": {
        devices[0]: {"household": "home"},
        devices[1]: {"household": "home", "modules": {"TTS": "Other"}},
    }, "households": {"home": {"profile": "local"}}, "profiles": {"local": {"TTS": "Local"}}}))
    services = admin_services({"type": "azure"})
    services.config["server"] = {"auth": {"households_file": str(path)}}
    services.config["TTS"].update({
        "Local": {"type": "multi", "engines": {"piper": {"voices": ["first"]}}},
        "Other": {"type": "multi", "engines": {"zonos": {"voices": ["second"]}}},
    })
    monkeypatch.setattr(multi, "build_engines", lambda section: {
        name: Fake(name, cfg) for name, cfg in section["engines"].items()
    })
    data = admin_tts.view(services)
    assert data["enabled"] and set(data["devices"]) == set(devices)
    assert data["devices"][devices[0]]["voice"] == "first"
    assert data["devices"][devices[1]]["voice"] == "second"
    body = {"device": devices[1], "engine": "zonos", "voice": "second", "story": False}
    admin_tts.change(services, "PUT", body)
    assert admin_tts.preview(services, body).startswith(b"RIFF")
    with pytest.raises(ValueError, match="router not enabled"):
        admin_tts.change(services, "PUT", {**body, "device": DEV})
    with pytest.raises(ValueError, match="engine"):
        admin_tts.change(services, "PUT", {**body, "device": devices[0]})


def test_admin_health_probe_authenticates_zonos_and_http_piper(monkeypatch):
    from core.admin import tts as admin_tts

    monkeypatch.setenv("MIKROBI_TTS_TOKEN", "test-placeholder")
    zonos = E.ZonosEngine("zonos", {"url": "http://local"})
    piper = E.PiperEngine("piper", {"url": "http://local"})
    for service in (zonos, piper.http_engine):
        service.http.get = MagicMock()
        service.http.get.return_value.__enter__.return_value.status_code = 200
    state = {"engines": {"zonos": zonos, "piper": piper}, "probe": (float("-inf"), {})}
    assert admin_tts._probe(state) == {"zonos": True, "piper": True}
    for service in (zonos, piper.http_engine):
        service.http.get.assert_called_once_with("http://local/health", headers=service._auth_headers(), timeout=1.0)
        assert "Authorization" in service.http.get.call_args.kwargs["headers"]


def test_preview_requires_protected_json_post(monkeypatch):
    from core.admin import server
    from tests.test_admin_api import Client

    services = admin_services({"type": "multi"})
    preview = Mock(return_value=b"RIFF")
    monkeypatch.setattr(server.tts, "preview", preview)

    async def check():
        client = Client(server.create_app(services))
        url = "/api/tts/preview"
        body = {"engine": "azure", "voice": None, "story": False}
        headers = {"X-Robi-Admin": "1"}
        assert (await client.get(url)).status == 405
        assert (await client.request("HEAD", url)).status == 405
        assert (await client.post(url, json=body)).status == 403
        assert (await client.post(url, headers=headers, data="{}")).status == 415
        preview.assert_not_called()
        response = await client.post(url, headers=headers, json=body)
        assert response.status == 200 and response.content_type == "audio/wav"
        assert response.body == b"RIFF"
        assert "media-src 'self' blob:" in response.headers["Content-Security-Policy"]
        preview.assert_called_once_with(services, body, cancelled=ANY)

    asyncio.run(check())


def test_preview_timeout_keeps_slot_until_worker_exits(monkeypatch):
    from core.admin import server
    from tests.test_admin_api import Client

    services = admin_services({"type": "multi"})
    entered, finish = threading.Event(), threading.Event()

    def preview(*args, cancelled):
        entered.set()
        assert finish.wait(2)
        assert cancelled()
        return b"RIFF"

    monkeypatch.setattr(server.tts, "preview", Mock(side_effect=preview))
    monkeypatch.setattr(server, "TTS_PREVIEW_TIMEOUT", 0.1)

    async def check():
        client = Client(server.create_app(services))
        url = "/api/tts/preview"
        options = {"headers": {"X-Robi-Admin": "1"}, "json": {"engine": "azure"}}
        first = asyncio.create_task(client.post(url, **options))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await client.post(url, **options)).status == 429
            assert (await first).status == 504
            assert (await client.post(url, **options)).status == 429
            server.tts.preview.assert_called_once()
        finally:
            finish.set()

    asyncio.run(check())


@pytest.fixture
def local_service(monkeypatch):
    parents = Path(__file__).resolve().parents
    path = parents[3] / "ai-robot" / "tools" / "tts_server" / "server.py" if len(parents) > 3 else None
    if path is None or not path.is_file():
        pytest.skip("standalone TTS service is outside the voice-server image")
    monkeypatch.delenv("MIKROBI_TTS_HOST", raising=False)
    monkeypatch.delenv("MIKROBI_TTS_TOKEN", raising=False)
    spec = importlib.util.spec_from_file_location("local_tts_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_service_bind_requires_token_off_loopback(local_service, monkeypatch):
    assert local_service.HOST == "127.0.0.1"
    build_app = Mock()
    run_app = Mock()
    monkeypatch.setattr(local_service, "build_app", build_app)
    monkeypatch.setattr(local_service.web, "run_app", run_app)
    local_service.main()
    assert run_app.call_args.kwargs["host"] == "127.0.0.1"
    assert run_app.call_args.kwargs["handler_cancellation"] is True
    build_app.reset_mock()
    monkeypatch.setattr(local_service, "HOST", "0.0.0.0")
    with pytest.raises(SystemExit, match="MIKROBI_TTS_TOKEN is required"):
        local_service.main()
    build_app.assert_not_called()


def test_local_service_aborts_connection_on_midstream_error(local_service, monkeypatch):
    engine = local_service.Engine()
    engine.sample_rate = RATE
    engine.default_voice = lambda: "v"
    engine.voices = lambda: ["v"]
    started, proceed = threading.Event(), threading.Event()

    def broken(*args):
        started.set()
        assert proceed.wait(2)
        yield b"\x01\x00"
        raise RuntimeError("test failure")

    engine.synth = broken
    response = Mock(prepare=AsyncMock(), write=AsyncMock(), write_eof=AsyncMock())
    monkeypatch.setattr(local_service.web, "StreamResponse", Mock(return_value=response))

    async def check():
        request = SimpleNamespace(app={"engines": {"test": engine}}, transport=Mock(),
                                  json=AsyncMock(return_value={"engine": [], "text": "Test"}))
        assert (await local_service.tts(request)).status == 400
        request.json.return_value["engine"] = "test"
        stream = asyncio.create_task(local_service.tts(request))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            assert (await local_service.tts(request)).status == 429
        finally:
            proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await stream
        response.write.assert_awaited_once_with(b"\x01\x00")
        response.write_eof.assert_not_awaited()
        request.transport.close.assert_called_once()

    try:
        asyncio.run(check())
    finally:
        engine.executor.shutdown()
