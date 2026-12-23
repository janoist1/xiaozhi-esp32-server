"""Admin: per-device TTS engine/voice (Robot tab), preview, and usage/cost per engine (Beállítások tab).

Only works for devices using the router (type: multi). Engine configs are never sent to the
browser: only names, voices, license flags and availability (secrets stay on the server).
"""
import io
import threading
import time
import wave
from contextlib import closing

from core import households

PREVIEW_TEXT = "Szia! Mikrobi vagyok. A 12-es busz 3 perc múlva indul, utána 14:25-kor jön a következő."
STORY_TEXT = "Egyszer volt, hol nem volt, élt egyszer egy kicsi sárkány. Nagyon félt a sötétben."
_engines_cache = {}
_engines_lock = threading.Lock()


def router_section(config, device=None):
    name = (config.get("selected_module") or {}).get("TTS")
    if config.get("_scope_root"):
        return name, None  # The legacy catalog, overrides and metrics are private.
    if device:
        try:
            overrides = households.private_config(config, device)
        except (AttributeError, TypeError, ValueError):
            # Use server defaults when the connection would discard an invalid profile.
            overrides = {}
        name = overrides.get("selected_module", {}).get("TTS", name)
    section = (config.get("TTS") or {}).get(name) or {}
    return (name, section) if section.get("type") == "multi" else (name, None)


def enabled(config):
    if router_section(config)[1] is not None:
        return True
    devices = (households._data(config) or {}).get("devices") or {}
    return any(router_section(config, device)[1] is not None for device in devices)


def _engine_state(module, section):
    from core.providers.tts import multi

    with _engines_lock:
        state = _engines_cache.get(module)
        if state is None or state["section"] is not section:
            state = {"section": section, "engines": multi.build_engines(section), "probe": (float("-inf"), {})}
            _engines_cache[module] = state
        return state


def _probe(state):
    """Reachability of the local TTS service engines (1 s timeout), cached for 30 s."""
    now = time.monotonic()
    probe_at, cached = state["probe"]
    if now - probe_at < 30:
        return cached
    result = {}
    for name, engine in state["engines"].items():
        service = getattr(engine, "http_engine", None) or engine
        health = getattr(service, "healthy", None)
        if health is None:
            continue
        try:
            result[name] = health()
        except Exception:
            result[name] = False
    state["probe"] = (now, result)
    return result


def _catalog(module, section):
    from core.providers.tts import multi

    state = _engine_state(module, section)
    engines = state["engines"]
    probe = _probe(state)
    infos = []
    for name, engine in engines.items():
        info = engine.info()
        if info["available"] and not probe.get(name, True):
            info.update(available=False, reason="a helyi TTS szolgáltatás nem érhető el")
        infos.append(info)
    chain = multi.chain_names(section, engines)
    return {"default": chain[0] if chain else None, "fallback": chain[1:], "engines": infos}, engines


def view(services):
    config = services.config
    module, section = router_section(config)
    if not enabled(config):
        return {"enabled": False, "module": module}
    from core.providers.tts import multi
    from core.utils import tts_select

    sections = {module: section} if section is not None else {}
    selections = tts_select.selections()
    known = (households._data(config) or {}).get("devices") or {}
    device_modules = {}
    for device in sorted(set(known) | set(selections) | set(services.devices.view())):
        name, device_section = router_section(config, device)
        if device_section is not None:
            sections[name] = device_section
            device_modules[device] = name

    catalogs = {name: _catalog(name, value) for name, value in sections.items()}
    modules = {name: catalog for name, (catalog, _) in catalogs.items()}
    devices = {}
    for device, name in device_modules.items():
        catalog, engines = catalogs[name]
        if not engines:
            continue
        chosen = selections.get(device)
        engine = chosen["engine"] if chosen and chosen.get("engine") in engines else catalog["default"]
        voice = (chosen or {}).get("voice") if chosen and chosen.get("engine") == engine else None
        if voice not in engines[engine].voice_ids():
            voice = engines[engine].default_voice()
        devices[device] = {"name": (known.get(device) or {}).get("name", ""), "selection": chosen,
                           "module": name, "engine": engine, "voice": voice,
                           "voice_name": multi.voice_name(engines, engine, voice)}
    tts_select.flush()
    prices = {}
    for _, engines in catalogs.values():
        for name, engine in engines.items():
            price = engine.price_per_m
            prices[name] = price if prices.get(name, price) == price else None
    return {"enabled": True, "module": module, **modules.get(module, {}), "modules": modules,
            "devices": devices, "metrics": tts_select.summary(31, prices)}


def _device(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError("device")
    return households.normalize(value)


def _voice(engine, voice):
    if voice is not None and (not isinstance(voice, str) or voice not in engine.voice_ids()):
        raise ValueError("voice")
    return voice


def change(services, method, body):
    device = _device(body.get("device"))
    module, section = router_section(services.config, device)
    if section is None:
        raise ValueError("TTS router not enabled")
    from core.utils import tts_select

    if method == "DELETE":
        tts_select.clear(device)
        return
    engines = _engine_state(module, section)["engines"]
    engine = body.get("engine")
    if not isinstance(engine, str) or engine not in engines:
        raise ValueError("engine")
    voice = _voice(engines[engine], body.get("voice"))
    tts_select.set(device, engine, voice, by="admin")


def preview(services, body, *, cancelled=lambda: False):
    """WAV of a short test sentence, processed as the robot does: normalizer, tempo, pitch and robot_fx."""
    device = _device(body["device"]) if "device" in body else None
    module, section = router_section(services.config, device)
    if section is None:
        raise ValueError("TTS router not enabled")
    from core.providers.tts.robot_fx import RobotFx
    from core.utils import hu_normalize, story_mode

    engines = _engine_state(module, section)["engines"]
    engine = engines[body["engine"]]
    voice = _voice(engine, body.get("voice")) or engine.default_voice()
    story = body.get("story", False)
    if not isinstance(story, bool):
        raise ValueError("story")
    style = {}
    if story:
        params = story_mode.effective(services.config)
        style = {"rate": params["rate"], "pause_ms": params["pause_ms"]}
    rate = 24000
    pcm = bytearray()
    for sentence in (STORY_TEXT.split(". ") if story else [PREVIEW_TEXT]):
        if cancelled():
            return
        text = sentence if sentence.endswith(".") else sentence + "."
        text = hu_normalize.normalize(text) if engine.normalize else text
        fx = RobotFx.from_config(engine.robot_fx(voice, section.get("robot_fx")), rate)  # fresh for each sentence
        with closing(engine.stream(text, voice, style, rate)) as chunks:
            for chunk in chunks:
                if cancelled():
                    return
                pcm.extend(fx.process(chunk) if fx else chunk)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()
