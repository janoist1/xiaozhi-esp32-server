"""The model starts before the end of the turn is certain, so that a long wait for the child is not felt as a slow robot.

Watch follows one turn of the recogniser and says when a start is possible. The start is the recogniser's final piece: a partial still lacks the capital and
the full stop, so its request would never equal the real one. With the switch "early" (settings page, or `early_start: true` in the configuration) a Draft then asks the model and keeps the answer
to itself: no sound, caption, tool, history or game. chat() runs as always, and only when its own request is the same, letter by letter, does it read the
draft instead of asking again. Whatever goes wrong here costs a model call and never changes an answer. Without the switch there is only the log line."""
import copy
import json
import queue
import socket
import threading
import time
from types import SimpleNamespace

from core import occasions, turn_repair, turn_settings, turn_stats, usage_machine, voiceid
from core.agent_policy import isolated
from core.board import bag_show
from core.kids import chess
from core.utils import humor, llm_request, llm_select
from core.utils.exit_phrases import is_exit_phrase

SILENCE = 0.4  # s without a voice before a start
MAX_STARTS = 2  # per turn
SPARE = 20  # calls that must be left under the household's limit
KEPT = 6  # s a draft may wait for its turn
_WHOLE = ("complete", "telling", "order")  # turn_end.classify(), tells() and long_order()
_NO_QUESTION = ("nomem", "mem_report_only")  # memory modules that ask nobody


def plain(conn, text):
    """"" for plain talk that goes straight to the model, else what stands in the way. Only reads."""
    memory = getattr(conn, "memory", None)
    kids_board = getattr(conn, "kids_board", None)
    game = getattr(conn, "active_riddle", None)
    checks = (
        ("mode", lambda: isolated(conn) or conn.client_listen_mode == "manual" or getattr(conn, "intent_type", None) != "function_call"),
        ("voice", lambda: voiceid.may_tag(conn) or getattr(conn, "voiceprint_provider", None)),
        ("memory", lambda: memory is not None and type(memory).__module__.rsplit(".", 1)[-1] not in _NO_QUESTION),
        ("speaking", lambda: getattr(conn, "client_is_speaking", False) and not turn_repair.waiting(conn)),
        ("closing", lambda: getattr(conn, "need_bind", False) or getattr(conn, "close_after_chat", False) or is_exit_phrase(text)),
        ("game", lambda: game is not None and not getattr(game, "expired", False)),
        ("lesson", lambda: getattr(conn, "lesson", None)),
        ("tale", lambda: getattr(conn, "story_active", False)),
        ("question", lambda: getattr(conn, "kids_question", None) or getattr(conn, "kids_group", None) or getattr(conn, "drawing_to_delete", None) or bag_show.asked_back(conn)
            or getattr(kids_board, "wish", None) or getattr(kids_board, "offered", None)),
        ("routed", lambda: humor.current_move(conn, text).action != "ordinary" or chess.answers(conn, text)),
    )
    return next((name for name, met in checks if met()), "")


def _local(conn, text):
    """Whether the server answers this without the model. Not in plain(): the turn repair joins such a request like any other talk."""
    try:
        from core import direct

        return direct.wanted(conn, text, frozenset(f["function"]["name"] for f in llm_request.tools(conn, "") or ()))
    except Exception:
        return False


def switched_on(conn):
    """The switch on the settings page, else `early_start: true` in the configuration."""
    page = turn_settings.chosen().get("early")
    return (getattr(conn, "config", None) or {}).get("early_start") is True if page is None else page


def _house(conn):
    return getattr(getattr(conn, "scope", None), "household", None) or turn_stats.NO_HOUSEHOLD


def _count(what, *args):
    try:
        what(*args)
    except Exception:
        pass  # Counting must never cost a turn.


def ended(conn, watch):
    """The turn goes to chat(). Only turns that a draft can serve are compared, with the switch on and off alike."""
    conn.early_turn = {"on": watch.on} if watch.kept and watch.why in ("", "busy") else None


def heard(conn, total):
    """The first sound of the reply is out, total seconds after the last word."""
    turn, conn.early_turn = getattr(conn, "early_turn", None), None
    if turn and total is not None:
        _count(turn_stats.early, _house(conn), "on" if turn["on"] else "off", total)


class Watch:
    """One turn: when a start would have been made, and whether the turn ended with the same text."""

    def __init__(self, on=False):
        self.on, self.draft = on, None
        self.starts = 0
        self.text = self.since = self.voice = None
        self.why = ""
        self.kept = False  # The turn ended with the words of the last start.
        self.ended = False  # line() has judged it, and the draft is chat()'s now

    def tick(self, conn, text, final, kind, last_voice, now):
        """From the recogniser's watchdog, on the loop. text: as chat() will get it. final: nothing of it is a partial."""
        if self.text is not None and (text != self.text or not final or last_voice != self.voice):
            self.text = None  # The child goes on.
            self.drop()
        if self.text is None and final and kind in _WHOLE and self.starts < MAX_STARTS and now - last_voice >= SILENCE:
            self.starts += 1
            self.text, self.since, self.voice, self.why = text, now, last_voice, plain(conn, text) or ("occasion" if occasions.may_be_today(conn) else "local" if _local(conn, text) else "")
            if self.on and not self.why:
                self.draft = start(conn, text)
                self.why = "" if self.draft else "busy"

    def abandon(self):
        """The turn is over. Without a judged text nobody will come for the draft."""
        if not self.ended:
            self.drop()

    def drop(self):
        if self.draft:
            self.draft.drop()
            self.draft = None

    def line(self, text, now):
        """The log line at the end of the turn, without its words, or "". A draft of other words is dropped here; chat() decides about the rest."""
        self.ended = True
        self.kept = self.text is not None and text == self.text
        if text != self.text:
            self.drop()
        if not self.starts:
            return ""
        return (f"early start{'' if self.on else ' (not made)'}: {self.starts} possible, " + (f"the last one kept, {now - self.since:.2f} s earlier" if self.kept else "none kept")
                + (", but no draft: the last one still runs" if self.why == "busy" else f", but not plain talk: {self.why}" if self.why else ""))


def _key(llm, messages, functions):
    """The whole request as text. Taken before the call, as a provider may complete the messages in place."""
    return json.dumps([id(llm), getattr(llm, "model_name", None), messages, functions], ensure_ascii=False, sort_keys=True, default=repr)


class Draft:
    """One answer of the model that nobody has asked for yet, and an iterator over it once it is adopted.

    One lock guards the state: running, then dropped, or adopted and later closed. From outside only a running draft can be dropped: an adopted one
    belongs to chat(), which closes it like any other stream."""

    def __init__(self, llm, session_id, messages, functions):
        self.key, self.began = _key(llm, messages, functions), time.monotonic()
        self.done = threading.Event()  # The reader has left its worker.
        self._llm = llm
        more = {"opened": self._opened} if getattr(llm, "can_cut", False) is True else {}
        more.update(llm_select.marked(llm, "draft"))
        self._ask = lambda: llm.response_with_functions(session_id, messages, functions=functions, **more)
        self._socket = None  # of this call alone, see _cut()
        self._parts = queue.Queue()  # ("part", ...) and at last ("end", None) or ("error", exception)
        self._lock, self._state, self._failed = threading.Lock(), "running", False

    def _opened(self, sock):
        """From the provider, on the reading thread: the connection of this call, which no other call uses before or after its end."""
        with self._lock:
            self._socket = sock
        if self._over():
            self._cut()

    def _cut(self):
        """Ends the call at once. The reading thread, which may wait for the next part for seconds, wakes up and closes its own stream."""
        with self._lock:
            sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Already over.

    def drop(self):
        """Without a socket the reading thread notices it at the next part; nobody closes its stream from outside."""
        with self._lock:
            if self._state != "running":
                return
            self._state = "dropped"
        self._cut()

    def _over(self, enough=True):
        with self._lock:
            if self._state == "running" and (not enough or time.monotonic() - self.began > KEPT):
                self._state = "dropped"
            return self._state in ("dropped", "closed")

    def read(self):
        """On a worker of the connection, until the answer ends or nobody wants it any more."""
        stream = None
        try:
            spare = getattr(self._llm, "spare", None)  # Near the daily limit the calls that are left belong to real questions.
            if self._over(enough=spare is None or spare(SPARE)):
                return
            stream = self._ask()
            for part in stream:
                if self._over():
                    return
                self._parts.put(("part", part))
        except Exception as exc:
            with self._lock:
                self._failed = True
            self._parts.put(("error", exc))
        finally:
            self._parts.put(("end", None))  # Always: whoever reads must never wait for a reader that has gone.
            if close := getattr(stream, "close", None):
                try:
                    close()
                except Exception:
                    pass
            self.done.set()

    def adopt(self, key):
        """Itself, as chat() would get the answer from the model, or None. A draft that has already failed is not taken: then the real call is made."""
        with self._lock:
            fits = self._state == "running" and not self._failed and key == self.key and time.monotonic() - self.began <= KEPT
            if fits:
                self._state = "adopted"
        if not fits:
            self.drop()
        return self if fits else None

    def __iter__(self):
        return self

    def __next__(self):
        if self._state == "closed":
            raise StopIteration
        kind, value = self._parts.get()
        if kind == "part":
            return value
        self.close()
        if kind == "error":
            raise value
        raise StopIteration

    def close(self):
        with self._lock:
            self._state = "closed"
        self._parts.put(("end", None))


def start(conn, text):
    """On the loop, where nothing else changes the state it reads. None when there is nothing to start."""
    if (last := getattr(conn, "early_reader", None)) is not None and not last.done.is_set():
        last.drop()
        return None  # Never more than one worker for drafts, also when the model hangs.
    history = copy.copy(conn.dialogue)
    history.dialogue = [*conn.dialogue.dialogue, SimpleNamespace(role="user", content=text, tool_calls=None, tool_call_id=None, is_temporary=False)]
    functions = llm_request.tools(conn, "")
    messages, _ = llm_request.messages(conn, history, "", functions, "" if getattr(conn, "memory", None) is not None else None,
                                       first=not getattr(conn, "turn_count", 0))  # chat() counts the turn at its start.
    draft = Draft(conn.llm, conn.session_id, messages, functions)
    conn.executor.submit(draft.read)
    conn.early_draft = conn.early_reader = draft
    _count(turn_stats.early, _house(conn), "drafts")
    return draft


def adopt(conn, messages, functions, log):
    """From chat(), just before it asks the model: the draft's answer for exactly this request, or None. The draft is used up either way."""
    draft, conn.early_draft = getattr(conn, "early_draft", None), None
    if draft is None:
        return None
    try:
        answer = draft.adopt(_key(conn.llm, messages, functions))
    except Exception as exc:
        draft.drop()
        log.warning(f"early start: not compared ({type(exc).__name__})")
        return None
    if answer:
        _count(turn_stats.early, _house(conn), "used")
        _count(usage_machine.adopted)
    log.info(f"early start: adopted, {time.monotonic() - draft.began:.2f} s ahead" if answer else "early start: dropped, another request or too late")
    return answer
