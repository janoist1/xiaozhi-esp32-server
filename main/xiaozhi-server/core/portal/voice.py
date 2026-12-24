"""Sign-in to the family portal at the robot: the number, signing everybody out, and what happened on the page. No model takes part.

Only on a connection that proved the robot's device key. The number is said in a turn of its own (core/utils/private_speech.py): the model, the
dialogue, the history, the logs and the caches never get it. An open game, lesson or tale stays as it is."""
import asyncio
import logging
import math
import re
import time
import uuid

from core.kids import routines
from core.ota import consent
from core.utils import follow_up, humor, private_speech, spoken_history, turn_record

QUIET = 1.5       # seconds of silence before a notice, so that it does not speak into a first sentence
WISH_TTL = 30
TIMES = 2         # A notice that is cut off is said once more, then in the next conversation.
log = logging.getLogger(__name__)

_LEAD = r"(?:(?:szia|hello|na|jo|akkor|most) )*"
_TAIL = r"(?: (?:most|koszonom|koszi))*"
_PAGE = r"a (?:csaladi|szuloi) (?:oldal|portal)"
_SAY = r"(?:(?:mondd|mondanad)(?: el)? (?:ujra|meg egyszer)|ismeteld (?:meg|el))"
_NUMBER = re.compile(_LEAD + rf"""(?:
    (?:(?:kerek|kernek|szeretnek) )?szuloi\ belepest?(?:\ (?:kerek|kernek|szeretnek))?
    |(?:be\ (?:szeretnek|szeretnenk|akarok|akarunk|kell)\ lepni|(?:szeretnek|szeretnenk|akarok|akarunk)\ belepni|belepnek|belepnenk|belepes)\ {_PAGE}ra
    |{_PAGE}ra\ (?:be\ )?(?:szeretnek|szeretnenk|akarok|akarunk)\ (?:be)?lepni
    |(?:kerek|kernek|kerem|szeretnek|mondj|mondd|adj)(?:\ egy|\ a)?(?:\ uj)?\ belepo\ ?szamot(?:\ {_PAGE}hoz)?
    )""".replace("\n", "").replace("    ", "") + _TAIL)
_AGAIN = re.compile(_LEAD + rf"(?:{_SAY} a belepo ?szamot|a belepo ?szamot {_SAY})" + _TAIL)
_REPEAT = re.compile(_LEAD + rf"(?:{_SAY}(?: a szamot)?|a szamot {_SAY}|meg egyszer)" + _TAIL)  # only straight after the number
# Said in a hurry, often as the answer to NOTICES. The model cannot do it, so more forms than elsewhere.
_PUT = r"(?:leptess(?:el)?|lepj|jelentkeztess(?:el)?)"
_DENIED = r"(?:(?:de|jaj|nem|ez|az|(?:mi|en) (?:voltunk|voltam|vagyunk|leptunk be|leptem be)|(?:voltunk|voltam) (?:mi|en)|ismer(?:em|juk)(?: ot)?|tud(?:om|juk) ki (?:volt|ez|az)) )*"
_HURRY = r"(?: (?:most|azonnal|rogton|gyorsan|(?:legy|legyen|legyel) sziv(?:es|esen)|legyszives|legyszi|kerlek|koszonom|koszi))*"
_OUT = re.compile(_DENIED + _LEAD + rf"(?:{_PUT} ki (?:onnan )?mindenkit|mindenkit {_PUT} ki)(?: {_PAGE}rol| onnan)?" + _HURRY)

ASKED = "Előbb válaszolj a kérdésemre, utána kérj belépő számot!"
SIGNED_OUT = "Kész, mindenkit kiléptettem a családi oldalról."
NOT_SAVED = "Most nem sikerült befejeznem a kiléptetést. Addig senki sem látja a családi oldalt. Mondd újra egy kicsit később!"
NOTICES = {"signin": "Valaki belépett a családi oldalra. Ha nem ti voltatok, mondd: Léptess ki mindenkit!",
           "approval": "Valaki engedélyt kapott a családi oldalon."}


def _portal(conn):
    """The sessions, when this connection may touch them. The demo and a robot without a proved key have none."""
    if getattr(conn, "device_key_verified", False) is not True:
        return None
    scope = getattr(conn, "scope", None)
    portal = getattr(getattr(scope, "_registry", None), "portal", None)
    return portal if portal and scope._setup and getattr(conn.tts, "private_speech", False) is True else None


def ready(conn):
    """Whether this robot can say a number now that somebody can use. Also decides if the model gets the tool."""
    portal = _portal(conn)
    return bool(portal and portal.ready(conn.scope) and conn.scope.current())


def wish(conn):
    """The model's tool: the number comes after its turn, see check()."""
    conn.portal_wish = time.monotonic()


def holds(conn):
    """A number is wanted or live: no update question now."""
    portal = _portal(conn)
    return bool(portal and (getattr(conn, "portal_wish", None) or portal.live(conn.scope.device_id)))


# --- Shared with the paired boards (core/board/voice.py) ----------------------------------------------------------------------------

def asking(conn):
    """The server itself has asked something, and the next sentence is the answer."""
    question, drawing = getattr(conn, "kids_question", None), getattr(conn, "drawing_to_delete", None)
    return bool(consent.blocked(conn) or question and not question.expired or drawing and drawing[0] == getattr(conn, "turn_count", 0))


def _own_turn(conn, sid):
    with conn._turn_lock:
        if conn.sentence_id == sid:
            conn.foreign_speech, conn._playback_only_sid = None, sid


async def show_words(conn, text):
    from core.handle.sendAudioHandle import send_stt_message

    story = getattr(conn, "story_active", False)
    await send_stt_message(conn, text)
    conn.story_active = story  # The words are no turn of the tale.


def begin(conn, sid, text, speaker):
    """A turn of the server's own. The model never hears of it, and whatever is open stays open."""
    conn.sentence_id = sid
    turn_record.begin(conn, sid, text, speaker=speaker)
    conn.client_abort = False
    _own_turn(conn, sid)


def overtaken(conn, sid):
    return conn.sentence_id != sid or conn.client_abort


def _state(conn, key):
    """notice -> how often it was begun in this conversation"""
    if getattr(conn, f"{key}_said", None) is None:
        setattr(conn, f"{key}_said", {})
    return getattr(conn, f"{key}_said")


def heard(conn, key, told):
    """Call it with every frame, before tell(). Once a notice was heard to its end, `await told(notices)` writes that down."""
    sid, notices, sentence = getattr(conn, f"{key}_telling", None) or (None, (), "")
    if notices and (getattr(conn, "heard_reply", None) or ("",))[0] == sid:
        setattr(conn, f"{key}_telling", (sid, (), ""))
        if not spoken_history.contains(conn.heard_reply[1], sentence):  # The voice service failed, so nobody heard all of it.
            return
        said = _state(conn, key)
        said.update(dict.fromkeys(notices, TIMES))
        setattr(conn, f"{key}_task", asyncio.create_task(_told(told, notices, said)))


def _occupied(conn, have_voice):
    recognising = getattr(getattr(getattr(conn, "asr", None), "_turn", None), "finishing", False) is True  # A sentence that is no turn yet.
    return routines.busy(conn, have_voice) or getattr(conn, "_history_turn", None) or recognising


async def tell(conn, have_voice, key, notices, sentence):
    """Say sentence(notices) in a quiet moment. key: the prefix of what the connection remembers of it."""
    said, now = _state(conn, key), time.monotonic()
    if not (notices := [n for n in notices if said.get(n, 0) < TIMES]):
        return
    if _occupied(conn, have_voice) or asking(conn):
        setattr(conn, f"{key}_quiet", None)
        return
    if not getattr(conn, f"{key}_quiet", None):
        setattr(conn, f"{key}_quiet", now)
    if now - getattr(conn, f"{key}_quiet") < QUIET:
        return
    setattr(conn, f"{key}_quiet", None)
    for notice in notices:
        said[notice] = said.get(notice, 0) + 1

    def begins(sid):
        _own_turn(conn, sid)
        setattr(conn, f"{key}_telling", (sid, notices, text))

    text = sentence(notices)
    await follow_up.speak(conn, text, begins)


async def _told(told, notices, said):
    try:
        await told(notices)
        for notice in notices:  # The next sign-in is news again.
            said.pop(notice, None)
    except Exception as exc:
        log.warning("Notice stays (%s)", type(exc).__name__)


# --- The number and signing out ------------------------------------------------------------------------------------------------------

def _lasts(seconds):
    return "Három percig jó." if seconds > 150 else "Két percig jó." if seconds > 90 else "Egy percig jó." if seconds > 45 else "Már csak fél percig jó."


def _number(conn):
    """(sid, sentence). Nothing but this pair ever holds the digits outside the portal's own memory."""
    if asking(conn):
        return uuid.uuid4().hex, ASKED
    number, wait = _portal(conn).number(conn.scope)
    if not number:
        minutes = math.ceil(wait / 60)
        return uuid.uuid4().hex, f"Most nem mondhatok több új számot. Próbáld újra {minutes} perc múlva!"
    pairs = ", ".join(re.findall("..", number.digits))
    # The voice cuts the first piece at the first mark, so the number is a sentence of its own: the screen shows it in one piece.
    return private_speech.new_sid(), (f"Mondom a belépő számot! {pairs}. {_lasts(number.left)} "
                                      "Csak a családi oldalra írd be, és senkinek ne mondd el!")


def _wanted(conn, text):
    words = humor.request_words(text)
    if _OUT.fullmatch(words):
        return "out" if _portal(conn) and conn.scope.current() else None
    if not (_NUMBER.fullmatch(words) or _AGAIN.fullmatch(words) or _REPEAT.fullmatch(words)) or not ready(conn):
        return None
    if _NUMBER.fullmatch(words):
        return "number"
    again = _AGAIN.fullmatch(words) or private_speech.private(conn.sentence_id)
    return "number" if again and _portal(conn).live(conn.scope.device_id) else None


async def handle(conn, text, speaker=None):
    """Called for every sentence of the user, before anything else understands it. True: it was for the portal and is answered."""
    conn.portal_wish = None
    if not (wanted := _wanted(conn, text)):
        return False
    from core.handle.textHandler.listenMessageHandler import _speak_once

    await show_words(conn, text)
    sid, sentence = _number(conn) if wanted == "number" else (uuid.uuid4().hex, SIGNED_OUT)
    begin(conn, sid, text, speaker)
    if wanted == "out":
        try:
            await asyncio.to_thread(_portal(conn).logout_all, conn.scope)
        except Exception as exc:
            log.warning("Portal sign-out not written (%s)", type(exc).__name__)
            sentence = NOT_SAVED
        if overtaken(conn, sid):
            return True
    _speak_once(conn, sentence)
    return True


async def check(conn, have_voice):
    """Called for every microphone frame, so the robot is awake and listening."""
    portal = _portal(conn)
    if not portal:
        return
    try:
        await _check(conn, portal, have_voice)
    except Exception as exc:  # It must never stop the hearing.
        log.warning("Portal sentence skipped (%s)", type(exc).__name__)


async def _check(conn, portal, have_voice):
    heard(conn, "portal", lambda notices: asyncio.to_thread(portal.told, conn.scope, notices))
    asked = getattr(conn, "portal_wish", None)
    if asked and time.monotonic() - asked > WISH_TTL:
        asked = conn.portal_wish = None
    if not asked:
        await tell(conn, have_voice, "portal", portal.notices(conn.scope.device_id), lambda notices: " ".join(NOTICES[n] for n in notices))
    elif _occupied(conn, have_voice):
        conn.portal_quiet = None
    else:
        conn.portal_wish = None
        if ready(conn):
            sid, sentence = _number(conn)
            await follow_up.speak(conn, sentence, lambda sid: _own_turn(conn, sid), sid=sid)
