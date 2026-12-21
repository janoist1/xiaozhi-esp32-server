"""Pair the standalone client with real demo sessions over in-memory transports."""

import asyncio
import io
import sys
import wave
from contextlib import asynccontextmanager, redirect_stdout
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")
tool = load_module("web_demo_e2e", "a1_client")


class Client(f.Case):
    async def test_three_tabs(self):
        await self.exercise("manual", 1)

    async def test_auto_two_questions_then_sleep(self):
        await self.exercise("auto", 3)

    async def exercise(self, mode, turns):
        class Media(f.Media):
            def decode(self, packet, samples):
                if packet != b"silence":
                    self.text = {1: "Mesélj!", 2: "Mi történt?", 3: "Aludj!"}[packet[0]]
                    packet = b"packet"
                return super().decode(packet, samples)

        self.service.providers = Media
        handler = f.handler.DemoHandler(self.service)
        origin = self.settings.origin
        issued = []

        @asynccontextmanager
        async def post(url, headers, json, allow_redirects):
            self.assertEqual((url, headers, json, allow_redirects),
                             (origin + f.common.MINT_PATH, {"Origin": origin}, {}, False))
            req = NS(headers=headers, content=NS(read=AsyncMock(side_effect=[b"{}", b""])),
                     content_type="application/json", content_length=2, query_string="", remote="192.0.2.1")
            result = await handler.handle_post(req)
            if result.status == 201:
                issued.append(result.data["websocket"]["token"])
            yield NS(status=result.status, json=AsyncMock(return_value=result.data))

        @asynccontextmanager
        async def client(**kwargs):
            yield NS(post=post)

        @asynccontextmanager
        async def connect(url, **kwargs):
            self.assertEqual(url, "wss://mikrobi.istvan.io" + f.common.WS_PATH)
            self.assertEqual(kwargs["origin"], origin)
            up, down, closed = asyncio.Queue(maxsize=4), asyncio.Queue(), asyncio.Event()
            public = NS(send=up.put, recv=down.get, wait_closed=closed.wait, close_code=None)
            async def close(code, reason):
                public.close_code = code
                public.close_reason = reason
                closed.set()
            async def receive():
                msg = await up.get()
                if msg is None:
                    raise ConnectionError
                if isinstance(msg, bytes):
                    self.clock.advance(0.02)
                return msg
            server = NS(send=down.put, recv=receive, close=close, remote_address=("192.0.2.1", 1234),
                        request=NS(headers={"Origin": origin}))
            task = asyncio.create_task(f.session.DemoSession(self.service).run(server))
            try:
                yield public
            finally:
                if not closed.is_set():
                    await up.put(None)
                await task

        async def pace(_):
            await asyncio.sleep(0)

        def encode(frame, samples):
            return frame[:1] if any(frame) else b"silence"

        fake = {
            "aiohttp": NS(ClientSession=client, DummyCookieJar=Mock(), ClientTimeout=Mock()),
            "websockets.asyncio.client": NS(connect=connect),
            "opuslib_next": NS(APPLICATION_AUDIO=0, Encoder=Mock(return_value=NS(encode=encode)),
                               Decoder=Mock(return_value=NS(decode=lambda *_: bytes(2880)))),
        }
        clips = [self.path.with_name(f"input-{i}.wav") for i in range(turns)]
        args = NS(wav=clips, mode=mode, expect_sleep=None,
                  sessions=3, cap=3, origin=origin, base=origin,
                  ws_base=None, frame_ms=20, save=self.path.with_name("output.wav"))
        for sample, clip in enumerate(clips, 1):
            with wave.open(str(clip), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                stream.writeframes(bytes([sample, 0]) * 320)
        logs = io.StringIO()
        with patch.dict(sys.modules, fake), redirect_stdout(logs), patch.object(
                tool, "asyncio", NS(**{**vars(asyncio), "sleep": pace})):
            await asyncio.wait_for(tool.run(args), 2)
        with wave.open(str(args.save), "rb") as output:
            self.assertEqual((output.getframerate(), output.getnframes()), (24000, 2880))
        self.assertIn("Capacity check passed", logs.getvalue())
        self.assertIn("forged-call rejection", logs.getvalue())
        if mode == "auto":
            self.assertIn("sleep after goodbye", logs.getvalue())
            for index in (1, 2):
                heard = [line.split("  ", 1)[1] for line in logs.getvalue().splitlines()
                         if line.startswith(f"[{index}] Te  ")]
                self.assertEqual(heard, ["Mesélj", "Mi történt", "Aludj"])
        self.assertEqual(len(set(issued)), 3)
        self.assertFalse(any(token in logs.getvalue() for token in issued))
        self.assertFalse(self.service.active or self.service.pending or self.ledger.held)
