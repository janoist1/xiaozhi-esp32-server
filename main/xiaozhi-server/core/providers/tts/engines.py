"""ai-robot: TTS engines behind one interface, for the per-device router (core/providers/tts/multi.py).

An engine turns one text segment into raw 16-bit mono PCM at the rate the robot wants:

    engine.stream(text, voice, style, rate_hz) -> iterator of PCM bytes

style = {"rate": percent, "pitch": percent, "pause_ms": ms}. Engines with SSML (Azure, Google WaveNet)
put the tempo and the story pause into SSML; the others get a speed factor and the pause is appended as
silence, so story mode sounds the same with every engine. Native rates are resampled (soxr) here.

A voice in `voices` is a plain name or {name, description, rate, pitch, robot_fx}: its own values replace the
engine's rate and pitch and the router's robot_fx, which stay in force for whatever the voice leaves out.

Errors raise EngineError(transient=...). Secrets come from the engine config or the environment and are
only sent in request headers (never in a URL, never logged).

Engine types (config `type:`):
  azure       Azure Neural (REST, SSML, streams)          api_key | AZURE_SPEECH_KEY, region | AZURE_SPEECH_REGION
  google      Google Cloud TTS (REST, WaveNet SSML,       api_key | GOOGLE_TTS_API_KEY
              Chirp3-HD plain text)
  piper       Piper VITS, in-process via sherpa-onnx      model_dir (with .onnx, tokens.txt, espeak-ng-data)
              (CPU, runs on the Pi) or backend: http       or url (the local TTS service, ai-robot/tools/tts_server)
  zonos       ZONOS3-Mini on the local TTS service        url, token | MIKROBI_TTS_TOKEN
  edge        Microsoft Edge read-aloud (dev only: no      voice
              commercial license)
  openai      OpenAI /audio/speech (gpt-4o-mini-tts)      api_key | OPENAI_API_KEY, base_url, model
  elevenlabs  ElevenLabs streaming (eleven_flash_v2_5)    api_key | ELEVENLABS_API_KEY, model
"""
import base64
import io
import json
import math
import os
import queue
import threading
import time
from contextvars import copy_context
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

import requests

from core.utils import foreign_speech

try:
    import numpy as np
except ImportError:  # pragma: no cover - the image has numpy
    np = None

try:
    import soxr
except ImportError:  # pragma: no cover
    soxr = None


class EngineError(Exception):
    def __init__(self, message, transient=True):
        super().__init__(message)
        self.transient = transient


class EngineBusyError(EngineError):
    """The engine rejected this request because it is busy or rate limited."""


def silence(ms, rate_hz):
    return b"\x00\x00" * int(rate_hz * max(0, ms) / 1000)


class Resampler:
    """Streaming 16-bit mono resampler (soxr; linear numpy fallback)."""

    def __init__(self, src, dst):
        self.src, self.dst = int(src), int(dst)
        self.pending = b""
        self.stream = None
        if self.src != self.dst and soxr is not None:
            self.stream = soxr.ResampleStream(self.src, self.dst, 1, dtype="int16")

    def process(self, data, last=False):
        data = self.pending + data
        cut = len(data) - len(data) % 2
        self.pending, data = data[cut:], data[:cut]
        if self.src == self.dst:
            return data
        samples = np.frombuffer(data, dtype=np.int16)
        if self.stream is not None:
            return self.stream.resample_chunk(samples, last=last).astype(np.int16).tobytes()
        if not len(samples):
            return b""
        count = max(1, int(round(len(samples) * self.dst / self.src)))  # linear fallback, per chunk
        out = np.interp(np.linspace(0, len(samples) - 1, count), np.arange(len(samples)), samples)
        return out.astype(np.int16).tobytes()


def _records(raw):
    """Voice records from an ID-to-name (or ID-to-record) map or a list."""
    if isinstance(raw, dict):
        return [{**v, "id": k} if isinstance(v, dict) else {"id": k, "name": v} for k, v in raw.items()]
    return raw


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _effect(value):
    return isinstance(value, dict) and all(_number(v) and v >= 0 for v in value.values())


def voice_tuning(voices):
    """{voice ID: its own rate, pitch and robot_fx}, only what is set. An empty robot_fx means no effect.
    A value that cannot be used counts as not set: it would silence the voice."""
    return {str(v["id"]): {k: v[k] for k, usable in (("rate", _number), ("pitch", _number), ("robot_fx", _effect))
                           if usable(v.get(k))}
            for v in _records(voices or ()) if isinstance(v, dict) and v.get("id")}


def _voices(cfg, defaults):
    """Public catalog from configured voice records, an ID-to-name map or a list of IDs."""
    out = []
    for item in _records(cfg.get("voices") or defaults):
        if isinstance(item, str):
            item = {"id": item, "name": item}
        elif not isinstance(item, dict):
            continue
        voice_id = item.get("id")
        if isinstance(voice_id, (str, int)) and voice_id:
            name = item.get("name")
            voice = {"id": str(voice_id), "name": name if isinstance(name, str) and name else str(voice_id)}
            for key in ("gender", "description"):
                if isinstance(item.get(key), str):
                    voice[key] = item[key]
            if isinstance(item.get("price_per_m"), (int, float)):
                voice["price_per_m"] = item["price_per_m"]
            out.append(voice)
    return out


class Engine:
    kind = "base"
    default_label = ""
    ssml = False          # tempo + pause go into SSML
    normalize = False     # run core.utils.hu_normalize before synthesis
    commercial = True     # license allows commercial use
    dev_only = False
    license = ""
    price_per_m = None    # USD per 1M characters (list price, for the cost estimate)
    default_voices = []
    first_audio_timeout = 4.0  # seconds; slower than this -> the router falls back
    read_timeout = 4.0

    def __init__(self, name, cfg):
        self.name = name
        self.cfg = dict(cfg or {})
        self.label = self.cfg.get("label") or self.default_label or name
        self.voices = _voices(self.cfg, self.default_voices)
        self.tuning = voice_tuning(self.cfg.get("voices"))
        self.rate = int(self.cfg.get("rate") or 0)    # the engine's own base tempo (percent)
        self.pitch = int(self.cfg.get("pitch") or 0)
        if "normalize" in self.cfg:
            self.normalize = bool(self.cfg["normalize"])
        if self.cfg.get("price_per_m") is not None:
            self.price_per_m = float(self.cfg["price_per_m"])
        self.first_audio_timeout = float(self.cfg.get("first_audio_timeout", self.first_audio_timeout))
        self.http = requests.Session()

    # -- catalog
    def default_voice(self):
        voice = self.cfg.get("voice")
        if isinstance(voice, (str, int)) and voice:
            return str(voice)
        return self.voices[0]["id"] if self.voices else None

    def voice_ids(self):
        return [v["id"] for v in self.voices]

    def available(self):
        """(ok, reason) without network calls where possible."""
        return True, ""

    def info(self):
        ok, reason = self.available()
        return {"id": self.name, "type": self.kind, "label": self.label, "voices": self.voices,
                "default_voice": self.default_voice(), "available": ok, "reason": reason,
                "commercial": self.commercial, "dev_only": self.dev_only, "license": self.license,
                "price_per_m": self.price_per_m, "ssml": self.ssml}

    # -- synthesis
    def prosody(self, voice, style):
        """(rate, pitch) in percent: the voice's own or the engine's, plus the style's."""
        own = self.tuning.get(voice, {})
        return (int(own.get("rate", self.rate)) + int(style.get("rate") or 0),
                int(own.get("pitch", self.pitch)) + int(style.get("pitch") or 0))

    def robot_fx(self, voice, default):
        return self.tuning.get(voice, {}).get("robot_fx", default)

    def speed(self, style, voice=None):
        return max(0.5, min(2.0, 1.0 + self.prosody(voice, style)[0] / 100.0))

    def stream(self, text, voice, style, rate_hz):
        """PCM at rate_hz. Non-SSML engines get the story pause as trailing silence."""
        voice = voice or self.default_voice()
        style = style or {}
        chunks, native = self._synth(text, voice, style, int(rate_hz))
        have_audio = False
        try:
            resampler = Resampler(native, rate_hz)
            for chunk in chunks:
                out = resampler.process(chunk)
                if out:
                    have_audio = True
                    yield out
            if resampler.pending:
                raise EngineError(f"{self.kind}: incomplete PCM sample")
            tail = resampler.process(b"", last=True)
            if tail:
                have_audio = True
                yield tail
        finally:
            close = getattr(chunks, "close", None)
            if close:
                close()
        if not have_audio:
            raise EngineError(f"{self.kind}: no audio")
        pause = int(style.get("pause_ms") or 0)
        if pause > 0 and not self.uses_ssml(voice):
            yield silence(pause, rate_hz)

    def uses_ssml(self, voice):
        return self.ssml

    def _synth(self, text, voice, style, rate_hz):
        """(iterator of PCM bytes, native rate)."""
        raise NotImplementedError

    # -- helpers
    def _check(self, resp):
        if resp.status_code == 200:
            return resp
        status = resp.status_code
        resp.close()
        message = f"{self.kind} HTTP {status}"
        if status == 429:
            raise EngineBusyError(message)
        raise EngineError(message, transient=status >= 500)

    def _post(self, url, **kwargs):
        kwargs.setdefault("timeout", (3.0, self.read_timeout))
        try:
            return self._check(self.http.post(url, **kwargs))
        except requests.RequestException as e:
            raise EngineError(f"{self.kind} request failed: {type(e).__name__}", True) from e

    def _iter(self, resp, size=4096):
        try:
            for chunk in resp.iter_content(chunk_size=size):
                if chunk:
                    yield chunk
        except requests.RequestException as e:
            raise EngineError(f"{self.kind} stream broke: {type(e).__name__}", True) from e
        finally:
            resp.close()


def _strip_wav(data):
    """LINEAR16 from Google comes with a RIFF header: return (pcm, rate)."""
    if data[:4] != b"RIFF":
        return data, None
    import wave
    with wave.open(io.BytesIO(data)) as w:
        return w.readframes(w.getnframes()), w.getframerate()


_AZURE_RATES = {8000: "raw-8khz-16bit-mono-pcm", 16000: "raw-16khz-16bit-mono-pcm",
                22050: "raw-22050hz-16bit-mono-pcm", 24000: "raw-24khz-16bit-mono-pcm",
                44100: "raw-44100hz-16bit-mono-pcm", 48000: "raw-48khz-16bit-mono-pcm"}


class AzureEngine(Engine):
    kind = "azure"
    default_label = "Azure Neural"
    ssml = True
    license = "Azure AI Speech (commercial, pay-as-you-go)"
    price_per_m = 15.0
    default_voices = [{"id": "hu-HU-NoemiNeural", "name": "Noémi", "gender": "female"},
                      {"id": "hu-HU-TamasNeural", "name": "Tamás", "gender": "male"}]

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.api_key = self.cfg.get("api_key") or os.environ.get("AZURE_SPEECH_KEY")
        self.region = self.cfg.get("region") or os.environ.get("AZURE_SPEECH_REGION", "northeurope")
        self.lang = self.cfg.get("speak_lang") or "hu-HU"

    def available(self):
        return (True, "") if self.api_key else (False, "no Azure key")

    def ssml_text(self, text, voice, style):
        rate, pitch = self.prosody(voice, style)

        def toned(chunk):
            return f"<prosody rate='{rate:+d}%' pitch='{pitch:+d}%'>{escape(chunk)}</prosody>" if rate or pitch else escape(chunk)
        if style.get("foreign") and foreign_speech.multilingual(voice):
            # Side by side, not nested: SSML allows no <lang> inside <prosody>.
            body = "".join(f"<lang xml:lang='{lang}'>{toned(chunk)}</lang>" for lang, chunk in foreign_speech.split(text, style["foreign"], self.lang))
            if int(style.get("pause_ms") or 0) > 0:
                body += f"<break time='{int(style['pause_ms'])}ms'/>"
            return (f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{self.lang}'>"
                    f"<voice name='{voice}'>{body}</voice></speak>")
        body = toned(text)
        if int(style.get("pause_ms") or 0) > 0:
            body += f"<break time='{int(style['pause_ms'])}ms'/>"
        if not voice.lower().startswith(self.lang.lower()):  # multilingual voice: make it speak Hungarian
            body = f"<lang xml:lang='{self.lang}'>{body}</lang>"
        return (f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{self.lang}'>"
                f"<voice name='{voice}'>{body}</voice></speak>")

    def _synth(self, text, voice, style, rate_hz):
        if not self.api_key:
            raise EngineError("Azure: no key", transient=False)
        native = rate_hz if rate_hz in _AZURE_RATES else 24000
        resp = self._post(
            f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1",
            headers={"Ocp-Apim-Subscription-Key": self.api_key, "Content-Type": "application/ssml+xml",
                     "X-Microsoft-OutputFormat": _AZURE_RATES[native], "User-Agent": "ai-robot"},
            data=self.ssml_text(text, voice, style).encode("utf-8"), stream=True)
        return self._iter(resp), native


class GoogleEngine(Engine):
    kind = "google"
    default_label = "Google Cloud TTS"
    ssml = True
    license = "Google Cloud Text-to-Speech (commercial, pay-as-you-go)"
    price_per_m = 4.0  # WaveNet (legacy tier, 4M chars/month free); Chirp3-HD is 30 (1M free) - per voice below
    default_voices = [{"id": "hu-HU-Wavenet-B", "name": "WaveNet B", "price_per_m": 4.0},
                      {"id": "hu-HU-Chirp3-HD-Kore", "name": "Kore (Chirp3-HD)", "price_per_m": 30.0},
                      {"id": "hu-HU-Chirp3-HD-Charon", "name": "Charon (Chirp3-HD)", "price_per_m": 30.0}]
    URL = "https://texttospeech.googleapis.com/v1/text:synthesize"

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.api_key = self.cfg.get("api_key") or os.environ.get("GOOGLE_TTS_API_KEY")

    def available(self):
        return (True, "") if self.api_key else (False, "no Google API key")

    def uses_ssml(self, voice):
        return "chirp" not in (voice or "").lower()  # Chirp 3 HD takes plain text only

    def request_body(self, text, voice, style, rate_hz):
        lang = "-".join(voice.split("-")[:2]) if voice.count("-") >= 2 else "hu-HU"
        audio = {"audioEncoding": "LINEAR16", "sampleRateHertz": rate_hz}
        if self.uses_ssml(voice):
            body = escape(text)
            rate = self.prosody(voice, style)[0]
            if rate:
                body = f"<prosody rate='{100 + rate}%'>{body}</prosody>"
            if int(style.get("pause_ms") or 0) > 0:
                body += f"<break time='{int(style['pause_ms'])}ms'/>"
            source = {"ssml": f"<speak>{body}</speak>"}
        else:
            source = {"text": text}
            audio["speakingRate"] = round(self.speed(style, voice), 2)
        return {"input": source, "voice": {"languageCode": lang, "name": voice}, "audioConfig": audio}

    def _synth(self, text, voice, style, rate_hz):
        if not self.api_key:
            raise EngineError("Google: no key", transient=False)
        resp = self._post(self.URL, headers={"X-Goog-Api-Key": self.api_key, "Content-Type": "application/json"},
                          data=json.dumps(self.request_body(text, voice, style, rate_hz)))
        try:
            audio = base64.b64decode(resp.json()["audioContent"])
        except (ValueError, KeyError) as e:
            raise EngineError("Google: bad response", True) from e
        finally:
            resp.close()
        pcm, native = _strip_wav(audio)
        return iter([pcm]), native or rate_hz


_SHERPA = {}
_SHERPA_LOCK = threading.Lock()


class PiperEngine(Engine):
    kind = "piper"
    default_label = "Piper (helyi)"
    normalize = True
    license = "Piper (MIT) + hu_HU imre voice (CC0)"
    price_per_m = 0.0
    default_voices = [{"id": "hu_HU-imre-medium", "name": "Imre", "gender": "male"}]
    first_audio_timeout = 6.0  # last link of the chain: give it time

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.backend = self.cfg.get("backend") or ("http" if self.cfg.get("url") else "sherpa")
        self.threads = int(self.cfg.get("num_threads") or 2)
        self.http_engine = ServiceEngine(name, {**self.cfg, "engine": "piper"}) if self.backend == "http" else None
        if not self.http_engine:
            model_dir = self.cfg.get("model_dir") or "data/tts/vits-piper-hu_HU-imre-medium"
            self.model_dir = os.path.realpath(model_dir)

    def _model_files(self, voice):
        if not isinstance(voice, str) or not voice or any(part in voice for part in ("/", "\\", "..", "\0")):
            raise EngineError("Piper: invalid voice ID", transient=False)

        def model_path(name):
            path = os.path.realpath(os.path.join(self.model_dir, name))
            if not Path(path).is_relative_to(self.model_dir):
                raise EngineError("Piper model files must stay in model_dir", transient=False)
            return path

        onnx = model_path(f"{voice}.onnx")
        if not os.path.isfile(onnx) and os.path.isdir(self.model_dir):
            found = [f for f in os.listdir(self.model_dir) if f.endswith(".onnx")]
            onnx = model_path(found[0]) if found else onnx
        return onnx, model_path("tokens.txt"), model_path("espeak-ng-data")

    def available(self):
        if self.http_engine:
            return True, ""
        try:
            onnx, tokens, data = self._model_files(self.default_voice())
        except EngineError as e:
            return False, str(e)
        if not (os.path.isfile(onnx) and os.path.isfile(tokens) and os.path.isdir(data)):
            return False, f"Piper model missing in {self.model_dir}"
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            return False, "sherpa-onnx not installed"
        return True, ""

    def _load(self, voice):
        onnx, tokens, data = self._model_files(voice)
        key = (onnx, self.threads)
        with _SHERPA_LOCK:
            if key not in _SHERPA:
                import sherpa_onnx
                config = sherpa_onnx.OfflineTtsConfig(
                    model=sherpa_onnx.OfflineTtsModelConfig(
                        vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=onnx, tokens=tokens, data_dir=data),
                        num_threads=self.threads),
                    max_num_sentences=1)
                _SHERPA[key] = (sherpa_onnx.OfflineTts(config), threading.Lock())
            return _SHERPA[key]

    def warm_up(self):
        if not self.http_engine and self.available()[0]:
            tts, lock = self._load(self.default_voice())
            with lock:
                tts.generate("Szia.", sid=0, speed=1.0)  # the first inference is slow (graph init)

    def _synth(self, text, voice, style, rate_hz):
        if self.http_engine:
            return self.http_engine._synth(text, voice, style, rate_hz)
        try:
            tts, lock = self._load(voice)
        except EngineError:
            raise
        except Exception as e:
            raise EngineError(f"Piper load failed: {type(e).__name__}", transient=False) from e
        with lock:  # one synthesis per model at a time
            audio = tts.generate(text, sid=0, speed=self.speed(style, voice))
        samples = np.clip(np.asarray(audio.samples, dtype=np.float32), -1.0, 1.0)
        return iter([(samples * 32767).astype(np.int16).tobytes()]), audio.sample_rate


class ServiceEngine(Engine):
    """The local TTS service (ai-robot/tools/tts_server): POST /v1/tts -> streamed raw PCM."""
    kind = "service"
    normalize = True

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.url = (self.cfg.get("url") or "http://127.0.0.1:8766").rstrip("/")
        self.token = self.cfg.get("token") or os.environ.get("MIKROBI_TTS_TOKEN")
        self.engine = self.cfg.get("engine") or "zonos"
        self.read_timeout = float(self.cfg.get("read_timeout", 6.0))

    def available(self):
        return (True, "") if self.url else (False, "no url")

    def _auth_headers(self):
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def healthy(self):
        with self.http.get(self.url + "/health", headers=self._auth_headers(), timeout=1.0) as response:
            return response.status_code == 200

    def _synth(self, text, voice, style, rate_hz):
        headers = {"Content-Type": "application/json", **self._auth_headers()}
        body = {"engine": self.engine, "text": text, "voice": voice, "speed": round(self.speed(style, voice), 3),
                "language": "hu"}
        resp = self._post(self.url + "/v1/tts", headers=headers, data=json.dumps(body), stream=True)
        native = int(resp.headers.get("X-Sample-Rate") or 24000)
        return self._iter(resp), native


class ZonosEngine(ServiceEngine):
    kind = "zonos"
    default_label = "ZONOS3-Mini (helyi)"
    license = "ZONOS3-Mini weights Apache-2.0 (Zyphra), MLX port MIT"
    price_per_m = 0.0  # self-hosted: hardware/electricity only
    first_audio_timeout = 3.0
    # Best Hungarian intelligibility in the 2026-12-21 A/B (no Hungarian built-in voice exists); any other
    # built-in voice id from GET /v1/voices can be listed in voices:.
    default_voices = [{"id": "ginevra", "name": "Ginevra", "gender": "female"},
                      {"id": "liesel", "name": "Liesel", "gender": "female"}]


class EdgeEngine(Engine):
    kind = "edge"
    default_label = "Edge"
    commercial = False
    dev_only = True
    license = "Microsoft Edge read-aloud: no commercial license (dev only)"
    price_per_m = 0.0
    default_voices = [{"id": "hu-HU-NoemiNeural", "name": "Noémi (Edge)"},
                      {"id": "hu-HU-TamasNeural", "name": "Tamás (Edge)"}]

    def _synth(self, text, voice, style, rate_hz):
        import asyncio
        import edge_tts
        from pydub import AudioSegment

        rate = self.prosody(voice, style)[0]

        async def fetch():
            audio = b""
            async for chunk in edge_tts.Communicate(text, voice, rate=f"{rate:+d}%").stream():
                if chunk["type"] == "audio":
                    audio += chunk["data"]
            return audio

        try:
            mp3 = asyncio.run(fetch())
        except Exception as e:
            raise EngineError(f"edge failed: {type(e).__name__}", True) from e
        if not mp3:
            raise EngineError("edge: no audio", True)
        seg = AudioSegment.from_file(io.BytesIO(mp3), format="mp3").set_channels(1).set_sample_width(2)
        return iter([seg.raw_data]), seg.frame_rate

    def speed(self, style, voice=None):
        return 1.0  # rate goes into the edge request itself


class OpenAIEngine(Engine):
    kind = "openai"
    default_label = "OpenAI TTS"
    license = "OpenAI API (commercial; disclose AI-generated voice)"
    price_per_m = 15.0  # tts-1; gpt-4o-mini-tts is billed per token (~0.015 USD/min audio)
    default_voices = [{"id": "nova", "name": "Nova"}, {"id": "shimmer", "name": "Shimmer"},
                      {"id": "onyx", "name": "Onyx"}]

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.api_key = self.cfg.get("api_key") or os.environ.get("OPENAI_API_KEY")
        self.base_url = (self.cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.model = self.cfg.get("model") or "gpt-4o-mini-tts"

    def available(self):
        return (True, "") if self.api_key else (False, "no OpenAI key")

    def _synth(self, text, voice, style, rate_hz):
        if not self.api_key:
            raise EngineError("OpenAI: no key", transient=False)
        body = {"model": self.model, "voice": voice, "input": text, "response_format": "pcm",
                "speed": round(self.speed(style, voice), 2)}
        if self.cfg.get("instructions"):
            body["instructions"] = self.cfg["instructions"]
        resp = self._post(self.base_url + "/audio/speech", stream=True, data=json.dumps(body),
                          headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        return self._iter(resp), 24000


class ElevenLabsEngine(Engine):
    kind = "elevenlabs"
    default_label = "ElevenLabs"
    license = "ElevenLabs API (commercial on paid plans)"
    price_per_m = 50.0  # Flash v2.5, varies by plan
    default_voices = []  # voice ids are account specific: set voices: in config

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.api_key = self.cfg.get("api_key") or os.environ.get("ELEVENLABS_API_KEY")
        self.model = self.cfg.get("model") or "eleven_flash_v2_5"

    def available(self):
        if not self.api_key:
            return False, "no ElevenLabs key"
        return (True, "") if self.voices else (False, "no voices configured")

    def _synth(self, text, voice, style, rate_hz):
        if not self.api_key:
            raise EngineError("ElevenLabs: no key", transient=False)
        if voice not in self.voice_ids() or voice in (".", ".."):
            raise EngineError("ElevenLabs: voice is not in the configured catalog", transient=False)
        voice_path = quote(voice, safe="")
        native = rate_hz if rate_hz in (16000, 22050, 24000, 44100) else 24000
        body = {"text": text, "model_id": self.model, "language_code": "hu",
                "voice_settings": {"speed": round(max(0.7, min(1.2, self.speed(style, voice))), 2)}}
        resp = self._post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice_path}/stream?output_format=pcm_{native}",
                          headers={"xi-api-key": self.api_key, "Content-Type": "application/json"},
                          data=json.dumps(body), stream=True)
        return self._iter(resp), native


TYPES = {cls.kind: cls for cls in (AzureEngine, GoogleEngine, PiperEngine, ZonosEngine, EdgeEngine,
                                    OpenAIEngine, ElevenLabsEngine, ServiceEngine)}


def create(name, cfg):
    kind = (cfg or {}).get("type", name)
    if not isinstance(kind, str) or kind not in TYPES:
        raise ValueError("unknown TTS engine type")
    return TYPES[kind](name, cfg)


def timed_first(iterator, timeout, cancelled=lambda: False):
    """Pull the first chunk of a blocking iterator in a worker thread.

    Returns (first_chunk, closeable_rest_iterator, seconds). Raises EngineError on error, on timeout and
    when the iterator ends without audio. The worker keeps reading in the background so the rest streams.
    """
    q = queue.Queue(maxsize=64)
    stop = threading.Event()
    done = object()

    def put(item):
        while not stop.is_set():
            try:
                q.put(item, timeout=0.1)
                return
            except queue.Full:
                continue

    def pump():
        try:
            while not stop.is_set():
                put(next(iterator))
        except StopIteration:
            put(done)
        except EngineError as e:
            put(e)
        except BaseException as e:  # noqa: B902 - handed to the consumer
            put(EngineError(f"engine stream failed: {type(e).__name__}"))
        finally:
            close = getattr(iterator, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    pass

    t0 = time.monotonic()
    threading.Thread(target=copy_context().run, args=(pump,), name="tts-engine", daemon=True).start()
    deadline = t0 + timeout
    while True:
        if cancelled():
            stop.set()
            raise EngineError("cancelled", transient=False)
        left = deadline - time.monotonic()
        if left <= 0:
            stop.set()
            raise EngineError(f"no audio within {timeout:.1f}s", transient=True)
        try:
            first = q.get(timeout=min(0.05, left))
            break
        except queue.Empty:
            continue
    if first is done:
        stop.set()
        raise EngineError("no audio", transient=True)
    if isinstance(first, EngineError):
        stop.set()
        raise first
    seconds = time.monotonic() - t0

    class Rest:
        def __iter__(self):
            return self

        def __next__(self):
            deadline = time.monotonic() + 8.0
            while not stop.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    self.close()
                    raise EngineError("stream stalled")
                try:
                    item = q.get(timeout=min(0.1, left))
                except queue.Empty:
                    continue
                if item is done or stop.is_set():
                    break
                if isinstance(item, EngineError):
                    self.close()
                    raise item
                return item
            self.close()
            raise StopIteration

        def close(self):
            stop.set()

    return first, Rest(), seconds
