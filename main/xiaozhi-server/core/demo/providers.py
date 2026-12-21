"""Public speech streams, codecs and stateless, bounded HTTP requests."""

import asyncio
import json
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


class _Recognition:
    """One killable SDK process per turn. The event loop only handles bounded pipes."""

    def __init__(self, pool, auto, prebuffer):
        self.pool = pool
        self.auto = auto
        self.heard = asyncio.Event()
        self.auto_stop = asyncio.Event()
        self.process = None
        self.sealed = self.aborted = False
        self.buffer = bytearray()
        # Include the authorized wake burst and up to one second for SDK startup.
        self.limit = (prebuffer + 10) * 1922 + 32100
        self.task = asyncio.create_task(self._run())
        pool.turns.add(self)
        self.task.add_done_callback(lambda _: pool.turns.discard(self))

    def write(self, pcm):
        if self.task.done() or self.sealed or self.aborted:
            raise RuntimeError
        frame = len(pcm).to_bytes(2, "big") + pcm
        if self.process is None:
            if len(self.buffer) + len(frame) > self.limit:
                raise Overloaded
            self.buffer.extend(frame)
        else:
            pipe = self.process.stdin
            if pipe.transport.get_write_buffer_size() + len(frame) > self.limit:
                raise Overloaded
            pipe.write(frame)

    async def finish(self):
        self.sealed = True
        if self.process:
            self.process.stdin.close()
        result = await asyncio.shield(self.task)
        if result is None:
            raise RuntimeError
        return result

    def abort(self):
        self.aborted = True
        if self.process and self.process.returncode is None:
            with suppress(ProcessLookupError):
                self.process.kill()

    async def close(self):
        self.abort()
        try:
            await asyncio.wait_for(asyncio.shield(self.task), 1)
        except asyncio.TimeoutError:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _run(self):
        try:
            if self.aborted:
                return None
            proc = self.process = await asyncio.create_subprocess_exec(
                sys.executable, "-B", "-m", "core.demo.speech_worker", cwd=ROOT,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=65536)
            if self.aborted:
                return None
            s = self.pool.settings
            config = [s.asr_key, s.asr_region, self.auto, s.asr_endpoint]
            proc.stdin.write(json.dumps(config).encode("ascii") + b"\n")
            proc.stdin.write(bytes(self.buffer))
            self.buffer.clear()
            if self.sealed:
                proc.stdin.close()
            while line := await proc.stdout.readline():
                event, text = json.loads(line)
                if event == "heard":
                    self.heard.set()
                elif event == "stop":
                    self.auto_stop.set()
                elif event == "result" and self.sealed and isinstance(text, str):
                    # Most workers exit immediately. Bound native library cleanup too.
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(proc.wait(), 0.1)
                    return text
                else:
                    raise RuntimeError
        except Exception:
            return None
        finally:
            self.buffer.clear()
            if self.process and self.process.returncode is None:
                self.abort()
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.process.wait(), 0.5)


class ProviderPool:
    """Bound the number of simultaneous recognition processes."""

    def __init__(self, settings):
        try:
            import azure.cognitiveservices.speech as sdk
        except Exception:
            raise SpeechUnavailable from None
        import opuslib_next as opus

        self.opus, self.settings = opus, settings
        self.turns = set()

    def __call__(self):
        return Providers(self)

    def close(self):
        for turn in self.turns:
            turn.abort()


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
        if len(self.pool.turns) >= self.settings.max_sessions:
            raise Overloaded
        return _Recognition(self.pool, auto, prebuffer)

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
