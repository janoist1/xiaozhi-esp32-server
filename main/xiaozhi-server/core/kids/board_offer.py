"""The board for a family that has not opened it: who needs it, what the model knows, one offer a day, and what waits until it opens (a game, a timer, a View).

What a conversation knows lives in conn.kids_board. The day of the last offer and a "Ne ajánlgasd!" are kept per robot in kids_board.json. An offer
counts only when it was heard, and nothing here runs while a board is open."""
import asyncio
import logging
import re
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from time import time as now

from core.agent_policy import allowed
from core import kids
from core.board import hub
from core.board.links import links
from core.households import normalize
from core.kids import boards, games, group, languages, lines, listener as who, quiz, routines
from core.utils import humor, spoken_history, textUtils, turn_record
from core.utils.stop_phrases import fold

log = logging.getLogger(__name__)
NONE, OPTIONAL, REQUIRED = "none", "optional", "required"
SOLVED, TALE_END = "once something is solved or new", "end of the tale"
LONG_TIMER = "timer over 3 minutes"
CHESS = "chess"
NEEDS = {  # mode -> (how much it needs the board, where the offer stands). KIDS_MODES.md has the same table.
    "joke": (NONE, None),
    "riddle": (OPTIONAL, SOLVED), "quiz": (OPTIONAL, SOLVED), games.WORD: (OPTIONAL, SOLVED), "language": (OPTIONAL, SOLVED), "learning": (OPTIONAL, SOLVED),
    "story": (OPTIONAL, TALE_END),
    "routine": (OPTIONAL, None), "timer": (OPTIONAL, None),
    games.MEMORY: (REQUIRED, None), games.TICTACTOE: (REQUIRED, None), LONG_TIMER: (REQUIRED, None),
    CHESS: (REQUIRED, None),  # or by voice, if the child wants that: chess.on_board()
    "bag": (REQUIRED, None),  # the chooser of the bags' pictures, plugins_func/functions/bag_board.py
}
WAIT = 180  # seconds a game or timer waits for the board
_FILE = "kids_board.json"
_lock = threading.Lock()
_NO_BOARD = object()  # Nobody has ever opened it.

# Read without the polite words around it (_said). Repeating it changes nothing.
_ASIDE = frozenset("koszonom koszi kosz szepen nekem nekunk most mar kerlek".split())
_WANT = r"(?:kerem|kerjuk|kerek|kerunk|kernem|kernenk|szeretnem|szeretnenk)"
_WANTS = re.compile(rf"(?:(?:(?:igen|jo|oke|ok|persze|na|hat|akkor|de|rendben) )*(?:{_WANT} (?:a )?tablat|(?:a )?tablat {_WANT}|johet(?:ne)? (?:a )?tabla|(?:a )?tabla johet"
                    r"|nyissuk (?:ki|meg) a tablat)(?: is)?(?: |$))+")
# With an open board this is about a drawing, and for the model.
_SHOWS = re.compile(r"(?:(?:(?:igen|jo|oke|ok|persze|na|hat|akkor|de) )*mutasd (?:meg )?(?:(?:ezt|azt) )?(?:is )?a tablan(?: is)?(?: |$))+")
_NOT_WANTED = r"nem (?:kell|kerem|kerjuk|kerek|kerunk)"
_STOPS = re.compile(rf"(?:(?:(?:nem|na|jo|de|tobbet|tobbszor) )*(?:{_NOT_WANTED} (?:a )?tablat?|(?:a )?tablat? {_NOT_WANTED}"
                    r"|ne ajanl(?:gasd|gassad|d) (?:(?:tobbet|folyton|mindig) )*(?:a )?tablat)(?: (?:tobbet|tobbszor))?(?: |$))+")
_STOPS_THIS = re.compile(r"(?:(?:tobbet|tobbszor) )?ne ajanl(?:gasd|gassad|d)(?: (?:ezt|azt|tobbet|tobbszor|folyton|mindig))*")  # right after the offer
_YES = re.compile(r"(?:na )?igen(?: (?:igen|persze|jo|kerem|kerjuk|kerek|kerunk|szeretnem|szeretnenk|johet|mehet))*")
# While a game waits for the board every no and every other plan ends the waiting. A lost wish costs one more sentence; a game nobody waits for must
# never start. Not a no: asking the robot to wait (left out before the rest is judged), and a board that does not open.
_PLAYS = r"(?:kell|ker(?!es)|akar|szeretn|jat(?:sz|ssz)|memori|amob|sakk|idozit|var|kezd|indit)\w*"
_WAITS = re.compile(rf"(?<!ne )\bvarj\w*|\bmeg nem\b(?! {_PLAYS})|\bne menj\w*|\bne (?:\w+ ){{1,3}}nelkul(?:em|unk)\b|\bhogy(?:an)? kell\b")
_NO = re.compile(r"\b(?:nem|ne|se|sem)\b")
_TROUBLE = re.compile(r"\b(?:tud\w*|talal\w*|lat\w*|nyil\w*|nyit\w*|mukod\w*|megy|tolt\w*|jon be|kapcsol\w*)\b")
_ENDS = re.compile(rf"^(?=.*{_NO.pattern}).*\b{_PLAYS}|^(?!.*\b(?:tablet|telefon|tabla|hoz|keres|erte|nyit|kinyit))(?:.* )?(?:el)?megy(?:ek|unk)\b"
                   r"|\b(?:megse|megsem|hagyj\w*|hagyd\w*|abbahagy\w*|mindegy|un(?:om|juk|alm\w*)|eleg|inkabb|kesobb|maskor|holnap|dehogy\w*|kedv\w*|erdekes|vege|akkor ne|nem baj"
                   r"|mas(?:t|ik)?(?! (?:tablet|telefon|szoba))|nelkul|rajzol\w*|zene\w*|aludni|alszom|alszunk|almos\w*|(?:el)?farad\w*|vacsor\w*|nincs (?:tablet|telefon)\w*|(?:tablet|telefon)\w* nincs$)\b")
_INSISTS = re.compile(r"(?: *\b(?:en|mi|inkabb|hanem|csak|szeretnek|szeretnenk|kerek|kerunk|akarok|akarunk|jatsszunk|jatszani|a|az)\b)* *")
_ONLY_NO = re.compile(r"(?:(?:na|jo|akkor|inkabb|de|nem|ne|se|sem|megse|megsem|mindegy|hagyjuk|hagyd|abba|abbahagyjuk|unom|unjuk|erdekes|eleg|a|az|azt|ezt|jatek|jatekot|kell|kerem|kerek"
                      r"|kerjuk|kerunk|akarok|akarunk|akarom|szeretnek|szeretnenk|kedvem|nincs|hozza|jatszani|jatszom|jatszunk|jatsszunk|jatsszuk|memoria|memoriat|memoriazni|memoriazzunk"
                      r"|amoba|amobat|amobazni|amobazzunk|sakk|sakkot|sakkozni|sakkozom|sakkozzunk|tobbet)(?: |$))+")
_NOTHING = frozenset("wait unclear quiz_wait quiz_unclear game_wait game_unclear ordinary game_talk".split())  # moves that make nothing of the sentence
_AGREES = frozenset("merj merjel annyit inditsd inditsuk indulhat harom perc percet rendben".split())
_BEDTIME = re.compile(r"\b(?:esti|elalv\w*|elalsz\w*|elalud\w*|alvas\w*|alud\w*|aludj\w*|lefekv\w*|lefeksz\w*|fekves\w*|altato\w*|almos\w*|jo ?ejszak\w*|agyba\w*)")


class View:
    """Anything else that needs the board and starts by itself when it opens, such as a game of chess. A tool or mode with a view of its own makes a subclass
    and an entry in NEEDS with the line board.need.<mode> (and board.instead.<mode>, if something goes without the board). When boards.connected() is
    false, it answers with view_needs() instead of beginning."""
    mode = ""
    game = False  # whether a bare no gets the goodbye of the games

    def begin(self, conn):
        """(text, what its first sound does, picture or None), or None when it is out of date. On the event loop, so nothing here may wait."""
        raise NotImplementedError


@dataclass(frozen=True)
class Wish:
    """What starts by itself when the board opens."""
    what: object  # games.Request, routines.Timer or a View
    ends: float


@dataclass(frozen=True)
class Reply:
    """The reply that is being made."""
    sid: str
    mode: str = ""
    count: int = 0   # the how many-th of this mode it is
    offer: str = ""  # the sentence in it


@dataclass
class Talk:
    mode: str = ""
    count: int = 0           # replies of this mode that were heard
    reply: Reply | None = None
    offered: str = ""        # the turn whose offer was heard
    knows: bool = False      # The board was open or talked about in this conversation: no offer any more.
    behind: object = None    # What the board held when something was said that an opening one must show.
    wish: Wish | None = None
    explained: str = ""      # the turn that last spoke of it
    instead: str = ""        # the turn that offered three minutes
    hold: float = 0.0        # The game or timer is being announced; not again before this,
    tries: int = 0           # and not for ever.
    nudged: float = 0.0      # when the waiting robot last got a message
    by_voice: bool = False   # They want to play chess without the board.


def of(conn):
    if not isinstance(getattr(conn, "kids_board", None), Talk):
        conn.kids_board = Talk()
    return conn.kids_board


def _join(*parts):
    return " ".join(filter(None, parts))


# --- What is true for this robot -------------------------------------------------------------------------------------------

def required(mode):
    return NEEDS[mode][0] == REQUIRED


def _public(conn):
    """The demo on the website. It has no board, and its replies stay as they are."""
    scope = getattr(conn, "scope", None)
    return bool(scope and scope.policy.demo)


def linked(conn):
    """Whether somebody in this home can open the board at all."""
    device = getattr(conn, "device_id", None)
    return bool(device) and allowed(conn, "server_plugin", "board_show") and links.works(device, getattr(conn, "scope", None))


def _where(conn):
    """(device, path) of what is stored, without a path for the public demo."""
    try:
        return humor._identity(conn, _FILE)
    except (OSError, ValueError, RuntimeError):
        return "", None


def _keep(conn, kind, value):
    """Off the event loop. value "" takes the entry away."""
    device, path = _where(conn)
    if not path:
        return

    def write():
        with _lock:
            humor._remember(path, device, kind, value or "-", int(bool(value)))
    try:
        asyncio.get_running_loop().run_in_executor(None, write)
    except RuntimeError:
        write()


def _today():
    return datetime.fromtimestamp(now()).date().isoformat()


def may_offer(conn):
    """Reads a file, so never under the turn lock."""
    if not kids.enabled(conn) or of(conn).knows or not linked(conn):
        return False
    device, path = _where(conn)
    known = humor._history(path).get(device, {}) if path else {}
    return bool(path) and not known.get("off") and _today() not in known.get("offered", ())


def open_board(conn):
    """How the family opens the board. The step with the QR code will replace this and the wording in closed()."""
    return lines.of(conn).say("board.open")


# It lies in the layer Home (docs/PROMPT_LAYERS.md), so it has to stay the same, word for word, as long as the board is closed.
_CLOSED = ('The picture board (a tábla) is not open now, so you cannot show or draw anything on it and never claim to. If they ask about it, say that it is not open, and how to open it: '
           '"{how}" Never mention a link. If they want a drawing or a picture and name no bag, say kindly that the board has to be opened for that, and offer no bag instead. '
           "Games start as always: the server asks for the board when one needs it.")


def closed(conn):
    """What the model knows while the board is not open, or "": for a robot without a board nothing changes."""
    if not kids.enabled(conn) or _public(conn) or boards.connected(conn) or not linked(conn):
        return ""
    return _CLOSED.format(how=lines.catalog()["board.open"][0])


# --- The offer in a reply of the server --------------------------------------------------------------------------------------

def _mode(move, before=None):
    """The mode of a move in NEEDS, "" when it is none."""
    action = move.action
    if action in ("ask_age", "routine", "ordinary", "game_talk"):
        return ""
    if action in ("get_riddle", "tell_joke"):
        return "riddle" if action == "get_riddle" else "joke"
    if action.startswith("quiz"):
        return "quiz"
    if action.startswith("game"):
        return _game_mode(move.game or before)
    return "riddle" if isinstance(move.game or before, humor.Riddle) else ""


def _game_mode(game):
    if isinstance(game, humor.Riddle):
        return "riddle"
    if isinstance(game, quiz.Quiz):
        return "quiz"
    name = getattr(game, "wanted", "") or getattr(game, "kind", "")
    return name.partition(":")[0]


_BEGINS = ("get_riddle", "quiz", "game")
_SOLVED = group._SOLVED | {"game_right", "game_missed"}
_MORE = {"quiz": "quiz.next", games.WORD: "game.again", "language": "lang.more"}


def _goes_on(conn, move, mode):
    """Whether this mode was already being played before the move."""
    from core.kids import state

    if move.action not in _BEGINS:
        return True
    game = getattr(conn, "active_riddle", None)
    game = game if game and not game.expired else state.left(conn)
    return _game_mode(game) == mode or mode == "riddle" and getattr(conn, "last_humor", None) == "get_riddle"


def _split(move, commit, text, mode):
    """(what comes before the offer, what comes after it) when the reply solves or brings something, else None: a question that stays open is not
    torn from its choices."""
    if commit:
        return "", text
    if move.action not in _SOLVED:
        return None
    game = move.game
    if not game:  # A solved riddle asks nothing, unless the next child of a group is asked something.
        return None if text.endswith("?") else (text, "")
    goes_on = isinstance(game, languages.Round) and not game.over
    asks = languages._question(game) if goes_on else game.lines.last(_MORE[mode])
    return (text[:-len(asks)].strip(), asks) if asks and text.endswith(asks) else None


def reply(conn, sid, move, commit, text, viewer, *, before=None, by_model=False):
    """(text, Reply) for a reply of the prepared modes, perhaps with the offer in it. before: the game of the turn before.
    by_model: the model says the result in its own words, so the offer waits for another reply."""
    if not kids.enabled(conn) or _public(conn):
        return text, None
    talk = of(conn)
    if viewer:
        talk.knows = True
        return text, None
    mode = _mode(move, before)
    if mode not in NEEDS:
        return text, Reply(sid)
    count = talk.count + 1 if mode == talk.mode and _goes_on(conn, move, mode) else 1
    made = Reply(sid, mode, count)
    if NEEDS[mode][1] != SOLVED or count < 2 or by_model or not (parts := _split(move, commit, text, mode)) or not may_offer(conn):
        return text, made
    offer = lines.of(conn).say("board.offer")
    return _join(parts[0], offer, parts[1]), replace(made, offer=offer)


def arm(conn, made, *, shown=False):
    """Under the turn lock, together with the reply. shown: its picture goes to an open board."""
    if made:
        talk = of(conn)
        talk.reply = made
        if not boards.attached(conn):  # A page out of sight misses nothing from now on.
            talk.behind = _held(conn)
    elif shown and getattr(conn, "kids_board", None):
        conn.kids_board.behind = None


def spoken(conn, *, ended=False):
    """On the event loop, with every sentence that starts and at the end of the reply: what was heard of it counts. The sentence that has only
    started does not, so an aborted offer comes again."""
    talk = getattr(conn, "kids_board", None)
    made = talk.reply if isinstance(talk, Talk) else None
    if not made or not (made.count or made.offer) or made.sid != conn.sentence_id or conn.client_abort:
        return
    if made.mode and made.count and conn.opening_heard(made.sid):
        talk.mode, talk.count = made.mode, made.count
        made = talk.reply = replace(made, count=0)
    said = spoken_history.spoken_texts(conn, made.sid)
    if made.offer and spoken_history._compact(made.offer) in spoken_history._compact(" ".join(said if ended else said[:-1])):
        talk.reply, talk.offered, talk.knows = replace(made, offer=""), made.sid, True
        _keep(conn, "offered", _today())


# --- The offer in a lesson or tale, which the model speaks ---------------------------------------------------------------------

def sleepy(conn):
    """Whether they are getting ready for bed, by their last words or the evening list."""
    desk = routines.desk_of(conn)
    said = [m.content for m in getattr(getattr(conn, "dialogue", None), "dialogue", ()) if m.role == "user" and isinstance(m.content, str)][-4:]
    said.append(getattr(getattr(conn, "kids_story", None), "request", ""))
    return bool(desk and desk.item and desk.item["kind"] == "evening") or any(_BEDTIME.search(fold(text)) for text in said)


def _bedtime(conn):
    """A picture and a tablet would only wake the child up."""
    hour = datetime.fromtimestamp(now()).hour
    return hour >= 19 or hour < 6 or sleepy(conn)


# "Milyen tábla?" right after the offer: without this the model took it for its own slip of the tongue.
_JUST_OFFERED = ("<board>\nYou have just offered the board (a tábla): a page with pictures and games that the family opens on a tablet, phone or computer. The offer was meant. "
                 "If they ask about it, say what it is in one short sentence; if they want it or ask how, tell them to say: kérjük a táblát. If neither, do not mention it.\n</board>")


def just_offered(conn):
    """The part of the prompt in the turn after an offer that was heard, also beside a game, or ""."""
    talk = getattr(conn, "kids_board", None)
    just = isinstance(talk, Talk) and talk.offered and talk.offered == getattr(conn, "previous_sentence_id", None)
    return _JUST_OFFERED if just and not boards.connected(conn) else ""


def instruction(conn, sid):
    """The part of the prompt with the exact sentence, or "". spoken() finds out whether the model has said it."""
    if not kids.enabled(conn) or boards.connected(conn):
        return ""
    lesson, talk = getattr(conn, "lesson", None), of(conn)
    if boards.telling(conn):
        mode, count = "story", 1
    elif lesson and lesson.teaching and not lesson.ending and not getattr(conn, "story_active", False):
        mode, count = "learning", talk.count + 1 if talk.mode == "learning" and lesson.turns > 1 else 1
    else:
        return ""
    if talk.reply and talk.reply.sid == sid:  # The second model call of the same turn.
        made = talk.reply if talk.reply.mode == mode else Reply(sid, mode, count)
    else:
        made = Reply(sid, mode, count)
    # The next line reads a file, so the turn lock comes after it.
    if not made.offer and may_offer(conn):
        if mode == "story" and getattr(conn, "intent_type", "") == "function_call" and not _bedtime(conn):  # Only then has a tale pictures.
            made = replace(made, offer=lines.of(conn).say("board.offer.tale"))
        elif mode == "learning" and count > 1:
            made = replace(made, offer=lines.of(conn).say("board.offer"))
    with conn._turn_lock:
        if conn.sentence_id != sid:
            return ""
        talk.reply = made
    if not made.offer:
        return ""
    where = ("When the tale is completely over, say this sentence once, word for word, as the very last one. Leave it out if the tale does not end in this reply"
             if mode == "story" else "If this reply brings a new question or task, say this sentence once, word for word, right before it, so that the question stays the last thing "
             "they hear. Leave it out if the question before stays open: a wrong answer, a hint, a repetition")
    return f"<board>\n{where}: {made.offer}\nSay nothing else about a board.\n</board>"


# --- What the child says about the board -----------------------------------------------------------------------------------

def hear(conn, services, text, move):
    """The Plan of a whole sentence about the board, or None. "Táblás játék" or "a tábla közepe" is none. move: what an open game makes of it."""
    if _public(conn):
        return None
    words, talk = _said(text), getattr(conn, "kids_board", None)
    wants = bool(_WANTS.fullmatch(words))
    if boards.connected(conn):
        return _aside(conn, services, lines.of(conn).say("board.already"), "board_open") if wants else None
    before = ""
    if talk and words:
        before = getattr(conn, "previous_sentence_id", None) or ""
        if talk.instead and talk.instead == before and quiz.agrees(set(words.split()), _AGREES):
            return _planned(routines.set_timer(conn, routines.Timer(routines.SHORT)))
        wants = wants or talk.offered and talk.offered == before and bool(_YES.fullmatch(words)) and _yes_is_free(conn, move)
    if wants or _SHOWS.fullmatch(words):
        return _aside(conn, services, open_board(conn) if linked(conn) else lines.of(conn).say("board.unset"), "board_open", lambda: _wanted(conn, True))
    if _STOPS.fullmatch(words) or before and talk.offered == before and _STOPS_THIS.fullmatch(words):
        plan = _aside(conn, services, lines.of(conn).say("board.off"), "board_off", lambda: _wanted(conn, False), remind=False)
        return replace(plan, unwish=True)
    return None


def _said(text):
    return " ".join(word for word in humor.request_words(text).split() if word not in _ASIDE)


def _yes_is_free(conn, move):
    """Whether a yes answers nothing else: something new is open, or a solved riddle ended with the offer."""
    from core.kids import state

    return move.action in _NOTHING and (state.open_game(conn) is not None or conn.kids_board.mode == "riddle")


def _only_named(conn):
    """The offer of word guessing is not the last thing the robot has said: a bare yes no longer means it, its name still does."""
    offer = getattr(conn, "active_riddle", None)
    if isinstance(offer, games.Offer) and offer.waits:
        conn.active_riddle = replace(offer, kinds=(games.WORD, offer.waits.wanted))


def _wanted(conn, on):
    of(conn).knows = True
    _keep(conn, "off", "" if on else "off")


def _planned(step, conn=None):
    from core.kids import modes

    return modes.Plan(humor.RiddleMove("routine", step.text), routine=step, group=group.current(conn) if conn else None)


def _aside(conn, services, text, note, then=None, remind=True):
    """A few words about the board. What was open stays open, and is asked once more."""
    asked = getattr(conn, "kids_question", None)
    asked = replace(asked, asked=who.time.monotonic()) if asked and not asked.expired else None

    def apply():
        if then:
            then()
        _only_named(conn)
        of(conn).explained = getattr(conn, "sentence_id", None) or ""
        game = getattr(conn, "active_riddle", None)
        if game and not game.expired and hasattr(game, "talked_at"):
            conn.active_riddle = replace(game, talked_at=who.time.monotonic())  # The child is still here.
    step = routines.Step(_join(text, _open_question(conn, services, asked) if remind else ""), apply, note=note)
    return replace(_planned(step, conn), question=asked)


def _open_question(conn, services, asked):
    from core.kids import state

    say = lines.of(conn).say
    lesson = getattr(conn, "lesson", None)
    if lesson and lesson.teaching and not lesson.ending:  # Its question is in the last reply of the model.
        said = next((m.content for m in reversed(conn.dialogue.dialogue) if m.role == "assistant" and isinstance(m.content, str)), "")
        found = re.search(r"[^.!?…\n]+\?\s*$", said)
        return found[0].strip() if found else ""
    if asked:
        return who.ask(conn, asked.step, replace(who.resolve(conn, services), maybe=asked.maybe), asked.mode, asked.request)[0]
    if (team := group.current(conn)) and team.ready and team.asked == group.AGE:
        return say("group.age", name=team.player.name)
    game = getattr(conn, "active_riddle", None)
    if not game or game.expired:
        return ""
    if state.finished(game):
        return say("quiz.next" if isinstance(game, quiz.Quiz) else "lang.more" if isinstance(game, languages.Round) else "game.again")
    if isinstance(game, quiz.Quiz):
        return quiz.spoken(game)
    if isinstance(game, languages.Round):
        return languages._question(game)
    riddle = getattr(game, "riddle", game)
    if isinstance(riddle, humor.Riddle):
        return humor.HINT_OFFER if riddle.asked_hint else riddle.item["question"]
    remind = games.reminder(game)
    return remind() if remind else ""


# --- A game or timer that needs the board -----------------------------------------------------------------------------------

def waiting(conn):
    """The Wish that still waits, or None."""
    wish = getattr(getattr(conn, "kids_board", None), "wish", None)
    return wish if wish and now() < wish.ends else None


def _game(what):
    return isinstance(what, games.Request) or isinstance(what, View) and what.game


def _same(wish, what):
    if isinstance(what, View):
        return isinstance(wish.what, View) and wish.what.mode == what.mode
    if isinstance(what, games.Request) and isinstance(wish.what, games.Request):
        return wish.what.wanted == what.wanted
    return isinstance(what, routines.Timer) and isinstance(wish.what, routines.Timer) and wish.what.seconds == what.seconds


def _explain(conn, what, need, instead=None):
    """(text, whether it offers what goes without a board)"""
    say, wish = lines.of(conn).say, waiting(conn)
    if not linked(conn):
        return _join(say(need), say("board.unset"), instead and say(instead)), True
    if wish and _same(wish, what):
        return say("board.need.again"), False
    return _join(say(need), open_board(conn), instead and say(instead)), True


def _wait_for(conn, what):
    """With the first sound of the explanation."""
    talk = of(conn)
    talk.knows, talk.hold, talk.tries, talk.nudged = True, 0.0, 0, now()
    talk.explained = getattr(conn, "sentence_id", None) or ""
    talk.wish = Wish(what, now() + WAIT) if linked(conn) else None


def game_needs(conn, request):
    """The move instead of a game that cannot be played now: word guessing, and until then the wish."""
    if _public(conn):
        name = "A memória" if request.wanted == games.MEMORY else "Az amőba"
        return humor.RiddleMove("game_menu", f"{name} csak nyitott táblával megy. Játsszunk inkább szókitalálót?", games.Offer(kinds=(games.WORD,)))
    text, offers = _explain(conn, request, f"board.need.{request.wanted}", "board.instead.word")
    return humor.RiddleMove("game_menu", text, games.Offer(kinds=(games.WORD,) if offers else (games.WORD, request.wanted), waits=request))


def timer_needs(conn, timer):
    if _public(conn):
        return routines.Step("Három percnél hosszabb időt csak nyitott táblával tudok mérni, mert közben elalszom.", note="timer_no")
    text, offers = _explain(conn, timer, "board.need.timer", "board.instead.timer")

    def apply():
        _wait_for(conn, timer)
        of(conn).instead = (getattr(conn, "sentence_id", None) or "") if offers else ""
    return routines.Step(text, apply, note="timer_board")


def view_needs(conn, view):
    """The Step instead of a View that cannot be seen now. Its apply belongs to the first sound: from then on the view waits for the board."""
    instead = f"board.instead.{view.mode}"
    text, _ = _explain(conn, view, f"board.need.{view.mode}", instead if instead in lines.catalog() else None)
    return routines.Step(text, lambda: _wait_for(conn, view), note=f"{view.mode}_board")


def when_heard(conn, move, activate):
    """What the first sound of a server reply does besides its own work, under the turn lock. move: as it was made by games.start."""
    waits = getattr(move.game, "waits", None)
    if not waits or move.action != "game_menu":
        return activate

    def heard():
        if activate:
            activate()
        _wait_for(conn, waits)
    return heard


def settle(conn, plan):
    """Under the turn lock: the wish is over as soon as the child turns to something else. At once and not with the first sound, because a game nobody
    waits for must never start by itself."""
    from core.kids import modes

    if not (wish := getattr(getattr(conn, "kids_board", None), "wish", None)):
        return
    if plan.unwish or _turns_away(conn, plan, wish):
        conn.kids_board.wish = None
    elif isinstance(wish.what, games.Request) and (told := plan.overheard) and told.known and not told.adult:  # "Bence vagyok, öt éves."
        band = modes._leveled(conn, told, wish.what.wanted).band
        conn.kids_board.wish = replace(wish, what=replace(wish.what, band=band, age_unknown=False))


def _turns_away(conn, plan, wish):
    move, asks = plan.move, plan.question
    if plan.routine:
        return plan.routine.note in ("routine_start", "routine_stop", "timer_stop") or plan.routine.note == "timer" and plan.routine.apply is not None
    if move.action in ("ordinary", "game_talk"):
        lesson = getattr(conn, "lesson", None)
        return bool(plan.story or plan.tale or getattr(conn, "story_active", False) or lesson and (_game(wish.what) or lesson.turns <= 1))
    if move.action == "ask_age":
        return not (asks and asks.mode == "game" and _same(wish, games.Request(wanted=asks.request)))
    if move.action == "game_ask" and plan.group and plan.group.mode:  # The group is asked for a name or an age before it plays.
        team, now_ = plan.group, group.current(conn)
        if isinstance(wish.what, routines.Timer):
            return not (now_ and (now_.mode, now_.request) == (team.mode, team.request))
        return not (team.mode == "game" and _same(wish, games.Request(wanted=team.request)))
    if move.action in _BEGINS:
        mode = _mode(move)
        return not (move.game and _same(wish, move.game)) and not (isinstance(wish.what, routines.Timer) and _goes_on(conn, move, mode))
    return move.action in ("tell_joke", "game_menu", "end", "quiz_end", "game_end")


def refused(conn, plan, text):
    """The plan of a sentence that ends the waiting, whatever else it means. A bare no to a game gets the goodbye of the games."""
    if not (wish := waiting(conn)):
        return plan
    named = games._NAMED.get(getattr(wish.what, "wanted", ""))
    if named and any(named.search(part) and _INSISTS.fullmatch(named.sub("", part)) for part in map(fold, re.split(r"[.,!?;:…]+", text)[1:])):
        return plan  # "Nem, memóriát!" answers the offer of another game.
    words = " ".join(_WAITS.sub(" ", humor.request_words(text) or fold(text)).split())
    if not (_ENDS.search(words) or _NO.search(words) and not _TROUBLE.search(words) or humor.ended(words)):  # "Még nem." declines nothing.
        return replace(plan, move=humor.RiddleMove("ordinary")) if not words and plan.move.text == games.ANOTHER_TIME else plan
    last = conn.kids_board.explained == (getattr(conn, "previous_sentence_id", None) or "")  # Else it answers what was asked since, "Biztosan töröljem?".
    if last and _game(wish.what) and plan.move.action == "ordinary" and not plan.story and _ONLY_NO.fullmatch(_said(text)):
        plan = replace(plan, move=humor.RiddleMove("game_end", games.ANOTHER_TIME))
    return replace(plan, unwish=True)


def seen(conn, mode):
    """The View of this mode is being shown by other means: nobody waits for it any more."""
    if (wish := waiting(conn)) and isinstance(wish.what, View) and wish.what.mode == mode:
        conn.kids_board.wish = None


def unask(conn):
    """The button, a lesson that begins: nothing waits any more."""
    if isinstance(getattr(conn, "kids_board", None), Talk):
        conn.kids_board.wish = None


# --- When the board opens ------------------------------------------------------------------------------------------------------

async def check(conn, have_voice):
    """Called for every microphone frame, so the robot is awake and listening."""
    talk = getattr(conn, "kids_board", None)
    if not isinstance(talk, Talk) or not talk.wish and not talk.behind:
        return
    try:
        if talk.wish and not waiting(conn):
            talk.wish = None
        if talk.wish:
            routines.stay_awake(conn)
            if not getattr(conn, "_history_turn", None) and not getattr(conn, "client_is_speaking", False) and now() - talk.nudged > routines.KEEP_AWAKE / 1000:
                talk.nudged = now()
                await textUtils.get_emotion(conn, "😶")  # The robot hangs up by itself after 120 s without a message. While it thinks or speaks it gets others, and keeps its thinking eyes.
            if now() < talk.hold:
                return
        recognising = getattr(getattr(getattr(conn, "asr", None), "_turn", None), "finishing", False) is True  # A sentence that is no turn yet.
        if not boards.connected(conn) or getattr(conn, "_history_turn", None) or recognising or routines.busy(conn, have_voice):
            return
        if talk.wish:
            await _begin(conn, talk)
        else:
            show(conn)
    except Exception as exc:  # It must never stop the hearing.
        log.warning("Opened board not used (%s)", type(exc).__name__)


async def _begin(conn, talk):
    """The board is open and the child has waited for this."""
    from core.kids import modes, state

    wish = talk.wish
    if talk.tries >= 2 or not isinstance(wish.what, routines.Timer) and (state.open_game(conn) or getattr(conn, "lesson", None) or getattr(conn, "story_active", False)):
        talk.wish = None  # Never heard, or something else is on.
        return
    talk.hold, talk.tries = now() + 10, talk.tries + 1
    say, services = lines.of(conn).say, turn_record.bound(conn)
    if isinstance(wish.what, routines.Timer):
        step = routines.set_timer(conn, wish.what)
        text, activate, picture = step.text, step.apply, step.scene
    elif isinstance(wish.what, View):
        if not (begun := wish.what.begin(conn)):
            talk.wish = None
            return
        text, activate, picture = begun
    else:
        plan = group.enter(conn, services, humor.RiddleMove("game", game=wish.what), "game", "") or modes.Plan(humor.RiddleMove("game", game=wish.what))
        move, commit = games.start(conn, plan.move.game, True)
        text, picture = _join(plan.lead, move.text), group.titled(conn, plan, boards.riddle_step(None, move, commit.item))
        activate = group.when_heard(conn, plan, commit.activate)

    def heard():
        talk.wish, talk.behind, talk.knows = None, None, True
        activate()
    await routines.unasked(conn, f"{say('board.here')} {text}", heard, picture)


def scene(conn):
    """The picture of what is open now, never with a solution, or None."""
    from core.kids import modes, state

    if getattr(conn, "story_active", False) or getattr(conn, "lesson", None):
        return None
    game = state.open_game(conn)
    if isinstance(game, humor.Riddle):
        return boards.riddle_ops(game.item, game.hints_given)
    if isinstance(game, quiz.Quiz):
        return boards.quiz_ops(game.item, game.options)
    if game and game.kind == "chess":
        return None  # chess_board.py follows the stored game by itself.
    if game:
        return group.titled(conn, modes.Plan(humor.RiddleMove("game", game=game)), games.ops(game))
    desk = routines.desk_of(conn) if getattr(conn, "device_id", None) else None
    return routines.ops(desk) if desk else None


def _held(conn):
    """The scene of this robot's board, a new object with every picture."""
    found = hub.boards.get(normalize(getattr(conn, "device_id", None)))
    return found.scene if found else _NO_BOARD


def show(conn):
    """On the event loop: a board that opens in the middle gets what it has missed, unless something newer was drawn on it already."""
    talk, held = conn.kids_board, _held(conn)
    drawn = held.items and held is not talk.behind
    talk.behind, talk.knows = None, True
    if not drawn and (ops := scene(conn)):
        boards.publish(conn, ops)


def heard(conn):
    """On the event loop, with the sound of a reply that was made without a board: it may have opened since."""
    talk = getattr(conn, "kids_board", None)
    if not isinstance(talk, Talk) or getattr(conn, "_playback_only_sid", None) != conn.sentence_id:
        return  # The model speaks, perhaps about a move whose picture is on its way.
    if talk.behind and not talk.wish and not getattr(conn, "_pending_riddle", None) and not conn.client_abort and boards.connected(conn):
        show(conn)
