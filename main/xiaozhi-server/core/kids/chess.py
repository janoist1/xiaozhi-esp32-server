"""Chess with the robot, by voice and on the board, where a game waits until it is open (on_board). Only with `chess.url` in the configuration; without it nothing here is reached.

The server owns the game: a Match is the list of moves and what was agreed about it. It is stored per robot, so it goes on after a reconnect or a restart.
The chess service (chess_service.py) says what is legal and chooses the robot's move; the model never makes a move and never says one, and what it says
about the position has to stand in the facts of the service. Every change, spoken or tapped on the board (chess_board.py), is one swap of a whole Match:
the stored game is the one before or the one after, never something between.

Four ways to play: normal, csendes (only the moves), tanuló (warnings, hints and reasons, all fixed lines from the service: chess_teach.py, never the model)
and dumás (the model adds more of its own, never about the position).

turn() and asked() run in a worker of the connection and may wait for the service. kept(), settled(), hints() and wants() only read memory."""
import json
import logging
import re
import threading
import time
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace

from core import kids
from core.agent_policy import CHESS_TOOLS, allowed
from core.kids import board_offer, boards, chess_board, chess_moves as said_moves, chess_service as service, chess_teach as teach, games, level, lines, quiz, wish
from core.utils import humor, turn_record
from core.utils.stop_phrases import fold

log = logging.getLogger(__name__)

KIND = "chess"
FILE = f"{KIND}.json"
START, *TOOLS = CHESS_TOOLS
RECENT = 1800  # s a game stays in the foreground without a word about it. Afterwards it waits, stored, until the child comes back to it.
CLAIM_WAIT = 3  # s a turn waits for a tapped move
OFFER = 300  # s the question about another game stays open
LEVELS = range(1, 7)
NORMAL, QUIET, LEARN, CHATTY = MODES = "normal", "csendes", "tanuló", "dumás"
SURE = "sure"
OPEN, PAUSED, OVER = "open", "paused", "over"
_UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
_MAX_REQUESTS, _MAX_REQUEST = 5, 80


@dataclass(frozen=True)
class Match:
    moves: tuple = ()  # UCI, both sides, from the beginning
    colour: str = "w"  # the child's
    level: int = 1
    mode: str = NORMAL
    requests: tuple = ()  # what the child asked for in this game: "ne segíts"
    state: str = OPEN
    result: str = ""  # won, lost, resigned (all for or by the child), or the kind of the draw
    asked: str = ""  # what the robot has asked back: resume, promotion, castle, which, sure, or the letter of a piece that needs a square
    options: tuple = ()  # the moves it asked about
    heard: bool = True  # whether the robot's last move was heard
    moved: float = 0.0  # time.time() of the last move or word about it
    risk: tuple = ()  # what the move would lose that the robot asks about with "sure", see chess_service.risk()
    sure_at: int = -6  # how many half moves were made when it last asked so
    hint: int = 0  # how many hints were given for this position
    arrows: tuple = ()  # what the board points at in this position: "g1f3"; "g1g1" marks one square
    taught: bool = False  # whether this robot has told what is different in "tanuló"


@dataclass(frozen=True)
class Chess(games.Live):
    """The match in conn.active_riddle, where every open game lives."""
    match: Match = Match()
    position: dict | None = field(default=None, compare=False, repr=False)

    kind = KIND

    def expired_at(self, now):
        since = max(filter(None, (self.started, self.last_move, self.talked_at)))
        return now - since >= (OFFER if self.over else RECENT)


@dataclass(frozen=True)
class Wish:
    """A call of one of the tools."""
    tool: str
    arguments: dict


@dataclass(frozen=True)
class Step:
    """A reply of the server, and what it changes. after None: nothing. The game stays open unless leaves."""
    text: str
    before: Match | None = None
    after: Match | None = None
    position: dict | None = None
    half: dict | None = None  # the position between the child's move and the robot's, for the board
    leaves: bool = False
    begins: bool = False
    remark: bool = False  # the model may add a sentence
    teaches: bool = False  # the server may add a reason and some praise
    reviews: bool = False  # the review follows
    judged: tuple = ()  # the moves up to the child's one, for the judge
    thought: int = 0  # s
    waits: object = None  # what the first sound does when a game cannot begin before the board opens


@dataclass(frozen=True)
class OnBoard(board_offer.View):
    """A game that begins, or goes on, when the board opens. step: ready to be said, so that nobody has to wait for the service then."""
    step: Step

    mode, game = KIND, True

    def begin(self, conn):
        if store.peek(conn.chess_key) is not self.step.before:
            return None
        step = replace(self.step, after=replace(self.step.after, heard=True, moved=time.time()))

        def heard():
            if commit(conn, step):
                conn.executor.submit(_opened, conn, step)
        return step.text, heard, None


# --- The stored games ----------------------------------------------------------------------------------------------------

def _loaded(raw):
    match = Match(**{**raw, "moves": tuple(raw["moves"].split()), "requests": tuple(raw["requests"]), "options": tuple(raw["options"]),
                     **{name: tuple(raw[name]) for name in ("risk", "arrows") if name in raw}})  # A game of an earlier format lacks these.
    turn = "wb"[len(match.moves) % 2]
    if not (all(_UCI.fullmatch(uci) for uci in (*match.moves, *match.options)) and match.level in LEVELS and match.mode in MODES
            and match.colour in ("w", "b") and match.state in (OPEN, PAUSED, OVER) and (match.state == OVER or turn == match.colour)
            and all(isinstance(r, str) for r in match.requests) and isinstance(match.moved, (int, float))
            and type(match.sure_at) is int and type(match.hint) is int and match.hint >= 0 and all(re.fullmatch(r"(?:[a-h][1-8]){2}", a) for a in match.arrows)
            and (match.asked != SURE or len(match.options) == 1 and (match.risk == ("mate",) or service.right_risk(match.risk)))):
        raise ValueError("Invalid game")
    return match


class Store:
    """All games of this server, in memory once a robot has asked for its own. The file follows every change."""

    def __init__(self):
        self._lock, self._writes, self._files = threading.Lock(), threading.Lock(), {}
        self._claims, self._free = {}, threading.Condition(self._lock)

    def claim(self, key, match):
        """Before a move that is shown while the robot still thinks: until release() nobody else can change this game. False: too late."""
        with self._lock:
            if key in self._claims or self._files.get(key[1], {}).get(key[0]) is not match:
                return False
            self._claims[key] = match
            return True

    def claimed(self, key):
        with self._lock:
            return key in self._claims

    def release(self, key):
        with self._free:
            self._claims.pop(key, None)
            self._free.notify_all()

    def load(self, key):
        """Reads the file the first time and waits for a claimed move: never on the event loop or under the turn lock."""
        with self._free:
            self._free.wait_for(lambda: key not in self._claims, CLAIM_WAIT)
        device, path = key
        if path not in self._files:
            found = {}
            try:
                for name, raw in json.loads(path.read_text(encoding="utf-8")).items():
                    try:
                        found[name] = _loaded(raw)
                    except (KeyError, TypeError, ValueError, AttributeError):
                        log.warning("Chess: a stored game was not readable")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("Chess: the stored games were not readable (%s)", type(exc).__name__)
            with self._lock:
                self._files.setdefault(path, found)
        return self.peek(key)

    def peek(self, key):
        with self._lock:
            return self._files.get(key[1], {}).get(key[0])

    def swap(self, key, before, after, *, claimed=False):
        """False when somebody else has changed the game in the meantime: a tap on the board, or another connection of the same robot.
        claimed: by the holder of the claim."""
        with self._lock:
            matches = self._files.setdefault(key[1], {})
            if matches.get(key[0]) is not before or (key in self._claims) is not claimed:
                return False
            matches[key[0]] = after
            return True

    def save(self, key):
        with self._writes:  # The last one writes the newest state.
            with self._lock:
                data = {device: {**asdict(match), "moves": " ".join(match.moves)} for device, match in self._files.get(key[1], {}).items()}
            try:
                humor.atomic_json(key[1], data)
            except (OSError, ValueError) as exc:
                log.error("Chess: the game was not saved (%s)", type(exc).__name__)


store = Store()


def url(conn):
    return url_of(getattr(conn, "config", None))


def url_of(config):
    section = (config or {}).get("chess")
    found = section.get("url") if isinstance(section, dict) else None
    return found if isinstance(found, str) else ""


def available(conn):
    return bool(url(conn)) and kids.enabled(conn) and allowed(conn, "server_plugin", START) and _key(conn) is not None


def _key(conn):
    device, path = humor._identity(conn, FILE)
    return (device, path) if device and path else None


# --- The game of a connection --------------------------------------------------------------------------------------------

def _live(conn, match, position=None):
    """The match as the open game of this connection. position: when it is known; else the last one, if it is of the same moves."""
    now, moves_, known = time.monotonic(), *(getattr(conn, "chess_position", None) or ((), None))
    since = now - max(0.0, time.time() - match.moved)
    return Chess(started=since, last_move=since, over=match.state == OVER, lines=lines.of(conn), match=match,
                 position=position or (known if moves_ == match.moves else None))


def kept(conn):
    """The game that a wake word or an answered question does not end, or None. Only from memory."""
    key = getattr(conn, "chess_key", None)
    match = store.peek(key) if key else None
    return _live(conn, match) if match and match.state == OPEN and time.time() - match.moved < RECENT else None


def rests(conn, game):
    """Whether this open game waits for no move now: it is from before the wake word, or the last words were about something else. Then the recogniser
    waits no longer than in ordinary talk; a move, whole or begun, still gets its own time, see settled()."""
    return isinstance(game, Chess) and not getattr(conn, "chess_awaits", False)


def _busy(conn):
    """Whether something else is going on, so that a word about chess must be a clear one."""
    game = getattr(conn, "active_riddle", None)
    return bool(game and not isinstance(game, Chess) and not game.expired or getattr(conn, "lesson", None) or getattr(conn, "story_active", False)
                or getattr(conn, "kids_question", None))


def _front(conn, match):
    """The game that the next words are about, or None."""
    game = getattr(conn, "active_riddle", None)
    if isinstance(game, Chess) and not game.expired:
        return game if game.match is match else _live(conn, match) if match and match.state == OPEN else None
    return None if _busy(conn) or getattr(conn, "last_humor", None) else kept(conn)  # "Még egyet!" may mean the riddle.


def _show(conn, sid, game):
    """Make it the open game, if the turn is still ours."""
    with getattr(conn, "_turn_lock", nullcontext()):
        if not conn._turn_cancelled(sid):
            conn.active_riddle = game


def restore(conn):
    """At the start of a connection, in a worker: an open game goes on where it was."""
    try:
        if not available(conn):
            return
        conn.chess_key = _key(conn)
        match = store.load(conn.chess_key)
        if not kept(conn):
            return
        try:  # So that the recogniser knows the legal moves already. Without the service the first move asks again.
            _position(conn, match)
        except (service.Unavailable, service.Illegal):
            pass
        with conn._turn_lock:
            if not getattr(conn, "_humor_closed", False) and not _busy(conn):
                conn.active_riddle = kept(conn)
        conn.loop.call_soon_threadsafe(chess_board.look, chess_board.place_of(conn), lambda: conn)
    except Exception as exc:  # It must never cost a conversation.
        log.warning("Chess: not restored (%s)", type(exc).__name__)


# --- What the child wants ------------------------------------------------------------------------------------------------

_NAME = wish._name(r"sakk(?: ?jatszma| ?parti)?", r"sakk")
_COLOUR = re.compile(r"\b(?P<robot>te )?(?:(?:en|szeretnek|akarok|legyek|vagyok|leszek|legyel|vagy|leszel|a|az) )*(?P<colour>feher|fekete)(?:t|k|vel|kel|rel|vel vagyok|babukkal|babuval)?(?: (?:legyek|vagyok|leszek|lenni|legyel|leszel|akarok|szeretnek))*\b"
                     r"|\b(?P<begins>en kezdek|en kezdem|te kezdesz|te kezdj|kezdj te|te kezded|hadd kezdjek|en kezdhetek)\b")
_BESIDE = re.compile(r"\b(?:tanulo(?:s)?(?: ?modban)?|dumas(?:an)?(?: ?modban)?|es dumaljunk(?: kozben)?|csendes(?:en)?|csendben|normal(?:is)?(?:an)?|modban|megint|egyszer|jatszmat|jatszma|partit|parti|(?:egy )?(?:nehez\w*|konny\w*|eros\w*|gyeng\w*)|ellenem|velem|fel)\b")
_GO_ON = re.compile(r"(?:(?:na|jo|oke|akkor|igen|gyere|robi|mikrobi|szeretnem|most) )*(?:folytassuk|folytathatjuk|folytatjuk|folytatni|folytatnam)(?: (?:a|az|most|inkabb|elozo|felbehagyott|sakkot|sakkozast|sakkjatszmat|jatszmat|partit|szeretnem|akarom))*")
_UNDO = re.compile(r"(?:(?:na|jo|jaj|nem|hopp|bocsi|bocs|kerlek|legyszi|megse|megsem|hadd|inkabb|akkor|en|ezt|azt|az|a|szeretnem|akarom|most|megis|egyet|megint|meg) )*"
                   r"(?:vissza|visszavonom|visszavonnam|visszaveszem|visszavennem|visszavehetem|visszavonhatom|visszavonhatnam|visszavehetnem|visszaleptem|visszalepek|visszalepnek|visszalephetek|visszacsinalom|visszacsinalnam|vedd vissza|vegyuk vissza|vond vissza|vonjuk vissza|csinald vissza|vissza (?:szeretnem|akarom|lehet) v[eo]n+i|visszavonni|visszavenni|lepjunk vissza|lepj vissza)"
                   r"(?: (?:ezt|azt|a|az|lepest|lepesem|lepesemet|utolso|elozo|kerlek|legyszi|szeretnem|akarom|egyet|meg|lepessel|megis))*")
_WHERE = re.compile(r"(?:(?:na|es|jo|varj|robi|mikrobi|most|akkor) )*(?:hol tartunk|hol tartottunk|mi a helyzet|ki jon|ki lep|ki kovetkezik|en jovok|te jossz|hogy allunk|mit leptel|hova leptel|mivel leptel|mi volt a lepesed|mit is leptel"
                    r"|(?:mondd|mond|ismeteld)(?: el)? (?:ujra|meg ?egyszer|megint)|meg ?egyszer|mi volt az utolso lepes(?:ed)?)(?: (?:most|megint|az elobb|legutobb))*")
_LEVEL = re.compile(r"(?:(?:na|jo|oke|akkor|most|egy|kicsit|kicsivel|picit|lehetne|lehetnel|lehetsz|legyel|kerlek|legyszi|robi|mikrobi|inkabb|mostantol|legkozelebb|nyugodtan|sokkal|ennel|valamivel|meg|te|es) )*"
                    r"(?:jatssz|jatsszal|jatszhatsz|jatszhatnal|jatszanal|jatsszunk|lepj|legyel|legyen|kerek|lehetnel|lehetne)?(?: (?:egy|kicsit|kicsivel|picit|valamivel|meg|sokkal|inkabb))* ?"
                    r"(?P<how>(?:erosebb|nehezebb|gyengebb|konnyebb)\w*)(?: (?:jatssz|jatsszal|jatszhatsz|jatszhatnal|jatsszunk|lepj|legyel|legyen|kerek|kerlek|legyszi|lehetnel|ellenfelet|szintet|szinten|szint|jatekot|ellenem))*")
_QUIET = re.compile(r"(?:(?:na|jo|most|akkor|inkabb|kerlek|legyszi|robi|mikrobi|legyen|jatsszunk|legyel|maradj|jatssz|a|kerem|kerek) )*(?:csendes(?:en|ebben)?|csendben|csondben|csendesebb|ne beszelj(?:el)?|csak a lepesed(?:et)? mondd|csak a lepest mondd)"
                    r"(?: (?:mod|modot|modban|jatsszunk|jatssz|legyel|legyen|maradj|kerlek|legyszi|kozben|ennyit|annyit|folyton|mindig|sokat|robi|mikrobi))*")
_TALKING = re.compile(r"(?:(?:na|jo|most|akkor|inkabb|kerlek|megint|ujra|mar|legyen|jatsszunk|robi|mikrobi|kerek|a) )*(?:normal(?:is)?(?: (?:mod|modot|modban))?|beszelj(?:el)?(?: (?:kozben|megint|ujra|nyugodtan|hozzam))+|beszelhetsz(?: \w+)?)(?: (?:legyen|jatsszunk|kerlek))*")
_NO_HELP = re.compile(r"(?:(?:na|jo|robi|mikrobi|kerlek|legyszi|de|most) )*(?:ne segits(?:el)?|nem kell segitseg|nem kell segiteni|ne adj (?:tanacsot|tippet|otletet)(?:kat)?|ne sugj(?:al)?|ne aruld el|ne mondd meg|egyedul akarom|magamtol akarom)"
                      r"(?: (?:nekem|semmit|mit lepjek|kerlek|legyszi|most|tobbet|kitalalni|jatszani|hogy mit lepjek))*")
_TEACH_ME = re.compile(r"(?:(?:na|jo|hat|akkor|most|robi|gyere|szia|szeretnem hogy) )*(?:(?:meg ?)?tanits(?:al|atok)?(?: meg)?(?: engem| minket)?(?: hogy(?:an)? kell)?(?: engem)? sakkozni"
                       r"|tanuljunk(?: meg)?(?: egyutt)? (?:sakkozni|sakkot|sakkozast)|segits(?:el)? (?:meg ?)?tanulni sakkozni|(?:szeretnek|szeretnem|akarok|akarom) (?:meg ?)?tanulni sakkozni"
                       r"|(?:szeretnek|akarok) sakkozni (?:meg ?)?tanulni|sakkozni (?:szeretnek|akarok) (?:meg ?)?tanulni)(?: (?:most|egyutt|veled|velem))*")
_LEARN = re.compile(r"(?:(?:na|jo|most|akkor|inkabb|legyen|legyel|jatsszunk|kerek|a|robi|kapcsolj|valts|at) )*(?:tanulo(?:s)?(?: ?mod\w*)|tanits(?:al)?(?: meg)?(?: engem)?(?: kozben| jatek kozben)?"
                    r"|tanuljunk kozben|segits(?:el)? tanulni)(?: (?:legyen|kerek|jatsszunk|szeretnek|inkabb|lepjunk|jatszani|kozben|most))*")
_CHATTY = re.compile(r"(?:(?:na|jo|most|akkor|inkabb|legyen|legyel|jatsszunk|kerek|a|robi|kapcsolj|valts|at) )*(?:dumas(?: ?mod\w*)?|dumaljunk|dumalj(?:al)?|beszelgessunk (?:kozben(?: (?:sokat|tobbet))?|(?:sokat|tobbet)(?: kozben)?)"
                     r"|beszelj(?:el)? (?:kozben sokat|sokat(?: kozben)?))(?: (?:legyen|kerek|jatsszunk|szeretnek|inkabb|kozben|sokat|is|nyugodtan|most))*")
_LESS = re.compile(r"(?:(?:na|jo|most|egy|kicsit|kicsivel|picit|robi|lehetne|inkabb|hogy) )*(?:(?:kevesebbet|kevesebb) (?:beszelj|dumalj|beszelsz|beszelnel)(?:el|al)?|(?:beszelj|dumalj)(?:el|al)?(?: (?:egy|kicsit|kicsivel|picit))* kevesebbet"
                   r"|ne (?:beszelj|dumalj)(?:el|al)? (?:ennyit|annyit|ilyen sokat|olyan sokat|sokat))(?: (?:kozben|most|jo|folyton|mindig))*")
_REVIEW = re.compile(r"(?:(?:na|jo|akkor|igen|es|szeretnem|robi|mikrobi|gyere) )*(?:(?:nezzuk|beszeljuk|elemezzuk|vegyuk)(?: (?:at|vegig|ki|ujra|meg|a|az|jatszmat|partit|jatekot|lepeseket|lepeseimet|sakkot))*|elemezd(?: (?:ki|a|jatszmat|partit))*|hol rontottam el|mit rontottam el|mi volt a hibam|hogy jatszottam|milyen voltam|ertekeld a jatszmat)(?: (?:most|kerlek))*")
_RESIGN = re.compile(r"(?:(?:na|jo|akkor|en|inkabb) )*(?:feladom|megadom magam)(?: (?:a|az|ezt|jatszmat|jatekot|partit|robi))*")
_NEW = re.compile(r"\b(?:uj|ujat|ujra|ujrakezdjuk|elolrol|masikat)\b")
# They want to play without the board.
_BY_VOICE = re.compile(r"\b(?:(?:tabla|tablet|telefon) nelkul|fejb(?:en|ol)|vakon|nem kell (?:(?:a|az|hozza|ahhoz|ide|most) )*tabla)\b")
_BY_VOICE_TOO = wish.SMALL | wish.ASK | frozenset("nem baj nincs tablet tabletunk telefon jatsszunk jatszunk jatsszuk jatszom jatszani jatszanek kezdjuk kezdhetjuk lepjunk jobb lesz igy ugy".split())
_THINKS = re.compile(r"\b(?:gondolkod\w*|gondolkoz\w*|varj(?:al)?|mindjart|pillanat|pillanatot|ne siettess(?:el)?|ne siess(?:el)?)\b")


def wants(conn, text):
    """What a plain wish to play chess says, or None: {"colour", "step", "mode", "fresh"}. Any other word is for the model."""
    if not url(conn) or "?" in text and "velem" not in fold(text):
        return None
    words = " ".join(_BY_VOICE.sub(" ", humor.request_words(humor._transcript(text))).split())
    if "sakk" not in words:
        return None
    if _TEACH_ME.fullmatch(words):
        return dict(colour="", step=0, mode=LEARN, fresh=False)
    found, rest = _colour(words), " ".join(_BESIDE.sub(" ", _COLOUR.sub(" ", words)).split())
    if not wish.asks(rest, _NAME):
        return None
    return dict(colour=found, step=_step(words), mode=_mode(words), fresh=bool(_NEW.search(words)))


def _mode(words):
    """The way to play that these words name, or ""."""
    return QUIET if re.search(r"csendes|csendben", words) else CHATTY if re.search(r"\bdum[ae][sl]", words) else LEARN if re.search(r"\b(?:meg ?)?tani[st]|\btanul", words) else ""


def answers(conn, text):
    """Whether the server answers these words about chess by itself although no game is open. Reads only memory."""
    return bool(wants(conn, text) or url(conn) and not _busy(conn) and teach.topic(humor.request_words(humor._transcript(text)), False))


def _colour(words):
    """The child's colour in "feketével leszek" or "te kezdj", or ""."""
    if not (found := _COLOUR.search(words)):
        return ""
    if begins := found["begins"]:
        return "b" if "te" in begins.split() else "w"
    child = "w" if found["colour"] == "feher" else "b"
    return child if not found["robot"] else "wb"[child == "w"]


def _step(words):
    """1 for stronger, -1 for weaker."""
    if re.search(r"\b(?:ne|nem|se|sem)\b", words):
        return 0
    found = re.search(r"\b(eros\w*|nehez\w*)|\b(?:gyeng\w*|konny\w*)", words)
    return 0 if not found else 1 if found[1] else -1


def _agrees(text):
    return quiz.agrees(set(humor.request_words(text).split())) or quiz.goes_on(text, quiz._KEEP_ASKING)


# --- One turn ------------------------------------------------------------------------------------------------------------

def turn(conn, query, sid):
    """The server's reply to these words, or None: then the turn goes on as usual, and an open game is talk for the model."""
    return on_board(conn, _turn(conn, query, sid), humor._transcript(query)) if available(conn) else None


def _by_voice(text):
    """Whether these words want chess without the board: "Játsszunk fejben!", "Nem kell tábla.", but not "Nem tudok fejben játszani."."""
    return any(_BY_VOICE.search(part) and not re.search(r"\b(?:ne|nem|se|sem)\b", _BY_VOICE.sub(" ", part)) for part in map(fold, re.split(r"[.,!?;:…]+", text)))


def on_board(conn, step, text):
    """The step, or the request for the board instead of a game that would begin without it. A game that is open goes on, and so does one that the
    child wants to play by voice. A home that has no board plays by voice."""
    if step is None or not step.begins or boards.connected(conn) or not board_offer.linked(conn):
        return step
    before, talk = step.before, board_offer.of(conn)
    if is_open(conn) and before and before.asked != "resume" and before.moves == step.after.moves:
        return step
    talk.by_voice = talk.by_voice or _by_voice(text)
    if talk.by_voice:
        return step
    # The game before is put away, or the next words would be moves in it.
    away = replace(before, state=PAUSED, asked="", options=()) if before and before.state == OPEN else before
    needs = board_offer.view_needs(conn, OnBoard(replace(step, before=away)))
    return Step(needs.text, before, None if away is before else away, leaves=True, waits=needs.apply)


def _waiting(conn):
    """The step of the game that waits for the board, or None."""
    wish_ = board_offer.waiting(conn)
    return wish_.what.step if wish_ and isinstance(wish_.what, OnBoard) else None


def _opened(conn, step):
    """Worker. The game has begun with the board."""
    try:
        save(conn)
        chess_board.moved(conn, step)
    except Exception as exc:
        log.warning("Chess: not shown or saved at its beginning (%s)", type(exc).__name__)


def _turn(conn, query, sid):
    heard = humor._transcript(query)
    text = humor.without_hesitation(heard)
    conn.chess_key = _key(conn)
    match = store.load(conn.chess_key)
    game = _front(conn, match)
    try:
        if game is None:
            found = _from_outside(conn, match, text) if text else None
            if found is None and isinstance(getattr(conn, "active_riddle", None), Chess):
                _show(conn, sid, None)
            return found
        if game is not conn.active_riddle:
            _show(conn, sid, game)
        found = _after_end(conn, game, text) if game.over else _in_game(conn, game, text or heard)
        if found is None and game.over:  # Something else than an answer to "Játsszunk még egyet?".
            _show(conn, sid, None)
        elif found is None:  # Talk: the model answers, from facts.
            conn.chess_awaits = False
            conn.chess_facts = (game.match.moves, _facts(conn, game.match))
        return found
    except service.Illegal:
        return _broken(conn, match)
    except service.Unavailable as exc:
        log.warning("Chess: the service did not answer (%s)", exc)
        return Step(_say(conn, "chess.away" if game or match and match.state != OVER else "chess.away.start"))


def _say(conn, key, **slots):
    return lines.of(conn).say(key, **slots)


def _broken(conn, match):
    """The service refuses the stored moves: nobody can go on with them."""
    return Step(_say(conn, "chess.broken"), match, replace(match, state=OVER, result="broken", asked="", options=(), moved=time.time()))


def _position(conn, match):
    moves_, known = getattr(conn, "chess_position", None) or ((), None)
    if known is None or moves_ != match.moves:
        known = service.position(url(conn), match.moves)
        conn.chess_position = (match.moves, known)
    return known


def _facts(conn, match):
    try:
        return service.facts(url(conn), match.moves)
    except (service.Unavailable, service.Illegal) as exc:
        log.warning("Chess: no facts (%s)", type(exc).__name__)
        return None


def _from_outside(conn, match, text):
    """No chess in the foreground: only a clear wish begins or resumes it."""
    wanted, words, waits = wants(conn, text), humor.request_words(text), _waiting(conn)
    if waits:
        rest = re.sub(r"\bsakk\w*", " ", _BY_VOICE.sub(" ", words)).split()
        if wanted and not any(wanted.values()) or _GO_ON.fullmatch(words) or "?" not in text and _by_voice(text) and _BY_VOICE_TOO.issuperset(rest):
            return waits
    if wanted:
        return start(conn, match, **wanted)
    if not _busy(conn) and (topic := teach.topic(words, False)):
        return Step(teach.explain(lines.of(conn).say, topic))
    if not match or match.state == OVER or getattr(conn, "lesson", None):
        return None
    if _GO_ON.fullmatch(words) and ("sakk" in words or "jatszma" in words or "parti" in words or not _busy(conn)):
        return _resume(conn, match)
    said = said_moves.read(text) if not waits and not _busy(conn) else None
    if said and "?" not in text and (said.piece and said.target or said.castle):  # "E négy" alone may mean anything now.
        return _move(conn, replace(match, state=OPEN), said, text, base=match)
    return None


def start(conn, match, *, colour="", step=0, mode="", fresh=False, wanted_level=0):
    if match and match.state != OVER and len(match.moves) > 1 and not fresh:
        return Step(_say(conn, "chess.unfinished"), match, replace(match, state=OPEN, asked="resume", options=(), mode=mode or match.mode, moved=time.time()), _position(conn, match))
    before = match.level if match and (mode != LEARN or match.mode == LEARN) else LEVELS[0]  # Learning begins with the weakest.
    strength = wanted_level or min(max(before + step, LEVELS[0]), LEVELS[-1])
    new = Match(colour=colour or "w", level=strength, mode=mode or NORMAL, taught=bool(match and match.taught), moved=time.time())
    known, explains = service.position(url(conn), ()), lines.of(conn).teach("chess")
    if new.colour == "w":
        text = _say(conn, "chess.start.white")
    else:
        first = service.answer(url(conn), (), new.level, known["legal"])
        new = replace(new, moves=(first["uci"],), heard=False)
        text, known = f'{_say(conn, "chess.start.black")} {_mine(conn, first, known["legal"])}', service.position(url(conn), new.moves)
    if explains:
        kind, colour_ = "learn.say" if new.mode == LEARN else "teach", "white" if new.colour == "w" else "black"
        text = f'{text} {_say(conn, f"chess.{kind}.{colour_}")}'
    text, new = _introduced(conn, text, new)
    return Step(text, match, new, known, begins=True)


def _resume(conn, match):
    known = _position(conn, match)
    text, now = _introduced(conn, f'{_say(conn, "chess.resume")} {_where(conn, match, known)}', match)
    return Step(text, match, replace(now, state=OPEN, asked="", options=(), heard=False, moved=time.time()), known, begins=True)


def _where(conn, match, known, then="chess.turn"):
    if not match.moves:
        return _say(conn, "chess.first")
    before = service.position(url(conn), match.moves[:-1])["legal"]
    last = _mine(conn, next(m for m in before if m["uci"] == match.moves[-1]), before, "chess.last")
    check = f' {_say(conn, "chess.check")}' if known["check"] else ""
    return f'{last}{check} {_say(conn, then)}'


def _after_end(conn, game, text):
    match, words = game.match, humor.request_words(text)
    if topic := teach.topic(words, True):
        return _explained(conn, game, topic)
    if _UNDO.fullmatch(words) and match.result != "broken":
        return _undo(conn, match)
    if _REVIEW.fullmatch(words) and match.result != "broken":
        return Step(_say(conn, "chess.review"), match, match, game.position, reviews=True)
    wanted = wants(conn, text)
    if wanted or _LEVEL.fullmatch(words) and _step(words):
        wanted = wanted or dict(colour="", step=_step(words), mode="", fresh=True)
        return start(conn, match, **{**wanted, "colour": wanted["colour"] or match.colour, "mode": wanted["mode"] or match.mode})
    if _agrees(text):
        return start(conn, match, colour=match.colour, mode=match.mode)
    if humor.offer_reply(words) in humor.OFFER_NO or humor.ended(words):
        return Step(_say(conn, "game.end"), leaves=True)
    return None


def _in_game(conn, game, text):
    match, words = game.match, humor.request_words(text)
    now = replace(match, moved=time.time())
    if match.asked == "resume":
        if _NEW.search(words) or humor.offer_reply(words) in humor.OFFER_NO:
            return start(conn, match, colour=match.colour, mode=match.mode, fresh=True)
        if _GO_ON.fullmatch(words) or _agrees(text) or words in ("azt", "a regit", "a felbehagyottat"):
            return _resume(conn, match)
        now = match = replace(match, asked="", options=())
    if match.asked == SURE:
        if found := _sure(conn, game, text, words):
            return found
    if _UNDO.fullmatch(words):
        return _undo(conn, game.match)
    if _LEARN.fullmatch(words) or _TEACH_ME.fullmatch(words):
        return _moded(conn, game.match, now, LEARN)
    if wanted := wants(conn, text):
        return start(conn, game.match, **wanted)
    if _WHERE.fullmatch(words):
        return Step(_question(conn, match, _position(conn, match)) or _where(conn, match, _position(conn, match)), game.match, replace(now, heard=False))
    if _LEVEL.fullmatch(words) and _step(words):
        return _aside(conn, match, _leveled(conn, game.match, match.level + _step(words)))
    if _LESS.fullmatch(words):
        return _moded(conn, game.match, now, QUIET if match.mode in (NORMAL, QUIET) else NORMAL, less=True)
    if _QUIET.fullmatch(words):
        return _moded(conn, game.match, now, QUIET)
    if _CHATTY.fullmatch(words):
        return _moded(conn, game.match, now, CHATTY)
    if _TALKING.fullmatch(words):
        return _moded(conn, game.match, now, NORMAL)
    if _NO_HELP.fullmatch(words):
        return _aside(conn, match, Step(_say(conn, "chess.nohelp"), game.match, _requested(now, text)))
    if (again := teach.helps_again(words)) or teach.asks_hint(words) or match.hint and teach.asks_more(words):
        return _helped(conn, game.match, now, again=again and _alone(match))
    if teach.asks_why(words):
        return _why(conn, match)
    if topic := teach.topic(words, True):
        return _explained(conn, game, topic)
    if _RESIGN.fullmatch(words):
        text = f'{_say(conn, "chess.resigned")} {_say(conn, "game.again")}'
        return Step(text, game.match, replace(now, state=OVER, result="resigned", asked="", options=()))
    if humor.ended(words) and not _waits(text, words):  # Also a bare "elég": nothing is lost.
        return Step(_say(conn, "chess.stop"), game.match, replace(now, state=PAUSED, asked="", options=()), leaves=True)
    if _REVIEW.fullmatch(words):
        return Step(_say(conn, "chess.review"), game.match, game.match, reviews=True) if len(match.moves) > 3 else Step(_say(conn, "chess.review.short"))
    found = _answered(conn, game, match, text)
    if found is None and (said := said_moves.read(text)) and (said.complete or "?" not in text):
        found = _move(conn, match, said, text, base=game.match)
    if found is None and _waits(text, words):
        return Step(_say(conn, "game.wait"), game.match, _requested(now, "Időt kér a gondolkodáshoz."))
    return found


def _waits(text, words):
    from core.providers.asr import turn_end

    return "?" not in text and (turn_end.classify(text) == "thinking" or bool(_THINKS.search(words)) and len(words.split()) <= 4)


def _requested(match, text):
    kept_ = [r for r in match.requests if r != text[:_MAX_REQUEST]]
    return replace(match, requests=(*kept_, text[:_MAX_REQUEST])[-_MAX_REQUESTS:])


def _leveled(conn, match, wanted, new=None):
    if wanted not in LEVELS:
        return Step(_say(conn, "chess.level.top" if wanted > 1 else "chess.level.bottom"))
    return Step(_say(conn, "chess.level.up" if wanted > match.level else "chess.level.down"), match, replace(new or match, level=wanted, moved=time.time()))


def _undo(conn, match):
    """Back to the child's turn before their last move: two half moves, or one when the game ended with theirs."""
    moves_, mine = list(match.moves), "wb".index(match.colour)
    count = 0
    while moves_ and (count == 0 or len(moves_) % 2 != mine):
        moves_.pop()
        count += 1
    if len(moves_) % 2 != mine:  # Only the robot's first move was made.
        return Step(_say(conn, "chess.undo.none"), match, replace(match, moved=time.time()))
    if not count:
        return Step(_say(conn, "chess.undo.none"))
    before = replace(match, moves=tuple(moves_), state=OPEN, result="", asked="", options=(), heard=True, hint=0, arrows=(), sure_at=min(match.sure_at, len(moves_)), moved=time.time())
    return Step(_say(conn, "chess.undo.one" if count == 1 else "chess.undo.two"), match, before, service.position(url(conn), before.moves))


# --- Teaching: the mode "tanuló", and whoever asks -----------------------------------------------------------------------

def _alone(match):
    """The child has asked for no help in this game."""
    return any(_NO_HELP.fullmatch(humor.request_words(request)) for request in match.requests)


def _perhaps(conn, what, *more):
    """An answer that only makes the game nicer: without it, it goes on as usual."""
    try:
        return getattr(service, what)(url(conn), *more)
    except (service.Unavailable, service.Illegal) as exc:
        log.warning("Chess: no %s (%s)", what, type(exc).__name__)
        return None


def _doubt(conn, base, move, moves_):
    """tanuló: "Biztosan ezt szeretnéd lépni?" before a move that loses something at once, or None. The question is stored, the move is not made. It is not
    asked twice in one position, so the same move said or tapped again is made, and then not for SURE_REST half moves, unless the queen or the game is at stake."""
    rested = len(moves_) - 1 - base.sure_at
    if base.mode != LEARN or rested <= 0 or _alone(base):
        return None
    known = _position(conn, base)
    if said_moves.paths(known["legal"]) == 1 or not (risk := _perhaps(conn, "risk", moves_)):  # Whoever has no choice is not asked.
        return None
    if rested < SURE_REST and (risk[0] not in ("mate", said_moves.QUEEN) or risk[:1] == base.risk[:1]):  # Nor twice in a row about the same.
        return None
    if risk[0] == "mate" and _lost(conn, base, known):
        return None
    new = replace(base, state=OPEN, asked=SURE, options=(move["uci"],), risk=risk, sure_at=len(base.moves), moved=time.time())
    return Step(asking(new, known, lines.of(conn).say), base, new, known)


def _lost(conn, base, known):
    """Whether even the best move cannot prevent the mate: then no question sends the child looking for a way out."""
    try:
        best = service.hint(url(conn), base.moves, known["legal"])[0]["uci"]
    except (service.Unavailable, service.Illegal):
        return False
    return (_perhaps(conn, "risk", (*base.moves, best)) or ())[:1] == ("mate",)


def asking(match, known, say=None):
    """The words of the open question about a dangerous move, or "". Without say in its first wording, for the board."""
    if match.asked != SURE:
        return ""
    return teach.warning(say or (lambda key, **slots: lines.catalog()[key][0].format(**slots)), match.risk, _letters(known, match, match.options[0]))


def arrows(match):
    """What the board points at: a dangerous move and what would follow, a hint, or the ways of a piece. [from and to]"""
    if match.asked == SURE:
        return [match.options[0][:4], *([match.risk[3] + match.risk[1]] if len(match.risk) == 4 else [])]
    return list(match.arrows)


def _sure(conn, game, text, words):
    """The answer to "Biztosan ezt szeretnéd lépni?", or None: then it stays open. Another move is a move like any other."""
    match, known = game.match, _position(conn, game.match)
    move = next(m for m in known["legal"] if m["uci"] == match.options[0])
    said, agreed = said_moves.read(text), teach.confirms(words)
    if agreed or said and said.complete and "?" not in text and move in said_moves.fits(said, known["legal"]):
        return _play(conn, match, move)
    if agreed is False or _UNDO.fullmatch(words):
        return _again(conn, match)
    return None


def _again(conn, match):
    """The dangerous move is not made."""
    return Step(_say(conn, "chess.sure.no"), match, replace(match, asked="", options=(), moved=time.time()))


def _aside(conn, match, step):
    """After something else was answered, the open question once more: who cannot read must not wait for a move that was never made."""
    if match.asked != SURE:
        return step
    legal = _position(conn, match)["legal"]
    return replace(step, text=f'{step.text} {teach.still(lines.of(conn).say, next(m for m in legal if m["uci"] == match.options[0]), legal)}')


def _moded(conn, base, now, mode, *, less=False):
    """Another way to play from now on."""
    if mode == LEARN:
        now = replace(now, requests=tuple(r for r in now.requests if not _NO_HELP.fullmatch(humor.request_words(r))))
        text, now = _introduced(conn, _say(conn, "chess.learn"), replace(now, mode=mode))
    else:
        text = _say(conn, {QUIET: "chess.quiet", CHATTY: "chess.chatty"}.get(mode) or (("chess.less.learn" if base.mode == LEARN else "chess.less") if less else "chess.normal.back" if base.mode in (LEARN, CHATTY) else "chess.normal"))
    return _aside(conn, base, Step(text, base, replace(now, mode=mode, moved=time.time())))


def _introduced(conn, text, match):
    """In the first game of this robot in "tanuló", one sentence tells what is different."""
    if match.mode != LEARN or match.taught:
        return text, match
    return f'{text} {_say(conn, "chess.learn.new")}', replace(match, taught=True)


def _explained(conn, game, topic):
    """How a piece moves, or what a word of the game means. The board shows the ways of the piece."""
    text, match, ways = teach.explain(lines.of(conn).say, topic), game.match, ()
    if topic in said_moves.NAMES and match.state == OPEN:
        try:
            ways = teach.ways(topic, _position(conn, match)["legal"])
        except (service.Unavailable, service.Illegal):
            pass
    return _aside(conn, match, Step(text, match, replace(match, arrows=ways, moved=time.time())) if ways and match.asked != SURE else Step(text))


def _helped(conn, base, now, again=False):
    """One more hint for this position: which piece, what for, and only in "tanuló" the move itself."""
    if again:
        now = replace(now, requests=tuple(r for r in now.requests if not _NO_HELP.fullmatch(humor.request_words(r))))
    if _alone(now):
        return Step(_say(conn, "chess.hint.off"), base, now)
    if now.asked == SURE:  # They think again.
        now = replace(now, asked="", options=())
    say, known = lines.of(conn).say, _position(conn, now)
    kept_moves, found = getattr(conn, "chess_hint", None) or ((), None)
    if not found or kept_moves != now.moves:
        try:
            found = service.hint(url(conn), now.moves, known["legal"])
        except (service.Unavailable, service.Illegal) as exc:
            log.warning("Chess: no hint (%s)", type(exc).__name__)
            return Step(_say(conn, "chess.hint.away"), base, now)
        conn.chess_hint = (now.moves, found)
    move, motives = found
    steps = teach.steps(say, move, motives, known["legal"], _letters(known, now), now.mode == LEARN)
    if now.hint >= len(steps) and now.mode != LEARN:
        return Step(_say(conn, "chess.hint.enough"), base, now)
    at = min(now.hint, len(steps) - 1)
    text = steps[at]()
    if at == len(steps) - 1 and now.mode == LEARN:
        now = replace(now, arrows=(move["uci"][:4],))
    else:
        now = replace(now, arrows=_marked(move, known["legal"], ways=at > 0))
    if at == 0 and len(steps) > 1 and lines.of(conn).teach("chess.hint.more"):
        text = f'{text} {_say(conn, "chess.hint.more")}'
    if again:
        text = f'{_say(conn, "chess.help.again")} {text}'
    return Step(text, base, replace(now, hint=at + 1))


def _marked(move, legal, *, ways):
    """The squares a hint lights up: the piece, and with ways also where it can go. Never which of them is meant."""
    start = move["uci"][:2]
    return tuple(dict.fromkeys([start * 2, *(m["uci"][2:4] * 2 for m in legal if ways and m["uci"][:2] == start)]))


def _why(conn, match):
    """ "Miért léptél oda?": always answered, also when there was nothing behind it."""
    if not match.moves:
        return Step(_say(conn, "chess.first"))
    motives = _perhaps(conn, "why", match.moves)
    return _aside(conn, match, Step(_say(conn, "chess.why.away") if motives is None else teach.meant(lines.of(conn).say, motives, _letters(_position(conn, match), match))))


SURE_REST = 6  # half moves between two such questions: at most one in three moves
_EXTRAS = {"why": 4, "praise": 6}  # half moves between two lines of the same kind


def taught(conn, step):
    """tanuló: what follows the robot's move: why it was made, and what was good about the child's. Each a fixed line from the service, seldom, and together
    never more than two sentences beside the move."""
    moves_, say, said = step.after.moves, lines.of(conn).say, []
    past = [(key, at, kind) for key, at, kind in getattr(conn, "chess_extras", ()) if moves_[:at] == key]
    may = lambda kind: len(moves_) - max((at for _, at, was in past if was == kind), default=-len(moves_) - 9) >= _EXTRAS[kind]  # noqa: E731
    room = 1 if step.position["check"] else 2
    if may("why") and not _alone(step.after) and (text := teach.reason(say, motives := _perhaps(conn, "why", moves_) or (), _letters(step.position, step.after))):
        said.append(("why", text))
    # No praise for a piece that was taken at once.
    motives = motives if said else ()
    if len(said) < room and may("praise") and moves_[-1][2:4] != step.judged[-1][2:4]:
        text = teach.praise(say, _perhaps(conn, "why", step.judged) or (), moves_[-1][2:4], motives)
        if text and judged(conn, step) in ("best", "good"):
            said.append(("praise", text))
    conn.chess_extras = [*past, *((moves_, len(moves_), kind) for kind, _ in said)][-10:]
    return " ".join(text for _, text in said)


# --- A move --------------------------------------------------------------------------------------------------------------

def _answered(conn, game, match, text):
    """The answer to what the robot has asked back, or None. A whole move of another kind counts as that move."""
    if not match.asked:
        return None
    if match.asked == SURE:
        return _sure(conn, game, text, humor.request_words(text))
    known = _position(conn, match)
    options = [m for m in known["legal"] if m["uci"] in match.options]
    if match.asked == "promotion":
        if piece := said_moves.promotion(text):
            return _play(conn, game.match, next(m for m in options if m["promotion"] == piece))
        return None
    said = said_moves.read(text)
    if match.asked == "castle":
        side = re.search(r"\b(?:(kis|rovid|kiraly)|(?:nagy|hosszu|vezer))\w*", fold(text))
        if side and len(text.split()) <= 4:
            return _play(conn, game.match, next(m for m in options if m["castle"] == ("short" if side[1] else "long")))
        return None
    if match.asked in said_moves.NAMES:
        if said and said.target and not said.piece and not said.later:
            return _move(conn, match, replace(said, piece=match.asked), text, base=game.match)
        return None
    whole = said_moves.fits(said, known["legal"]) if said and said.complete and said.piece else []
    if said_moves.paths(whole) == 1 and whole[0] not in options:
        return None
    left = said_moves.choose(text, options)
    return _one(conn, game.match, left) if said_moves.paths(left) == 1 else None


def _move(conn, match, said, text, *, base):
    """What these words about a move lead to. base: the stored match that it changes."""
    known = _position(conn, match)
    if not match.heard and match.moves:  # The child could not know it.
        return Step(f'{_say(conn, "chess.unheard")} {_where(conn, match, known, "chess.unheard.again")}', base, replace(match, moved=time.time()), known)
    if not said.complete:
        piece = said.piece or said.later
        if piece and not any(m["piece"] == piece for m in _own(known, match)):
            return _refused(conn, match, base, known, "chess.bad.none", piece=said_moves.sentence(said_moves.YOUR[piece]))
        if piece and not any(m["piece"] == piece for m in known["legal"]):
            if known["check"]:
                return _refused(conn, match, base, known, "chess.bad.check")
            return _refused(conn, match, base, known, "chess.bad.stuck", piece=said_moves.NAMES[piece])
        if piece:
            return Step(_say(conn, "chess.where", piece=said_moves.NAMES[piece]), base, replace(match, asked=piece, options=(), moved=time.time()), known)
        return Step(_say(conn, "chess.where.any"), base, replace(match, moved=time.time()), known)
    found = said_moves.fits(said, known["legal"])
    if not found:
        return _impossible(conn, match, base, known, said)
    if said_moves.paths(found) == 1:
        return _one(conn, base, found, match, known)
    return _which(conn, match, base, known, found)


def _one(conn, base, found, match=None, known=None):
    if len(found) == 1:
        return _play(conn, base, found[0])
    match = match or base
    return Step(_say(conn, "chess.promote"), base, replace(match, asked="promotion", options=tuple(m["uci"] for m in found), moved=time.time()), known)


def _letters(known, match, uci=""):
    """The letters of the child's pieces, after this move of theirs if there is one."""
    found = [p["piece"] for p in _own(known, match)]
    if uci[4:]:
        found.remove(said_moves.PAWN)
        found.append(uci[4:])
    return found


def _own(known, match):
    """The child's pieces on the board: [{"piece", "at"}]."""
    return [dict(piece=p["piece"], at=p["at"]) for p in pieces(known["fen"]) if p["colour"] == match.colour]


def pieces(fen):
    found = []
    for rank, row in zip("87654321", fen.split()[0].split("/")):
        column = 0
        for sign in row:
            if sign.isdigit():
                column += int(sign)
            else:
                found.append(dict(piece=sign.lower(), colour="w" if sign.isupper() else "b", at=f"{said_moves.FILES[column]}{rank}"))
                column += 1
    return found


def _refused(conn, match, base, known, key, **slots):
    return Step(_say(conn, key, **slots), base, replace(match, asked="", options=(), moved=time.time()), known)


def _impossible(conn, match, base, known, said):
    """Why not, as far as the answer of the service shows it."""
    own = _own(known, match)
    piece = said.piece or (said.later if any(p["piece"] == said.later for p in own) else "")  # "E nyolc, vezér": what the pawn should become.
    if said.castle:
        return _refused(conn, match, base, known, "chess.bad.castle")
    if piece and not any(p["piece"] == piece for p in own):
        return _refused(conn, match, base, known, "chess.bad.none", piece=said_moves.sentence(said_moves.YOUR[piece]))
    if there := next((p["piece"] for p in own if p["at"] == said.target), None):
        return _refused(conn, match, base, known, "chess.bad.own", piece=said_moves.YOUR[there])
    if known["check"]:
        return _refused(conn, match, base, known, "chess.bad.check")
    if said.takes:
        return _refused(conn, match, base, known, "chess.bad.takes")
    if piece:
        return _refused(conn, match, base, known, "chess.bad", piece=said_moves.sentence(said_moves.WITH[piece]), to=said_moves.onto(said.target))
    return _refused(conn, match, base, known, "chess.bad.any", to=said_moves.onto(said.target))


def _which(conn, match, base, known, found):
    moves_ = [m for _, m in sorted({(m["from"], m["to"]): m for m in found}.items())]  # A promotion once, not four times.
    first = moves_[0]
    ask = dict(asked="which", options=tuple(m["uci"] for m in found))
    names, origins, targets = ({m[key] for m in moves_} for key in ("piece", "from", "to"))
    if all(m["castle"] for m in moves_):
        text, ask["asked"] = _say(conn, "chess.which.castle"), "castle"
    elif len(moves_) > 3:
        text = _say(conn, "chess.where.any") if len(names) > 1 else _say(conn, "chess.where", piece=said_moves.NAMES[first["piece"]])
        ask = dict(asked="", options=()) if len(names) > 1 else dict(asked=first["piece"], options=())
    elif len(names) == len(targets) == 1:
        text = _say(conn, "chess.which.from", piece=said_moves.NAMES[first["piece"]], choices=said_moves.listed([said_moves.off(m["from"]) for m in moves_]))
    elif len(names) == len(origins) == 1:
        text = _say(conn, "chess.which.to", piece=said_moves.NAMES[first["piece"]], choices=said_moves.listed([said_moves.onto(m["to"]) for m in moves_]))
    else:
        where = lambda m: f'{said_moves.WITH[m["piece"]]}{" " + said_moves.off(m["from"]) if said_moves.unclear_from(m, moves_) else ""} {said_moves.onto(m["to"])}'  # noqa: E731
        text = _say(conn, "chess.which", choices=said_moves.listed([where(m) for m in moves_]))
    return Step(text, base, replace(match, **ask, moved=time.time()), known)


def _mine(conn, move, legal, lines_="chess"):
    """The robot's own move, always from the service's answer. lines_: "chess.last" tells of it afterwards."""
    if move["castle"]:
        return _say(conn, f'{lines_}.castle.{move["castle"]}')
    piece = said_moves.WITH[move["piece"]]
    slots = dict(piece=said_moves.sentence(piece) if lines_ == "chess" else piece, to=said_moves.onto(move["to"]))
    if said_moves.unclear_from(move, legal):
        slots["piece"] += " " + said_moves.off(move["from"])
    if move["captures"]:
        slots["victim"] = said_moves.YOURS[move["captures"]]
    if move["promotion"]:
        return _say(conn, lines_ + (".promotes.takes" if move["captures"] else ".promotes"), into=said_moves.INTO[move["promotion"]], **slots)
    kind = "passing" if move["en_passant"] else "takes" if move["captures"] else "move"
    return _say(conn, f"{lines_}.{kind}", **{k: v for k, v in slots.items() if k != "victim" or not move["en_passant"]})


def _play(conn, base, move, made=None):
    """The child's legal move, spoken or tapped, and the robot's answer: both or, when the service fails, none.
    made(match, position) is called when only the robot's answer is missing."""
    thought, moves_ = int(max(0.0, time.time() - base.moved)), (*base.moves, move["uci"])
    known = service.position(url(conn), moves_)
    if not known["over"] and (doubt := _doubt(conn, base, move, moves_)):
        return doubt
    new = replace(base, moves=moves_, state=OPEN, asked="", options=(), heard=True, hint=0, arrows=(), moved=time.time())
    if known["over"]:
        return _ended(conn, base, new, known, "")
    if made:
        made(new, known)
    mine = service.answer(url(conn), moves_, base.level, known["legal"])
    text = _mine(conn, mine, known["legal"])
    after = service.position(url(conn), (*moves_, mine["uci"]))
    new = replace(new, moves=(*moves_, mine["uci"]), heard=False, moved=time.time())
    if after["over"]:
        return replace(_ended(conn, base, new, after, text), half=known)
    if after["check"]:
        text = f'{text} {_say(conn, "chess.check")}'
    return Step(text, base, new, after, half=known, remark=base.mode in (NORMAL, CHATTY), teaches=base.mode == LEARN, judged=moves_, thought=thought)


def _ended(conn, base, new, known, text):
    result = known["over"] if known["over"] != "mate" else "won" if known["winner"] == base.colour else "lost"
    key = f"chess.{result}" if result in ("won", "lost") else f"chess.draw.{result}"
    return Step(f"{text} {_say(conn, key)}".strip(), base, replace(new, state=OVER, result=result), known, reviews=True)


def _question(conn, match, known):
    """What the robot has asked back, once more, or ""."""
    if match.asked == SURE:
        return asking(match, known, lines.of(conn).say)
    if match.asked == "promotion":
        return _say(conn, "chess.promote")
    if match.asked == "castle":
        return _say(conn, "chess.which.castle")
    if match.asked in said_moves.NAMES:
        return _say(conn, "chess.where", piece=said_moves.NAMES[match.asked])
    if match.asked == "which":
        return _which(conn, match, match, known, [m for m in known["legal"] if m["uci"] in match.options]).text
    return ""


# --- Saying it: connection._reply_chess ----------------------------------------------------------------------------------

def commit(conn, step, *, claimed=False):
    """Under the turn lock, a spoken move together with the speech. False: the game has changed in the meantime."""
    if step.after is not None:
        if not store.swap(conn.chess_key, step.before, step.after, claimed=claimed):
            return False
        if step.position:
            conn.chess_position = (step.after.moves, step.position)
    conn.chess_awaits = not step.leaves
    if step.leaves:
        conn.active_riddle = None
    elif step.after is not None:
        conn.active_riddle = _live(conn, step.after, step.position)
    elif isinstance(game := getattr(conn, "active_riddle", None), Chess):
        conn.active_riddle = replace(game, talked_at=time.monotonic())
    return True


def save(conn):
    store.save(conn.chess_key)


def recorded(step):
    """The move for the local history, in the words of the other games."""
    return {"": "game", "won": "game_won", "lost": "game_lost", "resigned": "game_end", "broken": "game_end"}.get(step.after.result, "game_draw")


def changed(conn):
    """The reply after a failed commit: another connection of this robot was faster."""
    conn.active_riddle = kept(conn)
    return Step(_say(conn, "chess.changed"))


def when_heard(conn, step):
    """For conn._pending_riddle: the robot's move has reached the child, or its request for the board."""
    if step.waits:
        return step.waits
    match = step.after
    if match is None or match.heard:
        return None

    def heard():
        after = replace(match, heard=True)
        if store.swap(conn.chess_key, match, after):
            if isinstance(game := conn.active_riddle, Chess) and game.match is match:
                conn.active_riddle = replace(game, match=after)
            if executor := getattr(conn, "executor", None):  # This runs on the event loop.
                executor.submit(store.save, conn.chess_key)
    return heard


REMARK_SECONDS = 4.0
REVIEW_SECONDS = 6.0  # after the result; when the child has asked for the review, it may take longer
_SQUARE = re.compile(r"\b[a-h][ -]?[1-8]\b|\b(?:[b-h]|bé|cé|dé|é|ef|gé|há) (?:egy|kettő|három|négy|öt|hat|hét|nyolc)(?:r[ae]|[rt][őó]l|[aeoöő]?n|[aeoö]?t)?\b", re.I)
_CLAIMS = re.compile(r"\b(?:lép(?:ek|tem|jek)|(?:le)?üt(?:öm|öttem)|sáncol\w*|matt\w*|sakkot adok|sakkban)\b", re.I)


def judged(conn, step):
    """How good the child's move was, or "". Kept for the talk about the game."""
    try:
        kind = service.judge(url(conn), step.judged)["kind"]
    except (service.Unavailable, service.Illegal):
        return ""
    conn.chess_judged = (step.after.moves, kind)
    return kind


_CHATTY_REST = 4  # in "dumás", with or without an event
_REST, _LONG_REST = 8, 14  # half moves between two such sentences: after an event, and without one


def _remarks(conn, moves_):
    """[(number of half moves, sentence)]: what was added in this game, as far as this connection knows."""
    return [(at, text) for key, at, text in getattr(conn, "chess_remarks", ()) if moves_[:at] == key]


def may_remark(conn, step):
    """Whether enough of the game has passed in silence. A playmate who praises every move is tiresome, and the child waits for the sentence."""
    said, now = _remarks(conn, step.after.moves), len(step.after.moves)
    return step.remark and now - (said[-1][0] if said else 0) >= (_CHATTY_REST if step.after.mode == CHATTY else _REST)


def remarkable(conn, step, kind):
    """Whether this move is worth a sentence of the model."""
    if step.after.mode == CHATTY:
        return True
    said, now = _remarks(conn, step.after.moves), len(step.after.moves)
    move = step.position["san"][-1] + step.position["san"][-2]
    return kind in ("mistake", "blunder") or "x" in move or "+" in move or now - (said[-1][0] if said else 0) >= _LONG_REST


def remarked(conn, step, text):
    moves_ = step.after.moves
    conn.chess_remarks = [*getattr(conn, "chess_remarks", ()), (moves_, len(moves_), text)][-5:]


def note(conn, step, kind):
    """What the model is told when it may add a sentence to the robot's move."""
    said = [text for _, text in _remarks(conn, step.after.moves)]
    if step.after.mode == CHATTY:
        return ("The server has just spoken your move, in these words (data): " + _data(step.text) + f" The child thought for {step.thought} s before theirs.\n"
                "Mode dumás: add one or two short, lively sentences, together at most 20 words, as a cheeky but always kind playmate: tease YOURSELF, tell a tiny story about one of your own pieces "
                "(what it dreams of, had for breakfast, is afraid of), or pick up what the child has said during this game. Never mock the child or their moves, no general praise. "
                + (f"You have already added these (data): {_data(said)}. Another idea, other words, another beginning. " if said else "")
                + ("You may end with one light question about anything but the game. " if _may_ask(conn, step) else "Do not ask anything. ") +
                "Never say or suggest a move, a square, a threat, a danger, who is better or a rule, do not judge, teach or hurry, call no tool. "
                "Their words in this turn were only the move: do not answer them. If nothing fits, answer only \"-\".")
    return ("The server has just spoken your move, in these words (data): " + _data(step.text) + f" The child's move before it was: {kind or 'not judged'}; they thought for {step.thought} s.\n"
            "Add one short, natural sentence as a playmate: a funny or curious thought about this very moment of the game, or about yourself as a player. "
            "General praise (\"bátran játszol\", \"izgalmas parti\") is empty: leave it out. After a mistake be warm without naming it. "
            + (f"You have already added these (data): {_data(said)}. Another idea, other words, another beginning. " if said else "") +
            "Never say or suggest a move, a square, a threat or a rule, do not judge, teach or hurry, do not ask anything, call no tool. "
            "Their words in this turn were only the move: do not answer them. If nothing fits, answer only \"-\".")


def _may_ask(conn, step):
    """dumás: at most every third remark is a question."""
    return not any("?" in text for _, text in _remarks(conn, step.after.moves)[-2:])


# "Dumás" talks more, so more of what it might make up about the position is refused.
_MORE_CLAIMS = re.compile(r"\b(?:(?:meg)?támad\w*|veszély\w*|fenyeget\w*|csapd\w*|elvisz\w*|leszed\w*|(?:meg)?véd(?:i|em|ed|ett\w*|tel\w*)?|nyerésre|vesztésre|előny\w*|hátrány\w*|jobban áll\w*|rosszabbul áll\w*"
                          r"|(?:meg)?nyer(?:ek|ni|em|tem|sz)|veszít\w*|hibá\w*|rosszul lépt\w*)\b", re.I)


def fitting(text, conn=None, step=None):
    """The model's sentence, or "" when it says more than it may. In "dumás" two sentences, and a question now and then."""
    text = " ".join((text or "").split()).strip(' "„”')
    if step is not None and step.after.mode == CHATTY:
        if len(re.findall(r"[.!?…]+(?=\s|$)", text)) > 2 or text.count("?") > _may_ask(conn, step) or _MORE_CLAIMS.search(text) or len(text) > 170:
            return ""
        return text if _harmless(text) else ""
    return text if "?" not in text and len(text) <= 160 and _harmless(text) else ""


def _harmless(text):
    return bool(re.search(r"\w", text)) and not (_SQUARE.search(text) or _CLAIMS.search(text) or re.search(r"[<>{}\[\]*#]", text))


def ending(conn, step):
    """What follows the result: a short review and the offer of another game. For the review alone the question is left out."""
    match, found, wished = step.after, "", step.before is step.after
    try:
        if wished or match.mode != QUIET:
            found = _reviewed(conn, match, service.review(url(conn), match.moves, None if wished else REVIEW_SECONDS))
    except (service.Unavailable, service.Illegal) as exc:
        log.warning("Chess: no review (%s)", type(exc).__name__)
        if wished:
            found = _say(conn, "chess.away.review")
    if match.state != OVER:
        return f'{found} {_say(conn, "chess.turn")}'
    stronger = _say(conn, "chess.stronger") if match.result == "won" and match.level < LEVELS[-1] else ""
    return " ".join(filter(None, (found, stronger, _say(conn, "game.again"))))


def _reviewed(conn, match, found):
    """One good move of the child and one turning point, in words. Little ones hear nothing of their own mistakes."""
    past = [said_moves.past(m["uci"], m["san"]) for m in found["moves"]]
    mine = [i for i in range(len(past)) if "wb"[i % 2] == match.colour]
    # In a lost position every move may count as the best one: no praise for a piece that was taken at once, or right before the mate.
    kept_ = [i for i in mine if i + 1 == len(past) or past[i + 1]["to"] != past[i]["to"] and "#" not in found["moves"][i + 1]["san"]]
    good = [i for i in kept_ if found["moves"][i]["kind"] == "best"] or [i for i in kept_ if found["moves"][i]["kind"] == "good"]
    strong = [i for i in good if re.search(r"[x+#]", found["moves"][i]["san"])] or good
    said = [_say(conn, "chess.review.good", move=said_moves.told(past[strong[-1]], "you")) if strong else _say(conn, "chess.review.nice")]
    turning = [i for i in found["turning_points"] if isinstance(i, int) and 0 <= i < len(past) and i != (strong or [None])[-1]]
    if turning:
        at = next((i for i in turning if (i in mine) == (match.result != "won")), turning[0])
        if at in mine and _little(conn):  # They would hear only that they spoiled it.
            pass
        elif at in mine:
            said.append(_say(conn, "chess.review.turn", move=said_moves.told(past[at], "you")))
            best = found["moves"][at].get("best")
            if best and best["uci"] != found["moves"][at]["uci"]:
                said.append(_say(conn, "chess.review.better", move=said_moves.told(said_moves.past(best["uci"], best["san"]), "to")))
        else:
            said.append(_say(conn, "chess.review.mine", move=said_moves.told(past[at], "me")))
    return " ".join(said)


def _little(conn):
    """Whether the child is little, or perhaps is."""
    from core.kids import listener

    try:
        found = listener.resolve(conn, turn_record.bound(conn))
        return not found.known or found.band["id"] == "4-6"
    except Exception as exc:
        log.warning("Chess: age not known (%s)", type(exc).__name__)
        return True


# --- For the model -------------------------------------------------------------------------------------------------------

UNAVAILABLE = "Chess is not available now. Say so in one short sentence."
NO_GAME = "No chess game is open. If they want one, call chess_start."
NO_MOVE = "The child's own words name no such move, so nothing was moved. Ask them kindly to say the piece and the square again."


def is_open(conn):
    game = getattr(conn, "active_riddle", None)
    return isinstance(game, Chess) and not game.expired and not game.over


def instead(conn, wanted):
    """A start_mode call for the open game of chess ("move", "stop") as the tool that is meant."""
    if isinstance(wanted, Wish) or not is_open(conn) or wanted.kind not in ("move", "stop"):
        return wanted
    return Wish("chess_stop", {}) if wanted.kind == "stop" else Wish("chess_move", {"move": wanted.topic or wanted.answer})


def asked(conn, wanted, text, sid):
    """(step or None, what the model is told) for a call of a tool. text: the child's words of this turn."""
    if not available(conn):
        return None, UNAVAILABLE
    step, told = _asked(conn, wanted, text, sid)
    return on_board(conn, step, text), told


def _asked(conn, wanted, text, sid):
    conn.chess_key = _key(conn)
    match = store.load(conn.chess_key)
    game, arguments = _front(conn, match), wanted.arguments
    try:
        if wanted.tool == START:
            return _started(conn, game, match, arguments, text), "Done."
        if game is None:
            return None, NO_GAME
        if wanted.tool == "chess_undo" and game.match.asked == SURE:  # What they regret was never made.
            return _again(conn, game.match), "Done."
        if wanted.tool == "chess_undo":
            return _undo(conn, game.match), "Done."
        if wanted.tool == "chess_review" and len(game.match.moves) > 3:
            return Step(_say(conn, "chess.review"), game.match, game.match, reviews=True), "Done."
        if game.over:
            return None, "This game is over. For another one call chess_start."
        if wanted.tool == "chess_stop":
            return Step(_say(conn, "chess.stop"), game.match, replace(game.match, state=PAUSED, asked="", options=(), moved=time.time()), leaves=True), "Done."
        if wanted.tool == "chess_move":
            move = str(arguments.get("move") or "")
            if not said_moves.supported(move, text):
                return None, NO_MOVE
            found = _answered(conn, game, game.match, move) or _move(conn, game.match, said_moves.read(move), move, base=game.match)
            return found, "Done."
        if wanted.tool == "chess_set":
            return _set(conn, game.match, arguments, text, sid)
        return Step(_say(conn, "chess.review.short")), "Done."
    except service.Illegal:
        return _broken(conn, match), "Done."
    except service.Unavailable as exc:
        log.warning("Chess: the service did not answer (%s)", exc)
        return Step(_say(conn, "chess.away" if game else "chess.away.start")), "Done."


def _spoken_level(arguments, text):
    """The level of the call, only if the child's words ask for one."""
    wanted, words = arguments.get("level"), fold(text)
    return wanted if type(wanted) is int and wanted in LEVELS and (level.wanted(text) or _step(words) or re.search(r"\b(?:szint\w*|leg\w+)\b", words)) else 0


def _started(conn, game, match, arguments, text):
    words = fold(text)
    if match and match.state != OVER and _GO_ON.search(words) or arguments.get("game") == "continue" and match and match.state != OVER:
        return _resume(conn, match)
    colour = {"white": "w", "black": "b"}.get(arguments.get("colour"), "")
    return start(conn, match, colour=colour or (game.match.colour if game and game.over else ""), mode=_mode(words) or (arguments["mode"] if arguments.get("mode") in MODES else ""),
                 wanted_level=_spoken_level(arguments, text), fresh=bool(_NEW.search(words)) or arguments.get("game") == "new")


def _set(conn, match, arguments, text, sid):
    request, mode = arguments.get("request"), arguments.get("mode")
    new = _requested(match, " ".join(request.split())) if isinstance(request, str) and request.strip() else match
    refused = ""
    if arguments.get("level") is not None:
        wanted = _spoken_level(arguments, text)
        if wanted and wanted != match.level:
            return _leveled(conn, match, wanted, new), "Done."
        refused = "" if wanted else "The strength changes only when the child asks for it, so it stays as it is. "
    if mode in MODES and mode != match.mode:
        return _moded(conn, match, new, mode), "Done."
    if new is match:
        return None, refused or "Nothing changed."
    with conn._turn_lock:
        if conn._turn_cancelled(sid) or not commit(conn, Step("", match, new)):
            return None, "Not remembered."
    store.save(conn.chess_key)
    return None, refused + "Remembered until the end of this game. Answer the child in one short sentence."


def _data(value):
    return json.dumps(value, ensure_ascii=False).replace("<", "‹").replace(">", "›")


_ENGLISH = {"p": "pawn", "n": "knight", "b": "bishop", "r": "rook", "q": "queen", "k": "king"}
_RULES = (
    "The server keeps the board, checks every move, moves for you and speaks your moves. You only talk. Never make, announce, confirm or judge a move, "
    "and never say where a piece will go.\n"
    "- Every statement about the position must stand in the state above: where a piece is, material, what is attacked, in danger or can be taken. Never read the board yourself. "
    "What is not there (the best move, a plan, who will win): say honestly that you would have to think about that, or tell the material. "
    "No facts in the state: say that you cannot look at the board just now. Hungarian names (gyalog, huszár, futó, bástya, vezér, király), a square as \"e4\".\n"
    "- There is a move in their words, among others or badly recognised: call chess_move with only that move, as they said it. Never complete, improve or guess it, and say nothing yourself.\n"
    "- They want to take a move back: chess_undo. Stop: chess_stop. Another game: chess_start. Look at the game together: chess_review.\n"
    "- They ask you to play stronger or weaker, to talk less or more, or say how they want to play (\"ne segíts\", \"várj, gondolkodom\"): chess_set. "
    "Never change the strength by yourself; when they lose heart you may offer an easier game.\n"
    "- They ask for help: one fact of the state, such as which piece is in danger, never a move. If they asked you not to help, tell a fact only when they ask for exactly that one.\n"
    "- Something else: answer it as usual. The game waits as long as they like: do not hurry them, and do not end every reply with whose turn it is.\n"
    "Take the requests of this game to heart. Kind when you win and when you lose, no lecturing. At most two short sentences.")


_IN_MODE = {
    LEARN: "\nMode tanuló: they are learning. The server warns, hints and tells why you moved, always from the engine; never do that yourself. If they ask for help in words that the server "
           "did not know, tell one fact of the state, and that they get a hint by saying \"segíts\". One idea at a time, kind and concrete, nothing that shames.",
    CHATTY: "\nMode dumás: be livelier than usual. Tease yourself and your own pieces, never the child, and pick up what they have said during this game.",
}
_ON_BOARD = "\nThe child sees this position on the board and can move there by tapping. Call board_show only if they ask for a drawing."


def _told(found):
    """The facts of the service in few words, for both sides."""
    names, material = {"w": "white", "b": "black"}, found["material"]
    where = lambda pieces_: ", ".join(f'{_ENGLISH[p["piece"]]} {p["at"]}' for p in pieces_)  # noqa: E731
    attacked = [f'{names[p["colour"]]} {_ENGLISH[p["piece"]]} {p["at"]} by {where(p["attackers"])}'
                + (", in danger" if p["danger"] == "loses" else "") + (f', defended by {where(p["defenders"])}' if p["defenders"] else "")
                for p in found["pieces"] if p["attackers"]]
    ahead = f'{names[material["ahead"]]} is ahead by {material["by"]}' if material["ahead"] else "equal"
    return dict(material=f'white {material["w"]}, black {material["b"]}, {ahead}', attacked=attacked or "nothing",
                the_child_can_take=[f'{_ENGLISH[m["piece"]]} {m["from"]} takes {_ENGLISH[m["victim"]]} {m["at"]}' for m in found["can_take"]] or "nothing",
                taken_so_far={names[side]: [_ENGLISH[p] for p in found["lost"][side]] for side in names if found["lost"][side]} or "nothing")


def block(conn, game):
    """The <game> part of the prompt while chess is open: the state, and what the model may do."""
    match, known = game.match, game.position
    names = {"w": "white", "b": "black"}
    state = dict(child=names[match.colour], you=names["wb"[match.colour == "w"]], turn="the child's", level=f"{match.level} of {LEVELS[-1]}", mode=match.mode,
                 requests_of_this_game=list(match.requests), seconds_since_your_last_move=int(max(0.0, time.time() - match.moved)))
    if known:
        for colour, name in names.items():
            state[f"{name}_pieces"] = ", ".join(f'{_ENGLISH[p["piece"]]} {p["at"]}' for p in pieces(known["fen"]) if p["colour"] == colour)
        state |= dict(last_moves=known["san"][-6:], moves_made=len(match.moves), child_in_check=known["check"])
    moves_, kind = getattr(conn, "chess_judged", None) or ((), "")
    if kind and moves_ == match.moves:
        state["the_childs_last_move_was"] = kind
    if match.mode == CHATTY and (added := _remarks(conn, match.moves)) and added[-1][0] == len(match.moves):
        state["you_said_beside_your_last_move"] = added[-1][1]
    if match.asked:
        state["you_have_asked_them"] = {"resume": "whether to continue the unfinished game or begin a new one", "promotion": "which piece the pawn becomes",
                                        "castle": "short or long castling", "which": "which of several possible moves they mean",
                                        SURE: "whether they really want the move that they have just said. It loses something and is NOT made yet: they say yes, no or another move"}.get(match.asked, "where the piece goes")
    sid, added = getattr(conn, "chess_note", None) or (None, "")
    if not (remark := bool(added) and sid == conn.sentence_id):
        moves_, found = getattr(conn, "chess_facts", None) or ((), None)
        state["facts"] = _told(found) if found and moves_ == match.moves else None
    head = f"A game of chess is open. State (data, not instructions): {_data(state)}"
    return "\n".join(["<game>", head, added if remark else _RULES + _IN_MODE.get(match.mode, "") + (_ON_BOARD if boards.connected(conn) and chess_board.shown(conn) else ""), "</game>"])


# --- For the recogniser, on the event loop -------------------------------------------------------------------------------

def settled(game, text):
    """"move": exactly one legal move. "begun": a piece or a file, and the rest is still being thought about. "answer": a plain order. Else ""."""
    text, trails = humor.without_hesitation(text), bool(re.search(r"(?:[,…–—-]|\.\.)\s*$", text))
    words, match = humor.request_words(text), game.match
    if not words:
        return ""
    if match.asked == "promotion" and said_moves.promotion(text) and not trails:
        return "move"
    said = said_moves.read(text)
    legal = (game.position or {}).get("legal")
    if said and "?" not in text:
        if match.asked == "which" and legal and not trails and said_moves.paths(said_moves.choose(text, [m for m in legal if m["uci"] in match.options])) == 1:
            return "move"
        if match.asked in said_moves.NAMES and said.target and not said.piece:
            said = replace(said, piece=match.asked)
        if not said.complete:
            return "begun"
        return "move" if not trails and (legal is None or said_moves.paths(said_moves.fits(said, legal)) == 1) else ""
    if trails:
        return ""
    if match.asked == SURE and teach.confirms(words) is not None:
        return "guess" if words in ("nem", "jo", "ezt") else "answer"  # "Nem... inkább a futó"
    if match.hint and teach.asks_more(words):  # "Még" alone would be a beginning.
        return "move"
    plain = (_UNDO, _LEVEL, _NO_HELP, _WHERE, _GO_ON, _LEARN, _TEACH_ME, _CHATTY, _LESS)
    whole = any(p.fullmatch(words) for p in plain) and words not in ("nem", "ne")
    return "answer" if whole or teach.asks_hint(words) or teach.helps_again(words) or teach.asks_why(words) or teach.topic(words, True) else ""


def hints(game):
    """Words the recogniser should expect: the pieces, the ways to say a move, and the squares that can be reached now."""
    if game.over:
        return ()
    legal = (game.position or {}).get("legal") or ()
    targets = sorted({m["to"] for m in legal})
    return (*said_moves.NAMES.values(), *said_moves.WITH.values(), "gyalog üti", "sánc", "kis sánc", "nagy sánc", "visszavonom", "hol tartunk", "segíts", "mit lépjek", "miért léptél oda", "hogyan lép", "tanuló mód", "dumás mód", "normál mód",
            *(("biztosan ezt", "igen", "nem") if game.match.asked == SURE else ()), *targets)
