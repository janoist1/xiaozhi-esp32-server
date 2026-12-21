#!/usr/bin/env python3
"""Local TTS HTTP service for Mikrobi (ZONOS3-Mini on MLX + Piper).

Runs on an Apple Silicon Mac; the voice server (Raspberry Pi) calls it over HTTP.

Contract:
  GET  /health     -> {"ok": true, "engines": ["zonos", "piper"]}
  GET  /v1/voices  -> {"zonos": [...], "piper": ["hu_HU-imre-medium"]}
  POST /v1/tts     JSON {"engine", "text", "voice", "speed", "language"}
                   -> raw s16le mono PCM, chunked, streamed while generated.
                      Headers: Content-Type: audio/L16, X-Sample-Rate: <rate>.
                      Errors: JSON {"error": "..."} with 4xx/5xx before any audio.

Environment:
  MIKROBI_TTS_HOST            bind address (default 0.0.0.0)
  MIKROBI_TTS_PORT            port (default 8766)
  MIKROBI_TTS_TOKEN           if set, every request needs "Authorization: Bearer <token>"
  MIKROBI_TTS_ENGINES         comma list of engines to load (default "zonos,piper")
  MIKROBI_TTS_ZONOS_MODEL     HF repo or local path (default mlx-community/ZONOS3-Mini)
  MIKROBI_TTS_ZONOS_VOICE     default built-in voice (default "liesel")
  MIKROBI_TTS_ZONOS_INTERVAL  streaming interval in seconds (default 0.3)
  MIKROBI_TTS_ZONOS_BASE_RATE speaking rate (UTF-8 bytes/s) that speed=1.0 maps to (default 12.5)
  MIKROBI_TTS_PIPER_DIR       folder with <voice>.onnx(.json) (default ~/.cache/mikrobi-tts/models/piper)
  MIKROBI_TTS_PIPER_GAP       seconds of silence between Piper sentences (default 0.2)
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from aiohttp import web

log = logging.getLogger("mikrobi-tts")

HOST = os.environ.get("MIKROBI_TTS_HOST", "0.0.0.0")
# 8765 is taken by an unrelated process on the dev Mac, so the default is 8766.
PORT = int(os.environ.get("MIKROBI_TTS_PORT", "8766"))
TOKEN = os.environ.get("MIKROBI_TTS_TOKEN", "")
ENGINES = [e.strip() for e in os.environ.get("MIKROBI_TTS_ENGINES", "zonos,piper").split(",") if e.strip()]
ZONOS_MODEL = os.environ.get("MIKROBI_TTS_ZONOS_MODEL", "mlx-community/ZONOS3-Mini")
ZONOS_VOICE = os.environ.get("MIKROBI_TTS_ZONOS_VOICE", "liesel")
ZONOS_INTERVAL = float(os.environ.get("MIKROBI_TTS_ZONOS_INTERVAL", "0.3"))
# ZONOS3 conditions speaking rate in UTF-8 bytes/second. mlx-audio maps speed
# against an English baseline (15.19), which makes Hungarian *faster* at
# speed 0.88. Measured: unconditioned Hungarian speech is ~12-13 bytes/s.
ZONOS_BASE_RATE = float(os.environ.get("MIKROBI_TTS_ZONOS_BASE_RATE", "12.5"))
PIPER_DIR = Path(os.environ.get("MIKROBI_TTS_PIPER_DIR", "~/.cache/mikrobi-tts/models/piper")).expanduser()
PIPER_VOICE = "hu_HU-imre-medium"
PIPER_GAP = float(os.environ.get("MIKROBI_TTS_PIPER_GAP", "0.2"))

MAX_TEXT_CHARS = 2000
SPEED_RANGE = (0.5, 2.0)
WARMUP_TEXT = "Szia! Mikrobi vagyok, miben segíthetek ma?"


class Cancelled(Exception):
    pass


def float_to_s16le(audio) -> bytes:
    a = np.asarray(audio, dtype=np.float32).reshape(-1)
    return (np.clip(a, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class Engine:
    """One model, owned by one dedicated worker thread.

    The single-worker executor is the per-engine lock: jobs run strictly one
    after another, and all MLX work (load, warm-up, synthesis) happens on the
    same OS thread, which keeps MLX streams happy.
    """

    name = ""
    sample_rate = 0

    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"tts-{self.name}")

    def voices(self) -> list[str]:
        raise NotImplementedError

    def default_voice(self) -> str:
        raise NotImplementedError

    def load(self):
        raise NotImplementedError

    def synth(self, text: str, voice: str, speed: float, language: str):
        """Yield s16le PCM byte chunks. Runs on the worker thread."""
        raise NotImplementedError

    def run_job(self, text, voice, speed, language, emit, cancel: threading.Event):
        if cancel.is_set():
            emit(("end", None))
            return
        try:
            for chunk in self.synth(text, voice, speed, language):
                if cancel.is_set():
                    raise Cancelled()
                if chunk:
                    emit(("data", chunk))
            emit(("end", None))
        except Cancelled:
            log.info("%s: client went away, generation stopped", self.name)
            emit(("end", None))
        except Exception as exc:  # report to the HTTP handler
            log.exception("%s synthesis failed", self.name)
            emit(("error", f"{type(exc).__name__}: {exc}"))


class ZonosEngine(Engine):
    name = "zonos"
    sample_rate = 44100

    def __init__(self):
        super().__init__()
        self.model = None

    def load(self):
        from mlx_audio.tts import load

        self.model = load(ZONOS_MODEL)
        self.sample_rate = int(self.model.sample_rate)
        if ZONOS_VOICE not in self.voices():
            raise RuntimeError(f"default zonos voice {ZONOS_VOICE!r} not in {self.voices()}")
        # Warm-up: compiles kernels and loads the codec decoder (first call is ~4 s slower).
        for _ in self.synth(WARMUP_TEXT, ZONOS_VOICE, 1.0, "hu"):
            pass

    def voices(self):
        return list(self.model.voices) if self.model else []

    def default_voice(self):
        return ZONOS_VOICE

    def synth(self, text, voice, speed, language):
        # ZONOS3 has no language token: the language is inferred from the text
        # itself. lang_code only drives the built-in (English-centric) text
        # normalizer, which we disable because the server normalizes Hungarian.
        # speed == 1.0 leaves the rate unconditioned (most natural prosody);
        # otherwise condition explicitly on a Hungarian-calibrated rate.
        conditions = None
        if abs(speed - 1.0) > 1e-3:
            conditions = {"speaking_rate": ZONOS_BASE_RATE * speed}
        for result in self.model.generate(
            text=text,
            voice=voice,
            condition_values=conditions,
            lang_code=language or "hu",
            stream=True,
            streaming_interval=ZONOS_INTERVAL,
            text_normalization=False,
        ):
            yield float_to_s16le(result.audio)


class PiperEngine(Engine):
    name = "piper"
    sample_rate = 22050

    def __init__(self):
        super().__init__()
        self.voice = None

    def load(self):
        from piper_tts import PiperVoice

        model_path = PIPER_DIR / f"{PIPER_VOICE}.onnx"
        if not model_path.is_file():
            raise RuntimeError(
                f"missing {model_path}; run: python -m piper.download_voices "
                f"--download-dir {PIPER_DIR} {PIPER_VOICE}"
            )
        self.voice = PiperVoice.load(str(model_path))
        self.sample_rate = int(self.voice.config.sample_rate)
        for _ in self.synth(WARMUP_TEXT, PIPER_VOICE, 1.0, "hu"):
            pass

    def voices(self):
        return [PIPER_VOICE] if self.voice else []

    def default_voice(self):
        return PIPER_VOICE

    def synth(self, text, voice, speed, language):
        from piper_tts import SynthesisConfig

        # Piper normalizes to full scale; keep ~1 dB headroom to avoid clipped peaks.
        cfg = SynthesisConfig(length_scale=self.voice.config.length_scale / speed, volume=0.89)
        gap = b"\x00\x00" * int(PIPER_GAP * self.sample_rate)
        first = True
        # Piper yields one chunk per sentence; the first sentence streams early.
        for chunk in self.voice.synthesize(text, cfg):
            if not first and gap:
                yield gap
            first = False
            yield chunk.audio_int16_bytes


def json_error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


@web.middleware
async def auth_middleware(request, handler):
    if TOKEN:
        got = request.headers.get("Authorization", "")
        if not hmac.compare_digest(got.encode(), f"Bearer {TOKEN}".encode()):
            return json_error(401, "unauthorized")
    return await handler(request)


async def health(request):
    engines = request.app["engines"]
    return web.json_response({"ok": True, "engines": list(engines)})


async def voices(request):
    engines = request.app["engines"]
    return web.json_response({name: eng.voices() for name, eng in engines.items()})


async def tts(request: web.Request):
    engines = request.app["engines"]
    try:
        body = await request.json()
    except Exception:
        return json_error(400, "body must be JSON")
    if not isinstance(body, dict):
        return json_error(400, "body must be a JSON object")

    name = body.get("engine")
    if name not in engines:
        return json_error(400, f"unknown engine {name!r}; available: {list(engines)}")
    engine: Engine = engines[name]

    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return json_error(400, "text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS:
        return json_error(413, f"text longer than {MAX_TEXT_CHARS} characters")
    text = text.strip()

    voice = body.get("voice") or engine.default_voice()
    if voice not in engine.voices():
        return json_error(400, f"unknown {name} voice {voice!r}; available: {engine.voices()}")

    speed = body.get("speed", 1.0)
    if speed is None:
        speed = 1.0
    if not isinstance(speed, (int, float)) or not SPEED_RANGE[0] <= float(speed) <= SPEED_RANGE[1]:
        return json_error(400, f"speed must be a number in [{SPEED_RANGE[0]}, {SPEED_RANGE[1]}]")
    speed = float(speed)
    language = body.get("language") or "hu"

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    cancel = threading.Event()

    def emit(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    t0 = time.perf_counter()
    loop.run_in_executor(engine.executor, engine.run_job, text, voice, speed, language, emit, cancel)

    response = None
    nbytes = 0
    ttfa = None
    try:
        while True:
            kind, payload = await queue.get()
            if kind == "error":
                if response is None:
                    return json_error(500, payload)
                # Audio already sent: the only signal left is a truncated stream.
                log.error("%s error after audio started: %s", name, payload)
                break
            if kind == "end":
                if response is None:
                    return json_error(500, "synthesis produced no audio")
                break
            if response is None:
                response = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": "audio/L16",
                        "X-Sample-Rate": str(engine.sample_rate),
                        "X-Channels": "1",
                        "Cache-Control": "no-store",
                    },
                )
                response.enable_chunked_encoding()
                await response.prepare(request)
                ttfa = time.perf_counter() - t0
            await response.write(payload)
            nbytes += len(payload)
        await response.write_eof()
    except ConnectionResetError:
        # Client hung up (barge-in, timeout): stop generating, nothing to send.
        cancel.set()
        log.info("%s: client disconnected", name)
        raise asyncio.CancelledError()
    except asyncio.CancelledError:
        cancel.set()
        raise
    finally:
        cancel.set()
        total = time.perf_counter() - t0
        dur = nbytes / 2 / engine.sample_rate
        log.info(
            "%s voice=%s speed=%.2f chars=%d ttfa=%s total=%.2fs audio=%.2fs rtf=%s",
            name, voice, speed, len(text),
            f"{ttfa:.3f}s" if ttfa is not None else "-", total, dur,
            f"{total / dur:.2f}" if dur else "-",
        )
    return response


def build_app() -> web.Application:
    engines: dict[str, Engine] = {}
    classes = {"zonos": ZonosEngine, "piper": PiperEngine}
    for name in ENGINES:
        if name not in classes:
            raise SystemExit(f"unknown engine {name!r}")
        eng = classes[name]()
        t = time.perf_counter()
        # Load on the engine's own worker thread (MLX thread affinity).
        eng.executor.submit(eng.load).result()
        log.info("loaded %s (%d voices, %d Hz) in %.1fs", name, len(eng.voices()), eng.sample_rate, time.perf_counter() - t)
        engines[name] = eng

    app = web.Application(middlewares=[auth_middleware], client_max_size=64 * 1024)
    app["engines"] = engines
    app.router.add_get("/health", health)
    app.router.add_get("/v1/voices", voices)
    app.router.add_post("/v1/tts", tts)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    t = time.perf_counter()
    app = build_app()
    log.info("cold start %.1fs; listening on %s:%d (auth %s)", time.perf_counter() - t, HOST, PORT, "on" if TOKEN else "off")
    web.run_app(app, host=HOST, port=PORT, print=None, access_log=None)


if __name__ == "__main__":
    main()
