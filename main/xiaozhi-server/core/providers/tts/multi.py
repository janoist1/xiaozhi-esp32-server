"""ai-robot: per-device TTS router (type: multi).

Every device can speak with its own engine and voice (Azure Noémi, Piper Imre, ZONOS3, Google, ...).
The choice comes from core/utils/tts_select.py (admin Robot tab, or the child's "beszélj Imre hangján"
via the tts_voice tool) and is read on every segment, so it applies from the next sentence.
Isolated robots use the configured default chain without the legacy selection, metrics or phrase cache.

Reuses the Azure provider's streaming worker unchanged (segmenting, per-sentence emotion, turn timing,
abort, robot_fx, Opus): only _post() is replaced, and it returns a response-like object fed by an engine
from core/providers/tts/engines.py.

Fallback: if the selected engine errors or gives no audio within its first_audio_timeout, the next engine in
`fallback` takes over (Piper by default: local, free, runs on the Pi) and this is logged. An engine that just
failed is skipped for `cooldown_seconds` so every sentence does not wait for it again.
An engine that returns HTTP 429 can be tried again on the next sentence.

Story mode keeps its slower tempo and sentence pauses with every engine: SSML engines get prosody + break,
the others a speed factor + inserted silence (engines.Engine.stream).

Config (TTS section, type: multi):
  default: azure                # engine used by devices without a selection
  fallback: [piper]             # tried in order after the selected engine fails or is slow
  cooldown_seconds: 60
  cache: {enabled: true, max_chars: 60, max_files: 400, dir: data/tts_cache}   # short fixed phrases
  robot_fx, first_segment_min_chars, first_segment_force_chars, soft_segment_max_chars: as for azure
  engines:                      # name -> engine config (see engines.py for the types and their keys)
    azure:  {type: azure, voices: {hu-HU-NoemiNeural: Noémi, hu-HU-TamasNeural: Tamás}, rate: 8}
            # a voice may also be {name, description, rate, pitch, robot_fx} (engines.py)
    piper:  {type: piper, model_dir: data/tts/vits-piper-hu_HU-imre-medium}
    zonos:  {type: zonos, url: "http://<mac>:8765", voices: {liesel: Liesel}}
    google: {type: google, voices: {hu-HU-Wavenet-B: WaveNet B}}   # key: GOOGLE_TTS_API_KEY or api_key
    edge:   {type: edge}        # dev only (no commercial license)
"""
import io
import os
import threading
import time
import wave
from contextvars import copy_context

from config.logger import setup_logging
from core.providers.tts import azure as _azure
from core.providers.tts import engines as _engines
from core.providers.tts.base import TTSProviderBase
from core.utils import foreign_speech, hu_normalize, story_mode, tts_select
from core.utils.private_speech import private
from core.utils.tts_cache import PhraseCache

TAG = __name__
logger = setup_logging()

RobotFx = _azure.RobotFx


def build_engines(section):
    """{name: Engine} from a multi TTS section. Broken entries are logged and skipped."""
    out = {}
    for name, cfg in (section.get("engines") or {}).items():
        try:
            out[name] = _engines.create(name, cfg or {})
        except Exception as e:
            logger.bind(tag=TAG).error(f"TTS engine {name} skipped: {type(e).__name__}")
    return out


def chain_names(section, engines, selected=None):
    """[selected or default, *fallback, default]: the default is the last resort when it is not first."""
    default = section.get("default") if section.get("default") in engines else next(iter(engines), None)
    fallback = section.get("fallback")
    if fallback is None:
        fallback = [n for n, e in engines.items() if e.kind == "piper"][:1]
    elif isinstance(fallback, str):
        fallback = [fallback]
    names = []
    for name in [selected if selected in engines else default, *fallback, default]:
        if name in engines and name not in names:
            names.append(name)
    return names


def _fold(text):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    return "".join(ch for ch in text if not unicodedata.combining(ch)).strip()


def find_voice(engines, query):
    """(engine name, voice id) for a spoken name ("Imre", "noemi", "zonos", "hu-HU-TamasNeural"), or None."""
    q = _fold(query)
    if not q:
        return None
    for name, engine in engines.items():  # exact voice name / id first
        for voice in engine.voices:
            if q in (_fold(voice["name"]), _fold(voice["id"])):
                return name, voice["id"]
    for name, engine in engines.items():  # engine name or label: its default voice
        if q in (_fold(name), _fold(engine.label), _fold(engine.kind)):
            return name, engine.default_voice()
    for name, engine in engines.items():  # a voice name that starts with the query ("noémi (edge)")
        for voice in engine.voices:
            if _fold(voice["name"]).startswith(q) or q in _fold(voice["name"]).split():
                return name, voice["id"]
    return None


def selectable(engines, include_dev=False):
    """[(engine, voice)] in order, for "switch to another voice"."""
    out = []
    for name, engine in engines.items():
        if engine.dev_only and not include_dev:
            continue
        if not engine.available()[0]:
            continue
        out += [(name, v["id"]) for v in engine.voices]
    return out


def describe(engines, options):
    """"Noémi (magyar női hang), Imre": the configured names and descriptions, for the language model."""
    known = {(name, v["id"]): v for name, engine in engines.items() for v in engine.voices}
    return ", ".join(v["name"] + (f" ({v['description']})" if v.get("description") else "")
                     for v in (known[o] for o in options))


def voice_name(engines, engine, voice):
    eng = engines.get(engine)
    if not eng:
        return voice or engine
    for v in eng.voices:
        if v["id"] == voice:
            return v["name"]
    return voice or eng.label


class _Response:
    """Looks like the requests response that azure.TTSProvider.to_tts_stream iterates."""
    status_code = 200
    text = ""
    headers = {}

    def __init__(self, chunks, robot_fx=None, on_done=None, on_close=None):
        self._chunks = chunks
        self.robot_fx = robot_fx
        self._on_done = on_done
        self._on_close = on_close
        self._closed = False
        self.complete = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        self._closed = True
        if self._on_close:
            self._on_close()

    def iter_content(self, chunk_size=None):
        if self._closed:
            return
        try:
            for chunk in self._chunks:
                if self._closed:
                    return
                yield chunk
            if not self._closed:
                self.complete = True
                if self._on_done:
                    self._on_done()
        finally:
            self.close()


class TTSProvider(_azure.TTSProvider):
    MAX_ATTEMPTS = 1  # the fallback chain is the retry
    LOG_NAME = "TTS"

    def __init__(self, config, delete_audio_file):
        TTSProviderBase.__init__(self, config, delete_audio_file)  # not azure's: no Azure key required
        self.section = dict(config)
        self.isolated = bool(config.get("isolated"))
        self.supports_tts_voice = not self.isolated
        self.audio_file_type = "wav"
        self.http = None
        self.first_min_chars = int(config.get("first_segment_min_chars") or 14)
        self.first_force_chars = int(config.get("first_segment_force_chars", 48))
        self.soft_max_chars = int(config.get("soft_segment_max_chars") or 50)
        self.robot_fx_cfg = config.get("robot_fx") if RobotFx else None
        self.engines = build_engines(config)
        if not self.engines:
            raise ValueError("multi TTS: no engines configured")
        self.cooldown = float(config.get("cooldown_seconds", 60))
        self.cache = PhraseCache({"enabled": False} if self.isolated else config.get("cache"))
        self._down_until = {}
        for name in chain_names(config, self.engines)[1:]:
            engine = self.engines[name]
            if hasattr(engine, "warm_up"):  # the fallback must be ready at once
                threading.Thread(target=copy_context().run, args=(self._warm, engine), daemon=True).start()

    @staticmethod
    def _warm(engine):
        try:
            engine.warm_up()
        except Exception as e:
            logger.bind(tag=TAG).warning(f"TTS warm-up of {engine.name} failed: {e}")

    # ---- selection
    def device_id(self):
        conn = getattr(self, "conn", None)
        return getattr(conn, "device_id", None) or (getattr(conn, "headers", None) or {}).get("device-id")

    def selection(self):
        """(engine name, voice) for this device now."""
        chosen = None if self.isolated else tts_select.get(self.device_id())
        if chosen and chosen.get("engine") in self.engines:
            engine = self.engines[chosen["engine"]]
            voice = chosen.get("voice")
            return chosen["engine"], voice if voice in engine.voice_ids() else None
        default = chain_names(self.section, self.engines)[0]
        return default, None

    def _record(self, device, name, **metrics):
        if not self.isolated:
            tts_select.record(device, name, **metrics)

    def chain(self):
        selected, voice = self.selection()
        out = []
        for name in chain_names(self.section, self.engines, selected):
            out.append((name, voice if name == selected else None))
        return out

    def speaks_foreign(self):
        """Whether the selected voice can say a word in another language."""
        name, voice = self.chain()[0]
        engine = self.engines[name]
        return self._speaks_foreign(engine, voice or engine.default_voice())

    @staticmethod
    def _speaks_foreign(engine, voice):
        return engine.kind == "azure" and foreign_speech.multilingual(voice)

    def style(self, sentence_end):
        story = story_mode.tts_params(getattr(self, "conn", None))
        if not story:
            return {}
        return {"rate": int(story["rate"]), "pause_ms": int(story["pause_ms"]) if sentence_end else 0}

    # ---- synthesis (called by the azure streaming worker)
    def _post(self, text, sample_rate, sentence_end=False):
        sentence_id = getattr(self, "current_sentence_id", None)
        cancelled = (lambda: self._cancelled(sentence_id)) if getattr(self, "conn", None) is not None else (
            lambda: False)
        device = self.device_id()
        base_style = self.style(sentence_end)
        foreign = foreign_speech.of_turn(getattr(self, "conn", None), sentence_id, text)
        chain = self.chain()
        errors = []
        now = time.monotonic()
        for index, (name, voice) in enumerate(chain):
            engine = self.engines[name]
            last = index == len(chain) - 1
            if not last and self._down_until.get(name, 0) > now:
                errors.append(f"{name}: cooling down")
                continue
            voice = voice or engine.default_voice()
            marked = foreign and self._speaks_foreign(engine, voice)  # Others read the plain text, under its usual cache key.
            style = {**base_style, "foreign": foreign} if marked else base_style
            spoken = hu_normalize.normalize(text) if engine.normalize else text if foreign else hu_normalize.squares(text)
            fallback = index > 0
            robot_fx = engine.robot_fx(voice, self.robot_fx_cfg)
            # The cached audio has the tempo and pitch in it. The effect is added at playback.
            rate, pitch = engine.prosody(voice, style)
            key = (self.cache.key(name, voice, {**style, "rate": rate, "pitch": pitch}, sample_rate, spoken)
                   if self.cache.wants(spoken) and not private(sentence_id) else None)
            cached = self.cache.get(key) if key else None
            if cached:
                self._record(device, name, chars=0, ttfa=0.0, fallback=fallback, cache_hit=True)
                self._log(name, voice, device, len(spoken), 0.0, 0.0, fallback, cache=True)
                return _Response(iter([cached]), robot_fx)
            t0 = time.monotonic()
            try:
                first, rest, ttfa = _engines.timed_first(
                    engine.stream(spoken, voice, style, sample_rate), engine.first_audio_timeout, cancelled)
            except _engines.EngineError as e:
                if cancelled():
                    raise
                busy = isinstance(e, _engines.EngineBusyError)
                if not busy:
                    self._down_until[name] = time.monotonic() + self.cooldown
                self._record(device, name, error=True)
                errors.append(f"{name}: {e}")
                outcome = "was busy" if busy else "failed"
                logger.bind(tag=TAG).warning(
                    f"TTS {name} {outcome} after {time.monotonic() - t0:.2f}s ({e}); "
                    + (f"falling back to {chain[index + 1][0]}" if not last else "no fallback left"))
                continue
            except Exception as e:  # an engine bug must not kill the turn
                self._down_until[name] = time.monotonic() + self.cooldown
                self._record(device, name, error=True)
                errors.append(f"{name}: {type(e).__name__}")
                logger.bind(tag=TAG).error(f"TTS {name} crashed: {type(e).__name__}")
                continue
            self._down_until.pop(name, None)
            return self._respond(name, voice, device, spoken, first, rest, ttfa, t0, fallback, key, robot_fx)
        raise _engines.EngineError("all TTS engines failed: " + "; ".join(errors), transient=False)

    def _respond(self, name, voice, device, spoken, first, rest, ttfa, t0, fallback, key, robot_fx):
        collected = [first] if key else None

        def chunks():
            yield first
            try:
                for chunk in rest:
                    if collected is not None:
                        collected.append(chunk)
                    yield chunk
            except _engines.EngineError:
                self._record(device, name, error=True)
                raise

        def done():
            total = time.monotonic() - t0
            self._record(device, name, chars=len(spoken), ttfa=ttfa, fallback=fallback)
            self._log(name, voice, device, len(spoken), ttfa, total, fallback)
            if collected is not None:
                audio = b"".join(collected)
                if audio:
                    self.cache.put(key, audio)

        return _Response(chunks(), robot_fx, on_done=done, on_close=rest.close)

    def _fx_cfg(self, resp):
        return resp.robot_fx if RobotFx else None

    @staticmethod
    def _log(name, voice, device, chars, ttfa, total, fallback, cache=False):
        tag = (device or "?")[-5:]
        flags = (" FALLBACK" if fallback else "") + (" cache" if cache else "")
        logger.bind(tag=TAG).info(
            f"TTS {name}/{voice} dev=..{tag} chars={chars} first={ttfa:.2f}s total={total:.2f}s{flags}")

    # Non-streaming path (to_tts: wake greetings, test playback): whole clip as WAV.
    async def text_to_speak(self, text, output_file):
        rate = 24000
        with self._post(self._clean(text), rate) as resp:
            pcm = b"".join(resp.iter_content())
            robot_fx = self._fx_cfg(resp)
        if robot_fx:
            pcm = RobotFx.from_config(robot_fx, rate).process(pcm)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        audio = buf.getvalue()
        if output_file:
            os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)
            with open(output_file, "wb") as f:
                f.write(audio)
            return None
        return audio
