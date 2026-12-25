"""Sign-in to the family portal at the robot: the number, signing everybody out, and what happened on the page. No model takes part.

Only on a connection that proved the robot's device key. The number is said in a turn of its own (core/utils/private_speech.py): the model, the
dialogue, the history, the logs and the caches never get it. An open game, lesson or tale stays as it is."""
import asyncio
import logging
import math
import re
import time
import uuid

from core.board import bag_show
from core.kids import routines
from core.ota import consent
from core.utils import follow_up, humor, private_speech, turn_record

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
_OUT = re.compile(r"(?:(?:de|jaj|nem|ez|az|(?:mi|en) (?:voltunk|voltam|vagyunk|leptunk be|leptem be)|(?:voltunk|voltam) (?:mi|en)|ismer(?:em|juk)(?: ot)?) )*" + _LEAD
                  + rf"(?:{_PUT} ki (?:onnan )?mindenkit|mindenkit {_PUT} ki)(?: {_PAGE}rol| onnan)?"
                  + r"(?: (?:most|azonnal|rogton|gyorsan|(?:legy|legyen|legyel) sziv(?:es|esen)|legyszives|legyszi|kerlek|koszonom|koszi))*")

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


def _asking(conn):
    """The server itself has asked something, and the next sentence is the answer."""
    question, drawing = getattr(conn, "kids_question", None), getattr(conn, "drawing_to_delete", None)
    return bool(consent.blocked(conn) or question and not question.expired or drawing and drawing.turn == getattr(conn, "turn_count", 0) or bag_show.asked_back(conn))


def _lasts(seconds):
    return "Három percig jó." if seconds > 150 else "Két percig jó." if seconds > 90 else "Egy percig jó." if seconds > 45 else "Már csak fél percig jó."


def _number(conn):
    """(sid, sentence). Nothing but this pair ever holds the digits outside the portal's own memory."""
    if _asking(conn):
        return uuid.uuid4().hex, ASKED
    number, wait = _portal(conn).number(conn.scope)
    if not number:
        minutes = math.ceil(wait / 60)
        return uuid.uuid4().hex, f"Most nem mondhatok több új számot. Próbáld újra {minutes} perc múlva!"
    pairs = ", ".join(re.findall("..", number.digits))
    # The voice cuts the first piece at the first mark, so the number is a sentence of its own: the screen shows it in one piece.
    return private_speech.new_sid(), (f"Mondom a belépő számot! {pairs}. {_lasts(number.left)} "
                                      "Csak a családi oldalra írd be, és senkinek ne mondd el!")


def _own_turn(conn, sid):
    with conn._turn_lock:
        if conn.sentence_id == sid:
            conn.foreign_speech, conn._playback_only_sid = None, sid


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
    from core.handle.sendAudioHandle import send_stt_message

    story = getattr(conn, "story_active", False)
    await send_stt_message(conn, text)
    conn.story_active = story  # The words are no turn of the tale.
    sid, sentence = _number(conn) if wanted == "number" else (uuid.uuid4().hex, SIGNED_OUT)
    conn.sentence_id = sid
    turn_record.begin(conn, sid, text, speaker=speaker)
    conn.client_abort = False
    _own_turn(conn, sid)
    if wanted == "out":
        try:
            await asyncio.to_thread(_portal(conn).logout_all, conn.scope)
        except Exception as exc:
            log.warning("Portal sign-out not written (%s)", type(exc).__name__)
            sentence = NOT_SAVED
        if conn.sentence_id != sid or conn.client_abort:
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
    now = time.monotonic()
    said = getattr(conn, "portal_said", None)
    if said is None:
        said = conn.portal_said = {}  # notice -> how often it was begun in this conversation
    telling = getattr(conn, "portal_telling", None)
    if telling and (getattr(conn, "heard_reply", None) or ("",))[0] == telling[0]:  # Heard to its end.
        conn.portal_telling = None
        conn.portal_task = asyncio.create_task(_told(portal, conn.scope, telling[1], said))
    asked = getattr(conn, "portal_wish", None)
    if asked and now - asked > WISH_TTL:
        asked = conn.portal_wish = None
    notices = [n for n in portal.notices(conn.scope.device_id) if said.get(n, 0) < TIMES]
    if not asked and not notices:
        return
    recognising = getattr(getattr(getattr(conn, "asr", None), "_turn", None), "finishing", False) is True  # A sentence that is no turn yet.
    if routines.busy(conn, have_voice) or getattr(conn, "_history_turn", None) or recognising or _asking(conn) and not asked:
        conn.portal_quiet = None
        return
    if asked:
        conn.portal_wish = None
        if ready(conn):
            sid, sentence = _number(conn)
            await follow_up.speak(conn, sentence, lambda sid: _own_turn(conn, sid), sid=sid)
        return
    if not getattr(conn, "portal_quiet", None):
        conn.portal_quiet = now
    if now - conn.portal_quiet < QUIET:
        return
    conn.portal_quiet = None
    for notice in notices:
        said[notice] = said.get(notice, 0) + 1

    def begins(sid):
        _own_turn(conn, sid)
        conn.portal_telling = sid, notices

    await follow_up.speak(conn, " ".join(NOTICES[n] for n in notices), begins)


async def _told(portal, scope, notices, said):
    for notice in notices:
        said[notice] = TIMES
    try:
        await asyncio.to_thread(portal.told, scope, notices)
        for notice in notices:  # The next sign-in is news again.
            said.pop(notice, None)
    except Exception as exc:
        log.warning("Portal notice stays (%s)", type(exc).__name__)
