"""The server asks back in its own words before something goes for good. Only the very next sentence can be the yes, only when the question was heard to its
end, and with any doubt it is none: then the server asks again. Used by plugins_func/functions/board_keep.py and bag_board.py, which know what may go and
which words of their own may stand in the yes."""
import re
from dataclasses import dataclass

from core import voiceid
from core.utils import spoken_history
from core.utils.stop_phrases import fold

WAIT = 60  # seconds a yes may take

YES = frozenset("igen igenis persze hogyne jo oke ok okes rendben mehet biztos biztosan aha ja uhum".split())
POLITE = frozenset("nyugodtan kerlek kerem koszonom legyszi legyszives robi mikrobi hat na".split())
ARTICLES = frozenset("a az azt ezt".split())
PICTURE = frozenset("rajz rajzot rajzat rajzom rajzomat kepet".split())  # what is asked about, without its title
NO = frozenset("nem ne se sem nehogy dehogy dehogyis megse megsem hagyd".split())
DOUBT = NO | {"inkabb", "vagy", "de"}


@dataclass(frozen=True)
class Asked:
    """An open question."""
    turn: int  # in which it was asked
    sid: str  # of the reply that asks it
    question: str

    @property
    def end(self):
        """The words that must have been heard last."""
        return self.question

    def heard(self, conn):
        return spoken_history.heard_last(conn, self.sid, self.end, WAIT)


def said(conn):
    """What the user has just said."""
    return next((voiceid.clean(m.content or "") for m in reversed(conn.dialogue.dialogue) if m.role == "user" and not getattr(m, "is_temporary", False)), "")


def refused(text):
    return bool(NO & set(fold(text).split()))


def words(text, commands):
    """The words of a sentence that may be a yes, or none. commands: what says it as well as a yes, such as "töröld". Whether the other words fit too is for
    the caller to judge."""
    found = [word for word in re.findall(r"[^\W_]+", text) if fold(word) not in POLITE]
    known = {fold(word) for word in found}
    return [] if "?" in text or known & DOUBT or not known & (YES | commands) else found  # The doubt first: a title may hold these words too.
