"""Per-device TTS router (core/providers/tts/multi.py), engines, selection store, phrase cache, tts_voice tool
and the admin TTS API. Offline: engines are fakes or mocked HTTP."""
import base64
import importlib
import io
import json
import os
import time
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from core.providers.tts import engines as E
from core.utils import story_mode, tts_select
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
            yield b"\x01\x00" * (self.native // 100)  # 10 ms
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


def test_error_falls_back_and_is_logged_and_counted():
    bad, piper = Fake("zonos", {"mode": "error"}), Fake("piper", {})
    tts = make({"zonos": bad, "piper": piper}, default="zonos", fallback=["piper"])
    with patch.object(multi.logger, "bind") as bind:
        out = pcm(tts._post("Szia!", RATE))
    assert out and piper.calls
    assert any("falling back to piper" in str(c) for c in bind.return_value.warning.call_args_list)
    m = tts_select.summary(1)["devices"]["aa:bb:cc:dd:ee:01"]
    assert m["zonos"]["errors"] == 1 and m["piper"]["fallbacks"] == 1 and m["piper"]["chars"] == len("Szia!")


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
    assert err.value.transient
    z.http.post = Mock(side_effect=E.requests.ConnectionError("refused"))
    with pytest.raises(E.EngineError):
        list(z.stream("x", None, {}, RATE))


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


def test_cache_key_depends_on_voice_and_story_style():
    k = PhraseCache.key
    assert k("piper", "imre", {}, RATE, "Szia") != k("piper", "imre", {"pause_ms": 1000}, RATE, "Szia")
    assert k("piper", "imre", {}, RATE, "Szia") != k("azure", "imre", {}, RATE, "Szia")


def test_cache_prunes_oldest(tmp_path):
    cache = PhraseCache({"dir": str(tmp_path), "max_files": 2})
    for i in range(4):
        cache.put(f"{i:02d}" + "0" * 38, b"x")
        time.sleep(0.01)
    cache.prune()
    left = sorted(name for _, _, names in os.walk(tmp_path) for name in names)
    assert left == ["02" + "0" * 38 + ".pcm", "03" + "0" * 38 + ".pcm"]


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

    def names(tts_type):
        config = {"selected_module": {"TTS": "T", "Intent": "I"}, "TTS": {"T": {"type": tts_type}},
                  "Intent": {"I": {"functions": []}}}
        return set(ServerPluginExecutor(SimpleNamespace(config=config)).get_tools())

    assert "tts_voice" in names("multi") and "tts_voice" not in names("azure")


# ---------------------------------------------------------------- admin
def admin_services(section):
    config = {"selected_module": {"TTS": "MultiTTS"}, "TTS": {"MultiTTS": section}}
    return SimpleNamespace(config=config, devices=SimpleNamespace(view=lambda: {DEV.lower().replace("-", ":"): {}}))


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
