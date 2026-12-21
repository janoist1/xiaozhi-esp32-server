"""Public-only inputs, inert provider output and no conversation sinks."""

import asyncio
import builtins
import io
import json
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager, closing, redirect_stderr
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")
CANARY = "never-forward-this-fixture"


def gateway(*chunks):
    @asynccontextmanager
    async def post(url, timeout, **kwargs):
        async def parts(size):
            for chunk in chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk
        yield NS(iter_chunked=parts)
    return Mock(side_effect=post)


def event(**choice):
    return b"data: " + json.dumps({"choices": [choice]}, ensure_ascii=False).encode() + b"\r\n\r\n"


class Privacy(f.Case):
    async def test_no_private_imports_calls_logs_or_recordings(self):
        private = ("core.connection", "core.households", "core.auth", "core.admin", "core.voiceid",
                   "core.handle", "core.providers", "core.utils", "config.manage_api_client",
                   "plugins_func", "plugins_func.functions.family_memory",
                   "plugins_func.functions.home_control", "plugins_func.functions.get_departures",
                   "core.utils.turn_record", "core.utils.history_store", "core.utils.phrase_learning",
                   "core.utils.story_mode", "core.utils.auth", "core.providers.tools")
        traps = {name: Mock(side_effect=AssertionError) for name in private}
        imports, writes = [], []
        real_import, real_open = builtins.__import__, builtins.open

        def watch(name, *args, **kwargs):
            if name.startswith(private):
                imports.append(name)
            return real_import(name, *args, **kwargs)

        def watch_file(path, mode="r", *args, **kwargs):
            if set(mode) & set("wax+"):
                writes.append(path)
            return real_open(path, mode, *args, **kwargs)

        cfg = f.profile(max_turns=1)
        for key in ("prompt", "prompt_template", "memory", "family", "voiceprint", "history",
                    "tools", "admin", "wake_short_replies", "coordinates", "stops", "report"):
            cfg[key] = {"enabled": True, "value": CANARY}
        cfg["ASR"]["asr"].update(phrases=[CANARY], corrections=CANARY, output_dir=CANARY)
        cfg["TTS"]["tts"].update(private_voice=CANARY, output_dir=CANARY)
        cfg["LLM"]["chat"].update(prompt=CANARY, tools=[CANARY], user=CANARY)
        stderr = io.StringIO()
        with (patch.dict(sys.modules, traps), patch.object(builtins, "__import__", watch),
              patch.object(builtins, "open", watch_file), patch.object(io, "open", watch_file),
              redirect_stderr(stderr), self.assertNoLogs(level=logging.DEBUG)):
            for name in ("config", "admission", "turns", "speech_worker", "providers", "budget", "session"):
                load_module("demo_" + name, "a1_privacy_" + name)
            settings = f.config.DemoSettings.from_config(cfg)
            self.assertTrue(settings.available)
            self.service.settings = settings
            self.media.text = '{"type":"iot"}'
            ws = await self.drive(lambda sock: sock.push(sock.start("auto"), b"packet", *[b"silence"] * 14))
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertFalse(imports or writes or stderr.getvalue())
        for trap in traps.values():
            self.assertFalse(trap.mock_calls)
        system, user = self.media.messages[0]
        self.assertEqual(system["role"], "system")
        self.assertTrue(system["content"].startswith(settings.prompt + "\n\n<context>"))
        self.assertEqual(user, {"role": "user", "content": self.media.text})
        self.assertNotIn(CANARY, repr((settings, self.media.messages, self.media.spoken, ws.out)))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        with closing(sqlite3.connect(self.path)) as db:
            row, = db.execute("SELECT * FROM usage")
            self.assertTrue(all(type(value) is int for value in row))
        self.assertNotIn(self.media.text.encode(), self.path.read_bytes())

    async def test_no_model_tool_output_on_wire_or_in_audio(self):
        self.setup_service(max_turns=1)
        for frame in (
            event(delta={"function_call": {"name": CANARY}}),
            event(delta={"tool_calls": [{"name": CANARY}], "content": CANARY}),
            event(delta={"content": CANARY}, finish_reason="tool_calls"),
            event(delta={"content": CANARY}, finish_reason="function_call"),
            event(delta={"content": [{"text": CANARY}]}),
            event(delta={"content": "<tool_call>" + CANARY}),
            event(delta={"content": "[[ALVÁS]]" + CANARY}),
            event(delta={"content": "[[ALV"}) + event(delta={"content": CANARY}),
            event(delta={"content": "tool_"}) + event(delta={"content": "call " + CANARY}),
            event(delta={"content": CANARY * 100}),
        ):
            self.media = f.Media()
            self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
            post = gateway(frame, RuntimeError("read after unsafe event"))
            with patch.object(f.providers, "_post", post):
                ws = await self.drive(lambda sock: sock.turn(b"packet"))
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(" ".join(self.media.spoken[:-1]), f.config.FALLBACK)
            self.assertNotIn(CANARY, str(ws.out))
            post.assert_called_once()

    async def test_concurrent_tab_context_and_window(self):
        self.setup_service(max_turns=5)
        media, tasks, sockets = [], [], []
        def create():
            item = f.Media()
            item.text = "tab-" + str(len(media))
            item.deltas = ["Szia!"]
            media.append(item)
            return item
        self.service.providers = create
        for _ in range(3):
            ws = await self.socket()
            sockets.append(ws)
            ws.push(ws.hello)
            def advance(sock, msg):
                if (msg["type"] == "mcp" and msg["payload"]["id"] == 2 or msg.get("state") == "stop"):
                    self.clock.advance(1.1)
                    sock.turn(b"packet")
            ws.on_send = advance
            tasks.append(f.session.DemoSession(self.service).run(ws))
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        self.assertEqual(len({sock.sid for sock in sockets}), 3)
        for tab in media:
            self.assertEqual([len(turn) for turn in tab.messages], [2, 4, 6, 8, 8])
            for turn in tab.messages:
                self.assertEqual({m["content"] for m in turn if m["role"] == "user"}, {tab.text})
        self.assertFalse(self.service.active or self.ledger.held)

    async def test_positive_gateway_fields_and_ssml(self):
        pool = NS(settings=self.settings, opus=Mock())
        media = f.providers.Providers(pool)
        messages = [{"role": "system", "content": self.settings.prompt}]
        wire = (b": keep-alive\r\n\r\n" + event(delta={"role": "assistant"})
                + event(delta={"content": "Szia, "}) + event(delta={"content": "világ! 🙂"})
                + event(delta={}, finish_reason="stop")
                + b'data: {"choices":[],"usage":{"prompt_tokens":42,"completion_tokens":9}}\n\n'
                + b"data: [DONE]\n\n")
        post = gateway(*(wire[i:i + 1] for i in range(len(wire))))
        usage = []
        with patch.object(f.providers, "_post", post):
            self.assertEqual([d async for d in media.complete(messages, AsyncMock(side_effect=usage.append))], ["Szia, ", "világ! 🙂"])
        self.assertEqual(usage, [51])
        self.assertEqual(post.call_args.args, ("http://example.invalid/v1/chat/completions",))
        self.assertEqual(post.call_args.kwargs["json"],
                         dict(model="test", messages=messages, max_tokens=220, stream=True,
                              stream_options={"include_usage": True}))
        captured = {}
        @asynccontextmanager
        async def fake_post(url, timeout, headers, data):
            captured.update(headers=headers, body=data.decode())
            async def chunks(size):
                yield b"pcm"
            yield NS(iter_chunked=chunks)
        with patch.object(f.providers, "_post", fake_post):
            self.assertEqual([part async for part in media.synthesize("<tag>&")], [b"pcm"])
        self.assertIn("&lt;tag&gt;&amp;", captured["body"])
        self.assertIn("hu-HU-NoemiNeural", captured["body"])
        self.assertEqual(captured["headers"]["X-Microsoft-OutputFormat"], "raw-24khz-16bit-mono-pcm")

    async def test_cap_closes_http_before_next_chunk(self):
        self.setup_service(max_turns=1, reply_chars=60)
        self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
        closed = asyncio.Event()

        @asynccontextmanager
        async def post(*args, **kwargs):
            async def parts(size):
                yield event(delta={"content": "Szia! " + "x" * 100})
                raise RuntimeError("read past cap")
            try:
                yield NS(iter_chunked=parts)
            finally:
                closed.set()

        with patch.object(f.providers, "_post", post):
            ws = await self.drive(lambda sock: sock.turn(b"packet"))
        self.assertTrue(closed.is_set())
        self.assertEqual(ws.closed, (1000, "turns"))
        self.assertEqual(self.media.spoken, ["Szia!", f.config.GOODBYE])

    async def test_dedicated_speech_endpoints_use_only_the_override(self):
        destination = "wss://speech.example.invalid/stt"
        tts = "https://speech.example.invalid/tts"
        azure = dict(api_key="demo-only", region="test", asr_endpoint=destination,
                     tts_endpoint_env="TEST_TTS_ENDPOINT")
        with patch.dict("os.environ", {"TEST_TTS_ENDPOINT": tts}):
            settings = f.config.DemoSettings.from_config(f.profile(azure=azure))
            self.assertTrue(settings.available)
            self.assertNotIn("speech.example.invalid", repr(settings))
            azure["asr_endpoint"] = "ws://speech.example.invalid/stt"
            self.assertFalse(f.config.DemoSettings.from_config(f.profile(azure=azure)).available)
        media = f.providers.Providers(NS(settings=settings, opus=Mock()))
        post = gateway(b"pcm")
        with patch.object(f.providers, "_post", post):
            self.assertEqual([part async for part in media.synthesize("Szia!")], [b"pcm"])
        self.assertEqual(post.call_args.args[0], tts)
        self.assertEqual(post.call_args.kwargs["headers"]["Ocp-Apim-Subscription-Key"], "demo-only")
        sdk = Mock()
        turn = f.worker.SpeechTurn(Mock())
        sdk.audio.PushAudioInputStream.return_value.close.side_effect = turn.stopped.set
        turn.run(sdk, settings.asr_key, settings.asr_region, False, [], settings.asr_endpoint)
        sdk.SpeechConfig.assert_called_once_with(subscription="demo-only", endpoint=destination)

    async def test_gateway_without_usage_and_total_event_limit(self):
        media = f.providers.Providers(NS(settings=self.settings, opus=Mock()))
        usage = []
        post = gateway(event(delta={"content": "Szia!"}), b"data: [DONE]")
        with patch.object(f.providers, "_post", post):
            self.assertEqual([d async for d in media.complete([], AsyncMock(side_effect=usage.append))], ["Szia!"])
        self.assertEqual(usage, [])
        oversized = gateway(*([b":" + b"x" * 4094 + b"\n"] * 16), b"x")
        with patch.object(f.providers, "_post", oversized), self.assertRaises(ValueError):
            await anext(media.complete([], AsyncMock(side_effect=usage.append)))

    async def test_push_stream_only_and_late_callback(self):
        sdk, rec, stream = Mock(), Mock(), Mock()
        sdk.SpeechRecognizer.return_value = rec
        sdk.audio.PushAudioInputStream.return_value = stream
        def finish():
            rec.recognized.connect.call_args.args[0](NS(result=NS(reason=sdk.ResultReason.RecognizedSpeech,
                                                                 text="Szia!")))
            rec.session_stopped.connect.call_args.args[0](None)
        stream.close.side_effect = finish
        turn = f.worker.SpeechTurn(Mock())
        self.assertEqual(turn.run(sdk, "fake", "test", False, [bytes(640)]), "Szia!")
        rec.recognized.connect.call_args.args[0](NS(result=NS(text=CANARY)))
        sdk.SpeechConfig.assert_called_once_with(subscription="fake", region="test")
        self.assertEqual(sdk.SpeechConfig.return_value.speech_recognition_language, "hu-HU")
        self.assertFalse(sdk.SpeechConfig.return_value.mock_calls or sdk.PhraseListGrammar.mock_calls)
        stream.write.assert_called_once_with(bytes(640))
        stream.close.assert_called_once()
        rec.stop_continuous_recognition_async.assert_called_once()

    async def test_auto_partial_drives_turn_end_and_final_supersedes_it(self):
        self.assertEqual(f.worker.FINAL_WAIT_S, 0.4)
        for final in (True, False):
            sdk, rec, stream = Mock(), Mock(), Mock()
            sdk.SpeechRecognizer.return_value = rec
            sdk.audio.PushAudioInputStream.return_value = stream

            def result(text):
                return NS(result=NS(reason=sdk.ResultReason.RecognizedSpeech, text=text,
                                    offset=0, duration=600000))

            def write(frame):
                if any(frame):
                    rec.recognizing.connect.call_args.args[0](result("Igen"))

            def finish():
                if final:
                    rec.recognized.connect.call_args.args[0](result("Igen!"))

            stream.write.side_effect = write
            stream.close.side_effect = finish
            # Simulate a quiet speaker heard by Azure only. Skip real waits.
            with (patch.object(f.worker, "_Detector", return_value=NS(voice=lambda _: False)),
                  patch.object(f.worker, "FINAL_WAIT_S", 0)):
                events = []
                turn = f.worker.SpeechTurn(events.append)
                frames = [b"\x01\x00" * 960] + [bytes(1920)] * 8
                text = turn.run(sdk, "fake", "test", True, frames)
                self.assertEqual(events, ["heard", "stop"])
                self.assertEqual(text, "Igen!" if final else "Igen")
            rec.recognizing.connect.call_args.args[0](NS())  # Late callback is inert.
            sdk.SpeechConfig.return_value.set_property.assert_called_once_with(
                sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs, "600")
            self.assertFalse(sdk.PhraseListGrammar.mock_calls)
            self.assertEqual(stream.write.call_count, 9)

    async def test_stalled_speech_worker_is_killed_and_capacity_recovers(self):
        self.setup_service(max_sessions=1)
        pool = NS(settings=self.settings, opus=Mock(), turns=set())
        media = f.providers.Providers(pool)
        self.media.recognize = media.recognize
        self.media.deltas = ["Kész!"]
        stalled, killed = asyncio.Event(), asyncio.Event()

        async def read():
            stalled.set()
            await killed.wait()
            return b""

        pipe = Mock()
        pipe.transport.get_write_buffer_size.return_value = 0
        process = NS(stdin=pipe, stdout=NS(readline=read), returncode=None,
                     kill=Mock(side_effect=killed.set), wait=AsyncMock())
        ws = await self.socket()
        loop = asyncio.get_running_loop()
        with (patch.object(f.providers.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)) as spawn,
              patch.object(loop, "time", self.clock), patch.object(loop, "slow_callback_duration", float("inf"))):
            ws.push(ws.hello)
            ws.on_send = lambda sock, msg: sock.turn(b"packet") if (
                msg["type"] == "mcp" and msg["payload"]["id"] == 2) else None
            task = asyncio.create_task(f.session.DemoSession(self.service).run(ws))
            try:
                await stalled.wait()
                with self.assertRaises(f.providers.Overloaded):
                    media.recognize(False)
                while not pipe.close.called:
                    await asyncio.sleep(0)
                self.clock.advance(f.session.RECOGNITION_TIMEOUT_S + 0.1)
                await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertNotIn(self.settings.asr_key, str(spawn.call_args))
        self.assertEqual(ws.closed, (1011, "unavailable"))
        self.assertTrue(killed.is_set())
        process.wait.assert_awaited_once()
        self.assertFalse(pool.turns or self.service.active or self.ledger.held)
        output = [b'["heard",""]\n', b'["stop",""]\n', b'["result","Szia!"]\n']
        process.stdout = NS(readline=AsyncMock(side_effect=output))
        with patch.object(f.providers.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)):
            turn = media.recognize(True)
            turn.write(bytes(640))
            self.assertEqual(await turn.finish(), "Szia!")
            self.assertTrue(turn.heard.is_set() and turn.auto_stop.is_set())
            await turn.close()
        self.assertFalse(pool.turns)

    async def test_gateway_length_keeps_sentences_and_drops_incomplete_tail(self):
        self.setup_service(max_turns=1)
        for content, expected in (("Igen! Befejezetlen", ["Igen!"]), ("Befejezetlen", [])):
            self.media = f.Media()
            self.media.complete = f.providers.Providers(NS(settings=self.settings, opus=Mock())).complete
            post = gateway(event(delta={"content": "🙂 " + content}),
                           event(delta={}, finish_reason="length"), RuntimeError("read after terminal"))
            with patch.object(f.providers, "_post", post):
                ws = await self.drive(lambda sock: sock.turn(b"packet"))
            self.assertEqual(ws.closed, (1000, "turns"))
            self.assertEqual(self.media.spoken, expected + [f.config.GOODBYE])
            self.assertNotIn("Befejezetlen", str(ws.out))

    async def test_log_filters_before_bridge(self):
        with patch.dict(sys.modules, {k: Mock() for k in (
                "loguru", "config.config_loader", "config.settings", "core.utils.cache.manager")}), \
                patch.object(logging, "getLogger", return_value=Mock(handlers=[])):
            logger = load_module("server_logger", "a1_logger")
        check = logger._PublicSocketFilter()
        ws = NS()
        self.assertFalse(check.filter(NS(websocket=ws, msg="< GET %s HTTP/1.1", args=(f.common.WS_PATH,))))
        self.assertFalse(check.filter(NS(websocket=ws, msg=CANARY)))
        self.assertTrue(check.filter(NS(websocket=NS(), msg=CANARY)))
        marker = f.common.private_logs.set(True)
        try:
            logger._StdlibLogBridge().emit(NS())
        finally:
            f.common.private_logs.reset(marker)
        logger.logger.bind.assert_not_called()
        f.handler.AccessLogger().log(NS(path=f.common.MINT_PATH), None, 0)
