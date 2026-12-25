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
from core import turn_repair, turn_settings, turn_stats, voiceid  # noqa: F401 (load_stream() hides core.utils, which they need)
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
    stream.turn_stats = Mock()  # Its file.
    stream.turn_settings = SimpleNamespace(defaults=turn_settings.defaults, effective=lambda params: turn_settings.defaults(params)[0])  # Its file, too.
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

    async def test_a_failed_stream_keeps_a_careful_wait(self):
        """Without words there is nothing to judge, and REST reads the whole recording afterwards."""
        turn = await self.frame(1)
        self.provider.rest._recognize.return_value = ("Success", "Rajzolj egy kutyát!", "Rajzolj egy kutyát!", 0, 0, 0)
        turn.result.fail("4429")
        ticks = iter([1.8, 2.4, 2.49, 2.51])

        async def tick(_):
            self.now.return_value = next(ticks)
            self.conn.client_voice_stop = True

        with patch.object(self.stream, "asyncio", wraps=asyncio) as loop:
            loop.sleep = tick
            await turn.watchdog
        self.assertEqual(self.conn.turn_t["eot"], 2.51)
        self.assertIn("eot=failed/1500ms", self.stream.logger.info.call_args.args[0])

    async def among_voices(self, text, ticks, last_words=1, start=1, **settings):
        """The voice never ends, the last word came at last_words. When the turn has ended, or None."""
        self.provider._settle = Mock()
        self.provider.by_words = settings.get("on", True)
        turn = await self.frame(start)
        self.now.return_value = last_words
        self.final(text)
        left = iter(ticks)

        async def tick(_):
            at = next(left, None)
            if at is None:
                turn.watchdog.cancel()
                return await asyncio.sleep(0)
            self.now.return_value = turn.last_voice = at
            turn.audio_bytes = round((at - start) * 32000)
            turn.speech_end = at - start

        with patch.object(self.stream, "asyncio", wraps=asyncio) as loop:
            loop.sleep = tick
            try:
                await turn.watchdog
            except asyncio.CancelledError:
                return None
        return self.conn.turn_t.get("eot")

    async def test_among_voices_the_turn_ends_when_the_words_do(self):
        self.assertEqual(await self.among_voices("Mikrobi, mondj egy viccet!", [1.9, 2.1, 2.19, 2.21, 2.3]), 2.21)
        self.assertIn("by words", self.stream.logger.info.call_args.args[0])
        self.assertIsNone(self.provider._last_judged)  # What follows at once is no second half.
        self.assertEqual(self.provider._last_word_end, -self.stream.math.inf)

    async def test_without_his_name_only_a_long_turn_ends_by_words(self):
        self.assertEqual(await self.among_voices("Mondj egy viccet!", [3, 5, 8.9, 9.1, 9.5]), 9.1)

    async def test_words_that_need_a_longer_wait_get_it(self):
        self.assertEqual(await self.among_voices("Robi, várj, gondolkodom", [3, 5.4, 5.6, 7]), 5.6)

    async def test_switched_off_only_silence_ends_the_turn(self):
        self.assertIsNone(await self.among_voices("Mikrobi, mondj egy viccet!", [3, 9, 20], on=False))

    async def test_an_unfinished_text_never_ends_by_words(self):
        with patch.object(self, "final", lambda text: self.provider._turn.result.update(SimpleNamespace(result=SimpleNamespace(text=text, reason="Success", offset=0, duration=0)), False)):
            self.assertIsNone(await self.among_voices("Mikrobi, mondj egy", [3, 9, 20]))

    async def test_continuation_after_complete_turn_starts_with_preroll_and_is_logged_as_a_cutoff(self):
        turn = await self.frame(1)
        self.final("Mi a téma?")
        ticks = iter([1.45, 1.89, 1.91])

        async def tick(_):
            self.now.return_value = next(ticks)

        with patch.object(self.stream, "asyncio", wraps=asyncio) as loop:
            loop.sleep = tick
            await turn.watchdog
        self.assertEqual(self.conn.turn_t["eot"], 1.91)
        self.assertIn("eot=complete/900ms situation=talk", self.stream.logger.info.call_args.args[0])

        preroll = [bytes([i]) * 1920 for i in range(1, 5)]
        for i, frame in enumerate(preroll, start=1):
            self.assertIsNone(await self.frame(1.91 + i * 0.06, False, frame))
        self.provider._start.assert_called_once()
        voice = b"v" * 1920
        continuation = await self.frame(2.21, data=voice)
        self.assertEqual(self.provider._start.call_count, 2)
        self.assertEqual([c.args[0] for c in continuation.stream.write.call_args_list], preroll + [voice])
        self.assertEqual(self.provider.cutoffs, 0)
        await self.finish(4, "És még valami fontos.")
        self.assertEqual(self.provider.cutoffs, 1)
        self.stream.logger.info.assert_any_call("turn_end: likely cut-off, 0.30s after the previous turn (1 on this connection)")

    async def test_a_word_begun_before_the_turn_ended_starts_the_next_turn(self):
        """The VAD notices a voice late, so the first sounds of the next word are already in the audio of the old turn."""
        frame = lambda n: bytes([n]) * 1920
        await self.frame(1, data=frame(1))
        for n in range(2, 5):
            await self.frame(1 + n * 0.06, False, frame(n))
        await self.finish(1.3, "Mesélj egy.")
        self.assertEqual(b"".join(self.provider.handle_voice_stop.call_args.args[1]), b"".join(map(frame, range(1, 5))))
        self.assertIsNone(self.provider._turn)
        turn = await self.frame(1.36, data=frame(5))
        self.assertEqual(b"".join(c.args[0] for c in turn.stream.write.call_args_list), b"".join(map(frame, range(2, 6))))  # Not the old word.

    async def test_nothing_is_left_over_after_a_voice_or_with_push_to_talk(self):
        await self.frame(1)
        await self.finish(1.1, "Szia.")
        self.assertEqual(self.conn.asr_audio, [])
        self.conn.client_listen_mode = "manual"
        await self.frame(2)
        await self.frame(2.06, False)
        await self.finish(2.1, "Szia.")
        self.assertEqual(self.conn.asr_audio, [])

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
        self.assertEqual(self.provider.cutoffs, 0)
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
        self.assertEqual(self.provider.cutoffs, 1)
        await self.frame(8)
        await self.finish(9, "Elég.")
        self.assertEqual(self.provider.cutoffs, 1)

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
        self.conn.client_is_speaking = True
        await self.frame(2.6, data=bytes(64000))     # echo / tail: starts 0.6 s after the turn → no retry
        await self.finish(4.6, "", "Success")
        await self.frame(10, data=bytes(32000))      # real gap, but only a 1 s clip → no retry
        await self.finish(11, "", "Success")
        recognize.assert_not_called()
        self.provider.handle_voice_stop.assert_not_awaited()

    async def test_without_the_repair_a_name_is_a_first_half_like_any_other(self):
        await self.frame(1)
        await self.finish(4, "Robi!")
        self.provider.handle_voice_stop.reset_mock()
        self.provider.rest._recognize.return_value = ("Success", "Elestem.", "Elestem.", 0, 0, 0)
        await self.frame(4.6, data=bytes(64000))
        await self.finish(6.6, "", "Success")
        self.provider.handle_voice_stop.assert_awaited_once()

    async def test_the_second_half_of_a_cut_turn_gets_a_rest_retry(self):
        """It comes right behind words, and the robot was still silent when it began: no echo."""
        await self.frame(1)
        await self.finish(2, "Képzeld.")
        self.provider.handle_voice_stop.reset_mock()
        self.provider.rest._recognize.return_value = ("Success", "Elestem.", "Elestem.", 0, 0, 0)
        await self.frame(2.6, data=bytes(64000))
        await self.finish(4.6, "", "Success")
        self.provider.handle_voice_stop.assert_awaited_once()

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
