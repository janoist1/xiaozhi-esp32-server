"""Offline turn lifecycle tests. No Azure SDK, server dependencies or real clock needed."""
import asyncio
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ASR = Path(__file__).resolve().parents[1] / "core" / "providers" / "asr"
from tests.ai_robot_paths import load_module

phrases = load_module("asr_phrases", "phrases")
turn_end = load_module("asr_turn_end", "turn_end")


class FakeBase:
    preroll_ms = 600

    async def receive_audio(self, conn, frame, voiced):
        conn.asr_audio.append(frame)

    async def handle_voice_stop(self, conn, frames):
        path = None if self.delete_audio_file else self.save_audio_to_file(frames, conn.session_id)
        artifacts = SimpleNamespace(pcm_bytes=b"".join(frames), file_path=path)
        conn.text, _ = await self.speech_to_text(frames, conn.session_id, artifacts)


def load_stream():
    logger = Mock()
    logger.bind.return_value = logger
    azure = SimpleNamespace(
        ASRProvider=Mock(return_value=Mock(output_dir="tmp/")), NOT_UNDERSTOOD_MIN_CLIP_S=1.0,
        DEFAULT_CORRECTIONS={}, _build_corrections=lambda extra: extra,
        _correct=lambda text, rules: text.replace("Gond újra", "Mondd újra"),
    )
    stubs = {
        "config.logger": SimpleNamespace(setup_logging=lambda: logger),
        "core.providers.asr.azure": azure,
        "core.providers.asr.base": SimpleNamespace(ASRProviderBase=FakeBase),
        "core.providers.asr.dto.dto": SimpleNamespace(InterfaceType=SimpleNamespace(STREAM=1)),
        "core.providers.asr.phrases": phrases,
        "core.providers.asr.turn_end": turn_end,
        "core.utils": SimpleNamespace(phrase_learning=None),
        "core.utils.util": SimpleNamespace(speech_lead_in=lambda frames, preroll_ms: frames, tail_bytes=lambda frames, preroll_ms: frames),
        "numpy": SimpleNamespace(),
        "azure": None,
    }
    spec = importlib.util.spec_from_file_location("azure_stream", ASR / "azure_stream.py")
    stream = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(stream)
    stream.sdk = SimpleNamespace(ResultReason=SimpleNamespace(NoMatch="NoMatch"),
                                 NoMatchReason=SimpleNamespace(InitialSilenceTimeout="InitialSilenceTimeout"))
    stream.time = Mock()
    stream._Turn.normalize = lambda self, frame: frame
    return stream


class StreamTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stream = load_stream()
        self.now = self.stream.time.monotonic
        self.conn = SimpleNamespace(
            session_id="test", asr_audio=[], client_listen_mode="auto", client_voice_stop=False,
            turn_t={}, stop_event=asyncio.Event(), websocket=SimpleNamespace(send=AsyncMock()),
        )
        self.conn.reset_audio_states = Mock(side_effect=self.conn.asr_audio.clear)
        self.config = {"turn_end": {}}
        self.provider = self.stream.ASRProvider(self.config, True)
        self.provider._start = Mock(side_effect=lambda turn: setattr(turn, "stream", Mock()))
        self.provider.handle_voice_stop = AsyncMock(wraps=self.provider.handle_voice_stop)
        self.addAsyncCleanup(self.provider.close)

    async def frame(self, at, voiced=True, data=b"x" * 1920):
        self.now.return_value = at
        await self.provider.receive_audio(self.conn, data, voiced)
        return self.provider._turn

    def final(self, text, reason="Success", detail=None):
        result = SimpleNamespace(text=text, reason=reason, offset=0, duration=0,
                                 no_match_details=SimpleNamespace(reason=detail))
        self.provider._turn.result.update(SimpleNamespace(result=result), True)

    async def finish(self, at, text, reason="Success", detail=None):
        self.now.return_value = at
        self.final(text, reason, detail)
        await self.provider._send_stop_request()

    async def test_continuation_after_complete_turn_starts_with_preroll_and_bumps_wait(self):
        turn = await self.frame(1)
        self.final("A téma egész este igen.")
        ticks = iter([1.45, 1.79, 1.81])

        async def tick(_):
            self.now.return_value = next(ticks)

        with patch.object(self.stream, "asyncio", wraps=asyncio) as loop:
            loop.sleep = tick
            await turn.watchdog
        self.assertEqual(self.conn.turn_t["eot"], 1.81)
        self.assertIn("eot=complete/800ms short=800", self.stream.logger.info.call_args.args[0])

        preroll = [bytes([i]) * 1920 for i in range(1, 5)]
        for i, frame in enumerate(preroll, start=1):
            self.assertIsNone(await self.frame(1.81 + i * 0.06, False, frame))
        self.provider._start.assert_called_once()
        voice = b"v" * 1920
        continuation = await self.frame(2.11, data=voice)
        self.assertEqual(self.provider._start.call_count, 2)
        self.assertEqual([c.args[0] for c in continuation.stream.write.call_args_list], preroll + [voice])
        self.assertEqual(self.provider.bumps, 0)
        await self.finish(4, "És még valami fontos.")
        self.assertEqual(self.provider.bumps, 1)
        self.assertEqual(self.provider.params["short_ms"], 950)

    async def test_a_turn_starts_with_the_sound_the_lead_in_keeps(self):
        self.stream.speech_lead_in = Mock(side_effect=lambda frames, preroll_ms: frames[-2:])
        for i in range(5):
            await self.frame(1 + i * 0.06, False, bytes([i]) * 1920)
        self.stream.speech_lead_in.assert_not_called()
        turn = await self.frame(1.3, data=b"v" * 1920)
        self.stream.speech_lead_in.assert_called_once()
        self.assertEqual([c.args[0][:1] for c in turn.stream.write.call_args_list], [b"\4", b"v"])
        self.assertEqual((turn.audio_bytes, len(self.conn.asr_audio)), (2 * 1920, 2))
        await self.frame(1.36, data=b"w" * 1920)
        self.stream.speech_lead_in.assert_called_once()

    async def test_the_lead_in_searches_a_bounded_tail(self):
        """The VAD can latch without opening a turn, and then the base class no longer trims."""
        self.stream.tail_bytes = Mock(side_effect=lambda frames, preroll_ms: frames[-30:])
        self.stream.speech_lead_in = Mock(side_effect=lambda frames, preroll_ms: frames)
        self.conn.asr_audio = [bytes(1920)] * 500
        turn = await self.frame(1)
        self.assertEqual(self.stream.tail_bytes.call_args.args[1], self.provider.preroll_ms)
        self.assertEqual(self.stream.speech_lead_in.call_args.args[1], 660)  # 600 ms and the frame with the voice
        self.assertEqual(turn.audio_bytes, 30 * 1920)

    async def test_push_to_talk_keeps_every_frame(self):
        self.stream.speech_lead_in = Mock()
        self.conn.client_listen_mode = "manual"
        await self.frame(1)
        self.stream.speech_lead_in.assert_not_called()

    async def test_empty_echo_does_not_meter_signal_bump_or_replace_timing(self):
        await self.frame(1)
        await self.finish(2, "Igen.")
        marks = self.conn.turn_t.copy()
        self.provider.handle_voice_stop.reset_mock()
        self.provider.rest._recognize.return_value = ("Success", "", "", 0, 0, 0)  # the REST retry hears nothing too
        for start, text, reason in [(2.1, "", "NoMatch"), (8, "...", "Success")]:
            self.assertIsNotNone(await self.frame(start, data=bytes(64000)))
            await self.finish(start + 2, text, reason)
            self.assertFalse(self.conn.asr_audio)
            self.assertEqual(self.conn.turn_t, marks)
            self.assertTrue(any("status=Empty" in c.args[0] for c in self.stream.logger.info.call_args_list))
        self.assertEqual(self.provider.bumps, 0)
        self.assertEqual(self.provider.params["short_ms"], 800)
        self.provider.handle_voice_stop.assert_not_awaited()
        self.conn.websocket.send.assert_not_awaited()

    async def test_no_match_signal_guards(self):
        for start, size, detail, emoji in [
            (1, 31998, "NotRecognized", True),
            (5, 32000, "InitialSilenceTimeout", True),
            (9, 32000, "NotRecognized", False),
            (12, 32000, "NotRecognized", True),  # exactly 2 s after the previous end
            (15.01, 32000, "NotRecognized", True),
        ]:
            self.conn.features = {"emoji": emoji}
            await self.frame(start, data=bytes(size))
            await self.finish(start + 1, "", "NoMatch", detail)
            if start < 15:
                self.conn.websocket.send.assert_not_awaited()
        self.provider.handle_voice_stop.assert_not_awaited()
        self.conn.websocket.send.assert_awaited_once()
        self.assertEqual(json.loads(self.conn.websocket.send.call_args.args[0]), {
            "type": "llm", "text": "", "emotion": "dont_understand", "session_id": "test",
        })

    async def test_late_final_uses_start_time_for_cutoff_and_preserves_learning(self):
        await self.frame(1)
        await self.finish(2, "Mesélj egy mesét.")
        turn = await self.frame(3)
        self.stream.phrase_learning = SimpleNamespace(
            last_bot_reply=Mock(return_value="Tessék?"), record_turn=Mock(return_value=[])
        )
        turn.stream.close.side_effect = lambda: self.final("Gond újra!")
        self.now.return_value = 5
        await self.provider._finish(turn, "empty", 1200)
        self.assertEqual(self.conn.text, "Mondd újra!")
        self.stream.phrase_learning.record_turn.assert_called_once_with(
            None, "Mondd újra!", raw_text="Gond újra!", bot_reply="Tessék?"
        )
        self.assertEqual(self.conn.turn_t, dict(speech_end=3, eot=5, asr_final=5))
        self.stream.logger.info.assert_any_call("turn_end: short_ms 800 -> 950 (pauses p75 0, bumps 1)")
        self.assertEqual(turn_end.turn_end_wait("Mesélj egy mesét", self.provider.params), (950, "complete"))
        self.assertEqual(turn_end.turn_end_wait("Mondd újra", self.provider.params), (450, "quick"))
        self.assertEqual(turn_end.turn_end_wait("mondd", self.provider.params), (1800, "incomplete"))
        self.assertEqual(self.config["turn_end"], {})
        await self.frame(8)
        await self.finish(9, "Elég.")
        self.assertEqual(self.provider.bumps, 1)
        self.assertIn("short=950", self.stream.logger.info.call_args.args[0])

    async def test_bumps_decay_after_five_clean_turns(self):
        await self.frame(1)
        await self.finish(2, "Első mondat.")
        await self.frame(3)
        await self.finish(4, "Folytatás.")  # started 1 s after the previous turn → cut-off bump
        self.assertEqual(self.provider.bumps, 1)
        self.assertEqual(self.provider.params["short_ms"], 950)
        for i in range(5):
            await self.frame(10 + i * 10)
            await self.finish(11 + i * 10, "Rendben.")
        self.assertEqual(self.provider.bumps, 0)
        self.assertEqual(self.provider.params["short_ms"], 800)

    async def test_only_resumed_silences_enter_rolling_window(self):
        await self.frame(1)
        await self.frame(1.05, False)
        await self.frame(1.2)
        await self.frame(1.3, False)
        await self.frame(1.9)
        self.assertEqual(list(self.provider.pauses_ms), [700])
        self.assertEqual(self.provider.params["short_ms"], 800)
        for i in range(8):
            await self.frame(2 + i * 0.25, False)
            await self.frame(2.15 + i * 0.25)
        self.assertEqual(list(self.provider.pauses_ms), [250] * 8)
        self.assertEqual(self.provider.params["short_ms"], 600)

    async def test_configured_short_wait_bounds(self):
        provider = self.stream.ASRProvider(
            {"turn_end": {"short_ms": "850", "min_short_ms": "700", "adaptive_max_ms": "1000"}}, True
        )
        self.addAsyncCleanup(provider.close)
        self.assertEqual(provider.params["short_ms"], 850)
        provider.pauses_ms.extend([250, 300, 350])
        provider._adapt_short_wait()
        self.assertEqual(provider.params["short_ms"], 700)
        provider.bumps = 3
        provider._adapt_short_wait()
        self.assertEqual(provider.params["short_ms"], 1000)

    async def test_empty_stream_result_retries_rest_once_and_delivers(self):
        await self.frame(1)
        await self.finish(2, "Igen.")
        self.provider.handle_voice_stop.reset_mock()
        recognize = self.provider.rest._recognize
        recognize.reset_mock()

        def retry(*args, **kwargs):
            self.conn.sentence_id = "follow-up"  # output changed during REST, input is still valid
            return "Success", "Nem hallasz?", "Nem hallasz?", 0.3, 0, 12

        recognize.side_effect = retry
        await self.frame(10, data=bytes(64000))      # 2 s clip, 8 s after the previous turn
        await self.finish(12, "", "Success")         # Azure streaming returned nothing
        recognize.assert_called_once()
        self.provider.handle_voice_stop.assert_awaited_once()   # metered like any turn
        self.assertEqual(self.conn.text, "Nem hallasz?")
        self.stream.logger.info.assert_any_call("stream empty → REST retry: Nem hallasz?")

    async def test_empty_echo_or_short_clip_gets_no_rest_retry(self):
        await self.frame(1)
        await self.finish(2, "Igen.")
        self.provider.handle_voice_stop.reset_mock()
        recognize = self.provider.rest._recognize
        recognize.reset_mock()
        recognize.return_value = ("Success", "Igen, és az ott a robot", "Igen, és az ott a robot", 0, 0, 0)
        await self.frame(2.6, data=bytes(64000))     # echo / tail: starts 0.6 s after the turn → no retry
        await self.finish(4.6, "", "Success")
        await self.frame(10, data=bytes(32000))      # real gap, but only a 1 s clip → no retry
        await self.finish(11, "", "Success")
        recognize.assert_not_called()
        self.provider.handle_voice_stop.assert_not_awaited()

    async def test_rest_fallback_checks_words_and_reason_before_metering(self):
        self.stream.sdk = None
        recognize = self.provider.rest._recognize
        recognize.side_effect = [
            ("Success", "", "", 0, 0, 0),
            ("NoMatch", "", "", 0, 0, 0),
            ("Success", "Gond újra.", "Mondd újra.", 0, 0, 0),
        ]
        for start in (1, 5, 9):
            await self.frame(start, data=bytes(32000))
            await self.provider._send_stop_request()
            if start == 1:
                self.conn.websocket.send.assert_not_awaited()
        self.conn.websocket.send.assert_awaited_once()
        self.provider.handle_voice_stop.assert_awaited_once()
        self.assertEqual(self.conn.text, "Mondd újra.")
        self.assertEqual(recognize.call_count, 3)

    async def test_rest_debug_audio_path_is_reused(self):
        self.stream.sdk = None
        self.provider.delete_audio_file = False
        recognize = self.provider.rest._recognize
        recognize.return_value = ("Success", "Szia.", "Szia.", 0, 0, 0)
        with patch.object(FakeBase, "save_audio_to_file", create=True, return_value="clip.wav") as save:
            await self.frame(1, data=b"ab")
            await self.provider._send_stop_request()
        save.assert_called_once_with([b"ab"], "test")
        recognize.assert_called_once_with(b"ab", "clip.wav")


if __name__ == "__main__":
    unittest.main()
