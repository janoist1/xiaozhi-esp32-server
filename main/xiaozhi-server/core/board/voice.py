"""Pairing a tablet with the board, at the robot: the wish for a QR code, the news that a tablet has joined, and removing them all.

No model takes part. The code itself goes only through pairing.show(). An open game, lesson or tale stays as it is."""
import asyncio
import logging
import re
import time
import uuid

from core.kids import routines
from core.portal import voice as spoken
from core.utils import humor, textUtils
from . import hub, pairing

log = logging.getLogger(__name__)

_ONE = r"(?:tabl(?:at|amat|ankat)|tablagep(?:et|emet|unket)|tablet(?:et|emet|unket))"
_NEW = r"(?:(?:a|az|egy) )?(?:(?:uj|masik) )?"
_TO = r"a (?:tablahoz|tablagephez|tablethez)"
_CODE = rf"(?:(?:qr|kuer) ?kodot(?: {_TO})?|kodot {_TO})"  # A bare "kód" may belong to a game.
_WANT = r"(?:kerek|kerunk|kerem|kerjuk|kernek|kernenk|szeretnek|szeretnenk)"
_JOIN = r"(?:(?:csatlakoztas|parosits)(?:d|s|suk)|(?:csatlakoztat|parosita)(?:nam|nank))"
_LIKE = r"(?:szeretnem|szeretnek|szeretnenk)"
_REPEAT = r"(?: ujra| meg egyszer)?"
_WISH = re.compile(spoken._LEAD + "(?:" + "|".join((
    rf"mutasd(?: meg)?{_REPEAT} (?:a {_CODE}|a tabla (?:qr ?)?kodjat){_REPEAT}",
    rf"(?:{_WANT}|adj|mutass) {_NEW}{_CODE}", rf"{_NEW}{_CODE} {_WANT}", rf"{_TO} {_WANT} {_NEW}(?:qr ?)?kodot", rf"{_NEW}(?:qr ?)?kodot {_WANT} {_TO}",
    rf"(?:{_WANT}|adj|mutass) (?:egy )?(?:uj|masik) kodot", rf"(?:egy )?(?:uj|masik) kodot {_WANT}",  # The page tells them to ask for a new one.
    rf"{_JOIN} {_NEW}{_ONE}", rf"{_NEW}{_ONE} {_JOIN}",
    rf"{_LIKE} csatlakoztatni {_NEW}{_ONE}", rf"{_NEW}{_ONE} {_LIKE} csatlakoztatni", rf"csatlakoztatni {_LIKE} {_NEW}{_ONE}",
    rf"csatlakozz(?:unk)? {_TO}",
)) + ")" + spoken._TAIL)
_SHOW = re.compile(spoken._LEAD + r"mutasd (?:meg )?(?:(?:ezt|azt) )?a tablan" + spoken._TAIL)

_ALL = rf"(?:(?:a|az|minden|mindegyik|(?:az )?osszes|az uj|azt a|ezt a) )?(?:csatlakoztatott )?(?:{_ONE}|tablakat|tablagepeket|tableteket)"
_CUT = r"valas+z+(?:d|ad|a|atok)?"  # Speech recognition writes it in several ways.
_OFF = rf"(?:{_CUT}|kapcsold|kapcsolj|csatlakoztasd)"
_ASK = r"levalasztan(?:ad|atok)"
_REMOVE = re.compile(spoken._DENIED + spoken._LEAD + rf"(?:{_OFF} le {_ALL}|{_ALL} {_OFF} le|{_ASK} {_ALL}|{_ALL} {_ASK}|{_CUT} le (?:mindenkit|mindet|oket) a tablarol)" + spoken._HURRY)
_REMOVE_IT = re.compile(spoken._DENIED + spoken._LEAD + rf"{_CUT} le(?: (?:mindenkit|mindet|mindegyiket|oket|azt|ot))?" + spoken._HURRY)
_STRANGER = re.compile(r"\bnem (?:(?:mi|en) )?(?:volt(?:unk|am)|ismer(?:em|juk)|tud(?:om|juk) ki)\b")

SHOWN = "Olvasd be a kódot a képernyőmről a táblagéppel! Három percig jó."
WAIT = "Most még nem tudok új kódot mutatni. Várj egy kicsit, aztán kérj újat!"
NOT_NOW = "Most nem sikerült kódot mutatnom. Próbáld újra egy kicsit később!"
ASKED = "Előbb válaszolj a kérdésemre, utána kérj kódot!"
REMOVED = "Kész, leválasztottam a csatlakoztatott táblákat."
NONE = "Nincs csatlakoztatott tábla."
NOT_SAVED = "Most leválasztottam a táblákat, de ezt még nem tudtam elmenteni. Mondd újra egy kicsit később!"
JOINED = "Csatlakozott egy új tábla. Ha nem ti voltatok, mondd: Válaszd le a táblákat!"
SEVERAL = "Több új tábla csatlakozott. Ha nem ti voltatok, mondd: Válaszd le a táblákat!"


def _wanted(conn, text):
    unable = pairing.unable(conn)
    if unable in ("off", "unverified"):
        return None
    words = humor.request_words(text)
    # "Válaszd le!" alone means the tablets only as the answer to the news, or when a stranger is meant.
    if _REMOVE.fullmatch(words) or _REMOVE_IT.fullmatch(words) and (_STRANGER.search(words) or (getattr(conn, "board_telling", None) or ("",))[0] == conn.sentence_id):
        return "remove"
    if unable:
        return None
    if _WISH.fullmatch(words) or _SHOW.fullmatch(words) and not hub.connected(conn.scope.device_id, conn.scope):
        return "code"
    return None


async def handle(conn, text, speaker=None):
    """Called for every sentence of the user, after the portal. True: it was about pairing and is answered."""
    wanted = _wanted(conn, text)
    # The robot may have moved to another household, whose tablets are not its business.
    if not wanted or wanted == "remove" and not await asyncio.to_thread(conn.scope.current):
        return False
    from core.handle.textHandler.listenMessageHandler import _speak_once

    sid = uuid.uuid4().hex
    await spoken.show_words(conn, text)
    spoken.begin(conn, sid, text, speaker)
    if wanted == "remove":
        sentence = await _remove(conn)
    elif spoken.asking(conn):
        sentence = ASKED
    else:
        refused = await pairing.show(conn)
        sentence = SHOWN if refused is None else WAIT if refused == "wait" else NOT_NOW
        conn.board_nudged = time.monotonic()
    if not spoken.overtaken(conn, sid):
        _speak_once(conn, sentence)
    return True


async def _remove(conn):
    try:
        return REMOVED if await pairing.remove_all(conn) else NONE
    except Exception as exc:
        log.warning("Removed boards not written (%s)", type(exc).__name__)
        return NOT_SAVED


async def check(conn, have_voice):
    """Called for every microphone frame, so the robot is awake and listening."""
    if pairing.unable(conn) in ("off", "unverified"):  # Firmware that cannot show a code still warns.
        return
    try:
        pairings = pairing.store(conn)
        if pairings.showing(conn):
            await _stay_awake(conn)
        spoken.heard(conn, "board", pairings.told)
        await spoken.tell(conn, have_voice, "board", pairings.notices(conn.scope), lambda new: JOINED if len(new) == 1 else SEVERAL)
    except Exception as exc:  # It must never stop the hearing.
        log.warning("Board sentence skipped (%s)", type(exc).__name__)


async def _stay_awake(conn):
    """The code ends with the connection, and both sides hang up after 120 silent seconds. It was promised for longer."""
    routines.stay_awake(conn)
    if (time.monotonic() - getattr(conn, "board_nudged", 0.0) > routines.KEEP_AWAKE / 1000 and not getattr(conn, "client_is_speaking", False)
            and not getattr(conn, "_history_turn", None)):
        conn.board_nudged = time.monotonic()
        await textUtils.get_emotion(conn, "😶")
