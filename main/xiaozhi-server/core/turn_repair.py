"""The child speaks before the robot has made a sound. With `repair` both halves are answered as one turn. With `overhear`, which counts first, the
reply goes on as it was asked for, and the words go into the thread note for the next one: nobody can put the robot off its answer.

The robot closes its microphone on "tts start", so that message waits for the first sound (held turn). Design: ai-robot/docs/TURN_END.md, "Repair".
Everything here runs on the event loop, except the part for chat() at the end. Between two awaits nothing else can change a held turn."""
import asyncio
import json
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass

from core import board, thread_adapter, voiceid
from core.agent_policy import isolated
from core.utils import spoken_history, thinking_look, turn_record
from core.utils.stop_phrases import fold

TAG = __name__

NO_WORDS = 1.2  # s after a voice began: without a word by then it was noise, and the finished reply goes out
RECOGNISING = 3.0  # s after the end of a voice for its words to come, also from REST
NOBODY = 0.3  # s without a voice before a cancelled first half is answered alone
QUIET = 0.5  # s without a voice and without a word: the same, sooner
TICK = 0.04
POLITE = 1.0  # s that a finished reply waits at most for somebody whose words are only noted
MAX_JOINS = 2  # so many times a turn is taken back. Then it is answered: a television never stops talking.
ON_ITS_WAY = 20  # s after the question: a reply that has not come by then is lost, and "hahó" is a turn of its own

# These only look something up and may be asked again. Any other tool counts as acting, also one we do not know.
_READS = frozenset("self_get_device_status self_camera_take_photo get_departures get_time get_weather get_news_from_newsnow get_news_from_chinanews web_search "
                   "search_from_ragflow hass_get_state direct_answer".split())

# Folded. The child is only waiting: this belongs to no sentence and must not hold up the reply it waits for.
_WAITS = re.compile(r"(?:(?:na|de|hat|robi|mikrobi|haho|hallo|hahoo|ott vagy|itt vagy|vagy ott|nem hallasz|hallasz(?: engem)?|hallod|elsz meg|mi lesz mar)(?: |$))+")


def impatient(text):
    """"Hahó, ott vagy?", also the robot's name alone."""
    return bool(_WAITS.fullmatch(" ".join(re.findall(r"\w+", fold(text or "")))))


@dataclass
class Held:
    text: str
    speaker: object
    sid: str = None
    message: object = None  # its user message in the history
    opened: bool = False  # the robot was told to speak, its microphone is closed
    went_on: bool = False
    cancelled: bool = False  # to be joined with what comes
    expects: str = None  # the second half, on its way to startToChat()
    again: bool = False  # nothing came: the first half is asked again as it was
    firsts: tuple = ()  # the held turns that this one was joined from
    guard: object = None  # the task of _answer_anyway()
    since: float = 0.0
    noting: bool = False  # `overhear`: what comes is noted, and this turn is never taken back
    ready: float = 0.0  # when its first sound was there


def _of(conn):
    return getattr(conn, "_held_turn", None)


def waiting(conn):
    """The robot thinks and still listens: nothing of the reply has sounded."""
    held = _of(conn)
    return held is not None and held.sid is not None and held.sid == conn.sentence_id and not held.opened and not held.cancelled


def drop(conn):
    """An abort or a wake word: nothing is joined any more. What startToChat() has just joined stays, it belongs to the new turn."""
    conn._held_turn = None


def _notes(conn):
    return getattr(getattr(conn, "asr", None), "overhear", False) is True and thread_adapter.listens()


def _possible(conn, text):
    from core import early_start

    asr = getattr(conn, "asr", None)
    return ((getattr(asr, "repair", False) is True or _notes(conn)) and not isolated(conn) and getattr(conn, "client_listen_mode", None) == "auto"
            and not getattr(conn, "client_aec", False) and not text.lstrip().startswith("{") and early_start.plain(conn, text) == "")


# --- The first half ------------------------------------------------------------------------------------------------------

def begin(conn, text, speaker):
    """Before the reply is asked for. True: "tts start" waits for the first sound."""
    conn._held_turn = None
    held = Held(text, speaker, firsts=getattr(conn, "_joined_turn", ()), since=time.monotonic())
    try:
        if len(held.firsts) >= MAX_JOINS or not _possible(conn, text):
            return False
        held.noting = _notes(conn)
    except Exception as exc:  # It must never cost a turn.
        conn.logger.bind(tag=TAG).warning(f"turn repair: not held ({type(exc).__name__})")
        return False
    conn._held_turn = held
    return True


def lost(conn):
    """An abort came between begin() and own(): nobody holds "tts start" back any more, so it must go out now."""
    return _of(conn) is None


def own(conn, sid):
    """The turn that startToChat() begins, held or not."""
    conn._joined_sid = sid
    if (held := _of(conn)) is not None:
        held.sid = sid


def _hearing(conn, now):
    """Whether somebody is speaking now, or may be: a voice counts until it is clear that it brings no words."""
    turn = getattr(conn.asr, "_turn", None)
    if turn is None:
        return False
    if words := turn.words():
        return not impatient(words)
    if turn.finishing:
        return now - turn.decision < RECOGNISING
    return now - turn.started < NO_WORDS and now - turn.last_voice < QUIET


async def _silence(conn, held):
    """Wait until nobody speaks. False: the turn is over."""
    while True:
        if _of(conn) is not held or conn.sentence_id != held.sid or conn.client_abort or conn.stop_event.is_set():
            return False
        now = time.monotonic()
        if not _hearing(conn, now) or held.noting and now - held.ready >= POLITE:
            return True
        await asyncio.sleep(TICK)


async def first_sound(conn, sid):
    """Before anything of a reply goes to the robot. False: the turn is over, nothing may go out."""
    held = _of(conn)
    if held is None or held.sid != sid or held.opened:
        return True
    held.ready = held.ready or time.monotonic()
    if not await _silence(conn, held):
        return False
    if held.opened:  # Somebody else waited for the same silence: two tools, or a tool and a waiting phrase.
        return True
    held.opened = True  # From here on a voice is a new turn, as ever. No await since the last look at the recogniser.
    if (turn := getattr(conn.asr, "_turn", None)) is not None:  # Its rest must not become a turn while the robot speaks.
        turn.late = True
        if held.noting and getattr(turn, "aside", False) and (words := turn.words()):
            _note(conn, words)
        conn.asr.stop_ws_connection()
        conn.reset_audio_states()
    from core.handle.sendAudioHandle import send_tts_message

    await send_tts_message(conn, "start")
    return conn.sentence_id == sid and not conn.client_abort


async def may_run(conn, sid, name):
    """Just before a tool runs. One that acts waits for a voice that is heard now: the child may be changing its mind. Then the microphone
    closes as it does without the repair, so nobody can cut the tool off halfway or take back what it has done. False: the turn is over."""
    held = _of(conn)
    if held is not None and held.noting:  # Nothing takes this turn back, so its tools need no closed microphone.
        return conn.sentence_id == sid and not conn.client_abort
    return (name or "") in _READS or await first_sound(conn, sid)


# --- The second half -----------------------------------------------------------------------------------------------------

def _began_something(conn, held):
    """Whether the first half opened a game, a lesson or a question of ours. A tale only begins again with the whole request."""
    from core import early_start

    tale, conn.story_active = getattr(conn, "story_active", False), False
    if early_start.plain(conn, held.text) in ("game", "lesson", "question"):
        conn.story_active = tale
        return True
    return False


async def heard(conn, words):
    """The recogniser has words of somebody who speaks while the robot thinks."""
    held = _of(conn)
    if not waiting(conn) or held.noting or held.went_on or impatient(words):
        return
    held.went_on = True
    try:
        if _began_something(conn, held):
            conn.logger.bind(tag=TAG).info("turn repair: the child goes on, but something has begun: two turns")
            return
        held.cancelled = True
        held.guard = asyncio.create_task(_answer_anyway(conn, held))
        conn.logger.bind(tag=TAG).info("turn repair: the child goes on, the reply is held back")
        if not hasattr(conn, "_replaced_sids"):
            conn._replaced_sids = deque(maxlen=8)
        conn._replaced_sids.append(held.sid)
        conn.clearSpeakStatus()  # First: a robot that seems to speak joins nothing.
        conn._spoken_aborted_sid = held.sid
        conn.sentence_id = uuid.uuid4().hex  # Ends the worker: no tool and no sound of it begins any more.
        turn_record.flag(conn, held.sid, "repaired")
        turn_record.finish(conn, aborted=True)
        voiceid.invalidate(conn)
        board.hub.interrupt(conn)
        conn.clear_queues()
        await thinking_look.end(conn)
    except Exception as exc:  # The recogniser goes on, and _answer_anyway() too.
        conn.logger.bind(tag=TAG).warning(f"turn repair: not taken back cleanly ({type(exc).__name__})")


def whole(conn, text):
    """What the turn will say if it ends now: with the first half in front."""
    held = _of(conn)
    return f"{held.text} {text}" if held is not None and held.cancelled and text else text


def goes_on(conn):
    """Whether the words of this turn came while the robot was still thinking about the one before."""
    held = _of(conn)
    return held is not None and held.went_on


def _alone(conn, text):
    """"Viszlát!", "Játsszunk kvízt!": this one stands by itself."""
    from core import early_start

    try:
        return early_start.plain(conn, text) != ""
    except Exception as exc:  # Better joined than lost.
        conn.logger.bind(tag=TAG).warning(f"turn repair: not judged ({type(exc).__name__})")
        return False


def joining(conn, text):
    held = _of(conn)
    return held is not None and held.cancelled and not _alone(conn, text)


def aside(conn, turn=None):
    """Whether a voice of now is only noted. turn: one that has begun already. If the reply was dropped or never came, it is a turn like any other."""
    if turn is not None and not getattr(turn, "aside", False):
        return False
    held = _of(conn)
    return getattr(turn, "late", False) or waiting(conn) and held.noting and time.monotonic() - held.since < ON_ITS_WAY


def _note(conn, words):
    if not impatient(words):
        thread_adapter.overheard(conn, words)
        turn_record.flag(conn, conn.sentence_id, "overheard")
        conn.logger.bind(tag=TAG).info("overheard while thinking: noted, the reply goes on")


def expect(conn, text, turn=None):
    """The recogniser hands over what it heard. False: this is no turn. It was noted, or the child only waits for the reply, which is on its way or has just begun."""
    held = _of(conn)
    if aside(conn, turn):
        if not impatient(text):
            _note(conn, text)
        return False
    if impatient(text) and (waiting(conn) and time.monotonic() - held.since < ON_ITS_WAY or getattr(turn, "late", False)):
        return False
    if held is not None and held.cancelled:
        held.expects = text
    return True


def _content(text):
    """(the words, the rest): a voiceprint provider wraps them as {"speaker": ..., "content": ...}."""
    if text.lstrip().startswith("{"):
        try:
            if isinstance(rest := json.loads(text), dict) and isinstance(rest.get("content"), str):
                return rest["content"], rest
        except ValueError:
            pass
    return text, None


def take(conn, text):
    """In startToChat(): the text to answer. Only what the recogniser has just handed over is joined."""
    held, conn._held_turn, conn._joined_turn = _of(conn), None, ()
    if held is None or held.opened:
        return text
    words, rest = _content(text)
    if held.cancelled and held.expects == words:
        if impatient(words) and not held.again:  # Its first word looked like more: "Ott ..." became "Ott vagy?".
            words = ""
        if held.again or not words or not _alone(conn, words):
            conn._joined_turn = (*held.firsts, held)
            words = words if held.again else f"{held.text} {words}".strip()
            return json.dumps({**rest, "content": words}, ensure_ascii=False) if rest else words
    # The first half stays in the history, but nobody heard its reply.
    conn._spoken_aborted_sid = held.sid
    if held.message is not None:
        spoken_history.truncate(conn, held.sid)
    return text


async def _answer_anyway(conn, held):
    """A cancelled first half is always answered: with the second one, or alone when that brings no words, is dropped or fails on its way."""
    idle = 0
    while idle < NOBODY / TICK:
        await asyncio.sleep(TICK)
        if _of(conn) is not held or conn.stop_event.is_set():
            return
        idle = idle + 1 if getattr(conn.asr, "_turn", None) is None else 0
    from core.handle.receiveAudioHandle import startToChat

    conn.logger.bind(tag=TAG).info("turn repair: no words came, the first half is answered")
    held.again, held.expects = True, held.text
    try:
        await startToChat(conn, held.text, speaker=held.speaker, spoken=True)
    except Exception as exc:
        conn.logger.bind(tag=TAG).error(f"turn repair: the first half is lost ({type(exc).__name__})")


# --- In chat(), on the worker --------------------------------------------------------------------------------------------

def concerns(conn, sid):
    held = _of(conn)
    return held is not None and held.sid == sid or replaced(conn, sid) or getattr(conn, "_joined_sid", None) == sid and bool(getattr(conn, "_joined_turn", ()))


def replaced(conn, sid):
    """Under the turn lock, before anything of a turn is decided or kept: it was cancelled to be joined."""
    return sid in getattr(conn, "_replaced_sids", ())


def starts(conn, sid):
    """Under the turn lock, first thing in a turn: what this one replaces leaves the history, with whatever its worker left. False: this one is replaced itself."""
    if replaced(conn, sid):
        return False
    if getattr(conn, "_joined_sid", None) == sid and (firsts := getattr(conn, "_joined_turn", ())):
        conn._joined_turn = ()
        history = conn.dialogue.dialogue
        at = next((i for i, m in enumerate(history) if any(m is first.message for first in firsts)), None)
        if at is not None:
            del history[at:]
    return True


def publish(conn, sid, message):
    """Under the turn lock: put the user message into the history."""
    conn.dialogue.put(message)
    held = _of(conn)
    if held is not None and held.sid == sid:
        held.message = message
