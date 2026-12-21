"""Offline demo fixtures. Only the ledger uses a real (temporary) backing store."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module


def response(data=None, *, status=200, headers=None, **kwargs):
    return NS(data=data, status=status, headers=headers or {}, force_close=Mock(), **kwargs)


web = NS(json_response=response, Response=response, AccessLogger=object, middleware=lambda fn: fn)
common = load_module("demo_init", "core.demo")
config = load_module("demo_config", "core.demo.config")
budget = load_module("demo_budget", "core.demo.budget")
admission = load_module("demo_admission", "core.demo.admission")
turns = load_module("demo_turns", "core.demo.turns")
worker = load_module("demo_speech_worker", "core.demo.speech_worker")
providers = load_module("demo_providers", "core.demo.providers")
session = load_module("demo_session", "core.demo.session")
with patch.dict(sys.modules, {"aiohttp": NS(web=web)}):
    handler = load_module("demo_handler", "a1_demo_handler")


def profile(**options):
    return {
        "demo": {"enabled": True, **options}, "server": {"auth": {"enabled": True, "known_devices_file": "unused"}},
        "selected_module": {"ASR": "asr", "TTS": "tts", "LLM": "chat"},
        "ASR": {"asr": {"type": "azure_stream", "api_key": "fake", "region": "test"}},
        "TTS": {"tts": {"type": "azure", "api_key": "fake", "region": "test"}},
        "LLM": {"chat": {"type": "openai", "base_url": "http://example.invalid/v1",
                         "model_name": "test", "api_key": "fake"}},
    }


class Clock:
    def __init__(self):
        self.now = 1767225600

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def hello(mint, ms):
    return {"type": "hello", "version": 1, "transport": "websocket",
            "features": {"mcp": True, "emoji": True},
            "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": ms},
            "auth": {"device_id": mint["device_id"], "client_id": mint["client_id"],
                     "authorization": "Bearer " + mint["websocket"]["token"]}}


class Socket:
    def __init__(self, service, ms, mint, peer):
        self.remote_address = (peer, 4567)
        self.request = NS(path=common.WS_PATH, headers={
            "origin": service.settings.origin, "upgrade": "websocket", "connection": "Upgrade"})
        self.protocol = NS(fail=Mock())
        self.recv_messages = NS()
        self.mint = mint
        self.hello = hello(self.mint, ms)
        self.inbox = asyncio.Queue()
        self.out = []
        self.ready = asyncio.Event()
        self.started = asyncio.Event()
        self.closed = None
        self.sid = None
        self.on_send = None
        self.mcp = [{"type": "mcp", "payload": {"jsonrpc": "2.0", "id": i, "result": result}}
                    for i, result in enumerate(session.MCP_RESULTS, 1)]

    def push(self, *frames):
        for frame in frames:
            self.inbox.put_nowait(json.dumps(frame) if isinstance(frame, dict) else frame)

    def start(self, mode="manual"):
        return {"type": "listen", "state": "start", "mode": mode, "session_id": self.sid}

    def stop(self):
        return {"type": "listen", "state": "stop", "session_id": self.sid}

    def turn(self, *frames):
        self.push(self.start(), *frames, self.stop())

    async def recv(self):
        value = await self.inbox.get()
        if isinstance(value, Exception):
            raise value
        return value

    async def send(self, raw):
        if isinstance(raw, bytes):
            self.out.append(raw)
            return
        msg = json.loads(raw)
        self.out.append(msg)
        if msg["type"] == "hello":
            self.sid = msg["session_id"]
            self.started.set()
        if msg["type"] == "mcp" and msg["payload"]["id"] == 2:
            self.push(*self.mcp)
            self.ready.set()
        if self.on_send:
            self.on_send(self, msg)

    async def close(self, code, reason):
        self.closed = (code, reason)

    def respond(self, status, text):
        return status


class Recognition:
    def __init__(self, media):
        self.media = media
        self.auto_stop = asyncio.Event()
        self.heard = asyncio.Event()
        self.timing = turns.TurnEnd()
        self.closed = False

    def write(self, pcm):
        self.media.samples.append(len(pcm) // 2)
        voice = any(pcm)
        if self.timing.advance(len(pcm) // 32, voice):
            self.auto_stop.set()
        if voice:
            self.heard.set()
            self.timing.update(self.media.text, self.timing.elapsed)

    async def finish(self):
        return self.media.text

    async def close(self):
        self.closed = True


class Media:
    def __init__(self):
        self.text = "Mesélj!"
        self.deltas = ["🙂", " Szia!", " Hogy vagy?"]
        self.tokens = 48
        self.stream_closed = False
        self.samples, self.messages, self.spoken, self.encoded = [], [], [], []
        self.closed = False

    def recognize(self, auto, prebuffer=0):
        self.recognition = Recognition(self)
        return self.recognition

    def decode(self, packet, samples):
        if packet == b"silence":
            return bytes(2 * samples)
        return b"\x01\x00" * samples if packet == b"packet" else b"bad"

    def encode(self, pcm):
        self.encoded.append(len(pcm))
        return b"opus"

    async def complete(self, messages, report_usage):
        self.messages.append(messages)
        self.stream_closed = False
        try:
            for delta in self.deltas:
                if isinstance(delta, Exception):
                    raise delta
                if isinstance(delta, asyncio.Event):
                    await delta.wait()
                else:
                    yield delta
            if self.tokens is not None:
                await report_usage(self.tokens)
        finally:
            self.stream_closed = True

    async def synthesize(self, text):
        self.spoken.append(text)
        yield b"\x01\x00"

    def close(self):
        self.closed = True


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "usage.sqlite3"
        self.clock = Clock()
        self.media = Media()
        self.setup_service()

    def setup_service(self, **options):
        self.settings = config.DemoSettings.from_config(profile(**options))
        self.ledger = budget.DailyBudget(self.settings, self.path, self.clock)
        self.service = admission.DemoAdmission(self.settings, self.ledger, clock=self.clock,
                                               wall=self.clock, providers=Mock(
                                                   side_effect=lambda: self.media, close=AsyncMock()))

    async def socket(self, ms=60, mint=None, peer=None):
        peer = peer or f"192.0.2.{len(self.service.pending) + 1}"
        mint = mint or await self.service.mint(self.service.source_key(peer, {}))
        return Socket(self.service, ms, mint, peer)

    async def drive(self, script, ws=None):
        ws = ws or await self.socket()
        ws.push(ws.hello)
        def run_script(sock, msg):
            if msg["type"] == "mcp" and msg["payload"]["id"] == 2:
                script(sock)
        ws.on_send = run_script
        await asyncio.wait_for(session.DemoSession(self.service).run(ws), 1)
        self.assertFalse(self.service.active or self.service.unverified or self.service.sockets)
        return ws
