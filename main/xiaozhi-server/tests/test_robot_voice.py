"""Each voice with its own description, rate, pitch and robot_fx: robot, preview, cache, demo, spoken change, page, tool."""
import asyncio
import io
import json
import shutil
import subprocess
import wave
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.admin import tts as admin_tts
from core.admin.server import STATIC, create_app
from core.device_scope import _multi_tts_defaults
from core.providers.tts import engines as E
from core.providers.tts.robot_fx import RobotFx
from core.utils import tts_select
from tests.test_admin_api import GUARD, Client
from tests.test_tts_multi import DEV, RATE, Fake, admin_services, hermetic, make, multi, pcm, tool  # noqa: F401
from tools import azure_voices

ANDREW, AVA = "en-US-AndrewMultilingualNeural", "en-US-AvaMultilingualNeural"
FX = {"comb_ms": 8, "comb_fb": 0.65, "comb_mix": 0.7, "gain": 1.5}
OWN_FX = {"comb_ms": 8, "comb_fb": 0.65, "comb_mix": 0.4, "gain": 1.2}
OLD = {ANDREW: "Andrew", "hu-HU-NoemiNeural": "Noémi"}
NEW = {ANDREW: "Andrew", AVA: {"name": "Éva", "description": "fiatalos lányhang", "rate": 0, "pitch": 6, "robot_fx": OWN_FX}}


def azure(voices, **cfg):
    return E.AzureEngine("azure", {"api_key": "k", "rate": 8, "pitch": 22, "voices": voices, **cfg})


def section(voices=NEW):
    return {"type": "multi", "default": "azure", "fallback": [], "robot_fx": FX, "cache": {"enabled": False},
            "engines": {"azure": {"type": "azure", "api_key": "k", "rate": 8, "pitch": 22, "voices": voices}}}


# ---------------------------------------------------------------- config
def test_old_form_and_missing_values_use_the_engine_and_the_router():
    old, new = azure(OLD), azure({**NEW, "x": {"name": "X", "pitch": 3, "rate": "fast", "robot_fx": None}})
    for engine in (old, new):
        assert engine.prosody(ANDREW, {}) == (8, 22) and engine.robot_fx(ANDREW, FX) == FX
        assert engine.default_voice() == ANDREW
        assert "rate='+8%' pitch='+22%'" in engine.ssml_text("Szia", ANDREW, {})
    assert old.voices == [{"id": ANDREW, "name": "Andrew"}, {"id": "hu-HU-NoemiNeural", "name": "Noémi"}]
    assert new.prosody("x", {}) == (8, 3) and new.robot_fx("x", FX) == FX


@pytest.mark.parametrize("listed", [False, True])
def test_a_voice_has_its_own_values(listed):
    voices = [{"id": k, **(v if isinstance(v, dict) else {"name": v})} for k, v in NEW.items()] if listed else NEW
    engine = azure(voices)
    assert engine.prosody(AVA, {"rate": -20}) == (-20, 6)  # Zero replaces the engine's 8.
    assert "rate='-20%' pitch='+6%'" in engine.ssml_text("Szia", AVA, {"rate": -20})
    assert engine.robot_fx(AVA, FX) == OWN_FX
    assert engine.voices[1] == {"id": AVA, "name": "Éva", "description": "fiatalos lányhang"}


def test_other_engines_follow_the_voice_tempo():
    engine = Fake("piper", {"rate": 8, "voices": {"slow": {"name": "S", "rate": -10}}})
    assert engine.speed({}, "slow") == pytest.approx(0.9) and engine.speed({}, "other") == pytest.approx(1.08)


def test_an_additional_robot_keeps_the_values_of_the_default_voice():
    projected = _multi_tts_defaults(section({AVA: NEW[AVA]}))
    engine = E.create("azure", projected["engines"]["azure"])
    assert engine.default_voice() == AVA and engine.prosody(AVA, {}) == (0, 6)


@pytest.mark.parametrize("bad", [{"rate": float("inf")}, {"pitch": float("nan")}, {"rate": True}, {"robot_fx": {"comb_fb": None}},
                                 {"robot_fx": {"comb_ms": "8"}}, {"robot_fx": {"comb_ms": -8}}])
def test_a_value_that_would_silence_the_voice_is_not_used(bad):
    engine = azure({AVA: {"name": "Éva", **bad}})
    assert engine.prosody(AVA, {}) == (8, 22) and engine.robot_fx(AVA, FX) == FX


# ---------------------------------------------------------------- the robot and the preview
class Tone(Fake):
    """A loud square wave: an effect with other values gives other samples."""
    def _synth(self, text, voice, style, rate_hz):
        self.calls.append((text, voice, dict(style)))
        return iter([(b"\x00\x20" * 40 + b"\x00\xe0" * 40) * 30] * 2), rate_hz


def spoken(tts, text):
    """The PCM that the streaming worker gives to the encoder."""
    out = []
    tts.conn.sample_rate = RATE
    tts.tts_audio_queue = Mock()
    tts.ensure_encoder = lambda: NS(encode_pcm_to_opus_stream=lambda data, end_of_stream, callback: out.append(data),
                                    reset_state=Mock())
    tts.to_tts_stream(text, opus_handler=Mock())
    return b"".join(out)


@pytest.mark.parametrize("voice, fx", [("plain", FX), ("own", OWN_FX), ("bare", {})])
def test_preview_sounds_like_the_robot(monkeypatch, voice, fx):
    voices = {"plain": "P", "own": {"name": "O", "rate": 0, "robot_fx": OWN_FX}, "bare": {"name": "B", "robot_fx": {}}}
    engine = Tone("azure", {"voices": voices, "normalize": True})
    monkeypatch.setattr(multi, "build_engines", lambda _: {"azure": engine})
    monkeypatch.setattr(admin_tts, "PREVIEW_TEXT", "A 12-es busz")
    tts = make({"azure": engine}, default="azure", robot_fx=FX)
    tts_select.set(DEV, "azure", voice)
    heard = spoken(tts, "A 12-es busz.")
    body = {"device": DEV, "engine": "azure", "voice": voice}
    with wave.open(io.BytesIO(admin_tts.preview(admin_services(section()), body))) as w:
        assert w.readframes(w.getnframes()) == heard
    assert engine.calls[0][1:] == engine.calls[1][1:] and all("tizenkettes" in c[0] for c in engine.calls)
    raw = (b"\x00\x20" * 40 + b"\x00\xe0" * 40) * 60
    assert heard == (RobotFx.from_config(fx, RATE).process(raw) if fx else raw)
    clip = asyncio.run(tts.text_to_speak("A 12-es busz.", None))
    with wave.open(io.BytesIO(clip)) as w:
        assert w.readframes(w.getnframes()) == heard


def test_the_fallback_voice_brings_its_own_effect():
    broken = Tone("azure", {"voices": {"a": {"name": "A", "robot_fx": OWN_FX}}, "mode": "error"})
    broken._synth = Mock(side_effect=E.EngineError("boom"))
    tts = make({"azure": broken, "piper": Tone("piper", {"voices": {"imre": "Imre"}})},
               default="azure", fallback=["piper"], robot_fx=FX)
    with tts._post("Szia", RATE) as resp:
        assert tts._fx_cfg(resp) == FX


def test_cache_never_mixes_voices_or_settings(tmp_path):
    def say(voices, voice, **cfg):
        engine = Fake("azure", {"voices": voices, "rate": 8, **cfg})
        tts = make({"azure": engine}, default="azure", robot_fx=FX, cache={"dir": str(tmp_path)})
        tts_select.set(DEV, "azure", voice)
        with tts._post("Szia!", RATE) as resp:
            b"".join(resp.iter_content())
            return len(engine.calls), tts._fx_cfg(resp)

    voices = {"a": "A", "b": {"name": "B", "pitch": 5, "robot_fx": OWN_FX}}
    assert say(voices, "a") == (1, FX) and say(voices, "a") == (0, FX)
    assert say(voices, "b") == (1, OWN_FX)
    assert say(voices, "b") == (0, OWN_FX)  # The effect also belongs to a cached phrase.
    assert say({"b": {"name": "B", "pitch": 6}}, "b")[0] == 1
    assert say({"b": {"name": "B", "pitch": 5, "rate": 0}}, "b")[0] == 1
    assert say(voices, "a", rate=4)[0] == 1
    assert say({"b": {"name": "B", "pitch": 5}}, "b") == (0, FX)  # Only the effect changed: same audio.


def test_demo_uses_the_values_of_its_voice():
    from tests import demo_fakes as f

    def settings(voices, voice):
        cfg = f.profile(voice=voice)
        cfg["TTS"]["tts"] = {"type": "multi", "engines": {"azure": {
            "type": "azure", "api_key": "k", "region": "test", "rate": 8, "pitch": 22, "robot_fx": FX, "voices": voices}}}
        s = f.config.DemoSettings.from_config(cfg)
        assert s.available
        return s.voice, s.rate, s.pitch, dict(s.robot_fx)

    assert settings(OLD, ANDREW) == settings(NEW, ANDREW) == (ANDREW, 8, 22, FX)
    assert settings(NEW, AVA) == (AVA, 0, 6, OWN_FX)


# ---------------------------------------------------------------- spoken change
def test_spoken_change_by_name_and_description():
    tts = make({"azure": azure(NEW), "piper": Fake("piper", {"voices": {"imre": "Imre"}})}, default="azure")
    asked = tool(tts, action="set", voice="egy fiatalabb lányhangot").result
    assert "Éva (fiatalos lányhang)" in asked and "call action set" in asked and tts_select.get(DEV) is None
    assert "Andrew, Éva (fiatalos lányhang), Imre" in tool(tts, action="list").result
    assert "Éva" in tool(tts, action="set", voice="éva").result
    assert tts_select.get(DEV)["voice"] == AVA
    tts_select.reset_cache()  # A restart.
    assert tts.selection() == ("azure", AVA)


# ---------------------------------------------------------------- admin
def test_admin_refuses_an_unknown_voice_and_names_a_silent_one():
    services = admin_services(section())
    view = admin_tts.view(services)
    assert view["engines"][0]["voices"][1] == {"id": AVA, "name": "Éva", "description": "fiatalos lányhang"}

    async def check():
        client = Client(create_app(services))
        device = next(iter(view["devices"]))
        body = {"device": device, "engine": "azure", "voice": "en-US-NobodyMultilingualNeural"}
        assert (await client.put("/api/tts", headers=GUARD, json=body)).status == 400
        assert (await client.post("/api/tts/preview", headers=GUARD, json=body)).status == 400
        assert tts_select.get(device) is None
        with patch.object(E.AzureEngine, "_synth", side_effect=E.EngineError("azure HTTP 400")):
            answer = await client.post("/api/tts/preview", headers=GUARD, json={**body, "voice": AVA})
        assert answer.status == 502 and "nem szólalt meg" in json.loads(answer.text)["error"]
        assert (await client.put("/api/tts", headers=GUARD, json={**body, "voice": AVA})).status == 200
        tts_select.reset_cache()  # A restart.
        assert admin_tts.view(services)["devices"][device]["voice"] == AVA
    asyncio.run(check())


def test_page_lists_voices_without_ids_or_licences():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the admin JavaScript")
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const element = tag => ({tag, children: [], append(...c) { this.children.push(...c); },
  prepend(...c) { this.children.unshift(...c); }, replaceChildren(...c) { this.children = c; }});
const document = {querySelector: element, createElement: element};
const all = node => [node, ...(node.children ?? []).flatMap(all)];
// A closed <details> shows only its summary.
const shown = node => typeof node === 'string' ? node : (node.tag === 'details' ? node.children.slice(0, 1) : node.children).map(shown).join(' ');
const engine = (id, more) => ({id, label: 'Engine ' + id, default_voice: id + '-id-1', available: true, price_per_m: 15, license: 'LICENCE',
  voices: [{id: id + '-id-1', name: 'Andrew'}, {id: id + '-id-2', name: 'Éva', description: 'fiatalos lányhang'}], ...more});
const data = {enabled: true, devices: {'02:00:00:00:00:0a': {name: '', module: 'M', engine: 'azure', voice: 'azure-id-1', selection: null}},
  modules: {M: {default: 'azure', fallback: ['piper'], engines: [engine('azure'), engine('local', {default_voice: 'secret-id'}),
    engine('piper', {available: false, reason: 'off'})]}}, metrics: {days: 3, engines: {}}};
const calls = [], buttons = {};
const context = {document, get: async (path, method, body) => {
  if (method) { calls.push([path, body]); return {}; }
  return path === 'tts' ? data : path === 'model' ? {available: false} : {tts_voice_enabled: true, selected_module: {}};
}, capture: (label, fn) => { buttons[label] = fn; return label; }, URL: {createObjectURL: () => 'blob:1', revokeObjectURL() {}}};
vm.runInNewContext(require('node:fs').readFileSync(process.argv[1], 'utf8').replace(/\nrefresh\(\);\s*$/, '')
  + '\napi = change = get; button = capture; this.names = tabs.map(t => t[0]);', context);
(async () => {
  assert.equal(context.names[1], 'Robot');
  const page = Object.assign(element(), {isConnected: true});
  await context.robotPage(page);
  const text = shown(page);
  assert.match(text, /Most: Andrew \(alapértelmezett\)/);
  assert.match(text, /Éva\s+fiatalos lányhang/);
  assert.match(text, /Engine local alaphangja/);
  for (const hidden of ['-id', 'LICENCE', '02:00', '15', 'Engine azure']) assert.ok(!text.includes(hidden), hidden);
  const radios = all(page).filter(n => n.type === 'radio');
  assert.deepEqual(radios.map(r => r.checked), [true, false, false, false, false, false, false]);
  assert.deepEqual(radios.map(r => r.disabled), [false, false, false, false, false, true, true]);
  radios[1].onchange();
  await buttons['Mese-minta']();
  await buttons['Mentés']();
  radios[4].onchange();
  await buttons['Mentés']();
  const device = '02:00:00:00:00:0a';
  assert.equal(JSON.stringify(calls), JSON.stringify([
    ['tts/preview', {device, engine: 'azure', voice: 'azure-id-2', story: true}],
    ['tts', {device, engine: 'azure', voice: 'azure-id-2'}], ['tts', {device, engine: 'local', voice: null}]]));
  const settings = Object.assign(element(), {isConnected: true});
  await context.settings(settings);
  assert.match(shown(settings), /Hanghasználat/);
  assert.doesNotMatch(shown(settings), /Mese-minta|LICENCE/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-e", script, str(STATIC / "app.js")], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- tools/azure_voices.py
@pytest.mark.parametrize("failure", [None, RuntimeError("very-secret")])
def test_voice_list_tool_prints_no_secrets(monkeypatch, capsys, failure):
    from config import config_loader

    async def load_config():
        print("loader noise very-secret")
        if failure:
            raise failure
        cfg = section()
        cfg["engines"]["azure"].update(api_key="very-secret", region="testregion")
        return {"selected_module": {"TTS": "M"}, "TTS": {"M": cfg}}

    def voice(name, locale, **more):
        return {"ShortName": name, "Gender": "Female", "VoiceType": "Neural", "Status": "GA", "Locale": locale, **more}

    get = Mock(return_value=Mock(json=lambda: [
        voice("hu-HU-NoemiNeural", "hu-HU"), voice(AVA, "en-US", SecondaryLocaleList=["de-DE", "hu-HU"]),
        voice("en-US-JennyMultilingualNeural", "en-US", SecondaryLocaleList=["de-DE"]), voice("ga-IE-OrlaNeural", "ga-IE")]))
    monkeypatch.setattr(config_loader, "load_config", load_config)
    monkeypatch.setattr(azure_voices.requests, "get", get)
    assert azure_voices.main() == (1 if failure else 0)
    out, err = capsys.readouterr()
    assert err == "" and out == ("RuntimeError\n" if failure else
                                 f"{AVA}  Female  Neural  GA\nhu-HU-NoemiNeural  Female  Neural  GA\n")
    if not failure:
        section_without_key = section()
        section_without_key["engines"]["azure"]["api_key"] = ""
        monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
        monkeypatch.setattr(config_loader, "load_config", AsyncMock(return_value={"selected_module": {"TTS": "M"}, "TTS": {"M": section_without_key}}))
        assert azure_voices.main() == 1 and capsys.readouterr().out == "no Azure key\n"
        assert "very-secret" not in get.call_args.args[0] and "testregion" in get.call_args.args[0]
