"""One spoken OTA decision on the device's existing WebSocket connection."""

import asyncio
import json
import re
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass

YES = frozenset(("igen", "igen kérlek", "igen légyszi", "persze", "rendben", "mehet",
                 "telepítsd", "frissíts", "frissítsd", "jó", "oké", "ok"))
NO = frozenset(("nem", "ne", "most ne", "később", "majd később", "nem kérem"))
OFFER_ID = re.compile(r"[0-9a-fA-F]{32}")
TIMEOUT = 12
recognizing_reply = ContextVar("ota_recognizing_reply", default=False)


def classify(text):
    if isinstance(text, dict):
        text = text.get("content")
    if not isinstance(text, str):
        return "unclear"
    text = unicodedata.normalize("NFC", text).lower()
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or unicodedata.category(text[start]).startswith("P")):
        start += 1
    while end > start and (text[end - 1].isspace() or unicodedata.category(text[end - 1]).startswith("P")):
        end -= 1
    phrase = " ".join(text[start:end].split())
    if phrase in YES:
        return "yes"
    if phrase in NO:
        return "no"
    return "unclear"


@dataclass(eq=False)
class Consent:
    offer_id: str
    deadline: float
    timer: asyncio.Task | None = None
    listening: bool = False


class ReplyFrames(list):
    def __init__(self, frames, reply):
        super().__init__(frames)
        self.ota_reply = reply


def reply_for(conn, frames=None):
    if isinstance(frames, ReplyFrames):
        return frames.ota_reply
    reply = getattr(conn, "ota_reply", None)
    return reply if isinstance(reply, Consent) else None


def listen_start(conn):
    if reply_for(conn):
        conn.ota_reply = getattr(conn, "ota_session", None)
        if conn.ota_reply:
            conn.ota_reply.listening = conn.client_listen_mode == "manual"


def end(conn, session=None):
    active = getattr(conn, "ota_session", None)
    if not isinstance(active, Consent) or session is not None and active is not session:
        return
    conn.ota_session = None
    if active.timer and active.timer is not asyncio.current_task():
        active.timer.cancel()
    # Keep the audio turn marked until the next listen/start, including after cancellation or timeout.


async def send(conn, op, offer_id, **fields):
    await conn.websocket.send(json.dumps(dict(type="ota", op=op, offer_id=offer_id, **fields)))


async def finish(conn, session, text):
    if getattr(conn, "ota_session", None) is not session:
        return
    end(conn, session)
    decision = "unclear" if asyncio.get_running_loop().time() >= session.deadline else classify(text)
    await send(conn, "decision", session.offer_id, decision=decision)


async def expire(conn, session):
    try:
        await asyncio.sleep(max(0, session.deadline - asyncio.get_running_loop().time()))
        await finish(conn, session, None)
    except ConnectionError:
        pass
    except Exception as exc:
        # A disconnect can race the timer. Avoid logging WebSocket payloads.
        conn.logger.bind(tag=__name__).debug(f"OTA consent timeout delivery failed: {type(exc).__name__}")
