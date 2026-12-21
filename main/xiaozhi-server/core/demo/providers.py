"""Public speech streams, codecs and stateless, bounded HTTP requests."""

import asyncio
import queue
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from xml.sax.saxutils import escape

from core.demo import parse_object, private_logs
from core.demo.config import COMPLETION_LIMIT_S, PLAYBACK_LIMIT_S, ROOT
from core.demo.turns import TurnEnd

FINAL_WAIT_S = 0.4


class Overloaded(Exception):
    pass


@asynccontextmanager
async def _post(url, timeout, **kwargs):
    import aiohttp

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                     timeout=aiohttp.ClientTimeout(total=timeout),
                                     auto_decompress=False, headers={"Accept-Encoding": "identity"}) as client:
        async with client.post(url, allow_redirects=False, **kwargs) as response:
            if response.status != 200:
                raise RuntimeError
            yield response.content


async def _bounded_chunks(content):
    total = 0
    async for part in content.iter_chunked(4096):
        total += len(part)
        if total > 65536:
            raise ValueError
        yield part


async def post_json(url, **kwargs):
    async with _post(url, **kwargs) as content:
        data = bytearray()
        async for part in _bounded_chunks(content):
            data.extend(part)
        return parse_object(data.decode())


class UnsafeCompletion(Exception):
    """Stop the public stream without passing provider payloads to speech."""


async def _data_lines(content):
    # Split bytes first. Both UTF-8 characters and CRLF can span HTTP chunks.
    line = bytearray()
    async for part in _bounded_chunks(content):
        for piece in part.splitlines(keepends=True):
            line.extend(piece)
            if piece.endswith((b"\r", b"\n")):
                if line.startswith(b"data:"):
                    yield bytes(line[5:]).strip()
                line.clear()
    if line.startswith(b"data:"):
        yield bytes(line[5:]).strip()


def _usage(usage):
    if isinstance(usage, dict):
        counts = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
        if all(type(n) is int and n >= 0 for n in counts):
            return sum(counts)
        total = usage.get("total_tokens")
        if type(total) is int and total >= 0:
            return total
    return None


def _delta(event):
    if "error" in event:
        raise RuntimeError
    choices = event.get("choices", [])
    if not isinstance(choices, list) or len(choices) > 1:
        raise UnsafeCompletion
    choice = choices[0] if choices else {}
    if not isinstance(choice, dict):
        raise UnsafeCompletion
    delta = choice.get("delta", {})
    if (not isinstance(delta, dict) or choice.get("index", 0) != 0
            or choice.get("finish_reason") not in (None, "stop")
            or delta.get("role", "assistant") != "assistant"
            or any(obj.get(key) is not None for obj in (event, choice, delta)
                   for key in ("tool_calls", "function_call", "tool_call_id", "function"))
            or not isinstance(delta.get("content", ""), str)):
        raise UnsafeCompletion
    return delta.get("content", "")


class _Detector:
    """One local Silero state per utterance. No model downloads."""

    def __init__(self):
        import numpy as np
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.log_severity_level = 4
        self.model = ort.InferenceSession(str(ROOT / "models/snakers4_silero-vad/src/silero_vad/data/silero_vad.onnx"),
                                          sess_options=options, providers=["CPUExecutionProvider"])
        self.np = np
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)
        self.buffer = bytearray()
        self.window = deque(maxlen=5)
        self.active = False

    def voice(self, pcm):
        # core/providers/vad/silero.py: hysteresis and three of five 32 ms windows.
        np = self.np
        self.buffer.extend(pcm)
        while len(self.buffer) >= 1024:
            chunk = np.frombuffer(self.buffer[:1024], dtype="<i2").astype(np.float32) / 32768
            del self.buffer[:1024]
            audio = np.concatenate((self.context, chunk.reshape(1, -1)), axis=1)
            out, self.state = self.model.run(None, {"input": audio, "state": self.state,
                                                    "sr": np.array(16000, dtype=np.int64)})
            self.context = audio[:, -64:]
            probability = out.item()
            if probability >= 0.5:
                self.active = True
            elif probability <= 0.2:
                self.active = False
            self.window.append(self.active)
        return sum(self.window) >= 3


class _Recognition:
    """One SDK owner on a bounded worker. SDK callbacks never access a socket."""

    def __init__(self, pool, auto, prebuffer):
        self.pool = pool
        self.loop = asyncio.get_running_loop()
        self.frames = queue.Queue(maxsize=10 + prebuffer)
        self.sealed = threading.Event()
        self.aborted = threading.Event()
        self.stopped = threading.Event()
        self.auto_stop = asyncio.Event() if auto else None
        self.heard = threading.Event()
        self.future = pool.workers.submit(self._run)
        self.future.add_done_callback(lambda _: pool.permits.release())

    def write(self, pcm):
        if self.future.done():
            raise RuntimeError
        try:
            self.frames.put_nowait(pcm)
        except queue.Full:
            raise Overloaded from None

    async def finish(self):
        self.sealed.set()
        result = await asyncio.wrap_future(self.future)
        if result is None:
            raise RuntimeError
        return result

    def close(self):
        self.aborted.set()
        self.stopped.set()
        self.sealed.set()

    def _run(self):
        marker = private_logs.set(True)
        try:
            return self._stream()
        except Exception:
            return None
        finally:
            self.close()
            private_logs.reset(marker)

    def _stream(self):
        sdk, settings = self.pool.sdk, self.pool.settings
        detector = _Detector() if self.auto_stop else None
        timing = TurnEnd() if detector else None
        cfg = sdk.SpeechConfig(subscription=settings.asr_key, region=settings.asr_region)
        cfg.speech_recognition_language = "hu-HU"
        if timing:
            cfg.set_property(sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, "600")
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        stream = sdk.audio.PushAudioInputStream(fmt)
        lock = threading.Lock()
        parts, partial, finishing = [], "", False

        def update(event, final):
            nonlocal partial
            with lock:
                if self.stopped.is_set():
                    return
                result = event.result
                text = (result.text or "").strip()
                if final:
                    if result.reason == sdk.ResultReason.RecognizedSpeech and text:
                        parts.append(text)
                    else:
                        text = ""
                    partial = ""
                    if finishing and timing:
                        self.stopped.set()
                else:
                    partial = text
                if timing and text:
                    self.heard.set()
                    # Azure offsets and durations are in 100 ns ticks.
                    covered = ((result.offset or 0) + (result.duration or 0)) // 10000
                    timing.update(" ".join(parts + [partial]).strip(), covered)

        def canceled(event):
            if event.reason == sdk.CancellationReason.EndOfStream:
                self.stopped.set()
            else:
                self.close()

        rec = None
        try:
            rec = sdk.SpeechRecognizer(cfg, audio_config=sdk.audio.AudioConfig(stream=stream))
            if timing:
                rec.recognizing.connect(lambda e: update(e, False))
            rec.recognized.connect(lambda e: update(e, True))
            rec.canceled.connect(canceled)
            rec.session_stopped.connect(lambda _: self.stopped.set())
            start = rec.start_continuous_recognition_async()
            while not self.aborted.is_set():
                try:
                    frame = self.frames.get(timeout=0.02)
                except queue.Empty:
                    if self.sealed.is_set() and self.frames.empty():
                        break
                    continue
                if detector:
                    voice = detector.voice(frame)
                    if voice:
                        self.heard.set()
                    with lock:
                        ended = timing.advance(len(frame) // 32, voice)
                    if ended:
                        self.loop.call_soon_threadsafe(self.auto_stop.set)
                        detector = None
                stream.write(frame)
            with lock:
                finishing = True
                wait_final = not parts or bool(partial)
            stream.close()
            stream = None
            start.get()
            # Like azure_stream.py:_finish, keep the latest partial if the
            # final never arrives. Manual turns still wait for end of stream.
            if timing:
                if wait_final:
                    self.stopped.wait(FINAL_WAIT_S)
            elif not self.stopped.wait(3):
                raise RuntimeError
            with lock:
                self.stopped.set()
                if self.aborted.is_set():
                    raise RuntimeError
                return " ".join(parts + [partial]).strip()
        finally:
            if stream is not None:
                stream.close()
            with lock:
                self.stopped.set()
                parts.clear()
                partial = ""
            if rec is not None:
                rec.stop_continuous_recognition_async().get()


class ProviderPool:
    """Only blocking SDK work needs threads. HTTP operations stay on the event loop."""

    def __init__(self, settings):
        import azure.cognitiveservices.speech as sdk
        import opuslib_next as opus

        self.sdk, self.opus, self.settings = sdk, opus, settings
        self.workers = ThreadPoolExecutor(max_workers=settings.max_sessions, thread_name_prefix="demo")
        self.permits = threading.BoundedSemaphore(settings.max_sessions)

    def __call__(self):
        return Providers(self)

    def close(self):
        self.workers.shutdown(wait=False, cancel_futures=True)


class Providers:
    def __init__(self, pool):
        self.pool, self.settings = pool, pool.settings
        self.decoder = pool.opus.Decoder(16000, 1)
        self.encoder = pool.opus.Encoder(24000, 1, pool.opus.APPLICATION_AUDIO)

    def decode(self, packet, samples):
        return self.decoder.decode(packet, samples)

    def encode(self, pcm):
        return self.encoder.encode(pcm, 1440)

    def recognize(self, auto, prebuffer=0):
        if not self.pool.permits.acquire(blocking=False):
            raise Overloaded
        try:
            return _Recognition(self.pool, auto, prebuffer)
        except Exception:
            self.pool.permits.release()
            raise

    async def complete(self, messages, report_usage=None):
        """Yield only text. A gateway may omit the final usage-only event."""
        s = self.settings
        body = {"model": s.model_name, "messages": messages, "max_tokens": s.output_tokens,
                "stream": True, "stream_options": {"include_usage": True}}
        async with _post(s.base_url + "/chat/completions", timeout=COMPLETION_LIMIT_S,
                         headers={"Authorization": "Bearer " + s.api_key}, json=body) as content:
            async for data in _data_lines(content):
                if not data:
                    continue
                if data == b"[DONE]":
                    return
                event = parse_object(data.decode())
                tokens = _usage(event.get("usage"))
                if tokens is not None and report_usage is not None:
                    report_usage(tokens)
                text = _delta(event)
                if text:
                    yield text

    async def synthesize(self, text):
        s = self.settings
        body = escape(text)
        if s.rate or s.pitch:
            body = f"<prosody rate='{s.rate:+d}%' pitch='{s.pitch:+d}%'>{body}</prosody>"
        if not s.voice.lower().startswith("hu-hu-"):  # multilingual voice: make it speak Hungarian
            body = f"<lang xml:lang='hu-HU'>{body}</lang>"
        ssml = ("<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='hu-HU'>"
                f"<voice name='{s.voice}'>{body}</voice></speak>")
        fx = None
        if s.robot_fx:
            try:  # same timbre effect as the robot; pure PCM math, no state shared with robot sessions
                from core.providers.tts.robot_fx import RobotFx
                fx = RobotFx.from_config(dict(s.robot_fx), 24000)
            except Exception:
                fx = None
        headers = {"Ocp-Apim-Subscription-Key": s.tts_key, "Content-Type": "application/ssml+xml",
                   "X-Microsoft-OutputFormat": "raw-24khz-16bit-mono-pcm", "User-Agent": "MikrobiWeb"}
        url = f"https://{s.tts_region}.tts.speech.microsoft.com/cognitiveservices/v1"
        async with _post(url, PLAYBACK_LIMIT_S, headers=headers, data=ssml.encode()) as stream:
            async for chunk in stream.iter_chunked(2880):
                yield fx.process(chunk) if fx else chunk

    def close(self):
        self.decoder = self.encoder = None
