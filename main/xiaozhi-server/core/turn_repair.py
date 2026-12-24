"""A turn that ended too early: the child goes on before the robot has made a sound. Then both halves are answered as one turn.

The robot closes its microphone on "tts start", so that message waits for the first sound (held turn). Design: ai-robot/docs/TURN_END.md, "Repair".
Everything here runs on the event loop, except joined(), published() and the reads in chat(). Between two awaits nothing else can change a held turn."""
import asyncio
import re
import time
import uuid
from dataclasses import dataclass

from core import board, voiceid
from core.agent_policy import isolated
from core.utils import thinking_look, turn_record
from core.utils.stop_phrases import fold

TAG = __name__

NO_WORDS = 1.2  # s after a voice began: without a word by then it was noise, and the finished reply goes out
QUIET = 0.5  # s without a voice and without a word: the same, sooner
TICK = 0.04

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
    acted: bool = False
    opened: bool = False  # the robot was told to speak, its microphone is closed
    went_on: bool = False
    cancelled: bool = False  # to be joined with what comes
    expects: str = None  # the second half, on its way to startToChat()


def _of(conn):
    return getattr(conn, "_held_turn", None)


def waiting(conn):
    """The robot thinks and still listens: nothing of the reply has sounded."""
    held = _of(conn)
    return held is not None and held.sid is not None and not held.opened and not held.cancelled


def drop(conn):
    """An abort, a wake word or a new listening: nothing is joined any more."""
    conn._held_turn = None


def _possible(conn, text):
    from core import early_start

    return (getattr(getattr(conn, "asr", None), "repair", False) is True and not isolated(conn) and getattr(conn, "client_listen_mode", None) == "auto"
            and not getattr(conn, "client_aec", False) and not text.lstrip().startswith("{") and early_start.plain(conn, text) == "")


# --- The first half ------------------------------------------------------------------------------------------------------

def begin(conn, text, speaker):
    """Before the reply is asked for. True: "tts start" waits for the first sound."""
    conn._held_turn = None
    held = Held(text, speaker)
    try:
        if not _possible(conn, text):
            return False
    except Exception as exc:  # It must never cost a turn.
        conn.logger.bind(tag=TAG).warning(f"turn repair: not held ({type(exc).__name__})")
        return False
    conn._held_turn = held
    return True


def own(conn, sid):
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
        return True
    return now - turn.started < NO_WORDS and now - turn.last_voice < QUIET


async def _silence(conn, held):
    """Wait until nobody speaks. False: the turn is over."""
    while True:
        if _of(conn) is not held or conn.sentence_id != held.sid or conn.client_abort or conn.stop_event.is_set():
            return False
        if not _hearing(conn, time.monotonic()):
            return True
        await asyncio.sleep(TICK)


async def first_sound(conn, sid):
    """Before anything of a reply goes to the robot. False: the turn is over, nothing may go out."""
    held = _of(conn)
    if held is None or held.sid != sid or held.opened:
        return True
    if not await _silence(conn, held):
        return False
    held.opened = True  # From here on a voice is a new turn, as ever. No await since the last look at the recogniser.
    if getattr(conn.asr, "_turn", None) is not None:  # Noise: its rest must not become a turn while the robot speaks.
        conn.asr.stop_ws_connection()
        conn.reset_audio_states()
    from core.handle.sendAudioHandle import send_tts_message

    await send_tts_message(conn, "start")
    return conn.sentence_id == sid and not conn.client_abort


async def may_run(conn, sid, name):
    """Just before a tool runs. One that acts waits for a voice that is heard now: the child may be changing its mind. False: the turn is over."""
    held = _of(conn)
    if held is None or held.sid != sid or held.opened or (name or "") in _READS:
        return True
    if not held.acted and not await _silence(conn, held):
        return False
    held.acted = True
    return True


# --- The second half -----------------------------------------------------------------------------------------------------

async def heard(conn, words):
    """The recogniser has words of somebody who speaks while the robot thinks."""
    held = _of(conn)
    if not waiting(conn) or held.went_on or impatient(words):
        return
    held.went_on = True
    if held.acted:
        conn.logger.bind(tag=TAG).info("turn repair: the child goes on, but a tool has acted: two turns")
        return
    held.cancelled = True
    conn.logger.bind(tag=TAG).info("turn repair: the child goes on, the reply is held back")
    turn_record.flag(conn, held.sid, "repaired")
    turn_record.finish(conn, aborted=True)
    conn._spoken_aborted_sid = conn._replaced_sid = held.sid
    conn.sentence_id = uuid.uuid4().hex  # Ends the worker: no tool and no sound of it begins any more.
    voiceid.invalidate(conn)
    board.hub.interrupt(conn)
    conn.clear_queues()
    conn.clearSpeakStatus()
    await thinking_look.end(conn)


def whole(conn, text):
    """What the turn will say if it ends now: with the first half in front."""
    held = _of(conn)
    return f"{held.text} {text}" if held is not None and held.cancelled and text else text


def goes_on(conn):
    """Whether the words of this turn came while the robot was still thinking about the one before."""
    held = _of(conn)
    return held is not None and held.went_on


def joining(conn, text):
    from core import early_start

    held = _of(conn)
    return held is not None and held.cancelled and not early_start.plain(conn, text)


def expect(conn, text):
    """The recogniser hands over what it heard. False: the child only waits for the reply, which is on its way."""
    held = _of(conn)
    if waiting(conn) and impatient(text):
        return False
    if held is not None and held.cancelled:
        held.expects = text
    return True


def take(conn, text):
    """In startToChat(): the text to answer. Only what the recogniser has just handed over is joined."""
    from core import early_start

    held, conn._held_turn = _of(conn), None
    if held is None or not held.cancelled or held.expects != text:
        return text
    if impatient(text):  # Its first word looked like more: "Ott ..." became "Ott vagy?".
        text = ""
    elif early_start.plain(conn, text):  # "Viszlát!", "Játsszunk kvízt!": this one stands by itself, and the first half stays in the history.
        return text
    conn._joined_turn = held
    return f"{held.text} {text}".strip()


async def without_words(conn):
    """The second half brought no words after all: the first one is asked again."""
    held = _of(conn)
    if held is None or not held.cancelled or held.expects is not None or conn.stop_event.is_set() or getattr(conn, "client_abort", False):
        return
    from core.handle.receiveAudioHandle import startToChat

    conn.logger.bind(tag=TAG).info("turn repair: no words came, the first half is answered")
    held.text, text = "", held.text
    held.expects = text
    await startToChat(conn, text, speaker=held.speaker, spoken=True)


# --- In chat(), on the worker --------------------------------------------------------------------------------------------

def concerns(conn, sid):
    held = _of(conn)
    return held is not None and held.sid == sid or replaced(conn, sid) or getattr(conn, "_joined_turn", None) is not None


def replaced(conn, sid):
    """Under the turn lock, before the user message goes into the history: this turn was cancelled to be joined."""
    return getattr(conn, "_replaced_sid", None) == sid


def publish(conn, sid, message):
    """Under the turn lock: put the user message into the history, in place of the first half and whatever its worker left."""
    first, conn._joined_turn = getattr(conn, "_joined_turn", None), None
    history = conn.dialogue.dialogue
    if first is not None and first.message is not None:
        at = next((i for i, m in enumerate(history) if m is first.message), None)
        if at is not None:
            del history[at:]
    conn.dialogue.put(message)
    held = _of(conn)
    if held is not None and held.sid == sid:
        held.message = message
