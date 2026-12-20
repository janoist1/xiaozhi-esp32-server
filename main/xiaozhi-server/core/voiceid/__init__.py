"""Small integration surface shared by ASR, history, tools and chat."""
import asyncio
import copy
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


def household(conn, config):
    """Bind exactly once on the authenticated socket. None means unresolved, never default."""
    if not hasattr(conn, "voice_household"):
        from core import households
        if households.enabled(config):
            try:
                info = households.device_info(config, conn.device_id)
                conn.voice_household = info[1] if info and isinstance(info[1], str) and info[1] else None
            except (AttributeError, TypeError, ValueError):
                log.warning("voiceid: invalid household mapping")
                conn.voice_household = None
        else:
            conn.voice_household = "default"
    return conn.voice_household


def invalidate(conn):
    # Loop-owned. Every reset (listen/start, detect or handoff) and abort retires
    # older inputs. A handoff claims the generation *after* its own reset.
    conn.input_generation = getattr(conn, "input_generation", 0) + 1


def disconnect(conn):
    if getattr(conn, "voice_closed", False):
        return
    invalidate(conn)
    conn.voice_closed = True
    conn.voice_enrollment = conn.voice_saved = conn.voice_previous = conn.voice_tracker = None


def on_loop(conn, callback):
    """Publish worker results on the socket's loop. Offline connections have no loop."""
    loop = getattr(conn, "loop", None)
    if loop is None:
        callback()
    else:
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:
            pass  # loop closed during disconnect


def owner(conn):
    return (getattr(conn, "input_generation", 0), getattr(conn, "session_id", None),
            getattr(conn, "sentence_id", None))


def current(conn, stamp):
    return not getattr(conn, "voice_closed", False) and stamp == owner(conn)


@dataclass
class VoiceTurn:
    row: dict = field(repr=False)
    decision: "VoiceDecision"
    embedding: Optional["np.ndarray"] = field(repr=False)
    wait_ms: float
    tag: str
    latest: Optional[Future] = None
    upstream: object = None
    origin: Optional[tuple] = None
    versions: Optional[dict] = field(default=None, repr=False)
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
        if not local or not local.enabled or household(conn, local.config) is None:
            return
        tracker = conn.voice_tracker = local.tracker()
    if getattr(conn, "client_listen_mode", None) == "manual":
        tracker.manual = True  # Silero returns True for every frame in push-to-talk mode.
    else:
        tracker.feed(pcm, voice)


class Frames(list):
    """Preserve the metered ASR list interface across a pre-delivery reset."""


def capture(conn, eot=None):
    if eot is None:
        eot = time.monotonic()
    frames = Frames(conn.asr_audio)
    frames.tracker = getattr(conn, "voice_tracker", None)
    frames.eot = eot
    frames.origin = owner(conn)
    conn.voice_tracker = None
    if frames.tracker:
        local = get_service()
        if local:
            frames.versions = local.profiles.generation
        frames.tracker.eot = frames.eot
        # Submit the last job before Azure waits for its final or REST retry.
        frames.tracker.prepare(frames)
    return frames


def take(conn, eot=None):
    frames = capture(conn, eot)
    conn.reset_audio_states()
    frames.origin = owner(conn)
    return frames


def begin(conn, frames, pcm):
    """Detach synchronously, before ASR can yield to a new listen/start."""
    local = get_service()
    if not local or not local.enabled or household(conn, local.config) is None:
        return
    stamp = getattr(frames, "origin", owner(conn))
    tracker = getattr(frames, "tracker", None)
    if tracker is None:
        tracker = getattr(conn, "voice_tracker", None) or local.tracker()
        tracker.eot = getattr(frames, "eot", time.monotonic())
        tracker.manual = getattr(conn, "client_listen_mode", None) == "manual"
        conn.voice_tracker = None
    task = asyncio.create_task(local.recognize(conn, tracker, pcm))
    versions = getattr(frames, "versions", local.profiles.generation)
    return task, stamp, versions, getattr(conn, "client_abort", False)


async def finish(conn, job, pcm, accepted=True):
    try:
        if job is not None:
            task, stamp, versions, aborted = job
            turn = await task
            if turn is None or not current(conn, stamp) or (not aborted and getattr(conn, "client_abort", False)):
                return
            local = get_service()
            if local:
                turn.origin, turn.versions = stamp, versions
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


def clean(value):
    """Remove input-only tags from assistant text and structured tool records."""
    if isinstance(value, str):
        return TagFilter().push(value) if "[" in value else value
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value


def memory_messages(messages):
    """Memory providers receive a detached snapshot. Only the LLM needs speaker tags."""
    snapshot = copy.deepcopy(messages)
    for i, message in enumerate(snapshot):
        if isinstance(message, dict):
            snapshot[i] = clean(message)
        else:
            message.content = clean(message.content)
            if getattr(message, "tool_calls", None):
                message.tool_calls = clean(message.tool_calls)
    return snapshot
