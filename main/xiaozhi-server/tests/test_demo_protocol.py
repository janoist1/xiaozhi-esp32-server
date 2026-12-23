"""Drive the public socket without a network, sleep-based deadlines or a speech SDK."""

import asyncio
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from tests.ai_robot_paths import load_module, patch_path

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
            ws = await self.drive(lambda sock: sock.turn(b"packet"), await self.socket(ms))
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
                {"type": "stt", "text": "Mesélj", "session_id": sid},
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

    async def test_emotion_and_audio_precede_completion(self):
        self.setup_service(max_turns=1)
        ws = await self.socket()
        emotion, audio = asyncio.Event(), asyncio.Event()
        self.media.deltas = [" ", "🤔", emotion, " **Szi", "a!** 😊 ", audio, "Hogy vagy? 🚀"]
        send = ws.send

        async def observe(raw):
            await send(raw)
            msg = ws.out[-1]
            if isinstance(msg, dict) and msg["type"] == "llm":
                self.assertEqual((msg["text"], msg["emotion"]), ("🤔", "thinking"))
                emotion.set()
            if isinstance(raw, bytes) and not audio.is_set():
                self.assertFalse(self.media.stream_closed)
                audio.set()

        ws.send = observe
        await self.drive(lambda sock: sock.turn(b"packet"), ws)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertTrue(emotion.is_set() and audio.is_set() and self.media.stream_closed)
        self.assertEqual(self.media.spoken, ["Szia!", "Hogy vagy?", GOODBYE])
        self.assertEqual(self.totals()[2:], (48, 1))

    async def test_cap_discards_partial_tail_closes_stream_and_keeps_spoken_history(self):
        self.setup_service(max_turns=2, reply_chars=60)
        ws = await self.socket()
        self.media.deltas = ["Szia! ", "x" * 54, RuntimeError("read past cap")]
        ws.push(ws.hello)

        def advance(sock, msg):
            if msg["type"] == "mcp" and msg["payload"]["id"] == 2:
                sock.turn(b"packet")
            if msg.get("state") == "stop" and len(self.media.messages) == 1:
                self.assertTrue(self.media.stream_closed)
                self.media.deltas = ["Viszlát!"]
                sock.turn(b"packet")

        ws.on_send = advance
        await asyncio.wait_for(f.session.DemoSession(self.service).run(ws), 1)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.media.spoken, ["Szia!", "Viszlát!", GOODBYE])
        self.assertEqual(self.media.messages[1][-2], {"role": "assistant", "content": "Szia!"})
        self.assertEqual(self.totals()[2:], (self.ledger.turn.llm_tokens + 48, 2))

    async def test_long_sentence_break_and_late_tool_call(self):
        self.setup_service(max_turns=1)
        ws = await self.socket()
        played = asyncio.Event()
        prefix = "alma " * 20 + "körte,"
        self.media.deltas = [prefix + " szilva barack eper", played, f.providers.UnsafeCompletion()]
        send = ws.send

        async def observe(raw):
            await send(raw)
            if isinstance(raw, bytes):
                played.set()

        ws.send = observe
        await self.drive(lambda sock: sock.turn(b"packet"), ws)
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.media.spoken, [prefix, GOODBYE])
        self.assertEqual(self.totals()[2:], (self.ledger.turn.llm_tokens, 1))

    async def test_unsafe_delta_before_audio_discards_pending_speech(self):
        self.setup_service(max_turns=1)
        synthesizing = asyncio.Event()
        cancelled = asyncio.Event()
        self.media.deltas = ["Szia!", synthesizing, f.providers.UnsafeCompletion()]

        async def synthesize(text):
            if text == "Szia!":
                synthesizing.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            yield bytes(2880)

        self.media.synthesize = synthesize
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertTrue(cancelled.is_set())
        captions = [msg["text"] for msg in ws.out if isinstance(msg, dict) and msg.get("state") == "sentence_start"]
        self.assertEqual(" ".join(captions[:-1]), f.config.FALLBACK)
        self.assertEqual(self.totals()[1], len("Szia!") + sum(map(len, captions)))

    async def test_independent_stream_and_first_audio_deadlines(self):
        self.setup_service(max_turns=1)
        for deltas, limit in (([" "], 8), (["Szia"], 20), (["Szia!"], 5)):
            self.media = f.Media()
            self.media.deltas = [*deltas, asyncio.Event()]
            if limit == 5:
                async def stalled(text):
                    yield await asyncio.Future()
                self.media.synthesize = stalled
            ws = await self.socket()
            ws.push(ws.hello)
            ws.on_send = lambda sock, msg: sock.turn(b"packet") if (
                msg["type"] == "mcp" and msg["payload"]["id"] == 2) else None
            loop = asyncio.get_running_loop()
            with patch.object(loop, "time", self.clock), patch.object(loop, "slow_callback_duration", float("inf")):
                task = asyncio.create_task(f.session.DemoSession(self.service).run(ws))
                try:
                    for delay in (0, limit - 0.1, 0.2):
                        self.clock.advance(delay)
                        for _ in range(100):
                            await asyncio.sleep(0)
                        if delay == 0.2:
                            await task
                        else:
                            self.assertFalse(task.done())
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(ws.closed, (1011, "unavailable"))
            self.assertTrue(self.media.stream_closed)
        self.assertEqual(self.totals()[2:], (3 * self.ledger.turn.llm_tokens, 3))

    async def test_playback_allows_exactly_thirty_seconds_of_opus(self):
        self.setup_service(max_turns=1)
        self.assertEqual(f.config.PLAYBACK_LIMIT_S, 30)

        async def advance(seconds):
            self.clock.advance(seconds)

        for frames, expected in ((500, (1000, "turns")), (501, (1011, "unavailable"))):
            self.media = f.Media()
            self.media.deltas = ["Szia!"]

            async def audio(text):
                for _ in range(1 if text == GOODBYE else frames):
                    yield bytes(2880)

            self.media.synthesize = audio
            with patch.object(f.session.asyncio, "sleep", advance):
                ws = await self.drive(lambda sock: sock.turn(b"packet"))
            self.assertEqual(ws.closed, expected)
            self.assertEqual(ws.out.count(b"opus"), 500 + (expected[0] == 1000))

    async def test_bad_hello_replay_and_preauth_cap(self):
        ws = await self.socket()
        for frame in (b"packet", " " * 4097, '{"type":"hello","type":"hello"}',
                      dict(ws.hello, version=True), dict(ws.hello, features={"mcp": True}),
                      dict(ws.hello, auth={**ws.hello["auth"], "extra": 1}),
                      dict(ws.hello, audio_params={**ws.hello["audio_params"], "frame_duration": 30})):
            ws.push(frame)
            await f.session.DemoSession(self.service).run(ws)
            self.assertEqual(ws.closed[0], 4400)
        self.service.providers.assert_not_called()
        self.assertEqual(len(self.service.pending), 1)
        await self.drive(lambda sock: sock.push(ConnectionError()), ws)
        replay = await self.drive(lambda sock: None, await self.socket(mint=ws.mint))
        self.assertEqual(replay.closed[0], 4401)
        self.assertFalse(replay.out)
        self.service.providers.assert_called_once()

    async def test_saturated_hello_pool_accepts_distinct_tickets_behind_one_nat(self):
        self.setup_service(max_sessions=2, max_pending_hellos=2, max_pending_hellos_per_ip=2,
                           trusted_proxies=["192.0.2.10"])
        # Visitors can reach the WebSocket listener through a shared egress.
        holders = [await self.socket(peer=f"198.51.100.{i}") for i in (1, 2)]
        for holder in holders:
            holder.remote_address = ("192.0.2.10", 1234)
            holder.request.headers["CF-Connecting-IP"] = "198.51.100.3"
        waiting = []
        try:
            for _ in range(2):
                stalled = await self.socket(mint=holders[0].mint, peer="192.0.2.1")
                waiting.append(asyncio.create_task(f.session.DemoSession(self.service).run(stalled)))
            await asyncio.sleep(0)
            self.assertEqual(self.service.unverified, 2)

            capped = await self.socket(mint=holders[0].mint, peer="192.0.2.1")
            capped.request.headers["CF-Connecting-IP"] = "198.51.100.3"
            await f.session.DemoSession(self.service).run(capped)
            self.assertEqual(capped.closed, (4429, "overload"))

            for holder in holders:
                waiting.append(asyncio.create_task(f.session.DemoSession(self.service).run(holder)))
            await asyncio.sleep(0)
            self.assertEqual(self.service.unverified, 4)
            self.assertFalse(self.service.reserved_hellos)

            extra = await self.socket(mint=holders[0].mint, peer="192.0.2.5")
            await f.session.DemoSession(self.service).run(extra)
            self.assertEqual(extra.closed, (4429, "overload"))
            for holder in holders:
                holder.push(holder.hello)
            await asyncio.wait_for(asyncio.gather(*(holder.ready.wait() for holder in holders)), 1)
            self.assertEqual(len(self.service.active), 2)
            self.assertEqual(self.service.unverified, 2)
            self.assertFalse(self.service.reserved_hellos or self.service.pending)
            for holder in holders:
                holder.push(ConnectionError())
            await asyncio.wait_for(asyncio.gather(*waiting[-2:]), 1)
        finally:
            await self.service.shutdown()
            await asyncio.gather(*waiting, return_exceptions=True)
        self.assertFalse(self.service.unverified or self.service.unverified_by_ip or self.service.active)

    async def test_forbidden_and_wrong_states(self):
        for frame in (CALL, {"type": "mcp", "payload": [CALL]},
                      {"type": "listen", "state": "detect", "text": "[proactive]"},
                      *({"type": kind} for kind in ("iot", "abort", "ping", "server", "tools/call"))):
            ws = await self.drive(lambda sock: sock.push(frame))
            self.assertEqual(ws.closed[0], 4403)
        for script in (lambda sock: sock.push(sock.stop()), lambda sock: sock.push(b"packet"),
                       lambda sock: sock.push(sock.hello), lambda sock: sock.push(sock.start("always")),
                       lambda sock: sock.push(dict(sock.start(), session_id="other")),
                       lambda sock: sock.push(sock.start(), sock.start()),
                       lambda sock: sock.push(sock.start(), b"x" * 1276),
                       lambda sock: sock.push(sock.start(), b"wrong-sample-count")):
            ws = await self.drive(script)
            self.assertEqual(ws.closed[0], 4400)
        self.assertFalse(self.media.messages or self.media.samples or self.media.spoken)

    async def test_forged_catalog_before_ready(self):
        ws = await self.socket()
        ws.mcp[1] = {"type": "mcp", "payload": {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{}]}}}
        await self.drive(lambda sock: None, ws)
        self.assertEqual(ws.closed[0], 4403)
        self.service.providers.assert_not_called()

    async def test_no_barge_in_or_speech_after_disconnect(self):
        for frame, expected in ((CALL, (4403, "forbidden")), (b"packet", (4400, "protocol")),
                                (ConnectionError(), None)):
            ws = await self.socket()
            async def block(messages, report_usage):
                ws.push(frame)
                yield await asyncio.Future()
            self.media.complete = block
            await self.drive(lambda sock: sock.turn(b"packet"), ws)
            self.assertEqual(ws.closed, expected)
        self.assertFalse(self.media.spoken)
        self.assertEqual(self.totals(), (180, 0, 3 * self.ledger.turn.llm_tokens, 3))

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
        self.media.tokens = None
        ws = await self.socket()
        ws.push(ws.hello)
        def advance(sock, msg):
            if (msg["type"] == "mcp" and msg["payload"]["id"] == 2
                    or msg.get("state") == "stop" and len(self.media.spoken) == 2):
                sock.push(sock.start(), b"packet", sock.stop())
        ws.on_send = advance
        await asyncio.wait_for(f.session.DemoSession(self.service).run(ws), 1)
        self.assertEqual(ws.closed, (1000, "budget"))
        self.assertEqual(self.media.spoken[-1], GOODBYE)
        self.assertEqual(self.totals()[2:], (self.ledger.turn.llm_tokens, 1))

    async def test_jitter_limit(self):
        ws = await self.drive(lambda sock: sock.turn(*([b"packet"] * 5)))
        self.assertEqual(ws.closed[0], 4429)
        self.assertEqual(self.totals(), (240, 0, 0, 0))

    def test_robot_pause_thresholds_and_stale_partial(self):
        for text, wait in (("Igen", 450), ("Mi ez?", 450), ("Mesélj egy mesét.", 800),
                           ("Mesélj egy", 1800), ("Mondd, hogy", 1800), ("Öő", 1800),
                           ("Szia Mikrobi!", 2000), ("", 1200)):
            timing = f.turns.TurnEnd()
            self.assertFalse(timing.advance(10000, False))
            timing.advance(500, True)
            timing.update(text, 10500)
            self.assertFalse(timing.advance(wait - 1, False), text)
            self.assertTrue(timing.advance(1, False), text)
        timing = f.turns.TurnEnd()
        timing.advance(1000, True)
        for _ in range(24):
            timing.update("Igen", 400)
            self.assertFalse(timing.advance(100, False))
        self.assertTrue(timing.advance(100, False))
        self.assertFalse(timing.advance(100, True))  # Resumed speech resets silence.

    def test_robot_exit_phrases_and_first_greeting(self):
        for text in ("Aludj!", "JÓ ÉJT.", "viszlat", "elég", "kösz, ennyi", "ne figyelj",
                     "pihenj", "Hagyj békén!", "lepj ki", "Kérlek, kapcsold ki magad!",
                     "Mondom, hogy ne figyelj Robi", "Mikrobi, most már ne zavarj!"):
            self.assertTrue(f.turns.wants_sleep(text, False), text)
        for text in ("Szia!", "Szia, Robi!", "Csá"):
            self.assertFalse(f.turns.wants_sleep(text, False))
            self.assertTrue(f.turns.wants_sleep(text, True))
        for text in ("Elég jó", "Aludj?", "Mit jelent az, hogy viszlát?", "Szia, mesélj!", "Kész!"):
            self.assertFalse(f.turns.wants_sleep(text, True), text)

    async def test_auto_wake_buffer_stop_then_stt_and_no_ack(self):
        self.setup_service(max_turns=1)
        for ms in (20, 40, 60):
            self.media = f.Media()
            ws = await self.socket(ms)
            frames = 3000 // ms
            silence = (450 + ms - 1) // ms
            def listen(sock):
                sock.push(sock.start("auto"), *[b"packet"] * (frames - silence), *[b"silence"] * silence)
                sock.on_send = lambda s, msg: s.push(b"packet") if msg["type"] == "listen" else None
            await self.drive(listen, ws)
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(ws.out[3], ws.stop())
            self.assertEqual(ws.out[4]["type"], "stt")
            self.assertEqual(len(self.media.samples), frames)
        self.assertEqual(self.totals()[0], 9000)

    async def test_auto_oversized_wake_burst(self):
        ws = await self.drive(lambda sock: sock.push(sock.start("auto"), *[b"packet"] * 55))
        self.assertEqual(ws.closed, (4429, "overload"))
        self.assertEqual(self.totals(), (54 * 60, 0, 0, 0))

    async def test_auto_continues_after_empty_and_tts_then_sleeps_on_goodbye(self):
        ws = await self.socket()
        original = ws.recv

        async def paced():
            frame = await original()
            if isinstance(frame, bytes):
                self.clock.advance(0.06)
            return frame

        ws.recv = paced
        def listen(sock, text):
            self.media.text = text
            sock.push(sock.start("auto"), b"packet", *[b"silence"] * (20 if not text else 8))

        def next_turn(sock, msg):
            if msg.get("emotion") == "dont_understand":
                listen(sock, "Szia!")
            elif msg["type"] == "tts" and msg["state"] == "stop" and len(self.media.spoken) == 2:
                listen(sock, "Szia!")

        def first(sock):
            sock.on_send = next_turn
            listen(sock, "")

        await self.drive(first, ws)
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertEqual(ws.out.count(ws.stop()), 3)
        self.assertEqual(ws.out[4]["emotion"], "dont_understand")
        self.assertEqual(len(self.media.messages), 1)
        self.assertEqual(self.media.spoken, ["Szia!", "Hogy vagy?", f.session.SLEEP_GOODBYE])
        self.assertEqual(ws.out[-1], {"type": "tts", "state": "stop", "session_id": ws.sid})

    async def test_auto_cannot_restart_while_speaking(self):
        def start(sock):
            sock.push(sock.start("auto"), b"packet", *[b"silence"] * 8)
            def barge_in(s, msg):
                if msg.get("state") == "sentence_start":
                    s.push(s.start("auto"))
            sock.on_send = barge_in

        ws = await self.drive(start)
        self.assertEqual(ws.closed, (4400, "protocol"))
        self.assertEqual(len(self.media.messages), 1)

    async def test_auto_silence_sleeps_without_completion_or_farewell(self):
        ws = await self.socket()
        original = ws.recv

        async def paced():
            frame = await original()
            if isinstance(frame, bytes):
                self.clock.advance(0.06)
            return frame

        ws.recv = paced
        await self.drive(lambda s: s.push(s.start("auto"), *[b"silence"] * 167), ws)
        self.assertEqual(ws.out[3:], [ws.stop()])
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertFalse(self.media.spoken or self.media.messages)
        self.assertEqual(self.totals(), (166 * 60, 0, 0, 0))
        self.assertFalse(self.ledger.held)

    async def test_voice_exit_bypasses_llm_and_plays_one_farewell(self):
        self.media.text = "Mondom, hogy ne figyelj Robi!"
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertEqual(ws.out[3]["type"], "stt")
        self.assertEqual(ws.out[-2], b"opus")
        self.assertEqual(ws.out[-1]["state"], "stop")
        self.assertEqual(self.media.spoken, [f.session.SLEEP_GOODBYE])
        self.assertFalse(self.media.messages)
        self.assertEqual(self.totals(), (60, len(f.session.SLEEP_GOODBYE), 0, 0))

    async def test_streamed_sleep_marker_never_leaves_server(self):
        for deltas, expected in ((["😴 Szép álmokat! [[ALVÁS]]"], "Szép álmokat!"),
                                 (["😴 Szép álmokat", *"[[ALVÁS]]", " "], "Szép álmokat"),
                                 (["😴 Szép álmokat!", " [", "[AL", "VÁS]]"], "Szép álmokat!"),
                                 (["[[ALVÁS]]"], f.session.SLEEP_GOODBYE)):
            self.media = f.Media()
            self.media.deltas = deltas
            self.media.text = "Most mennem kell."
            ws = await self.socket()
            session = f.session.DemoSession(self.service)
            ws.push(ws.hello)
            ws.on_send = lambda s, msg: s.turn(b"packet") if (
                msg["type"] == "mcp" and msg["payload"]["id"] == 2) else None
            history = []
            close = self.media.close
            def observe():
                history.extend(session.dialogue)
                close()

            self.media.close = observe
            await asyncio.wait_for(session.run(ws), 1)
            self.assertEqual(ws.closed, (1000, "sleep"))
            self.assertEqual(self.media.spoken, [expected])
            self.assertNotIn("ALVÁS", str(ws.out))
            self.assertEqual(history, [(self.media.text, expected)])
            self.assertEqual(ws.out[-1]["state"], "stop")

    async def test_hard_limit_acknowledgement_only_in_manual_mode(self):
        self.setup_service(max_turns=1, utterance_s=1)
        for mode in ("auto", "manual"):
            self.media = f.Media()
            ws = await self.socket()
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
                    sock.push(sock.start(mode), *[b"packet"] * 16)
                if msg["type"] == "listen":
                    sock.push(b"packet")
                    if mode == "manual":
                        sock.push(sock.stop())
            ws.on_send = listen
            await asyncio.wait_for(f.session.DemoSession(self.service).run(ws), 1)
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(ws.out[3], ws.stop())
            self.assertEqual(len(self.media.samples), 16)

    async def jump(self, seconds, *, handshake=True, listen=None):
        ws = await self.socket()
        if handshake:
            ws.push(ws.hello)
            if listen:
                ws.on_send = lambda s, msg: s.push(s.start(listen)) if (
                    msg["type"] == "mcp" and msg["payload"]["id"] == 2) else None
        loop = asyncio.get_running_loop()
        with patch.object(loop, "time", self.clock), patch.object(loop, "slow_callback_duration", float("inf")):
            task = asyncio.create_task(f.session.DemoSession(self.service).run(ws))
            for _ in range(40):
                await asyncio.sleep(0)
            self.clock.advance(seconds + 0.01)
            for _ in range(80):
                await asyncio.sleep(0)
        await asyncio.wait_for(task, 1)
        return ws

    async def test_deadlines_without_frames(self):
        self.assertEqual((await self.jump(2, handshake=False)).closed[0], 4400)
        self.assertEqual((await self.jump(2, listen="manual")).closed[0], 4400)
        self.assertEqual((await self.jump(46)).closed, (1000, "idle"))
        self.setup_service(session_s=4)
        self.assertEqual((await self.jump(5)).closed, (1000, "time"))
        self.assertEqual(self.media.spoken, [GOODBYE, GOODBYE])
        self.assertFalse(self.ledger.held or self.service.active)

    async def test_auto_deadlines_without_packets(self):
        self.setup_service(listen_idle_s=9)
        ws = await self.jump(9, listen="auto")
        self.assertEqual(ws.closed, (1000, "sleep"))
        self.assertEqual(ws.out[3:], [ws.stop()])
        self.setup_service(idle_s=3)
        self.assertEqual((await self.jump(3, listen="auto")).closed, (1000, "idle"))
        self.assertEqual(self.media.spoken, [GOODBYE])
        self.assertFalse(self.ledger.held or self.service.active)

    async def test_auto_disabled_keeps_manual(self):
        self.setup_service(auto_vad=False, max_turns=1)
        ws = await self.drive(lambda sock: sock.push(sock.start("auto")))
        self.assertEqual(ws.closed, (4400, "protocol"))
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed, (1000, "turns"))

    async def test_shutdown_cancels_pending_hello_and_inflight_completion(self):
        started = asyncio.Event()
        async def stalled(messages, report_usage):
            started.set()
            yield await asyncio.Future()
        self.media.complete = stalled
        active, unverified = await self.socket(), await self.socket()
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
        self.assertEqual(self.totals(), (60, 0, self.ledger.turn.llm_tokens, 1))

    async def test_public_prompt_and_per_turn_budapest_context(self):
        self.assertTrue(self.settings.available)
        prompt = patch_path("demo_prompt").read_text(encoding="utf-8").strip()
        self.assertEqual(self.settings.prompt, prompt)
        self.assertLess(len(prompt.encode()), self.settings.input_bytes)
        wall = self.service.wall = f.Clock()
        wall.now = datetime(2026, 3, 29, 0, 59, tzinfo=timezone.utc).timestamp()
        session = f.session.DemoSession(self.service)
        session.ws = await self.socket()
        mint = session.ws.mint
        lease = session.lease = self.service.claim(mint["device_id"], mint["client_id"], mint["websocket"]["token"])
        self.addAsyncCleanup(self.service.release, lease)
        session.media = self.media
        self.media.deltas = ["🙂 Szia!"]
        later = f.session.FIRST_REPLY.sub("", prompt)
        self.assertIn("<first_reply>", prompt)
        self.assertNotIn("first_reply", later)
        # Only the first free reply is told to introduce the demo.
        for time, sent in (("01:59", prompt), ("03:00", later)):
            await session._reply(await self.service.begin_turn(lease), f.Recognition(self.media))
            await self.service.end_turn(lease)
            expected = (f"{sent}\n\n<context>\n- Current time: {time}\n"
                        "- Today: 2026-03-29 (vasárnap)\n- Location: Hungary\n</context>")
            messages = self.media.messages[-1]
            self.assertEqual(messages[0], {"role": "system", "content": expected})
            self.assertNotIn("<context>", str(messages[1:]))
            self.assertLessEqual(sum(len(m["content"].encode()) for m in messages), self.settings.input_bytes)
            wall.advance(60)
        self.assertEqual(list(session.dialogue), [(self.media.text, "Szia!")] * 2)

    async def test_input_budget_keeps_system_and_complete_pairs(self):
        session = f.session.DemoSession(self.service)
        system = session._messages("x")[0]["content"]
        self.assertTrue(system.startswith(self.settings.prompt + "\n\n<context>"))
        self.assertIn("2026-01-01 (csütörtök)", system)
        room = self.settings.input_bytes - len(system.encode())
        self.assertGreater(room, 100)
        session.dialogue.extend([("a" * 100, "b" * 100), ("Szia!", "Szia!")])
        messages = session._messages("x" * (room - 10))
        self.assertEqual([msg["role"] for msg in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[0]["content"], system)
        self.assertEqual(session._messages("x" * room)[0]["content"], system)
        with self.assertRaises(f.admission.Denied):
            session._messages("x" * (room - 1) + "ű")
        self.media.text = "x" * self.settings.input_bytes
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed[0], 4400)
        self.assertFalse(self.media.messages or self.media.spoken)

    async def test_provider_failure_and_failed_goodbye(self):
        self.media.deltas = [RuntimeError("private")]
        ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertEqual(ws.closed, (1011, "unavailable"))
        self.assertEqual(self.totals(), (60, 0, self.ledger.turn.llm_tokens, 1))
        self.setup_service(max_turns=1)
        async def broken(text):
            raise RuntimeError
            yield
        self.media.synthesize = broken
        ws = await self.drive(lambda sock: sock.turn())
        self.assertEqual(ws.out[-2]["text"], GOODBYE)
        self.assertEqual(ws.out[-1]["state"], "stop")
        self.assertEqual(ws.closed, (1000, "turns"))
