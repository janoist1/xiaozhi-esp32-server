"""ai-robot: keep the playback-time microphone stream as keyword-spotter training data.

Every barge-in session (one speaking period) is written locally as FLAC (16 kHz mono, the
echo-cancelled device mic), the TTS audio the server sent in the same period (<stem>.tts.flac,
decoded from the opus packets and placed at the mic offset at which each packet left the
server; the device plays it a little later because of its buffer), plus a JSON sidecar: the TTS sentences being played, the Azure
transcripts and the stop phrase, each at its offset in the audio. Real echo of the robot's own
voice with the child's "Figyelj, Robi" / "állj" on top is what a local spotter has to learn.

Config (top level, optional):
  barge_in:
    record: true                     # false: nothing is written
    record_dir: data/audio/bargein   # data -> /config on the Pi add-on
    record_min_free_gb: 5
"""

import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

from core.utils.history_store import local_ts

log = logging.getLogger(__name__)

BYTES_PER_SECOND = 32000           # 16 kHz, 16-bit, mono
MAX_SECONDS = 15 * 60              # one speaking period is never longer; a guard for memory
MIN_SECONDS = 1.0                  # a blip is not worth a file


def _config(conn):
    return (getattr(conn, "config", None) or {}).get("barge_in") or {}


def enabled(conn):
    return _config(conn).get("record", True) is not False


class Recording:
    def __init__(self, conn):
        self.conn = conn
        self.ts = local_ts()
        self.pcm = bytearray()
        self.ref = bytearray()     # TTS sent to the device, on the mic's timeline
        self.events = []

    def offset(self):
        return round(len(self.pcm) / BYTES_PER_SECOND, 2)

    def add(self, frame):
        if len(self.pcm) < MAX_SECONDS * BYTES_PER_SECOND:
            self.pcm += frame

    def add_ref(self, pcm):
        """TTS audio leaving the server now: at the current mic offset, never before earlier TTS."""
        if len(self.ref) >= MAX_SECONDS * BYTES_PER_SECOND:
            return
        if len(self.ref) < len(self.pcm):
            self.ref += bytes(len(self.pcm) - len(self.ref))
        self.ref += pcm

    def event(self, kind, **fields):
        self.events.append({"t": self.offset(), "type": kind, **fields})

    def meta(self, **extra):
        conn = self.conn
        return {
            "ts": self.ts,
            "session_id": getattr(conn, "session_id", None),
            "device_id": getattr(conn, "device_id", None),
            "sample_rate": 16000,
            "duration": self.offset(),
            "events": self.events,
            **extra,
        }


def _free_gb(folder):
    folder = folder.absolute()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free / 1e9


def _flac(folder, path, pcm, sf, np):
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".bargein-", suffix=".tmp", delete=False) as out:
        temp = Path(out.name)
    try:
        sf.write(temp, np.frombuffer(bytes(pcm), "<i2"), 16000, format="FLAC", subtype="PCM_16")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write(rec, root, min_free_gb=5, **extra):
    """Blocking: run it in an executor. Returns the FLAC path or None."""
    if len(rec.pcm) < MIN_SECONDS * BYTES_PER_SECOND:
        return None
    root = Path(root)
    if _free_gb(root) < min_free_gb:
        log.warning("barge-in recording skipped: low disk space")
        return None
    import numpy as np
    import soundfile as sf

    day, clock = rec.ts[:10], rec.ts[11:19].replace(":", "")
    sid = "".join(ch for ch in str(rec.meta()["session_id"] or "nosession") if ch.isalnum())[:8]
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{clock}_{sid}_{int(time.monotonic() * 1000) % 100000:05d}"
    path = folder / f"{stem}.flac"
    _flac(folder, path, rec.pcm, sf, np)
    if rec.ref:
        ref_path = folder / f"{stem}.tts.flac"
        _flac(folder, ref_path, rec.ref, sf, np)
        extra["tts_audio"] = ref_path.name
    meta = rec.meta(audio=path.name, **extra)
    (folder / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def save(conn, rec, loop, **extra):
    """Hand the recording to a worker thread; never blocks the connection."""
    if rec is None or not enabled(conn):
        return
    cfg = _config(conn)
    root = cfg.get("record_dir", "data/audio/bargein")
    min_free = cfg.get("record_min_free_gb", 5)
    logger = conn.logger.bind(tag=__name__)

    def run():
        try:
            path = write(rec, root, min_free, **extra)
            if path:
                logger.info(f"barge-in recording saved: {path.parent.name}/{path.name} ({rec.offset():.1f}s)")
        except Exception as exc:
            logger.warning(f"barge-in recording failed: {type(exc).__name__}: {exc}")

    loop.run_in_executor(None, run)
