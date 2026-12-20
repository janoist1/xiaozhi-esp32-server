"""Small integration surface shared by ASR, history, tools and chat."""
import asyncio
import logging
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import numpy as np
    from .decide import VoiceDecision

log = logging.getLogger(__name__)


def get_service():
    from core.utils import turn_record
    return getattr(turn_record.services, "voice", None)


@dataclass
class VoiceTurn:
    row: dict = field(repr=False)
    decision: "VoiceDecision"
    embedding: Optional["np.ndarray"] = field(repr=False)
    wait_ms: float
    tag: str
    latest: Optional[Future] = None
    upstream: object = None
    audio_ready: threading.Event = field(default_factory=threading.Event)

    def history(self):
        d = self.decision
        return dict(id=self.row["id"], ts=self.row["ts"], household=self.row["household"],
                    voice=dict(name=d.name, level=d.level, score=d.score, margin=d.margin,
                               speech_s=self.row["speech_s"], wait_ms=self.wait_ms),
                    _voice_turn=self)


def user_message(text, speaker):
    if isinstance(speaker, VoiceTurn) and speaker.tag:
        return speaker.tag + " " + text
    return text


def feed(conn, pcm, voice):
    tracker = getattr(conn, "voice_tracker", None)
    if tracker is None:
        local = get_service()
        if not local or not local.enabled:
            return
        tracker = conn.voice_tracker = local.tracker()
    tracker.feed(pcm, voice)


class Frames(list):
    """Preserve the metered ASR list interface across a pre-delivery reset."""


def capture(conn, eot=None):
    tracker = getattr(conn, "voice_tracker", None)
    if tracker is None:
        return conn.asr_audio.copy()
    frames = Frames(conn.asr_audio)
    tracker.eot = eot or time.monotonic()
    frames.tracker = tracker
    conn.voice_tracker = None
    return frames


def begin(conn, frames, pcm):
    """Detach synchronously, before ASR can yield to a new listen/start."""
    local = get_service()
    if not local or not local.enabled:
        return
    tracker = getattr(frames, "tracker", None)
    if tracker is None:
        tracker = getattr(conn, "voice_tracker", None) or local.tracker()
        conn.voice_tracker = None
    return asyncio.create_task(local.recognize(conn, tracker, pcm))


async def finish(conn, job, pcm, accepted=True):
    try:
        if job is not None:
            turn = await job
            local = get_service()
            if local:
                local.record(conn, turn, pcm, accepted)
                return turn
    except Exception:
        log.exception("voiceid: skipped failed turn")


class TagFilter:
    """Filter even an echoed tag split across LLM chunks before TTS segmentation."""
    prefixes = ("[hang:", "[hangtanulás:")
    complete = re.compile(r"\[hang(?:tanulás)?:[^\]]*\]", re.I)

    def __init__(self):
        self.tail = ""

    def push(self, text):
        text = self.complete.sub("", self.tail + text)
        self.tail = ""
        pos = text.rfind("[")
        if pos >= 0:
            rest = text[pos:].lower()
            if rest.startswith(self.prefixes) or any(prefix.startswith(rest) for prefix in self.prefixes):
                self.tail = text[pos:]
                return text[:pos]
        return text
