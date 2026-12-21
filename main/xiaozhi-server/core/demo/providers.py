"""Public speech streams, codecs and stateless, bounded HTTP requests."""

import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from xml.sax.saxutils import escape

from core.demo import parse_object
from core.demo.config import COMPLETION_LIMIT_S, PLAYBACK_LIMIT_S, ROOT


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


class CompletionLength(Exception):
    """The gateway reached its output limit. Keep only finished sentences."""


class SpeechUnavailable(Exception):
    """The selected runtime cannot load the Speech SDK."""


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
            or choice.get("finish_reason") not in (None, "stop", "length")
            or delta.get("role", "assistant") != "assistant"
            or any(obj.get(key) is not None for obj in (event, choice, delta)
                   for key in ("tool_calls", "function_call", "tool_call_id", "function"))
            or not isinstance(delta.get("content", ""), str)):
        raise UnsafeCompletion
    return delta.get("content", ""), choice.get("finish_reason")


SPEECH_START_TIMEOUT_S = 3


def _spawn_speech_worker():
    return subprocess.Popen(
        [sys.executable, "-B", "-m", "core.demo.speech_worker"], cwd=ROOT, bufsize=0,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


def _reap_speech_worker(process, finished):
    if finished:
        try:
            process.wait(timeout=0.1)
            return
        except subprocess.TimeoutExpired:
            pass
    with suppress(ProcessLookupError):
        process.kill()
    process.wait()


class _Recognition:
    """Bounded PCM and result pipes for one turn."""

    def __init__(self, worker, auto, prebuffer):
        self.worker = worker
        self.auto = auto
        self.heard = asyncio.Event()
        self.auto_stop = asyncio.Event()
        self.result = asyncio.get_running_loop().create_future()
        self.input = None
        self.sealed = False
        self.buffer = bytearray()
        # Include the authorized wake burst and up to one second for SDK startup.
        self.limit = (prebuffer + 10) * 1922 + 32100

    def write(self, pcm):
        if self.result.done() or self.sealed or self.worker.stopping:
            raise RuntimeError
        frame = len(pcm).to_bytes(2, "big") + pcm
        if self.input is None:
            if len(self.buffer) + len(frame) > self.limit:
                raise Overloaded
            self.buffer.extend(frame)
        else:
            if self.input.get_write_buffer_size() + len(frame) > self.limit:
                raise Overloaded
            self.input.write(frame)

    async def finish(self):
        self.sealed = True
        if self.input is not None:
            self.input.close()
        result = await asyncio.shield(self.result)
        if result is None:
            raise RuntimeError
        return result

    async def close(self):
        self.worker.stop()
        await asyncio.shield(self.result)

    async def run(self, pipe, reader):
        self.input = pipe
        settings = self.worker.pool.settings
        config = [settings.asr_key, settings.asr_region, self.auto, settings.asr_endpoint]
        pipe.write(json.dumps(config).encode("ascii") + b"\n")
        pipe.write(bytes(self.buffer))
        self.buffer.clear()
        if self.sealed:
            pipe.close()
        while not self.worker.stopping and (line := await reader.readline()):
            event, text = json.loads(line)
            if event == "heard":
                self.heard.set()
            elif event == "stop":
                self.auto_stop.set()
            elif event == "result" and self.sealed and isinstance(text, str):
                return text
            else:
                raise RuntimeError


class _SpeechWorker:
    """Start one SDK process, then give it at most one turn."""

    def __init__(self, pool, delay):
        self.pool = pool
        self.assignment = asyncio.get_running_loop().create_future()
        self.turn = None
        self.output = None
        self.ready = self.stopping = False
        self.task = asyncio.create_task(self._run(delay))

    def stop(self):
        if not self.stopping:
            self.stopping = True
            if self.output is not None:
                self.output.close()  # Wake the reader so the owner can reap the process.

    async def _run(self, delay):
        process = input_pipe = result = None
        try:
            if delay:
                await asyncio.sleep(delay)
            if self.stopping:
                return
            # Keep ownership even if the task is cancelled while Popen is running.
            spawn = asyncio.create_task(asyncio.to_thread(_spawn_speech_worker))
            try:
                process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                process = await spawn
                raise
            if self.stopping:
                return
            loop = asyncio.get_running_loop()
            reader = asyncio.StreamReader(limit=65536)
            self.output, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader), process.stdout
            )
            input_pipe, _ = await loop.connect_write_pipe(asyncio.Protocol, process.stdin)
            if self.stopping:
                return
            if await asyncio.wait_for(reader.readline(), SPEECH_START_TIMEOUT_S) != b"ready\n":
                return
            self.ready = True
            # EOF while parked means the next turn needs a fresh worker.
            idle = asyncio.create_task(reader.readline())
            try:
                done, _ = await asyncio.wait((self.assignment, idle), return_when=asyncio.FIRST_COMPLETED)
                if idle in done or self.stopping:
                    return
            finally:
                idle.cancel()
                await asyncio.gather(idle, return_exceptions=True)
            if not self.stopping:
                result = await self.turn.run(input_pipe, reader)
        except Exception:
            pass
        finally:
            delay = 0.25 if result is None and not self.stopping else 0
            self.stopping = True
            try:
                if process is not None:
                    try:
                        if self.output is not None:
                            self.output.close()
                            self.output = None
                        else:
                            process.stdout.close()
                        if input_pipe is None:
                            process.stdin.close()
                        elif not process.stdin.closed:
                            input_pipe.abort()
                    finally:
                        await asyncio.to_thread(_reap_speech_worker, process, result is not None)
            finally:
                self.pool.replace(self, delay)
                turn, self.turn = self.turn, None
                if turn is not None:
                    turn.buffer.clear()
                    turn.input = None
                    turn.result.set_result(result)


class ProviderPool:
    """Keep up to max_sessions speech workers, starting with the first demo visitor."""

    def __init__(self, settings):
        try:
            import azure.cognitiveservices.speech as sdk
        except Exception:
            raise SpeechUnavailable from None
        import opuslib_next as opus

        self.opus, self.settings = opus, settings
        self.workers = set()
        self.closed = False

    def _warm(self):
        if not self.closed and not self.workers:
            for _ in range(self.settings.max_sessions):
                self.workers.add(_SpeechWorker(self, 0))

    def __call__(self):
        self._warm()
        return Providers(self)

    def recognize(self, auto, prebuffer):
        self._warm()
        available = [worker for worker in self.workers
                     if not worker.assignment.done() and not worker.stopping]
        if not available:
            raise Overloaded
        worker = max(available, key=lambda worker: worker.ready)
        turn = _Recognition(worker, auto, prebuffer)
        worker.turn = turn
        worker.assignment.set_result(None)
        return turn

    def replace(self, worker, delay):
        self.workers.remove(worker)
        if not self.closed:
            self.workers.add(_SpeechWorker(self, delay))

    async def close(self):
        self.closed = True
        workers = tuple(self.workers)
        for worker in workers:
            worker.stop()
        await asyncio.gather(*(asyncio.shield(worker.task) for worker in workers))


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
        return self.pool.recognize(auto, prebuffer)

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
                    await report_usage(tokens)
                text, finish = _delta(event)
                if text:
                    yield text
                if finish == "length":
                    raise CompletionLength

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
        url = s.tts_endpoint or f"https://{s.tts_region}.tts.speech.microsoft.com/cognitiveservices/v1"
        async with _post(url, PLAYBACK_LIMIT_S, headers=headers, data=ssml.encode()) as stream:
            async for chunk in stream.iter_chunked(2880):
                yield fx.process(chunk) if fx else chunk

    def close(self):
        self.decoder = self.encoder = None
