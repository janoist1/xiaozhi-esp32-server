"""The simulated robot (WebSocket protocol, device tools) and the board viewer that watches its page."""
import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import websockets

from core.board.validation import Scene

from .isolated_server import speech_frames

DEVICE = "02:00:00:00:00:01"
FRAME_S = 0.06  # one downlink packet
SILENT_BYTES = 1920  # the same time of the microphone, 16 kHz
TOOLS = json.loads((Path(__file__).parent / "device_tools.json").read_text(encoding="utf-8"))
RESULTS = {  # What the fake device answers. Everything else just succeeds.
    "self.bag.status": "Még egy táskát sem ismerek. Kapcsold be, és megkeresem (self.bag.scan).",
    "self.bag.scan": "Nem látok bekapcsolt táskát. Kapcsold be, és hozd közelebb hozzám!",
    "self.get_device_status": '{"audio_speaker": {"volume": 70}, "screen": {"brightness": 75, "theme": "dark"}, "battery": {"level": 80}}',
}


@dataclass
class Turn:
    said: str
    sentences: list = field(default_factory=list)
    device_calls: list = field(default_factory=list)
    frames: list = field(default_factory=list)   # [(seconds of speech played so far, scene items)]
    first_s: float | None = None                 # end of the child's sentence -> first spoken sentence
    total_s: float = 0.0
    speech_s: float = 0.0                        # how long the real robot would talk
    row: dict = field(default_factory=dict)      # the server's own history entry
    press: int = 0                               # the child presses the button when so many sentences have begun

    @property
    def filler(self):
        return bool(self.row.get("flags", {}).get("filler"))

    @property
    def reply(self):
        return " ".join(self.sentences)


class Closed(Exception):
    """The server ended the conversation, as it does after a goodbye."""


class Robot:
    def __init__(self, url, bags=None, answers=None):
        self.url, self.bags, self.answers = url, bags, {**RESULTS, **(answers or {})}
        self.ws = None
        self.turn = Turn("")
        self.started = 0.0

    async def connect(self):
        self.ws = await websockets.connect(self.url, additional_headers={
            "device-id": DEVICE, "client-id": "scenario", "protocol-version": "1"}, max_size=None)
        await self._send(type="hello", version=1, transport="websocket", features={"mcp": True},
                         audio_params={"format": "pcm", "sample_rate": 16000, "channels": 1, "frame_duration": 60})
        # Ready when the server has asked for the tools and stops talking to us for a moment.
        listed = False
        while True:
            try:
                message = json.loads(await asyncio.wait_for(self.ws.recv(), 1.0 if listed else 20))
            except asyncio.TimeoutError:
                if not listed:
                    raise RuntimeError("the server never asked for the device tools") from None
                break
            listed |= await self._device(message)

    async def close(self):
        if self.ws:
            await self.ws.close()
            self.ws = None

    def _answer(self, name, arguments):
        """{without: argument, text: ...} answers so only when this argument is missing."""
        answer = self.answers.get(name, "true")
        return answer if isinstance(answer, str) else "true" if arguments.get(answer["without"]) else answer["text"]

    async def _send(self, **message):
        await self.ws.send(json.dumps(message, ensure_ascii=False))

    async def _device(self, message):
        """Answer a request for a device tool. True after the list of tools was sent."""
        if message.get("type") != "mcp":
            return False
        request = message["payload"]
        method, params = request.get("method"), request.get("params") or {}
        if "id" not in request:
            return False
        if method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name, arguments = params["name"], params.get("arguments") or {}
            self.turn.device_calls.append((name, arguments))
            said = self.bags.robot(name, arguments) if self.bags else None
            result = {"content": [{"type": "text", "text": said or self._answer(name, arguments)}], "isError": False}
        else:
            result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "scenario-robot", "version": "1"}}
        await self._send(type="mcp", payload={"jsonrpc": "2.0", "id": request["id"], "result": result})
        return method == "tools/list"

    async def say(self, text, timeout, press=0, meanwhile=""):
        """Speak one sentence and listen until the robot would open its microphone again."""
        if self.ws is None:
            await self.connect()
        turn = self.turn = Turn(text, press=press)
        try:
            await self._send(type="listen", state="start", mode="auto")
            for frame in speech_frames(f"{text}\n{meanwhile}" if meanwhile else text):
                await self.ws.send(frame)
            self.started = time.monotonic()
            await asyncio.wait_for(self._listen(turn), timeout)
        except websockets.ConnectionClosed:
            self.ws = None
            if not turn.sentences:
                raise Closed from None
        turn.total_s = time.monotonic() - self.started
        return turn

    async def wait(self, seconds=5):
        """Listen in silence. The turn has what the robot says by itself, if anything."""
        turn = self.turn
        self.started = time.monotonic()
        await self._send(type="listen", state="start", mode="auto")
        listening = asyncio.create_task(self._listen(turn))
        while not listening.done() and (turn.sentences or time.monotonic() - self.started < seconds):
            if not turn.sentences:  # While it speaks, the robot sends nothing.
                await self.ws.send(bytes(SILENT_BYTES))
            await asyncio.wait([listening], timeout=FRAME_S)
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
        turn.total_s = time.monotonic() - self.started
        return turn

    async def _listen(self, turn):
        speaking = False
        while True:
            data = await self.ws.recv()
            if isinstance(data, bytes):
                turn.speech_s += FRAME_S
                continue
            message = json.loads(data)
            await self._device(message)
            if message.get("type") != "tts":
                continue
            if message["state"] == "start":
                speaking = True
            elif message["state"] == "sentence_start":
                if turn.first_s is None:
                    turn.first_s = time.monotonic() - self.started
                turn.sentences.append(message.get("text", ""))
                if len(turn.sentences) == turn.press:
                    await self._send(type="abort")
            elif message["state"] == "stop" and speaking:
                return


class BoardViewer:
    """Keeps the scene exactly as the page would, with the server's own rules for applying operations."""

    def __init__(self, url, robot):
        self.url, self.robot = url, robot
        self.scene = Scene()
        self.task = self.ws = None

    async def open(self):
        ws = self.ws = await websockets.connect(self.url.replace("http:", "ws:") + "/live")
        await ws.send('{"v":1,"resume":0}')
        self.task = asyncio.create_task(self._watch(ws))

    async def _watch(self, ws):
        async with ws:
            async for data in ws:
                frame = json.loads(data)
                # Which pictures a drawing or a text gets is added after the server's own check.
                self.scene = self.scene.apply([{key: value for key, value in op.items() if key not in ("stage", "art")} for op in frame["ops"]])
                self.robot.turn.frames.append((round(self.robot.turn.speech_s, 1), self.items()))
                await ws.send(json.dumps({"v": 1, "ack": frame["seq"]}))

    async def seen(self, yes):
        """The page came into sight or went out of it, as the page sends it."""
        await self.ws.send(json.dumps({"v": 1, "seen": int(yes)}))

    async def tap(self, uci, n, pos):
        """A move in the game of chess on the board, as the page sends it."""
        await self.ws.send(json.dumps({"v": 1, "tap": uci, "n": n, "pos": pos}, separators=(",", ":")))

    def items(self):
        return [dict(item) for item in self.scene.items.values()]

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
