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
        self.service.providers = f.Media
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
            up, down, closed = asyncio.Queue(), asyncio.Queue(), asyncio.Event()
            public = NS(send=up.put, recv=down.get, wait_closed=closed.wait, close_code=None)
            async def close(code, reason):
                public.close_code = code
                closed.set()
            async def receive():
                msg = await up.get()
                if msg is None:
                    raise ConnectionError
                return msg
            server = NS(send=down.put, recv=receive, close=close)
            task = asyncio.create_task(f.session.DemoSession(self.service).run(server))
            try:
                yield public
            finally:
                await up.put(None)
                await task

        fake = {
            "aiohttp": NS(ClientSession=client, DummyCookieJar=Mock(), ClientTimeout=Mock()),
            "websockets.asyncio.client": NS(connect=connect),
            "opuslib_next": NS(APPLICATION_AUDIO=0, Encoder=Mock(return_value=NS(encode=lambda *_: b"packet")),
                               Decoder=Mock(return_value=NS(decode=lambda *_: bytes(2880)))),
        }
        args = NS(wav=self.path.with_name("input.wav"), sessions=3, cap=3, origin=origin, base=origin,
                  ws_base=None, frame_ms=20, save=self.path.with_name("output.wav"))
        with wave.open(str(args.wav), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            stream.writeframes(bytes(640))
        logs = io.StringIO()
        with patch.dict(sys.modules, fake), redirect_stdout(logs):
            await asyncio.wait_for(tool.run(args), 2)
        with wave.open(str(args.save), "rb") as output:
            self.assertEqual((output.getframerate(), output.getnframes()), (24000, 2880))
        self.assertIn("Capacity check passed", logs.getvalue())
        self.assertEqual(len(set(issued)), 3)
        self.assertFalse(any(token in logs.getvalue() for token in issued))
        self.assertFalse(self.service.active or self.service.pending or self.ledger.held)
