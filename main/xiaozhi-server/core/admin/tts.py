"""Admin: per-device TTS engine/voice (Beállítások tab), preview and usage/cost per engine.

Only works when the selected TTS module is the router (type: multi). Engine configs are never sent to the
browser: only names, voices, license flags and availability (secrets stay on the server).
"""
import io
import time
import wave

from core import households
from core.utils import tts_select

PREVIEW_TEXT = "Szia! Mikrobi vagyok. A 12-es busz 3 perc múlva indul, utána 14:25-kor jön a következő."
STORY_TEXT = "Egyszer volt, hol nem volt, élt egyszer egy kicsi sárkány. Nagyon félt a sötétben."
_engines_cache = {"key": None, "engines": None, "probe": {}, "probe_at": 0.0}


def router_section(config):
    name = (config.get("selected_module") or {}).get("TTS")
    section = (config.get("TTS") or {}).get(name) or {}
    return (name, section) if section.get("type") == "multi" else (name, None)


def _engines(section):
    from core.providers.tts import multi
    key = repr(sorted((section.get("engines") or {}).keys())), id(section)
    if _engines_cache["key"] != key:
        _engines_cache.update(key=key, engines=multi.build_engines(section), probe={}, probe_at=0.0)
    return _engines_cache["engines"]


def _probe(engines):
    """Reachability of the local TTS service engines (1 s timeout), cached for 30 s."""
    now = time.monotonic()
    if now - _engines_cache["probe_at"] < 30:
        return _engines_cache["probe"]
    result = {}
    for name, engine in engines.items():
        url = getattr(engine, "url", None)
        if not url:
            continue
        try:
            ok = engine.http.get(url + "/health", timeout=1.0).status_code == 200
        except Exception:
            ok = False
        result[name] = ok
    _engines_cache.update(probe=result, probe_at=now)
    return result


def view(services):
    config = services.config
    module, section = router_section(config)
    if section is None:
        return {"enabled": False, "module": module}
    from core.providers.tts import multi
    engines = _engines(section)
    probe = _probe(engines)
    infos = []
    for name, engine in engines.items():
        info = engine.info()
        if name in probe and not probe[name]:
            info.update(available=False, reason="a helyi TTS szolgáltatás nem érhető el")
        infos.append(info)
    chain = multi.chain_names(section, engines)
    selections = tts_select.selections()
    devices = {}
    known = (households._data(config) or {}).get("devices") or {}
    for device in sorted(set(known) | set(selections) | set(services.devices.view())):
        chosen = selections.get(device)
        engine = chosen["engine"] if chosen and chosen.get("engine") in engines else chain[0]
        voice = (chosen or {}).get("voice") if chosen and chosen.get("engine") == engine else None
        voice = voice or engines[engine].default_voice()
        devices[device] = {"name": (known.get(device) or {}).get("name", ""), "selection": chosen,
                           "engine": engine, "voice": voice,
                           "voice_name": multi.voice_name(engines, engine, voice)}
    tts_select.flush()
    prices = {name: e.price_per_m for name, e in engines.items()}
    return {"enabled": True, "module": module, "default": chain[0], "fallback": chain[1:],
            "engines": infos, "devices": devices, "metrics": tts_select.summary(31, prices)}


def change(services, method, body):
    module, section = router_section(services.config)
    if section is None:
        raise ValueError("TTS router not enabled")
    device = body.get("device")
    if not isinstance(device, str) or not device or len(device) > 64:
        raise ValueError("device")
    if method == "DELETE":
        tts_select.clear(device)
        return
    engines = _engines(section)
    engine = body.get("engine")
    if engine not in engines:
        raise ValueError("engine")
    voice = body.get("voice") or None
    if voice is not None and engines[engine].voices and voice not in engines[engine].voice_ids():
        raise ValueError("voice")
    tts_select.set(device, engine, voice, by="admin")


def preview(services, query):
    """WAV of a short test sentence with the chosen engine/voice (story=1: story tempo and pause)."""
    from core.utils import hu_normalize, story_mode
    module, section = router_section(services.config)
    if section is None:
        raise ValueError("TTS router not enabled")
    engines = _engines(section)
    engine = engines[query["engine"]]
    voice = query.get("voice") or engine.default_voice()
    if engine.voices and voice not in engine.voice_ids():
        raise ValueError("voice")
    story = query.get("story") == "1"
    style = {}
    if story:
        params = story_mode.effective(services.config)
        style = {"rate": params["rate"], "pause_ms": params["pause_ms"]}
    rate = 24000
    pcm = b""
    for sentence in (STORY_TEXT.split(". ") if story else [PREVIEW_TEXT]):
        text = sentence if sentence.endswith(".") else sentence + "."
        text = hu_normalize.normalize(text) if engine.normalize else text
        pcm += b"".join(engine.stream(text, voice, style, rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()
