"""Drive the public socket without a network, sleep-based deadlines or a speech SDK."""

import asyncio
import sqlite3
import uuid
from contextlib import closing
from unittest.mock import AsyncMock, patch

from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")
GOODBYE = f.config.GOODBYE
CALL = {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "home_control"}}}


class Protocol(f.Case):
    def totals(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT stt_ms,tts_chars,llm_tokens,llm_turns FROM usage").fetchone()

    async def test_complete_transcript_and_durations(self):
        self.setup_service(max_turns=1)
        for ms in (20, 40, 60):
            self.media = f.Media()
            ws = await self.drive(lambda sock: sock.turn(b"packet"), f.Socket(self.service, ms))
            sid = ws.sid
            self.assertEqual(uuid.UUID(sid).version, 4)
            self.assertEqual(ws.out[:3], [
                {"type": "hello", "version": 1, "transport": "websocket", "session_id": sid,
                 "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": ms}},
                {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                            "clientInfo": {"name": "XiaozhiClient", "version": "1.0.0"}}}},
                {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}},
            ])
            def tts(state, **fields):
                return {"type": "tts", "state": state, "session_id": sid, **fields}
            self.assertEqual(ws.out[3:], [
                {"type": "stt", "text": "Szia", "session_id": sid},
                tts("start"), {"type": "llm", "text": "🙂", "emotion": "happy", "session_id": sid},
                tts("sentence_start", text="Szia!"), b"opus",
                tts("sentence_start", text="Hogy vagy?"), b"opus", tts("stop"),
                tts("start"), tts("sentence_start", text=GOODBYE), b"opus", tts("stop"),
            ])
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(self.media.samples, [16 * ms])
            self.assertEqual(self.media.encoded, [2880] * 3)
            self.assertTrue(self.media.closed and self.media.recognition.closed)
        self.assertEqual(self.totals(), (120, 3 * (15 + len(GOODBYE)), 144, 3))

    async def test_bad_hello_replay_and_preauth_cap(self):
        ws = f.Socket(self.service)
        for frame in (b"packet", " " * 4097, '{"type":"hello","type":"hello"}',
                      dict(ws.hello, version=True), dict(ws.hello, features={"mcp": True}),
                      dict(ws.hello, auth={**ws.hello["auth"], "extra": 1}),
                      dict(ws.hello, audio_params={**ws.hello["audio_params"], "frame_duration": 30})):
            ws.push(frame)
            await f.session.DemoSession(self.service).run(ws)
            self.assertEqual(ws.closed[0], 4400)
        self.service.providers.assert_not_called()
        self.assertEqual(len(self.service.pending), 1)
        self.service.unverified = 6
        await f.session.DemoSession(self.service).run(ws)
        self.assertEqual(ws.closed[0], 4429)
        self.service.unverified = 0
        await self.drive(lambda sock: sock.push(ConnectionError()), ws)
        replay = await self.drive(lambda sock: None, f.Socket(self.service, mint=ws.mint))
        self.assertEqual(replay.closed[0], 4401)
        self.assertFalse(replay.out)
        self.service.providers.assert_called_once()

    async def test_forbidden_and_wrong_states(self):
        for frame in (CALL, {"type": "mcp", "payload": [CALL]},
                      {"type": "listen", "state": "detect", "text": "[proactive]"},
                      *({"type": kind} for kind in ("iot", "abort", "ping", "server", "tools/call"))):
            ws = await self.drive(lambda sock: sock.push(frame))
            self.assertEqual(ws.closed[0], 4403)
        for script in (lambda sock: sock.push(sock.stop()), lambda sock: sock.push(b"packet"),
                       lambda sock: sock.push(sock.hello), lambda sock: sock.push(sock.start("auto")),
                       lambda sock: sock.push(dict(sock.start(), session_id="other")),
                       lambda sock: sock.push(sock.start(), sock.start()),
                       lambda sock: sock.push(sock.start(), b"x" * 1276),
                       lambda sock: sock.push(sock.start(), b"wrong-sample-count")):
            ws = await self.drive(script)
            self.assertEqual(ws.closed[0], 4400)
        self.assertFalse(self.media.messages or self.media.samples or self.media.spoken)

    async def test_forged_catalog_before_ready(self):
        ws = f.Socket(self.service)
        ws.mcp[1] = {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{}]}}}
        await self.drive(lambda sock: None, ws)
        self.assertEqual(ws.closed[0], 4403)
        self.service.providers.assert_not_called()

    async def test_no_barge_in_or_speech_after_disconnect(self):
        for frame, expected in ((CALL, (4403, "forbidden")), (b"packet", (4400, "protocol")),
                                (ConnectionError(), None)):
            ws = f.Socket(self.service)
            async def block(messages):
                ws.push(frame)
                await asyncio.Future()
            self.media.complete = block
            await self.drive(lambda sock: sock.turn(b"packet"), ws)
            self.assertEqual(ws.closed, expected)
        self.assertFalse(self.media.spoken)
        self.assertEqual(self.totals(), (180, 0, 3 * 3456, 3))

    async def test_empty_recognition_counts_as_turn(self):
        self.setup_service(max_turns=1)
        self.media.text = ""
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.out[3], {"type": "llm", "text": "", "emotion": "dont_understand",
                                     "session_id": ws.sid})
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.media.spoken, [GOODBYE])
        self.assertFalse(self.media.messages)
        self.assertEqual(self.totals(), (60, len(GOODBYE), 0, 0))

    async def test_missing_usage_and_budget_goodbye(self):
        self.setup_service(daily={"llm_turns": 1})
        del self.media.answer["usage"]
        ws = f.Socket(self.service)
        ws.push(ws.hello)
        def advance(sock, msg):
            if (msg["type"] == "mcp" and msg["payload"]["id"] == 2
                    or msg.get("state") == "stop" and len(self.media.spoken) == 2):
                sock.push(sock.start(), b"packet", sock.stop())
        ws.on_send = advance
        await asyncio.wait_for(f.session.DemoSession(self.service).run(ws), 1)
        self.assertEqual(ws.closed, (1000, "budget"))
        self.assertEqual(self.media.spoken[-1], GOODBYE)
        self.assertEqual(self.totals()[2:], (3456, 1))

    async def test_jitter_limit(self):
        ws = await self.drive(lambda sock: sock.turn(*([b"packet"] * 5)))
        self.assertEqual(ws.closed[0], 4429)
        self.assertEqual(self.totals(), (240, 0, 0, 0))

    async def test_auto_and_hard_limit_acknowledgement(self):
        self.setup_service(max_turns=1, auto_vad=True, utterance_s=1)
        for mode in ("auto", "manual"):
            self.media = f.Media()
            ws = f.Socket(self.service)
            ws.push(ws.hello)
            original = ws.recv
            async def paced():
                frame = await original()
                if isinstance(frame, bytes):
                    self.clock.advance(0.06)
                return frame
            ws.recv = paced
            def listen(sock, msg):
                if msg["type"] == "mcp" and msg["payload"]["id"] == 2:
                    sock.push(sock.start(mode), *[b"packet"] * (16 if mode == "manual" else 1))
                if msg["type"] == "listen":
                    sock.push(b"packet", sock.stop())
            ws.on_send = listen
            await asyncio.wait_for(f.session.DemoSession(self.service).run(ws), 1)
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(ws.out[3], ws.stop())
            self.assertEqual(len(self.media.samples), 16 if mode == "manual" else 1)

    async def jump(self, seconds, *, handshake=True, listen=False):
        ws = f.Socket(self.service)
        if handshake:
            ws.push(ws.hello)
            if listen:
                ws.on_send = lambda s, msg: s.push(s.start()) if s.ready.is_set() else None
        loop = asyncio.get_running_loop()
        with patch.object(loop, "time", self.clock), patch.object(loop, "slow_callback_duration", float("inf")):
            task = asyncio.create_task(f.session.DemoSession(self.service).run(ws))
            for _ in range(40):
                await asyncio.sleep(0)
            self.clock.advance(seconds + 0.01)
            for _ in range(80):
                await asyncio.sleep(0)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.fail("socket did not respect deadline")
        await task
        return ws

    async def test_deadlines_without_frames(self):
        self.assertEqual((await self.jump(5, handshake=False)).closed[0], 4400)
        self.assertEqual((await self.jump(2, listen=True)).closed[0], 4400)
        self.assertEqual((await self.jump(46)).closed, (1000, "idle"))
        self.setup_service(session_s=4)
        self.assertEqual((await self.jump(5)).closed, (1000, "time"))
        self.assertEqual(self.media.spoken, [GOODBYE, GOODBYE])
        self.assertFalse(self.ledger.held or self.service.active)

    async def test_shutdown_cancels_pending_hello_and_inflight_completion(self):
        started = asyncio.Event()
        async def stalled(messages):
            started.set()
            await asyncio.Future()
        self.media.complete = stalled
        active, unverified = f.Socket(self.service), f.Socket(self.service)
        active.push(active.hello)
        active.on_send = lambda sock, msg: sock.turn(b"packet") if (
            msg["type"] == "mcp" and msg["payload"]["id"] == 2) else None
        tasks = [asyncio.create_task(f.session.DemoSession(self.service).run(ws))
                 for ws in (active, unverified)]
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(self.service.shutdown(), 1)
        self.assertTrue(all(task.done() for task in tasks))
        self.assertFalse(self.service.sockets or self.service.pending or self.service.active)
        self.assertFalse(self.service.unverified or self.ledger.held or self.media.spoken)
        self.assertTrue(self.media.closed and self.media.recognition.closed)
        self.assertEqual(self.totals(), (60, 0, 3456, 1))

    async def test_input_budget_keeps_system_and_complete_pairs(self):
        session = f.session.DemoSession(self.service)
        session.dialogue.extend([("a" * 1000, "b" * 1000), ("Szia!", "Szia!")])
        messages = session._messages("x" * 1000)
        self.assertEqual([msg["role"] for msg in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[0]["content"], self.settings.prompt)
        self.media.text = "x" * self.settings.input_bytes
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed[0], 4400)
        self.assertFalse(self.media.messages or self.media.spoken)

    async def test_provider_failure_and_failed_goodbye(self):
        self.media.complete = AsyncMock(side_effect=RuntimeError("private"))
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed, (1011, "unavailable"))
        self.assertEqual(self.totals(), (60, 0, 3456, 1))
        self.setup_service(max_turns=1)
        async def broken(text):
            raise RuntimeError
            yield
        self.media.synthesize = broken
        ws = await self.drive(lambda sock: sock.turn())
        self.assertEqual(ws.out[-2]["text"], GOODBYE)
        self.assertEqual(ws.out[-1]["state"], "stop")
        self.assertEqual(ws.closed, (1000, "turns"))
