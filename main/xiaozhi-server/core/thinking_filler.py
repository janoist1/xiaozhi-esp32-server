"""Thinking filler: if a reply has said nothing 4 s after the user's words, Robi says one short phrase.

docs/display-eyes/STATUS_UX_SPEC.md 2.2 (decision D3: on by default). After the "end of listening" earcon the
child otherwise hears nothing for the 3-7 s the LLM (and tools) need, and repeats the question or walks away.

How: chat() calls arm(conn, sentence_id, query) right after the turn's FIRST message. A timer fires after DELAY_S; if no
text of that turn has reached the TTS queue by then (and the turn was not aborted or replaced), it queues one
filler sentence. The queue's put() is wrapped once per TTS object, under a lock shared with the timer, so the
filler can never land after the real answer's first sentence. It fits the moment (_moment), claims and promises nothing,
and is never said twice in a conversation: when a set is used up, only the eyes show the wait (core/utils/thinking_look.py).

Off per household / device with features.thinking_filler = false.
"""

from contextvars import copy_context
import threading

from core.kids import boards, lines, state
from core.utils import story_mode, turn_record  # ai-robot: local turn observation
from core.utils.stop_phrases import fold
from config.logger import setup_logging
from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO

TAG = __name__
logger = setup_logging()

DELAY_S = 4.0


def _moment(conn, query):
    """The set of phrases that fits what goes on. Only looks at what is in memory."""
    if state.open_game(conn):
        return "filler.game"
    if getattr(conn, "story_active", False) or story_mode.is_story_request(query):
        return "filler.tale"
    if boards.wants_drawing(query):
        return "filler.draw"
    lesson = getattr(conn, "lesson", None)
    return "filler.learn" if lesson and lesson.teaching and not lesson.ending else "filler"


def _wrap_queue(conn):
    """Wrap conn.tts.tts_text_queue.put once: note when the current turn has queued real text."""
    q = conn.tts.tts_text_queue
    if getattr(q, "_robot_filler_wrapped", False):
        return
    original_put = q.put
    lock = threading.Lock()

    def put(item, *args, **kwargs):
        with lock:
            st = getattr(conn, "_robot_filler", None)
            if st is not None and not st["done"] and isinstance(item, TTSMessageDTO):
                if item.sentence_id != st["sid"] or (
                    item.content_type == ContentType.TEXT and (item.content_detail or "").strip()
                ) or item.sentence_type == SentenceType.LAST:
                    st["done"] = True  # the turn spoke (or ended, or a new turn began): no filler
            return original_put(item, *args, **kwargs)

    q.put = put
    q._robot_filler_lock = lock
    q._robot_filler_put = original_put
    q._robot_filler_wrapped = True


def arm(conn, sentence_id, query=""):
    """Start the filler timer for a new turn. Safe to call for every depth-0 chat()."""
    try:
        if not (getattr(conn, "features", None) or {}).get("thinking_filler", True):
            return
        if getattr(conn, "tts", None) is None:
            return
        _wrap_queue(conn)
        prev = getattr(conn, "_robot_filler", None)
        if prev is not None:
            prev["done"] = True
            if prev.get("timer"):
                prev["timer"].cancel()
        st = {"sid": sentence_id, "done": False, "timer": None, "query": query or ""}
        conn._robot_filler = st
        timer = threading.Timer(DELAY_S, copy_context().run, args=(_fire, conn, st))
        timer.daemon = True
        st["timer"] = timer
        timer.start()
    except Exception as e:  # never break a turn for a filler
        logger.bind(tag=TAG).warning(f"filler arm failed: {e}")


def _fire(conn, st):
    if st["done"]:
        return
    q = conn.tts.tts_text_queue
    phrase = lines.of(conn).once(_moment(conn, st.get("query", "")))  # Before the lock: the reply must not wait for it.
    with q._robot_filler_lock:
        if st["done"] or getattr(conn, "client_abort", False) or getattr(conn, "sentence_id", None) != st["sid"]:
            return
        st["done"] = True
        if not phrase:
            return
        turn_record.flag(conn, st["sid"], "filler")  # ai-robot: include interrupted fillers
        logger.bind(tag=TAG).info(f"thinking filler: {phrase}")
        st["left"] = fold(phrase)
        st["filler_end"] = len(phrase)  # raw TTS buffer offset, before the trailing space
        q._robot_filler_put(
            TTSMessageDTO(
                sentence_id=st["sid"],
                sentence_type=SentenceType.MIDDLE,
                content_type=ContentType.TEXT,
                content_detail=phrase + " ",
            )
        )
