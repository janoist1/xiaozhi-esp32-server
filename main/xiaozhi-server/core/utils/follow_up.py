"""ai-robot: one follow-up question after a few seconds of silence, decided on the audio stream.

A tool (family_memory) arms it with the LLM's own question ("Hány éves vagy?"). After the robot's reply has
been played, the device is back to listening and keeps streaming microphone frames; handleAudioMessage
calls check() for every frame with the VAD result. If nobody speaks for `delay_ms` after the last audio was
sent, the question is spoken once through TTS, without an LLM round, and appended to the dialogue so the next
answer has its context. Any voice, a new turn, an exit or the expiry drops it. If the device stops streaming,
nothing fires.
"""

import time
import uuid

DEFAULT_DELAY_MS = 4000
EXPIRE_MS = 30000
MAX_LEN = 120


def _now_ms():
    return time.time() * 1000


def arm(conn, text, delay_ms=None):
    from core.voiceid import output
    text = " ".join(output(conn, str(text or "")).split())[:MAX_LEN].strip()
    if not text:
        cancel(conn)
        return False
    conn.ai_follow_up = {"text": text, "armed": _now_ms(), "delay": int(delay_ms or DEFAULT_DELAY_MS)}
    return True


def cancel(conn):
    conn.ai_follow_up = None


def due(conn, have_voice, now=None):
    """The question to speak now, or None. Pure decision, no side effects except dropping a stale one."""
    fu = getattr(conn, "ai_follow_up", None)
    if not fu:
        return None
    now = _now_ms() if now is None else now
    if have_voice or getattr(conn, "close_after_chat", False) or now - fu["armed"] > EXPIRE_MS:
        cancel(conn)
        return None
    if getattr(conn, "client_is_speaking", False):
        return None  # the reply is still playing
    quiet_since = max(fu["armed"], getattr(conn, "last_activity_time", 0.0) or 0.0)
    if now - quiet_since < fu["delay"]:
        return None
    cancel(conn)
    return fu["text"]


def _remember_in_dialogue(conn, text):
    from core.utils.dialogue import Message

    turns = getattr(getattr(conn, "dialogue", None), "dialogue", None)
    if turns is None:
        return
    last = turns[-1] if turns else None
    if last is not None and last.role == "assistant" and not last.tool_calls and last.content:
        last.content = f"{last.content} {text}"  # keep user/assistant alternation
    else:
        conn.dialogue.put(Message(role="assistant", content=text))


async def speak(conn, text, prepare=None, after=None, *, sid=None):
    """Say a sentence nobody asked for right now. The robot must be listening. prepare(sid) runs before the text reaches the voice, after() behind it."""
    from core.handle.sendAudioHandle import send_tts_message
    from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO

    try:
        sid = conn.sentence_id = sid or uuid.uuid4().hex
        conn.client_abort = False
        await send_tts_message(conn, "start")
        conn.client_is_speaking = True
        if prepare:
            prepare(sid)
        conn.tts.store_tts_text(sid, text)
        conn.tts.tts_text_queue.put(TTSMessageDTO(sid, SentenceType.FIRST, ContentType.ACTION))
        conn.tts.tts_one_sentence(conn, ContentType.TEXT, content_detail=text)
        conn.tts.tts_text_queue.put(TTSMessageDTO(sid, SentenceType.LAST, ContentType.ACTION))
        if after:
            after()
        return True
    except Exception as exc:
        conn.logger.bind(tag=__name__).warning(f"ai-robot: unasked sentence skipped ({type(exc).__name__})")
        return False


async def check(conn, have_voice):
    text = due(conn, have_voice)
    if text and getattr(conn, "tts", None) and await speak(conn, text, after=lambda: _remember_in_dialogue(conn, text)):
        conn.logger.bind(tag=__name__).info("ai-robot: follow-up question spoken")
