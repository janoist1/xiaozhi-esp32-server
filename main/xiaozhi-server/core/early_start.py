"""When could the model start before the end of the turn is certain? For now this only watches and logs; no model is called.

The start is the recogniser's final piece: a partial still lacks the capital and the full stop, so its request would never equal the real one.
Design: a wait that is long for the child's sake must not be felt as a slow robot (ai-robot/docs/TURN_END.md)."""
from core import turn_repair, voiceid
from core.agent_policy import isolated
from core.utils import humor
from core.utils.exit_phrases import is_exit_phrase

SILENCE = 0.4  # s without a voice before a start
MAX_STARTS = 2  # per turn
_WHOLE = ("complete", "telling", "order")  # turn_end.classify(), tells() and long_order()
_NO_QUESTION = ("nomem", "mem_report_only")  # memory modules that ask nobody


def plain(conn, text):
    """"" for plain talk that goes straight to the model, else what stands in the way. Only reads."""
    memory = getattr(conn, "memory", None)
    kids_board = getattr(conn, "kids_board", None)
    game = getattr(conn, "active_riddle", None)
    checks = (
        ("mode", lambda: isolated(conn) or conn.client_listen_mode == "manual" or getattr(conn, "intent_type", None) != "function_call"),
        ("voice", lambda: voiceid.may_tag(conn)),
        ("memory", lambda: memory is not None and type(memory).__module__.rsplit(".", 1)[-1] not in _NO_QUESTION),
        ("speaking", lambda: getattr(conn, "client_is_speaking", False) and not turn_repair.waiting(conn)),
        ("closing", lambda: getattr(conn, "need_bind", False) or getattr(conn, "close_after_chat", False) or is_exit_phrase(text)),
        ("game", lambda: game is not None and not getattr(game, "expired", False)),
        ("lesson", lambda: getattr(conn, "lesson", None)),
        ("tale", lambda: getattr(conn, "story_active", False)),
        ("question", lambda: getattr(conn, "kids_question", None) or getattr(conn, "kids_group", None) or getattr(conn, "drawing_to_delete", None)
            or getattr(kids_board, "wish", None) or getattr(kids_board, "offered", None)),
        ("routed", lambda: humor.current_move(conn, text).action != "ordinary"),
    )
    return next((name for name, met in checks if met()), "")


class Watch:
    """One turn: when a start would have been made, and whether the turn ended with the same text."""

    def __init__(self):
        self.starts = 0
        self.text = self.since = self.voice = None
        self.why = ""

    def tick(self, conn, text, final, kind, last_voice, now):
        """From the recogniser's watchdog, on the loop. text: as chat() will get it. final: nothing of it is a partial."""
        if self.text is not None and (text != self.text or not final or last_voice != self.voice):
            self.text = None  # The child goes on.
        if self.text is None and final and kind in _WHOLE and self.starts < MAX_STARTS and now - last_voice >= SILENCE:
            self.starts += 1
            self.text, self.since, self.voice, self.why = text, now, last_voice, plain(conn, text)

    def line(self, text, now):
        """The log line at the end of the turn, without its words, or ""."""
        if not self.starts:
            return ""
        kept = self.text is not None and text == self.text
        return (f"early start (not made): {self.starts} possible, " + (f"the last one kept, {now - self.since:.2f} s earlier" if kept else "none kept")
                + (f", but not plain talk: {self.why}" if self.why else ""))
