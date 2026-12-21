"""Public speech streams, codecs and stateless, bounded HTTP requests."""

import asyncio
import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from xml.sax.saxutils import escape

from core.demo import parse_object, private_logs
from core.demo.config import FALLBACK, ROOT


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


async def post_json(url, **kwargs):
    async with _post(url, **kwargs) as content:
        data = bytearray()
        async for part in content.iter_chunked(4096):
            data.extend(part)
            if len(data) > 65536:
                raise ValueError
        return parse_object(data.decode())


def completion(result, limit):
    if not isinstance(result, dict):
        return FALLBACK, None
    usage = result.get("usage")
    tokens = None
    if isinstance(usage, dict):
        counts = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
        if all(type(n) is int and n >= 0 for n in counts):
            tokens = sum(counts)
    try:
        choice = result["choices"][0]
        msg = choice["message"]
        text = msg.get("content")
        if (len(result["choices"]) != 1 or choice.get("finish_reason") not in (None, "stop")
                or msg.get("role") != "assistant"
                or any(obj.get(key) for obj in (result, choice, msg)
                       for key in ("tool_calls", "function_call", "tool_call_id", "function"))
                or not isinstance(text, str) or not text.strip() or len(text) > limit
                or re.search(r'[<>{}\[\]`]|tools?/call|tool_calls?|function_call|\x00', text, re.I)):
            text = FALLBACK
        return text.strip(), tokens
    except (AttributeError, IndexError, KeyError, TypeError):
        return FALLBACK, tokens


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
        self.samples = self.last_voice = 0

    def stop(self, pcm):
        np = self.np
        self.buffer.extend(pcm)
        while len(self.buffer) >= 1024:
            chunk = np.frombuffer(self.buffer[:1024], dtype="<i2").astype(np.float32) / 32768
            del self.buffer[:1024]
            audio = np.concatenate((self.context, chunk.reshape(1, -1)), axis=1)
            out, self.state = self.model.run(None, {"input": audio, "state": self.state,
                                                    "sr": np.array(16000, dtype=np.int64)})
            self.context = audio[:, -64:]
            self.samples += 512
            if out.item() >= 0.5:
                self.last_voice = self.samples
        return self.samples + len(self.buffer) // 2 - self.last_voice >= (
            11520 if self.last_voice else 80000)


class _Recognition:
    """One SDK owner on a bounded worker. SDK callbacks never access a socket."""

    def __init__(self, pool, auto):
        self.pool = pool
        self.loop = asyncio.get_running_loop()
        self.frames = queue.Queue(maxsize=10)
        self.sealed = threading.Event()
        self.aborted = threading.Event()
        self.stopped = threading.Event()
        self.auto_stop = asyncio.Event() if auto else None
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
        cfg = sdk.SpeechConfig(subscription=settings.asr_key, region=settings.asr_region)
        cfg.speech_recognition_language = "hu-HU"
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        stream = sdk.audio.PushAudioInputStream(fmt)
        parts = []

        def recognized(event):
            if (not self.stopped.is_set() and event.result.reason == sdk.ResultReason.RecognizedSpeech
                    and event.result.text):
                parts.append(event.result.text)

        def canceled(event):
            if event.reason == sdk.CancellationReason.EndOfStream:
                self.stopped.set()
            else:
                self.close()

        rec = None
        try:
            rec = sdk.SpeechRecognizer(cfg, audio_config=sdk.audio.AudioConfig(stream=stream))
            rec.recognized.connect(recognized)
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
                stream.write(frame)
                if detector and detector.stop(frame):
                    self.loop.call_soon_threadsafe(self.auto_stop.set)
                    detector = None
            stream.close()
            stream = None
            start.get()
            if not self.stopped.wait(3) or self.aborted.is_set():
                raise RuntimeError
            return " ".join(parts)
        finally:
            if stream is not None:
                stream.close()
            self.stopped.set()
            parts.clear()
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

    def recognize(self, auto):
        if not self.pool.permits.acquire(blocking=False):
            raise Overloaded
        try:
            return _Recognition(self.pool, auto)
        except Exception:
            self.pool.permits.release()
            raise

    async def complete(self, messages):
        s = self.settings
        return await post_json(s.base_url + "/chat/completions", timeout=12,
                               headers={"Authorization": "Bearer " + s.api_key},
                               json={"model": s.model_name, "messages": messages,
                                     "max_tokens": s.output_tokens, "stream": False})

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
        async with _post(url, 20, headers=headers, data=ssml.encode()) as stream:
            async for chunk in stream.iter_chunked(2880):
                yield fx.process(chunk) if fx else chunk

    def close(self):
        self.decoder = self.encoder = None
