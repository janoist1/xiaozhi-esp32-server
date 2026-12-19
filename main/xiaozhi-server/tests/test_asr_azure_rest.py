"""Offline tests for the shared Azure REST provider."""
import sys as _sys
from pathlib import Path as _P
_sys.path.insert(0, str(_P(__file__).resolve().parent))
from ai_robot_paths import ROOT, patch_path, patch_dir_for  # noqa: E402
import asyncio
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

try:
    import numpy
except ImportError:
    numpy = None


class FakeBase:
    async def handle_voice_stop(self, conn, frames):
        artifacts = SimpleNamespace(pcm_bytes=b"".join(frames), file_path=None)
        # Upstream can schedule ASR in a child task alongside voiceprint identification.
        conn.result = await asyncio.create_task(self.speech_to_text(frames, conn.session_id, artifacts))
        if conn.result[0]:
            await conn.start_chat(conn.result[0])


def connection(session_id):
    return SimpleNamespace(session_id=session_id, stop_event=threading.Event(),
                           start_chat=AsyncMock(), websocket=SimpleNamespace(send=AsyncMock()))


class AzureRestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.artifacts = SimpleNamespace(pcm_bytes=b"\x01\x00" * 16000, file_path=None)
        self.log = Mock()
        self.log.bind.return_value = self.log
        self.http = Mock()
        self.response = self.http.post.return_value
        self.response.status_code = 200
        self.response.json.return_value = {"RecognitionStatus": "Success", "DisplayText": "Gond újra!"}
        stubs = {
            "config.logger": SimpleNamespace(setup_logging=lambda: self.log),
            "core.providers.asr.base": SimpleNamespace(ASRProviderBase=FakeBase),
            "core.providers.asr.dto.dto": SimpleNamespace(InterfaceType=SimpleNamespace(NON_STREAM=0)),
            "requests": SimpleNamespace(Session=lambda: self.http),
            "numpy": numpy if numpy is not None else SimpleNamespace(),
        }
        path = patch_path("asr_azure.py")
        timing = importlib.util.spec_from_file_location("turn_timing", patch_path("turn_timing.py"))
        helper = importlib.util.module_from_spec(timing)
        timing.loader.exec_module(helper)
        stubs["core.utils"] = SimpleNamespace(turn_timing=helper)
        spec = importlib.util.spec_from_file_location("asr_azure", path)
        azure = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, stubs):
            spec.loader.exec_module(azure)
        if numpy is None:
            azure._normalize = lambda pcm: (pcm, 24.0)
        config = {"api_key": "fake", "region": "test", "output_dir": tmp.name,
                  "corrections": {"teszt": "próba"}}
        self.provider = azure.ASRProvider(config, delete_audio_file=True)

    async def test_loop_ticks_during_post(self):
        posting = threading.Event()

        def slow_post(*args, **kwargs):
            posting.set()
            time.sleep(0.3)
            posting.clear()
            return self.response

        self.http.post.side_effect = slow_post
        task = asyncio.create_task(self.provider.speech_to_text([], "a", self.artifacts))
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.01)
            if posting.is_set():
                ticks += 1
        self.assertEqual(await task, ("Mondd újra!", None))
        self.assertGreater(ticks, 1)

    async def test_corrections_and_debug_wav(self):
        raw = "Gond újra, mond újra! Teszt, tesztel."
        fixed = "Mondd újra, mondd újra! Próba, tesztel."
        self.response.json.return_value["DisplayText"] = raw
        directory = Path(self.provider.output_dir)
        self.artifacts.file_path = str(directory / "clip.wav")
        result = await self.provider.speech_to_text([], "a", self.artifacts)
        self.assertEqual(result, (fixed, self.artifacts.file_path))
        self.log.info.assert_called_with(f"Azure ASR corrected: {raw!r} -> {fixed!r}")
        kwargs = self.http.post.call_args.kwargs
        self.assertEqual(kwargs["timeout"], (3, 10))
        self.assertTrue(kwargs["data"].startswith(b"RIFF"))
        self.assertEqual((directory / "clip_norm.wav").read_bytes(), kwargs["data"])

    async def test_changed_session_does_not_affect_other_connection(self):
        old, live = connection("old"), connection("live")
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def post(*args, **kwargs):
            if self.http.post.call_count == 1:
                loop.call_soon_threadsafe(started.set)
                release.wait(timeout=2)
            return self.response

        self.http.post.side_effect = post
        frames = [self.artifacts.pcm_bytes]
        pending = asyncio.create_task(self.provider.handle_voice_stop(old, frames))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            old.session_id = "new"
            await self.provider.handle_voice_stop(live, frames)
        finally:
            release.set()
        await pending
        self.assertEqual(old.result, ("", None))
        old.start_chat.assert_not_awaited()
        live.start_chat.assert_awaited_once_with("Mondd újra!")
        self.assertNotIn("asr_final", getattr(old, "turn_t", {}))
        self.assertIsInstance(live.turn_t["asr_final"], float)
        self.log.info.assert_any_call("Azure ASR result dropped (stale)")

    async def test_closed_connection_drops_result(self):
        conn = connection("a")

        def post(*args, **kwargs):
            conn.stop_event.set()
            return self.response

        self.http.post.side_effect = post
        await self.provider.handle_voice_stop(conn, [self.artifacts.pcm_bytes])
        self.assertEqual(conn.result, ("", None))
        conn.start_chat.assert_not_awaited()
        self.log.info.assert_called_once_with("Azure ASR result dropped (stale)")

    async def test_no_match_signal(self):
        conn = connection("a")
        self.response.json.return_value = {"RecognitionStatus": "NoMatch"}
        await self.provider.handle_voice_stop(conn, [self.artifacts.pcm_bytes])
        conn.start_chat.assert_not_awaited()
        conn.websocket.send.assert_awaited_once()
        self.assertEqual(json.loads(conn.websocket.send.call_args.args[0]), {
            "type": "llm", "text": "", "emotion": "dont_understand", "session_id": "a",
        })
        self.assertFalse(self.provider._not_understood)

    async def test_stream_fallback_in_fresh_loop(self):
        result = await asyncio.to_thread(
            asyncio.run, self.provider.speech_to_text([], "a", self.artifacts)
        )
        self.assertEqual(result, ("Mondd újra!", None))

    async def test_http_failure(self):
        self.response.status_code = 503
        self.response.text = "Unavailable"
        self.assertEqual(await self.provider.speech_to_text([], "a", self.artifacts), ("", None))
        self.log.error.assert_called_once_with("Azure ASR failed: HTTP 503: Unavailable")
