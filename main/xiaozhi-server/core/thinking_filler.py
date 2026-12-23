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
import re
import threading

from core.kids import lines, modes, state
from core.utils import humor, turn_record  # ai-robot: local turn observation
from core.utils.stop_phrases import fold
from config.logger import setup_logging
from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO

TAG = __name__
logger = setup_logging()

DELAY_S = 4.0


# On folded text. Only a clear request gets a playful set: "Mesélek valamit: meghalt a kutyám" or "Rajzoltam egyet, de elszakadt" may be sad.
_REFUSES = re.compile(r"\b(?:ne|nem|nehogy|se|sem|soha|sose|eleg)\b")
# "Mesélj egy mesét, mert meghalt a cicám", "Rajzold le, hogy ..." : what comes with the request may be serious, so the phrase is plain.
_SERIOUS = re.compile(r"\b(?:hogy|miert|mert|amikor|sir|sirok|sirt|fel|felek|faj)\b|hal(?:t|ott|al)|haln|temet|gyasz|szomor|beteg|korhaz|baleset|hianyz|bant|elvesz|elpusztul|elaltat|elszok|elvalt|elvaln")
_ASKS_DRAWING = re.compile(r"\b(?:le|meg|fel)?(?:rajzol(?:j|jal|d|nal|nad|hatnal)|fess(?:el|d)?)\b|\b(?:kerek|kernek|szeretnek) (?:\w+ ){0,3}rajzot\b")
_GOES_ON = re.compile(r"\b(?:folytas\w*|folytatn\w*|mesel(?:j|jel|nel) meg|tovabb|es aztan|mi tortent)\b")


def tale_goes_on(conn, query):
    """Whether this turn asks for the next part of the tale that the last one told. Call it once per turn of the model."""
    text = fold(humor._transcript(query or ""))
    told, active = getattr(conn, "tale_turn", None) == conn.turn_count - 1, getattr(conn, "story_active", False)
    goes_on = bool(active and told and _GOES_ON.search(text) and not _REFUSES.search(text) and not modes.wants_tale(query))
    if goes_on or active and getattr(conn, "kids_tale", False):
        conn.tale_turn = conn.turn_count
    return goes_on


def _moment(conn, query, tale_goes_on):
    """The set of phrases that fits what goes on. Only looks at what is in memory."""
    if state.open_game(conn):
        return "filler.game"
    text = fold(humor._transcript(query))
    if not _REFUSES.search(text) and not _SERIOUS.search(text):
        if tale_goes_on or modes.wants_tale(query):
            return "filler.tale"
        if _ASKS_DRAWING.search(text):
            return "filler.draw"
    lesson = getattr(conn, "lesson", None)
    return "filler.learn" if lesson and lesson.teaching and not lesson.ending else "filler"


def alone(texts):
    """Whether these spoken segments of a turn are nothing but the filler."""
    return bool(texts) and {fold(text) for text in texts if text} <= {fold(phrase) for phrase in PHRASES}


def alone(conn, sid, texts):
    """Whether these spoken segments of a turn are nothing but its phrase, or the start of it: the voice may split it at a comma."""
    st, said = getattr(conn, "_robot_filler", None) or {}, fold(" ".join(texts))
    return bool(said) and st.get("sid") == sid and f"{fold(st.get('phrase', ''))} ".startswith(f"{said} ")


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


def cancel(conn):
    """No phrase for the turn that waited so far: a new one begins, or the connection closes."""
    st = getattr(conn, "_robot_filler", None)
    if st is not None:
        st["done"] = True
        if st.get("timer"):
            st["timer"].cancel()


def arm(conn, sentence_id, query="", tale_goes_on=False):
    """Start the filler timer for a new turn. Safe to call for every depth-0 chat()."""
    try:
        if not (getattr(conn, "features", None) or {}).get("thinking_filler", True):
            return
        if getattr(conn, "tts", None) is None:
            return
        _wrap_queue(conn)
        cancel(conn)
        st = {"sid": sentence_id, "done": False, "timer": None, "query": query or "", "tale_goes_on": tale_goes_on}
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
    key = _moment(conn, st["query"], st["tale_goes_on"])
    lines.catalog()  # Read before the lock: the reply must not wait for the file.
    with q._robot_filler_lock:
        if (st["done"] or getattr(conn, "client_abort", False) or getattr(conn, "_humor_closed", False)
                or getattr(conn, "sentence_id", None) != st["sid"]):
            return
        st["done"] = True
        phrase = lines.of(conn).once(key)  # Only now: a phrase nobody hears must not be used up.
        if not phrase:
            return
        turn_record.flag(conn, st["sid"], "filler")  # ai-robot: include interrupted fillers
        logger.bind(tag=TAG).info(f"thinking filler: {phrase}")
        st["phrase"], st["left"] = phrase, fold(phrase)
        st["filler_end"] = len(phrase)  # raw TTS buffer offset, before the trailing space
        q._robot_filler_put(
            TTSMessageDTO(
                sentence_id=st["sid"],
                sentence_type=SentenceType.MIDDLE,
                content_type=ContentType.TEXT,
                content_detail=phrase + " ",
            )
        )
