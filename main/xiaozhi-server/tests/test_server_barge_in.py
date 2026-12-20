"""Offline tests for server-side barge-in (core/utils/stop_phrases.py, core/utils/barge_in.py)."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core.utils import barge_in
from core.utils.stop_phrases import StopSpotter, fold


class StopSpotterTests(unittest.TestCase):
    def setUp(self):
        self.s = StopSpotter()
        self.s.add_spoken("🙂 Egyszer volt, hol nem volt, élt egy kis róka, Pipacs.")
        self.s.add_spoken("Elindult az erdőbe, és elég sokáig ment.")

    def test_fold(self):
        self.assertEqual(fold("Állj meg, Robi!"), "allj meg robi")

    def test_child_phrases(self):
        self.assertEqual(self.s.match("Figyelj, Robi!"), "figyelj robi")
        self.assertEqual(self.s.match("Állj meg!"), "allj meg")
        self.assertEqual(self.s.match("Hagyd abba a mesét"), "hagyd abba")

    def test_phrase_inside_echo_transcript(self):
        # Azure often puts the robot's echo and the child's word in one transcript.
        self.assertEqual(self.s.match("elindult az erdőbe állj"), "allj")

    def test_robot_saying_it_is_ignored(self):
        self.assertIsNone(self.s.match("elég sokáig ment"))
        self.assertIsNone(self.s.match("egy kis róka"))

    def test_window_forgets_old_sentences(self):
        for i in range(4):
            self.s.add_spoken(f"Ez a {i}. mondat.")
        self.assertEqual(self.s.match("elég"), "eleg")

    def test_longer_words_of_the_robot_are_echo(self):
        s = StopSpotter(phrases=["csend", "elég", "állj"])
        s.add_spoken("Egy reggel a tenger nagyon csendes volt.")
        s.add_spoken("Eléggé fáradt volt már.")
        self.assertIsNone(s.match("ez reggeli csend"))
        self.assertIsNone(s.match("a rokonok barlangja eléggé elég"))
        self.assertEqual(s.match("állj"), "allj")

    def test_phrase_ending_a_partial_waits_for_the_next_one(self):
        s = StopSpotter()
        self.assertIsNone(s.match("a tenger stop", final=False))
        self.assertIsNone(s.match("a tenger stoppolt", final=False))  # it was a cut word
        self.assertIsNone(s.match("a róka állj", final=False))
        self.assertEqual(s.match("a róka állj", final=False), "allj")
        self.assertEqual(s.match("figyelj robi és még", final=False), "figyelj robi")  # not at the end
        self.assertEqual(s.match("a róka állj", final=True), "allj")  # a final never waits

    def test_no_csend_by_default(self):
        self.assertIsNone(StopSpotter().match("csend"))

    def test_r24_story_echo_does_not_stop(self):
        # Real transcripts of 2026-12-20 16:11 and 16:13, both fired before this fix.
        s = StopSpotter()
        for sentence in ("Boci ilyenkor elbújt egy nagy kőszikla mögött",
                         "Egyszer azt mondta magában: \"Biztos rossz az énekem",
                         "Egy reggel a tenger nagyon csendes volt", "Boci kiúszott a sziklák közül"):
            s.add_spoken(sentence)
        self.assertIsNone(s.match("még egy kis ruda a teddy dolgom van hogy megetek rajta beszéd ilyenkor "
                                  "elbújt egy nagyficamögött azt mondta magában biztos láttad énnekem "
                                  "ez reggeli csend", final=False))
        self.assertIsNone(s.match("egyedül a cameron csendes csendes sport tetszik már a stop", final=False))

    def test_echo_share(self):
        self.assertTrue(self.s.is_echo(fold("elindult az erdőbe és")))
        self.assertFalse(self.s.is_echo(fold("figyelj robi állj")))


class FakeStream:
    def __init__(self):
        self.frames = []

    def write(self, frame):
        self.frames.append(frame)

    def close(self):
        pass


async def drain():
    """Wait for the tasks barge_in scheduled (a fixed sleep is too short on a slow box)."""
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    await asyncio.gather(*tasks)


def make_conn(**kw):
    ws = SimpleNamespace(send=AsyncMock())
    c = SimpleNamespace(features={"barge_in": True}, config={"barge_in": {"enabled": True}}, client_is_speaking=True,
                        websocket=ws, session_id="s1", asr=None, logger=Mock(), story_active=True)
    c.__dict__.update(kw)
    return c


class InterceptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.streams = []

        def start(session):
            session.stream = FakeStream()
            session.recognizer = None
            self.streams.append(session.stream)

        patcher = patch.object(barge_in._Session, "_start", start)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher2 = patch.object(barge_in, "sdk", object())
        patcher2.start()
        self.addCleanup(patcher2.stop)

    async def test_unsupported_device_passes_through(self):
        c = make_conn(features={})
        self.assertFalse(barge_in.intercept(c, b"x", True))

    async def test_outside_a_story_playback_audio_is_dropped(self):
        c = make_conn(story_active=False)
        for _ in range(10):
            self.assertTrue(barge_in.intercept(c, b"q", True))  # kept from the ASR turn
        self.assertIsNone(getattr(c, "_barge", None))  # but never sent to Azure
        self.assertEqual(self.streams, [])

    async def test_frames_during_speech_are_kept_from_asr_and_gated_by_vad(self):
        c = make_conn()
        for _ in range(7):
            self.assertTrue(barge_in.intercept(c, b"q", False))
        self.assertEqual(self.streams, [])  # silence only: nothing sent to Azure
        self.assertTrue(barge_in.intercept(c, b"v", True))
        frames = self.streams[0].frames
        self.assertEqual(frames, [b"q"] * barge_in.PREROLL_FRAMES + [b"v"])
        for _ in range(barge_in.HANGOVER_FRAMES + 2):
            barge_in.intercept(c, b"t", False)
        self.assertEqual(frames.count(b"t"), barge_in.HANGOVER_FRAMES)

    async def test_tail_after_speech_is_swallowed_then_released(self):
        c = make_conn()
        barge_in.intercept(c, b"v", True)
        c.client_is_speaking = False
        self.assertTrue(barge_in.intercept(c, b"v", True))
        self.assertIsNone(getattr(c, "_barge"))
        c._barge_tail_until = 0.0
        self.assertFalse(barge_in.intercept(c, b"v", True))

    async def test_stop_phrase_sends_barge_in_once(self):
        c = make_conn()
        barge_in.spoken(c, "A róka elindult az erdőbe.")
        barge_in.intercept(c, b"v", True)
        session = c._barge
        with patch.object(barge_in, "FALLBACK_ABORT_S", 0):
            session.on_text("a róka elindult", False)
            c.websocket.send.assert_not_called()
            session.on_text("a róka elindult figyelj robi", False)
            session.on_text("figyelj robi állj", True)
            c.client_is_speaking = False  # the device aborted on its own
            await drain()
        c.websocket.send.assert_awaited_once()
        sent = json.loads(c.websocket.send.await_args.args[0])
        self.assertEqual(sent["type"], "barge_in")
        self.assertEqual(sent["text"], "figyelj robi")

    async def test_server_aborts_if_device_keeps_speaking(self):
        c = make_conn()
        barge_in.intercept(c, b"v", True)
        abort = AsyncMock()
        with patch.object(barge_in, "FALLBACK_ABORT_S", 0), \
                patch.object(barge_in, "_abort_handler", return_value=abort):
            c._barge.on_text("állj", False)  # in a story pause a partial ending in it is enough
            await drain()
        abort.assert_awaited_once_with(c)

    async def test_story_pause_stop_needs_no_second_partial(self):
        c = make_conn()
        barge_in.intercept(c, b"v", True)
        with patch.object(barge_in, "_abort_handler", return_value=AsyncMock()):
            c._barge.on_text("a róka állj", False)
            c.client_is_speaking = False  # the device aborted on its own
            await drain()
        sent = json.loads(c.websocket.send.await_args.args[0])
        self.assertEqual((sent["type"], sent["text"]), ("barge_in", "allj"))

    async def test_off_by_default(self):
        c = make_conn(config={})
        self.assertTrue(barge_in.intercept(c, b"v", True))  # still kept from the ASR turn
        self.assertIsNone(getattr(c, "_barge", None))
        self.assertEqual(self.streams, [])

    async def test_disabled_keeps_frames_from_asr_without_spotting(self):
        c = make_conn(config={"barge_in": {"enabled": False}})
        self.assertTrue(barge_in.intercept(c, b"v", True))
        self.assertIsNone(getattr(c, "_barge", None))
        self.assertEqual(self.streams, [])


if __name__ == "__main__":
    unittest.main()
