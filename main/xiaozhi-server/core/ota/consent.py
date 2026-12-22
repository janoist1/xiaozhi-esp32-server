"""One spoken OTA decision on the device's existing WebSocket connection."""

import asyncio
import json
import re
import time
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass

YES = frozenset(("igen", "igen kérlek", "igen légyszi", "persze", "rendben", "mehet",
                 "telepítsd", "frissíts", "frissítsd", "jó", "oké", "ok"))
NO = frozenset(("nem", "ne", "most ne", "később", "majd később", "nem kérem"))
OFFER_ID = re.compile(r"[0-9a-fA-F]{32}")
SETUP_TIMEOUT = 20
TIMEOUT = 12
QUIET_PERIOD = 3
recognizing_reply = ContextVar("ota_recognizing_reply", default=False)
recognition_turn = ContextVar("ota_recognition_turn", default=None)


# Hesitation sounds that carry no answer; the reply after them decides.
FILLERS = frozenset({"ö", "öö", "ööö", "őő", "ő", "e", "ee", "eee", "hm", "hmm", "hmmm", "mm", "mhm", "izé"})


def _phrase(text):
    text = unicodedata.normalize("NFC", text).lower()
    text = "".join(" " if unicodedata.category(char).startswith("P") else char for char in text)
    return " ".join(text.split())


def is_filler(text):
    """Empty or a bare hesitation: not yet an answer."""
    phrase = _phrase(text or "")
    return not phrase or all(word in FILLERS for word in phrase.split())


def classify(text):
    if isinstance(text, dict):
        text = text.get("content")
    if not isinstance(text, str):
        return "unclear"
    phrase = _phrase(text)
    if phrase in YES:
        return "yes"
    if phrase in NO:
        return "no"
    return "unclear"


@dataclass(eq=False)
class Consent:
    offer_id: str
    deadline: float | None = None
    setup_deadline: float = 0
    timer: asyncio.TimerHandle | None = None
    listening: bool = False
    listen_id: str | None = None
    started: float = 0.0
    frames: int = 0  # Reply frames that reached ASR, and how many of them Silero heard as voice.
    voiced: int = 0


@dataclass(frozen=True)
class RecognitionTurn:
    epoch: int
    reply: Consent | None


@dataclass(frozen=True)
class ConsentPCM:
    frame: bytes
    session: Consent

    def __len__(self):
        return len(self.frame)


class TurnFrames(list):
    def __init__(self, frames, turn):
        super().__init__(frames)
        self.turn = turn
        if hasattr(frames, "tracker"):
            self.tracker = frames.tracker


def enabled(conn):
    return getattr(conn, "ota_verified", False) is True and getattr(conn, "ota_store", None) is not None


def reply_for(conn):
    value = getattr(conn, "ota_reply", None)
    if not isinstance(value, Consent):
        return None
    if current(conn) is value or quiet(conn):
        return value
    conn.ota_reply = None
    return None


def current(conn):
    value = getattr(conn, "ota_session", None)
    return value if isinstance(value, Consent) else None


def quiet(conn):
    until = getattr(conn, "ota_quiet_until", 0)
    return isinstance(until, (int, float)) and until > 0 and time.monotonic() < until


def blocked(conn):
    return current(conn) is not None or quiet(conn)


def snapshot(conn):
    epoch = getattr(conn, "ota_epoch", 0)
    return RecognitionTurn(epoch if isinstance(epoch, int) else 0, reply_for(conn))


def turn_for(conn, frames):
    if isinstance(frames, TurnFrames):
        return frames.turn
    return recognition_turn.get() or watch(conn)


def watch(conn):
    # A verified OTA connection may open a session while ordinary ASR is awaiting a result.
    return snapshot(conn) if enabled(conn) or reply_for(conn) else None


def stale(conn, turn):
    if turn is None:
        return blocked(conn)
    if snapshot(conn).epoch != turn.epoch:
        return True
    if turn.reply is None:
        return blocked(conn)
    return (current(conn) is not turn.reply or turn.reply.deadline is None
            or time.monotonic() >= turn.reply.deadline)


async def forward(turn, callback, conn):
    """Run a streaming callback in the immutable recognition turn captured before connection setup."""
    token = recognition_turn.set(turn)
    try:
        await callback(conn)
    finally:
        recognition_turn.reset(token)


def _clear_audio(conn):
    for operation in ("discard_queued_audio", "reset_audio_states"):
        method = getattr(conn, operation, None)
        if method:
            method()
    clear = getattr(getattr(conn, "asr", None), "discard_ota_audio", None)
    if clear:
        clear()


def begin(conn, offer_id):
    conn.ota_epoch = snapshot(conn).epoch + 1
    _clear_audio(conn)
    session = Consent(offer_id, setup_deadline=time.monotonic() + SETUP_TIMEOUT,
                      listen_id=getattr(conn, "session_id", None))
    conn.ota_session = conn.ota_reply = session
    _arm(conn, session, SETUP_TIMEOUT)
    return session


def _arm(conn, session, seconds):
    if session.timer:
        session.timer.cancel()
    loop = asyncio.get_running_loop()
    session.timer = loop.call_later(seconds, lambda: loop.create_task(expire(conn, session)))


def listen_start(conn, mode, listen_id=None):
    session = current(conn)
    if session:
        if mode == "manual" and session.deadline is None and time.monotonic() < session.setup_deadline:
            session.started = time.monotonic()
            session.deadline = session.started + TIMEOUT
            session.listening = True
            if isinstance(listen_id, str) and listen_id:
                session.listen_id = listen_id
            _arm(conn, session, TIMEOUT)
        return
    reply = reply_for(conn)
    if reply and reply.listen_id and isinstance(listen_id, str) and listen_id and listen_id != reply.listen_id:
        resume(conn)


def resume(conn):
    """Release the quarantine for a fresh wake or an explicitly new listen session."""
    if current(conn) is None and (quiet(conn) or isinstance(getattr(conn, "ota_reply", None), Consent)):
        conn.ota_reply = None
        conn.ota_quiet_until = 0


def end(conn, session=None):
    active = current(conn)
    if active is None or session is not None and active is not session:
        return
    conn.ota_session = None
    conn.ota_quiet_until = time.monotonic() + QUIET_PERIOD
    active.listening = False
    if active.timer:
        active.timer.cancel()
    _clear_audio(conn)


async def send(conn, op, offer_id, **fields):
    await conn.websocket.send(json.dumps(dict(type="ota", op=op, offer_id=offer_id, **fields)))


async def finish(conn, session, text):
    if current(conn) is not session:
        return
    decision = (classify(text) if session.deadline is not None and time.monotonic() < session.deadline
                else "unclear")
    end(conn, session)
    logger = getattr(conn, "logger", None)
    if logger is not None:
        # No transcript or device id: the reply text stays private.
        elapsed = time.monotonic() - session.started if session.started else 0.0
        logger.bind(tag=__name__).info(f"OTA reply {decision} after {elapsed:.1f} s "
                                       f"({session.frames} frames, {session.voiced} voiced)")
    await send(conn, "decision", session.offer_id, decision=decision)


async def expire(conn, session):
    if current(conn) is not session:
        return
    deadline = session.deadline if session.deadline is not None else session.setup_deadline
    remaining = deadline - time.monotonic()
    if remaining > 0:
        _arm(conn, session, remaining)
        return
    try:
        await finish(conn, session, None)
    except ConnectionError:
        pass
    except Exception as exc:
        conn.logger.bind(tag=__name__).debug(f"OTA consent timeout delivery failed: {type(exc).__name__}")
