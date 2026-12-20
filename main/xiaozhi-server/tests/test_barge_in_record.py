"""Offline tests for core/utils/barge_in_record.py and its hooks in core/utils/barge_in.py."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core.utils import barge_in, barge_in_record

FRAME = b"\x01\x00" * 960  # 60 ms of 16 kHz audio


class FakeStream:
    def write(self, frame):
        pass

    def close(self):
        pass


def make_conn(**config):
    return SimpleNamespace(features={"barge_in": True}, config={"barge_in": config}, client_is_speaking=True,
                           websocket=SimpleNamespace(send=AsyncMock()), session_id="abc-123", device_id="dev",
                           asr=None, logger=Mock())


class WriteTests(unittest.TestCase):
    def test_flac_and_sidecar(self):
        import soundfile as sf

        rec = barge_in_record.Recording(make_conn())
        rec.event("tts", text="Egyszer volt.")
        for _ in range(25):
            rec.add(FRAME)
        rec.event("stop", phrase="allj", text="állj", final=False)
        with tempfile.TemporaryDirectory() as root:
            path = barge_in_record.write(rec, root, 0, ended="stop", stop="allj")
            audio, rate = sf.read(path, dtype="int16")
            meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            leftovers = list(Path(path.parent).glob(".bargein-*"))
        self.assertEqual(rate, 16000)
        self.assertEqual(len(audio), 25 * 960)
        self.assertEqual(path.parent.name, rec.ts[:10])
        self.assertEqual(meta["duration"], 1.5)
        self.assertEqual(meta["events"], [{"t": 0.0, "type": "tts", "text": "Egyszer volt."},
                                          {"t": 1.5, "type": "stop", "phrase": "allj", "text": "állj",
                                           "final": False}])
        self.assertEqual((meta["ended"], meta["stop"], meta["audio"]), ("stop", "allj", path.name))
        self.assertEqual(meta["session_id"], "abc-123")
        self.assertEqual(leftovers, [])

    def test_short_or_low_disk_is_skipped(self):
        rec = barge_in_record.Recording(make_conn())
        rec.add(FRAME)
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(barge_in_record.write(rec, root, 0))
            for _ in range(30):
                rec.add(FRAME)
            with patch.object(barge_in_record, "_free_gb", return_value=1.0):
                self.assertIsNone(barge_in_record.write(rec, root, 5))
            self.assertEqual(list(Path(root).rglob("*")), [])

    def test_memory_cap(self):
        rec = barge_in_record.Recording(make_conn())
        with patch.object(barge_in_record, "MAX_SECONDS", 1):
            for _ in range(40):
                rec.add(FRAME)
        self.assertLess(len(rec.pcm), 2 * barge_in_record.BYTES_PER_SECOND)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        def start(session):
            session.stream = FakeStream()
            session.recognizer = None

        for patcher in (patch.object(barge_in._Session, "_start", start), patch.object(barge_in, "sdk", object()),
                        patch.object(barge_in, "FALLBACK_ABORT_S", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.saved = []
        patcher = patch.object(barge_in_record, "save",
                               lambda conn, rec, loop, **extra: self.saved.append((rec, extra)))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_session_records_everything_with_offsets(self):
        c = make_conn()
        barge_in.spoken(c, "Egyszer volt, hol nem volt.")  # before the first mic frame
        for i in range(10):
            barge_in.intercept(c, FRAME, i >= 5)
        barge_in.spoken(c, "Élt egy kis csillag.")
        for _ in range(5):
            barge_in.intercept(c, FRAME, True)
        c._barge.on_text("élt egy kis", False)
        c._barge.on_text("élt egy kis csillag állj", True)
        barge_in.intercept(c, FRAME, True)  # recorded after the stop too
        c.client_is_speaking = False
        barge_in.intercept(c, FRAME, False)
        self.assertEqual(len(self.saved), 1)
        rec, extra = self.saved[0]
        self.assertEqual(len(rec.pcm), 16 * len(FRAME))
        self.assertEqual([e["type"] for e in rec.events], ["tts", "tts", "partial", "heard", "stop"])
        self.assertEqual(rec.events[0]["t"], 0.0)
        self.assertEqual(rec.events[1]["t"], 0.6)
        self.assertEqual(rec.events[4]["phrase"], "allj")
        self.assertEqual(extra["ended"], "stop")
        self.assertEqual(extra["stop"], "allj")

    async def test_device_abort_without_phrase(self):
        c = make_conn()
        barge_in.intercept(c, FRAME, True)
        c.client_abort = True
        c.client_is_speaking = False
        barge_in.intercept(c, FRAME, False)
        self.assertEqual(self.saved[0][1]["ended"], "abort")

    async def test_record_off(self):
        c = make_conn(record=False)
        barge_in.spoken(c, "Egyszer volt.")
        barge_in.intercept(c, FRAME, True)
        self.assertIsNone(c._barge.rec)
        c.client_is_speaking = False
        barge_in.intercept(c, FRAME, False)
        self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main()
