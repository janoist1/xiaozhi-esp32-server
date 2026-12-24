"""Small integration surface shared by ASR, history, tools and chat."""
import asyncio
import copy
import json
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
# The root logger stays at WARNING; config.logger bridges stdlib records into loguru, so INFO (ready, per-turn line) needs
# the package's own level, otherwise latency (wait, ready_before_eot) cannot be followed in server.log.
log.setLevel(logging.INFO)


def get_service(conn=None):
    from core.utils import turn_record
    return getattr(getattr(conn, "services", turn_record.services), "voice", None)


def enabled(conn):
    config = getattr(conn, "config", None) or getattr(conn, "common_config", None) or {}
    return bool((config.get("voiceprint_local") or {}).get("enabled"))


def may_tag(conn):
    """Can the end of the turn still add a speaker tag? Only reads. Without an enrolled voice or a running enrollment there is never one."""
    if not enabled(conn):
        return False
    if getattr(conn, "voice_enrollment", None) or getattr(conn, "voice_saved", None) or not hasattr(conn, "voice_household"):
        return True
    profiles = getattr(get_service(conn), "profiles", None)
    return profiles is None or bool(profiles.centroids.get(conn.voice_household))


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


def new_user_turn(conn):
    """Output-only activity such as a follow-up must not preempt recognition."""
    if enabled(conn):
        conn.voice_user_turn = getattr(conn, "voice_user_turn", 0) + 1


def invalidate(conn):
    # Only explicit interruption or a fresh manual recording retires a voice wait.
    # Routine provider cleanup must never invalidate a tool dispatched by that turn.
    if enabled(conn):
        conn.input_generation = getattr(conn, "input_generation", 0) + 1


def disconnect(conn):
    if not enabled(conn) or getattr(conn, "voice_closed", False):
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
    # Enrollment belongs to the socket/session, independent of input and output turns.
    return id(conn), getattr(conn, "session_id", None)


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


def user_message(conn, text, speaker):
    if isinstance(speaker, VoiceTurn) and speaker.tag and enabled(conn):
        return speaker.tag + " " + text
    return text


def feed(conn, pcm, voice):
    if not enabled(conn):
        return
    tracker = getattr(conn, "voice_tracker", None)
    if tracker is None:
        local = get_service(conn)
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
    """Copy the upstream buffer, preserving the tracker across the caller's reset."""
    tracker = getattr(conn, "voice_tracker", None)
    if tracker is None or not enabled(conn):
        return conn.asr_audio.copy()
    frames = Frames(conn.asr_audio)
    frames.tracker = tracker
    tracker.eot = time.monotonic() if eot is None else eot
    conn.voice_tracker = None
    return frames


def begin(conn, frames, pcm):
    """Detach synchronously and overlap embedding inference with ASR."""
    if not enabled(conn):
        return
    local = get_service(conn)
    if not local or not local.enabled or household(conn, local.config) is None:
        return
    tracker = getattr(frames, "tracker", None)
    if tracker is None:
        tracker = getattr(conn, "voice_tracker", None) or local.tracker()
        tracker.eot = time.monotonic()
        tracker.manual = getattr(conn, "client_listen_mode", None) == "manual"
        conn.voice_tracker = None
    task = asyncio.create_task(local.recognize(conn, tracker, pcm))
    return task, owner(conn), local.profiles.generation, getattr(conn, "voice_user_turn", 0)


STALE = object()


async def finish(conn, job, pcm, accepted=True):
    if job is None:
        return
    task, origin, versions, user_turn = job
    # Guard only the extra await introduced by voice ID. Upstream abort windows
    # before EOT of buffered speech and during intent analysis are out of scope.
    generation = getattr(conn, "input_generation", 0)
    try:
        turn = await task
    except Exception:
        log.exception("voiceid: recognition failed")
        turn = None
    if (generation != getattr(conn, "input_generation", 0) or not current(conn, origin)
            or user_turn != getattr(conn, "voice_user_turn", 0)):
        return STALE
    try:
        local = get_service(conn)
        if local and turn is not None:
            turn.origin, turn.versions = origin, versions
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
        # Tool arguments and results can themselves be serialized JSON. Filter
        # decoded values, preserving the original wire format when unchanged.
        if value.lstrip().startswith(("{", "[")) and ("[" in value or "\\u" in value):
            try:
                decoded = json.loads(value)
            except ValueError:
                pass
            else:
                filtered = clean(decoded)
                return value if filtered == decoded else json.dumps(filtered, ensure_ascii=False)
        return TagFilter().push(value) if "[" in value else value
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value


def output(conn, value):
    return clean(value) if enabled(conn) else value


def memory_messages(conn, messages):
    """Memory providers receive a detached snapshot. Only the LLM needs speaker tags."""
    if not enabled(conn):
        return messages
    snapshot = copy.deepcopy(messages)
    for i, message in enumerate(snapshot):
        if isinstance(message, dict):
            snapshot[i] = clean(message)
        else:
            message.content = clean(message.content)
            if getattr(message, "tool_calls", None):
                message.tool_calls = clean(message.tool_calls)
    return snapshot
