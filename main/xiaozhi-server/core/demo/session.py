"""A single, half-duplex public socket. Only the receiver changes protocol state."""

import asyncio
import json
import re
from collections import deque
from contextlib import aclosing, suppress
from datetime import datetime
from zoneinfo import ZoneInfo

from core.demo import IDENTITY, WS_PATH, headers_of, parse_object, private_logs
from core.demo.admission import Denied
from core.demo.budget import BudgetError
from core.demo.config import COMPLETION_LIMIT_S, FALLBACK, GOODBYE, PLAYBACK_LIMIT_S, WAKE_BUFFER_MS
from core.demo.humor_route import HumorRoute
from core.demo.providers import CompletionLength, Overloaded, UnsafeCompletion
from core.demo.turns import wants_sleep

DOWNLINK_MS = 60
RECOGNITION_TIMEOUT_S = 3
SLEEP_MARKER = "[[ALVÁS]]"
SLEEP_GOODBYE = "Rendben, pihenek. Szólj, ha kellek!"
WEEKDAYS = ("hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap")

EMOTIONS = {
    "😂": "funny", "😭": "crying", "😠": "angry", "😔": "sad", "😍": "loving",
    "😲": "surprised", "😱": "shocked", "🤔": "thinking", "😌": "relaxed",
    "😴": "sleepy", "😜": "silly", "🙄": "confused", "😶": "neutral", "🙂": "happy",
    "😆": "laughing", "😳": "embarrassed", "😉": "winking", "😎": "cool",
    "🤤": "delicious", "😘": "kissy", "😏": "confident",
}
MCP_REQUESTS = (
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "XiaozhiClient", "version": "1.0.0"}}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
)
MCP_RESULTS = (
    {"protocolVersion": "2024-11-05", "capabilities": {},
     "serverInfo": {"name": "MikrobiWeb", "version": "1.0.0"}},
    {"tools": []},
)


def valid_upgrade(request, service):
    if not service or request.path != WS_PATH:
        return False
    headers = {}
    for key, value in headers_of(request.headers):
        name = key.lower().replace("_", "-")
        if name in IDENTITY or name in headers:
            return False
        headers[name] = value
    try:
        service.check_enabled()
    except Denied:
        return False
    return (headers.get("origin") == service.settings.origin
            and headers.get("sec-fetch-site", "").lower() != "cross-site"
            and headers.get("upgrade", "").lower() == "websocket"
            and "upgrade" in {v.strip().lower() for v in headers.get("connection", "").split(",")})


def check_upgrade(ws, request, service):
    ws.demo_private = True
    if not valid_upgrade(request, service):
        return ws.respond(403, "Forbidden\n")
    # websockets 14 creates the assembler before process_request.
    ws.protocol.max_size = 4096
    # The parser closes oversized messages before recv() can validate them.
    # Map those failures on this protocol instance only.
    fail = ws.protocol.fail

    def fail_demo(code, reason=""):
        if code in (1002, 1007, 1009):
            return fail(4400, "protocol")
        return fail(code, reason)

    ws.protocol.fail = fail_demo
    ws.recv_messages.high, ws.recv_messages.low = 10, 2
    ws.close_timeout = 1
    return None


async def serve_demo(ws, service):
    marker = private_logs.set(True)
    try:
        if not valid_upgrade(ws.request, service):
            await ws.close(4403, "forbidden")
            return
        await DemoSession(service).run(ws)
    except Exception:
        with suppress(Exception):
            await ws.close(1011, "unavailable")
    finally:
        private_logs.reset(marker)


class Disconnected(Exception):
    pass


def _invalid():
    return Denied(4400, "protocol")


def _control(raw):
    if not isinstance(raw, str) or len(raw.encode()) > 4096:
        raise _invalid()
    try:
        msg = parse_object(raw)
    except (ValueError, RecursionError):
        raise _invalid() from None
    kind = msg.get("type")
    if (kind not in ("hello", "listen", "mcp") or msg.get("state") == "detect"
            or kind == "mcp" and (not isinstance(msg.get("payload"), dict) or "method" in msg["payload"])):
        raise Denied(4403, "forbidden")
    return msg


async def _cancel(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


_TRIM = r"*_~\u200d\ufe0f\u2600-\u27bf\U0001f000-\U0001faff"
_BOUNDARY = re.compile(rf"(?<=[.!?…])[{_TRIM}]*(?:\s+|$)")
_DECORATION = re.compile(rf"^[\s{_TRIM}]+|[\s{_TRIM}]+$")
_TOOL_MARKUP = re.compile(r'[<>{}\[\]\x60]|tools?/call|tool_calls?|function_call|\x00', re.I)


def _split(text, capped=False):
    """Return one complete sentence or a natural break in a long one."""
    match = _BOUNDARY.search(text)
    end = match.end() if match else 0
    if not capped and (match.start() if match else len(text)) >= 120:
        comma = text.rfind(",", 75, 120)
        cut = comma + 1 if comma >= 0 else text.rfind(" ", 1, 121)
        if cut > 0:
            end = cut
    return text[:end], text[end:].lstrip()


def _sentences(text):
    """Split fixed speech like a streamed reply, also pausing before a punchline."""
    for line in text.splitlines():
        pending = line.strip()
        while pending:
            part, pending = _split(pending)
            if not part:
                yield pending
                break
            yield part.rstrip()


class _Speech:
    """One reader and one synthesizer. Total queued text is bounded by reply_chars."""

    def __init__(self, *fixed):
        self.pending = asyncio.Queue()
        self.ready = asyncio.Event()
        self.fallback_released = asyncio.Event()
        self.spoken = []
        self.blocked = False
        self.sleep = False
        for sentence in fixed:
            self.add(sentence)
        if fixed:
            self.add(None)

    def add(self, sentence):
        self.pending.put_nowait(sentence)
        self.ready.set()
        if sentence is None:
            self.fallback_released.set()


class DemoSession:
    def __init__(self, service):
        self.service = service
        self.settings = service.settings
        self.clock = service.clock
        self.wall = service.wall
        self.lease = self.media = None
        self.dialogue = deque(maxlen=3)
        self.humor = HumorRoute(self.settings.reply_chars, self.clock)
        self.controls = deque()
        self.turns = 0
        self.speaking = self.closed = False
        self.inflight = 0
        self.inflight_until = 0

    async def run(self, ws):
        self.ws = ws
        service = self.service
        task = asyncio.current_task()
        service.sockets.add(task)
        code, reason = 1011, "unavailable"
        try:
            source = service.begin_hello(ws)
            try:
                hello = await self._before(self.clock() + self.settings.hello_s)
            finally:
                service.end_hello(source)
            self._hello(hello)
            self.deadline = self.lease.started + self.settings.session_s
            try:
                reason = await asyncio.wait_for(self._conversation(), self.settings.session_s)
            except asyncio.TimeoutError:
                reason = "time"
            code = 1000
            if reason != "sleep":
                with suppress(Exception):
                    await asyncio.wait_for(self._goodbye(), self.settings.goodbye_grace_s)
        except Denied as exc:
            code, reason = exc.status, exc.reason
        except Overloaded:
            code, reason = 4429, "overload"
        except Disconnected:
            code, reason = None, "disconnect"
        except Exception:
            code, reason = 1011, "unavailable"
        finally:
            try:
                await self.close(code, reason)
            finally:
                service.sockets.discard(task)

    async def close(self, code=1000, reason="disconnect"):
        if self.closed:
            return
        self.closed = True
        try:
            if self.media:
                self.media.close()
                self.media = None
            self.dialogue.clear()
            self.humor = None
            if code:
                with suppress(Exception):
                    await self.ws.close(code, reason)
        finally:
            if self.lease:
                await self.service.release(self.lease, reason)
                self.lease = None
            else:
                self.service.counts["denied", reason] += 1

    async def _send(self, kind, **fields):
        await self.ws.send(json.dumps(dict(type=kind, session_id=self.lease.session_id, **fields),
                                      ensure_ascii=False, separators=(",", ":")))

    async def _receive(self):
        while True:
            try:
                raw = await self.ws.recv()
            except Exception:
                raise Disconnected from None
            if not isinstance(raw, bytes):
                break
            if not 1 <= len(raw) <= 1275:
                raise _invalid()
            # Auto stop crosses audio already on the wire. Discard a bounded
            # tail without decoding it or carrying it into the next turn.
            if not self.inflight or self.clock() >= self.inflight_until:
                return raw
            self.inflight -= 1
        now = self.clock()
        while self.controls and self.controls[0] <= now - 1:
            self.controls.popleft()
        if len(self.controls) >= 10:
            raise Overloaded
        self.controls.append(now)
        return _control(raw)

    async def _before(self, deadline):
        try:
            return await asyncio.wait_for(self._receive(), deadline - self.clock())
        except asyncio.TimeoutError:
            raise _invalid() from None

    def _hello(self, msg):
        if not isinstance(msg, dict):
            raise _invalid()
        auth = msg.pop("auth", None)
        if not isinstance(auth, dict) or set(auth) != {"device_id", "client_id", "authorization"}:
            raise _invalid()
        bearer = auth["authorization"]
        if not isinstance(bearer, str) or not bearer.startswith("Bearer "):
            raise Denied(4401, "unauthorized")
        token = bearer[7:]
        with self.service.reserve_hello(token):
            self._validate_hello(msg)
            self.lease = self.service.claim(auth["device_id"], auth["client_id"], token)

    def _validate_hello(self, msg):
        audio = msg.pop("audio_params", None)
        if (msg != {"type": "hello", "version": 1, "transport": "websocket",
                    "features": {"mcp": True, "emoji": True}}
                or type(msg["version"]) is not int
                or not all(v is True for v in msg["features"].values())
                or not isinstance(audio, dict)):
            raise _invalid()
        self.frame_ms = audio.pop("frame_duration", None)
        if (self.frame_ms not in (20, 40, 60) or type(self.frame_ms) is not int
                or audio != {"format": "opus", "sample_rate": 16000, "channels": 1}
                or type(audio["sample_rate"]) is not int or type(audio["channels"]) is not int):
            raise _invalid()

    async def _conversation(self):
        await self._send("hello", version=1, transport="websocket",
                         audio_params={"format": "opus", "sample_rate": 24000, "channels": 1,
                                       "frame_duration": self.frame_ms})
        for payload in MCP_REQUESTS:
            await self.ws.send(json.dumps({"type": "mcp", "payload": payload}, separators=(",", ":")))
        until = self.clock() + 5
        for index, result in enumerate(MCP_RESULTS, 1):
            msg = await self._before(until)
            if (msg != {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": index, "result": result}}
                    or type(msg["payload"]["id"]) is not int):
                raise Denied(4403, "forbidden")
        self.media = self.service.providers()
        while self.clock() < self.deadline:
            try:
                msg = await asyncio.wait_for(self._receive(), self.settings.idle_s)
            except asyncio.TimeoutError:
                return "idle"
            if self.clock() >= self.deadline:
                return "time"
            auto = isinstance(msg, dict) and msg.get("mode") == "auto"
            if (msg != {"type": "listen", "state": "start", "session_id": self.lease.session_id,
                        "mode": "auto" if auto else "manual"} or auto and not self.settings.auto_vad):
                raise _invalid()
            try:
                hold = await self.service.begin_turn(self.lease)
            except BudgetError:
                return "budget"
            self.turns += 1
            self.inflight = 0
            reason = await self._listen(hold, auto)
            await self.service.end_turn(self.lease)
            if reason:
                return reason
            if self.turns >= self.settings.max_turns:
                return "turns"
        return "time"

    def _stop(self, msg):
        if msg != {"type": "listen", "state": "stop", "session_id": self.lease.session_id}:
            raise _invalid()

    async def _listen(self, hold, auto):
        start = self.clock()
        end = start + self.settings.utterance_s
        quiet = start + self.settings.listen_idle_s
        idle = start + self.settings.idle_s
        prebuffer = WAKE_BUFFER_MS // self.frame_ms if auto and self.turns == 1 else 0
        frames = 0
        max_frames = self.settings.utterance_s * 1000 // self.frame_ms
        recognizer = vad = None
        incoming = asyncio.create_task(self._receive())
        try:
            while True:
                if auto:
                    heard = recognizer and recognizer.heard.is_set()
                    deadline = min(end, idle) if heard else min(end, idle, quiet)
                else:
                    deadline = end if frames else min(end, start + 2)
                watched = {incoming, vad} if vad else {incoming}
                done, _ = await asyncio.wait(watched, timeout=deadline - self.clock(),
                                             return_when=asyncio.FIRST_COMPLETED)
                if incoming in done and isinstance(incoming.result(), dict):
                    if auto:
                        raise _invalid()
                    self._stop(incoming.result())
                    break
                now = self.clock()
                if auto:
                    silent = now >= quiet and (not recognizer or not recognizer.heard.is_set())
                    if silent or now >= idle or now >= end or vad in done:
                        await _cancel(incoming)
                        self.inflight = max(0, prebuffer - frames) + 4 + 1000 // self.frame_ms
                        self.inflight_until = now + 1
                        await self._send("listen", state="stop")
                        if silent:
                            return "sleep"
                        if now >= idle:
                            return "idle"
                        break
                    if not done:  # Speech began while waiting for the silence deadline.
                        continue
                elif not done or now >= end:
                    if not frames and deadline < end:
                        raise _invalid()
                    await self._send("listen", state="stop")
                    until = self.clock() + 1
                    # A stop already on the wire is the acknowledgement.
                    while True:
                        try:
                            msg = await asyncio.wait_for(incoming, until - self.clock())
                        except asyncio.TimeoutError:
                            raise _invalid() from None
                        if isinstance(msg, dict):
                            self._stop(msg)
                            break
                        incoming = asyncio.create_task(self._receive())
                    break
                idle = now + self.settings.idle_s
                if frames + 1 > prebuffer + 4 + (now - start) * 1000 / self.frame_ms:
                    raise Overloaded
                packet = incoming.result()
                samples = self.frame_ms * 16
                try:
                    pcm = self.media.decode(packet, samples)
                except Exception:
                    raise _invalid() from None
                if len(pcm) != samples * 2:
                    raise _invalid()
                if recognizer is None:
                    recognizer = self.media.recognize(auto, prebuffer)
                    if auto:
                        vad = asyncio.create_task(recognizer.auto_stop.wait())
                recognizer.write(pcm)
                frames += 1
                hold.used = hold.used._replace(stt_ms=frames * self.frame_ms)
                incoming = asyncio.create_task(self._receive())
                if frames == max_frames:
                    end = now
            return await self._process(hold, recognizer)
        finally:
            try:
                if recognizer:
                    await recognizer.close()
            finally:
                await _cancel(incoming, *([vad] if vad else []))

    async def _process(self, hold, recognizer):
        # Keep watching the wire during slow calls and playback. No buffered
        # input from this interval may become a new turn when playback ends.
        incoming = asyncio.create_task(self._receive())
        reply = asyncio.create_task(self._reply(hold, recognizer))
        try:
            done, _ = await asyncio.wait({incoming, reply}, return_when=asyncio.FIRST_COMPLETED)
            if incoming in done:
                incoming.result()
                raise _invalid()
            reason = reply.result()
        finally:
            await _cancel(incoming, reply)
        if self.speaking:
            await self._send("tts", state="stop")
            self.speaking = False
        else:
            await self._send("llm", text="", emotion="dont_understand")
        return reason

    def _messages(self, text, context=""):
        now = datetime.fromtimestamp(self.wall(), ZoneInfo("Europe/Budapest"))
        system = (f"{self.settings.prompt}\n\n<context>\n"
                  f"- Current time: {now:%H:%M}\n"
                  f"- Today: {now:%Y-%m-%d} ({WEEKDAYS[now.weekday()]})\n"
                  "- Location: Hungary\n</context>") + (f"\n{context}" if context else "")
        while True:
            messages = [{"role": "system", "content": system}]
            for question, answer in self.dialogue:
                messages.extend([{"role": "user", "content": question},
                                 {"role": "assistant", "content": answer}])
            messages.append({"role": "user", "content": text})
            if sum(len(m["content"].encode()) for m in messages) <= self.settings.input_bytes:
                return messages
            if self.dialogue:
                self.dialogue.popleft()
            elif context:
                return self._messages(text)  # A tight limit must not close the socket mid-riddle.
            else:
                raise _invalid()

    async def _reply(self, hold, recognizer):
        if not recognizer:
            return
        try:
            result = await asyncio.wait_for(recognizer.finish(), RECOGNITION_TIMEOUT_S)
            text = result.replace(SLEEP_MARKER, "").strip()
            if not text:
                return
            exit_requested = wants_sleep(text, bool(self.dialogue or self.humor.last))
            messages = self._messages(text)
            await self._send("stt", text=text.strip(" .!?,…"))
            await self._send("tts", state="start")
            self.speaking = True
            if exit_requested:
                await self._send("llm", text="😴", emotion="sleepy")
                await self._play_reply(hold, _Speech(SLEEP_GOODBYE))
                return "sleep"
            # Local replies use a daily turn too. Only dispatching a completion risks tokens.
            hold.used = hold.used._replace(llm_turns=1)
            routed = self.humor.reply(text)
            if routed:
                emoji, answer = routed
                await self._send("llm", text=emoji, emotion=EMOTIONS[emoji])
                speech = _Speech(*_sentences(answer))
                await self._play_reply(hold, speech)
            else:
                if self.humor.context:
                    # Rebuild so the extra context stays within the input limit.
                    messages = self._messages(text, self.humor.context)
                speech = await self._stream_reply(hold, messages)
                self.humor.judged(" ".join(speech.spoken))
            # Keep the entire riddle, including a fallback, solve or reveal, off the gateway.
            if speech.spoken and (not routed or not self.humor.is_riddle_reply):
                self.dialogue.append((text, " ".join(speech.spoken)))
            if speech.sleep:
                return "sleep"
        except asyncio.TimeoutError:
            raise RuntimeError from None

    async def _stream_reply(self, hold, messages):
        hold.used = hold.used._replace(llm_tokens=hold.limit.llm_tokens)
        speech = _Speech()
        reader = asyncio.create_task(self._read_reply(hold, messages, speech))
        player = asyncio.create_task(self._play_reply(hold, speech))
        try:
            await asyncio.gather(reader, player)
        except UnsafeCompletion:
            # The reader closed before any audio. Discard any queued PCM.
            await _cancel(player)
            speech = _Speech(*_sentences(FALLBACK))
            await self._play_reply(hold, speech)
            self.humor.pending = "get_riddle"
        finally:
            await _cancel(reader, player)
        return speech

    async def _read_reply(self, hold, messages, speech):
        async def report_usage(tokens):
            await self.service.report_tokens(hold, tokens)

        start = self.clock()
        remaining = self.settings.reply_chars
        pending = ""
        marker = ""
        emotion_sent = False
        truncated = False
        try:
            async with aclosing(self.media.complete(messages, report_usage)) as stream:
                while remaining:
                    deadline = start + (COMPLETION_LIMIT_S if emotion_sent else 8)
                    try:
                        delta = await asyncio.wait_for(anext(stream), deadline - self.clock())
                    except StopAsyncIteration:
                        break
                    except CompletionLength:
                        truncated = True
                        break
                    if not isinstance(delta, str):
                        raise UnsafeCompletion
                    delta = delta[:remaining]
                    remaining -= len(delta)
                    if not emotion_sent and delta.strip():
                        first = delta.lstrip()[0]
                        emoji = first if first in EMOTIONS else "🙂"
                        await self._send("llm", text=emoji, emotion=EMOTIONS[emoji])
                        emotion_sent = True
                    # Hold a possible terminal marker across SSE boundaries.
                    # Every other bracket still fails the tool markup check.
                    content, bracket, suffix = (marker + delta).partition("[")
                    marker = bracket + suffix
                    if marker and not (SLEEP_MARKER.startswith(marker) or marker.rstrip() == SLEEP_MARKER):
                        raise UnsafeCompletion
                    pending += content
                    if _TOOL_MARKUP.search(pending):
                        raise UnsafeCompletion
                    while pending:
                        part, pending = _split(pending, capped=not remaining)
                        if not part:
                            break
                        sentence = _DECORATION.sub("", part)
                        if sentence:
                            speech.add(sentence)
            # At the cap discard an unfinished tail and close the HTTP stream
            # immediately, even when the gateway hasn't sent its usage event.
            if marker and marker.rstrip() != SLEEP_MARKER and not truncated:
                raise UnsafeCompletion
            speech.sleep = marker.rstrip() == SLEEP_MARKER
            tail = _DECORATION.sub("", pending)
            if remaining and tail and not truncated:
                speech.add(tail)
            if speech.sleep and not speech.ready.is_set():
                speech.add(SLEEP_GOODBYE)
            if not speech.ready.is_set() and not truncated:
                raise UnsafeCompletion
        except UnsafeCompletion:
            speech.blocked = True
            if not emotion_sent:
                await self._send("llm", text="🙂", emotion="happy")
            if not speech.spoken:
                raise
        speech.add(None)

    async def _play_reply(self, hold, speech):
        await speech.ready.wait()
        await asyncio.wait_for(self._play(hold, speech), PLAYBACK_LIMIT_S)

    async def _produce(self, hold, speech, queue):
        # A single producer starts the next synthesis while the previous
        # sentence drains. It can get at most one second ahead of playback.
        try:
            while sentence := await speech.pending.get():
                # Until the first audio is sent or generation ends, a tool
                # delta could still require a separately billed fallback.
                chars = hold.used.tts_chars + len(sentence)
                if chars + len(FALLBACK) > hold.limit.tts_chars:
                    await speech.fallback_released.wait()
                if speech.blocked:
                    break
                if chars > hold.limit.tts_chars:
                    raise RuntimeError
                hold.used = hold.used._replace(tts_chars=chars)
                caption = sentence
                buffer = bytearray()
                async with aclosing(self.media.synthesize(sentence)) as stream:
                    async for chunk in stream:
                        buffer.extend(chunk)
                        while len(buffer) >= 2880:
                            await queue.put((caption, bytes(buffer[:2880])))
                            caption = None
                            del buffer[:2880]
                if len(buffer) % 2 or (not buffer and caption):
                    raise RuntimeError
                if buffer:
                    await queue.put((caption, bytes(buffer).ljust(2880, b"\0")))
            await queue.put(None)
        except Exception:
            await queue.put(False)

    async def _play(self, hold, speech, goodbye=False):
        queue = asyncio.Queue(16)
        producer = asyncio.create_task(self._produce(hold, speech, queue))
        try:
            start = None
            count = 0
            while True:
                # The next sentence may still be arriving from the gateway.
                item = await asyncio.wait_for(queue.get(), 5 if count == 0 else None)
                if item is None:
                    break
                if not item or count >= PLAYBACK_LIMIT_S * 1000 // DOWNLINK_MS:
                    raise RuntimeError
                caption, pcm = item
                if start is None:
                    start = self.clock()
                if count >= 2:
                    await asyncio.sleep(max(0, start + (count - 1) * DOWNLINK_MS / 1000 - self.clock()))
                if caption and speech.blocked:
                    break
                if caption and not goodbye:
                    await self._send("tts", state="sentence_start", text=caption)
                await self.ws.send(self.media.encode(pcm))
                if caption:
                    speech.spoken.append(caption)
                    speech.fallback_released.set()
                count += 1
        finally:
            await _cancel(producer)

    async def _goodbye(self):
        if self.speaking:
            await self._send("tts", state="stop")
            self.speaking = False
        await self._send("tts", state="start")
        await self._send("tts", state="sentence_start", text=GOODBYE)
        with suppress(Exception):
            # Keep the stop notification inside the outer grace deadline even
            # when synthesis never yields audio.
            await asyncio.wait_for(self._play(self.lease.goodbye, _Speech(GOODBYE), goodbye=True),
                                   self.settings.goodbye_grace_s - 0.1)
        await self._send("tts", state="stop")
