"""Where this server meets the thread of a conversation (core/thread_note, see ai-robot/docs/THREAD.md): reads the connection, asks the model, keeps the record.

Every function does nothing with the switch off (core/thread_settings.py), and whatever goes wrong in here only leaves a line in the log. heard() and phrases()
run on the event loop, block(), tools() and after() on a worker of the connection, the model of the note in a thread of its own."""
import logging
import re
import socket
import threading
import time
from functools import wraps

from core import households, thread_settings, turn_settings
from core.agent_policy import isolated
from core.kids import state
from core.providers.asr import turn_end
from core.thread_note import Thread
from core.thread_note.note import QUIET_MARK, fold
from core.thread_note.thread import PICKED_UP
from core.utils import llm_select, turn_record
from core.utils.humor import _transcript

log = logging.getLogger(__name__)
SPARE = 40  # calls that must be left under the household's limit
LINE = 300  # characters of the talk that the keeper reads from each sentence
_NAME = re.compile(r"\b(?:mik ?)?robi\b")
_left = {}  # (scope, device) -> (what Thread.leave() gave, when)
_lock = threading.Lock()


def _quietly(default):
    """Whatever goes wrong here changes nothing for the child."""
    def wrap(func):
        @wraps(func)
        def guarded(conn, *args):
            try:
                if thread_settings.mode() == "off" or isolated(conn):
                    if isinstance(getattr(conn, "thread_note", None), Thread):
                        conn.thread_note = None  # Switched on again, it does not go on with an old note.
                    return default
                return func(conn, *args)
            except Exception as exc:
                log.warning("thread note: %s failed (%s)", func.__name__, type(exc).__name__)
                return default
        return guarded
    return wrap


def _key(conn):
    return getattr(getattr(conn, "scope", None), "key", "legacy"), households.normalize(getattr(conn, "device_id", None))


def _of(conn):
    with _lock:  # Two workers may ask first.
        thread = getattr(conn, "thread_note", None)
        if not isinstance(thread, Thread):
            left, since = _left.pop(_key(conn), (None, 0))
            thread = conn.thread_note = Thread.wake(left, time.monotonic() - since)
        return thread


def _elsewhere(conn):
    """A game, a lesson, a tale or a question of the server has its own thread."""
    return bool(state.open_game(conn) or getattr(conn, "lesson", None) or getattr(conn, "story_active", False) or getattr(conn, "kids_question", None))


@_quietly("")
def block(conn, sid, said=""):
    """For the moment layer of the request. sid: "" for a request that is made early. said: the child's words."""
    conn.thread_quiet, conn.thread_called = None, False
    if _elsewhere(conn):
        return ""
    mode = thread_settings.mode()
    view = _of(conn).view(sent=bool(sid), named=named(_transcript(said)))
    if sid:
        late, conn.thread_late = getattr(conn, "thread_late", None) or [], []
        turn_record.thread(conn, sid, {"mode": mode, "note": view.note, "text": view.block, "ms": late})
        if view.block and mode == "watch":
            log.info("thread note, only watched: %s", ", ".join(view.decisions) or "a remark")
    if view.quiet and sid and mode == "on":
        conn.thread_quiet = sid
    return view.block if mode == "on" else ""


def named(text):
    """Whether his name is among the words, also as the recogniser likes to write it."""
    return bool(_NAME.search(fold(text or "")))


@_quietly(False)
def may_doze(conn, sid):
    """He has answered this turn with silence: whether he goes to sleep. The sentence before was not for him either, and nobody has said his name since."""
    return may_be_quiet(conn, sid) and turn_settings.dozes() and _of(conn).note.aside and not getattr(conn, "thread_called", False)


def may_be_quiet(conn, sid):
    """Whether silence is an answer in this turn: others talk to each other near the robot."""
    return bool(sid) and getattr(conn, "thread_quiet", None) == sid


@_quietly("")
def heard(conn, text):
    """The recogniser has new words of the child. How they settle what Robi has asked: "answer", "part" or ""."""
    settled = _of(conn).heard(text)
    return settled if thread_settings.mode() == "on" and not _elsewhere(conn) else ""


def listens():
    """Whether what is said beside a turn reaches the model."""
    return thread_settings.mode() == "on"


@_quietly(None)
def overheard(conn, text):
    """The child has said this while Robi was thinking (core/turn_repair.py). No turn: it only counts in the next one."""
    conn.thread_called = getattr(conn, "thread_called", False) or named(text)
    _of(conn).overheard(text[:LINE])


@_quietly(())
def phrases(conn):
    """Likely words of the next turn for the recogniser."""
    return _of(conn).note.words if thread_settings.mode() == "on" and not _elsewhere(conn) else ()


@_quietly(None)
def tools(conn, sid, results):
    """The tools of a turn have run. results: [(ActionResponse, call)]"""
    if conn.sentence_id == sid:
        _of(conn).tools([(call["name"], call.get("arguments") or "", result.result or result.response, result.action.name in ("ERROR", "NOTFOUND"))
                         for result, call in results])


def lines(messages):
    """[("Child" | "Robi" | "Tool", text)] of the talk, oldest first."""
    found, names = [], {}
    for message in messages:
        if getattr(message, "is_temporary", False) or message.role == "system":
            continue
        for call in getattr(message, "tool_calls", None) or ():
            function = call.get("function") or {}
            names[call.get("id")] = f"{function.get('name')}({str(function.get('arguments') or '')[:LINE]})"
        content = getattr(message, "content", None)
        if not isinstance(content, str) or not content.strip():
            continue
        if message.role == "tool":
            found.append(("Tool", f"{names.get(message.tool_call_id, '')} -> {content}"[:2 * LINE]))
        else:
            found.append(("Child", _transcript(content)) if message.role == "user" else ("Robi", content))
    return [(who, " ".join(text.split())[:2 * LINE if who == "Tool" else LINE]) for who, text in found]


def _trivial(said):
    """"Szia!", "halkabban", "köszi": nothing to keep."""
    words = " ".join(re.findall(r"\w+", said.lower()))
    return turn_end.classify(said) in ("command", "vocative", "empty") or bool(turn_end._SET_PHRASE.fullmatch(words) or turn_end._REACTION.fullmatch(words))


@_quietly(None)
def after(conn, sid):
    """chat() is through with a turn, its reply is on its way. Now, and not before, the keeper is asked."""
    thread = _of(conn)
    thread.over()
    if conn.sentence_id != sid or conn.client_abort or conn.stop_event.is_set() or _elsewhere(conn):
        return
    talk = lines(list(conn.dialogue.dialogue))
    last = max((i for i, (who, _) in enumerate(talk) if who == "Child"), default=None)
    reply = " ".join(text for who, text in talk[last:] if who == "Robi") if last is not None else ""
    if not reply:
        return
    job = thread.replied(reply, talk, _trivial(talk[last][1]))
    spare = getattr(conn.llm, "spare", None)  # Near the limit the calls that are left belong to answers.
    if job and not getattr(conn, "close_after_chat", False) and (spare is None or spare(SPARE)):
        threading.Thread(target=_keep, args=(conn, sid, thread, job), name="thread-note", daemon=True).start()


def _ask(llm):
    """The robot's model for Thread.run()."""
    def ask(messages, opened):
        marks = llm_select.marked(llm, "thread")
        if getattr(llm, "can_cut", False) is not True:
            return llm.response("", messages, **marks)
        return (part for part, _ in llm.response_with_functions("", messages, functions=None, opened=lambda sock: opened(lambda: _shut(sock)), **marks))
    return ask


def _shut(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # Already over.


def _keep(conn, sid, thread, job):
    began, how = time.monotonic(), "failed"
    try:
        how = thread.run(job, _ask(conn.llm))
    except Exception as exc:  # A wrong answer or none: the old note stays, and nobody asks again.
        how = f"not kept ({type(exc).__name__})"
    ms = round((time.monotonic() - began) * 1000)
    log.info("thread note: %s after %.1f s", how, ms / 1000)
    if not turn_record.thread_kept(conn, sid, ms):  # The turn is written down already: the next one counts it.
        conn.thread_late = [*(getattr(conn, "thread_late", None) or []), ms]


def leave(conn):
    """The conversation is over. The note waits for a moment, in memory only."""
    thread = getattr(conn, "thread_note", None)
    if not isinstance(thread, Thread):
        return
    left, now = thread.leave(), time.monotonic()
    with _lock:
        for key in [key for key, (_, since) in _left.items() if now - since > PICKED_UP]:
            del _left[key]
        if left and thread_settings.mode() != "off":
            _left[_key(conn)] = left, now
