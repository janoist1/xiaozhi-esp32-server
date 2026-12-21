"""A single, half-duplex public socket. Only the receiver changes protocol state."""

import asyncio
import json
import re
from collections import deque
from contextlib import aclosing, suppress

from core.demo import IDENTITY, WS_PATH, headers_of, parse_object, private_logs
from core.demo.admission import Denied
from core.demo.budget import BudgetError
from core.demo.config import FALLBACK, GOODBYE
from core.demo.providers import Overloaded, completion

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


class DemoSession:
    def __init__(self, service):
        self.service = service
        self.settings = service.settings
        self.clock = service.clock
        self.lease = self.media = None
        self.dialogue = deque(maxlen=3)
        self.controls = deque()
        self.turns = 0
        self.speaking = self.closed = False

    async def run(self, ws):
        self.ws = ws
        service = self.service
        if service.unverified >= 2 * self.settings.max_sessions:
            service.counts["denied", "overload"] += 1
            await ws.close(4429, "overload")
            return
        task = asyncio.current_task()
        service.sockets.add(task)
        code, reason = 1011, "unavailable"
        try:
            service.unverified += 1
            try:
                await self._hello()
            finally:
                service.unverified -= 1
            self.deadline = self.lease.started + self.settings.session_s
            try:
                reason = await asyncio.wait_for(self._conversation(), self.settings.session_s)
            except asyncio.TimeoutError:
                reason = "time"
            code = 1000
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
            if code:
                with suppress(Exception):
                    await self.ws.close(code, reason)
        finally:
            if self.lease:
                self.service.release(self.lease, reason)
                self.lease = None
            else:
                self.service.counts["denied", reason] += 1

    async def _send(self, kind, **fields):
        await self.ws.send(json.dumps(dict(type=kind, session_id=self.lease.session_id, **fields),
                                      ensure_ascii=False, separators=(",", ":")))

    async def _receive(self):
        try:
            raw = await self.ws.recv()
        except Exception:
            raise Disconnected from None
        if isinstance(raw, bytes):
            if not 1 <= len(raw) <= 1275:
                raise _invalid()
            return raw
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

    async def _hello(self):
        msg = await self._before(self.clock() + self.settings.hello_s)
        if not isinstance(msg, dict):
            raise _invalid()
        auth = msg.pop("auth", None)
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
        if not isinstance(auth, dict) or set(auth) != {"device_id", "client_id", "authorization"}:
            raise _invalid()
        bearer = auth["authorization"]
        if not isinstance(bearer, str) or not bearer.startswith("Bearer "):
            raise Denied(4401, "unauthorized")
        self.lease = self.service.claim(auth["device_id"], auth["client_id"], bearer[7:])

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
                hold = self.service.begin_turn(self.lease)
            except BudgetError:
                return "budget"
            self.turns += 1
            await self._listen(hold, auto)
            self.service.end_turn(self.lease)
            if self.turns >= self.settings.max_turns:
                return "turns"
        return "time"

    def _stop(self, msg):
        if msg != {"type": "listen", "state": "stop", "session_id": self.lease.session_id}:
            raise _invalid()

    async def _listen(self, hold, auto):
        start = self.clock()
        end = start + self.settings.utterance_s
        frames = 0
        max_frames = self.settings.utterance_s * 1000 // self.frame_ms
        recognizer = vad = None
        incoming = asyncio.create_task(self._receive())
        try:
            while True:
                deadline = end if frames else min(end, start + 2)
                watched = {incoming, vad} if vad else {incoming}
                done, _ = await asyncio.wait(watched, timeout=deadline - self.clock(),
                                             return_when=asyncio.FIRST_COMPLETED)
                if incoming in done and isinstance(incoming.result(), dict):
                    self._stop(incoming.result())
                    break
                if not done and not frames and deadline < end:
                    raise _invalid()
                now = self.clock()
                if now >= end or not done or vad in done:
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
                if frames + 1 > 4 + (now - start) * 1000 / self.frame_ms:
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
                    recognizer = self.media.recognize(auto)
                    if auto:
                        vad = asyncio.create_task(recognizer.auto_stop.wait())
                recognizer.write(pcm)
                frames += 1
                hold.used = hold.used._replace(stt_ms=frames * self.frame_ms)
                incoming = asyncio.create_task(self._receive())
                if frames == max_frames:
                    end = now
            await self._process(hold, recognizer)
        finally:
            if recognizer:
                recognizer.close()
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
            reply.result()
        finally:
            await _cancel(incoming, reply)
        if self.speaking:
            await self._send("tts", state="stop")
            self.speaking = False
        else:
            await self._send("llm", text="", emotion="dont_understand")

    def _messages(self, text):
        while True:
            messages = [{"role": "system", "content": self.settings.prompt}]
            for question, answer in self.dialogue:
                messages.extend([{"role": "user", "content": question},
                                 {"role": "assistant", "content": answer}])
            messages.append({"role": "user", "content": text})
            if sum(len(m["content"].encode()) for m in messages) <= self.settings.input_bytes:
                return messages
            if not self.dialogue:
                raise _invalid()
            self.dialogue.popleft()

    async def _reply(self, hold, recognizer):
        if not recognizer:
            return
        try:
            text = (await asyncio.wait_for(recognizer.finish(), 3)).strip()
            if not text:
                return
            messages = self._messages(text)
            await self._send("stt", text=text.strip(" .!?,…"))
            await self._send("tts", state="start")
            self.speaking = True
            hold.used = hold.used._replace(llm_turns=1, llm_tokens=hold.limit.llm_tokens)
            result = await asyncio.wait_for(self.media.complete(messages), 12)
            answer, tokens = completion(result, self.settings.reply_chars)
            if tokens is not None:
                self.service.budget.report_tokens(hold, tokens)
            emoji = answer[0] if answer[0] in EMOTIONS else "🙂"
            answer = answer.removeprefix(emoji).strip() or FALLBACK
            await self._send("llm", text=emoji, emotion=EMOTIONS[emoji])
            sentences = re.split(r"(?<=[.!?…])\s+", answer)
            await asyncio.wait_for(self._play(hold, sentences), 20)
            self.dialogue.append((text, answer))
        except asyncio.TimeoutError:
            raise RuntimeError from None

    async def _produce(self, hold, sentences, queue):
        # A single producer starts the next synthesis while the previous
        # sentence drains. It can get at most one second ahead of playback.
        try:
            for sentence in sentences:
                hold.used = hold.used._replace(tts_chars=hold.used.tts_chars + len(sentence))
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

    async def _play(self, hold, sentences, goodbye=False):
        queue = asyncio.Queue(16)
        producer = asyncio.create_task(self._produce(hold, sentences, queue))
        try:
            start = None
            count = 0
            while True:
                item = await asyncio.wait_for(queue.get(), 5)
                if item is None:
                    break
                if not item or count >= 333:
                    raise RuntimeError
                caption, pcm = item
                if start is None:
                    start = self.clock()
                if count >= 2:
                    await asyncio.sleep(max(0, start + (count - 1) * 0.06 - self.clock()))
                if caption and not goodbye:
                    await self._send("tts", state="sentence_start", text=caption)
                await self.ws.send(self.media.encode(pcm))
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
            await asyncio.wait_for(self._play(self.lease.goodbye, [GOODBYE], goodbye=True),
                                   self.settings.goodbye_grace_s - 0.1)
        await self._send("tts", state="stop")
