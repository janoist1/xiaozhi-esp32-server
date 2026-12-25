"""The events of one conversation and what follows from them.

in   heard()  the child has said something more       out  whether that settles what was asked
     overheard()  it spoke while Robi was thinking
     tools()  tools have run                              view()  the note, the lines for the model that talks, the likely words of the next turn
     replied()  a reply is on its way                         a Job for the model in the background, or None
     run()  does the job, in a thread of the caller's
     leave(), Thread.wake()  the end of a conversation, and a new one soon after it

Every method may be called from any thread, and none but run() waits for anything."""
import threading
import time
from dataclasses import dataclass, field, replace

from . import keeper, note as notes

PICKED_UP = 120  # s: a new conversation goes on with the note
SILENT = 90  # s after which a wish that nobody has taken up is let go, see also note.QUIET
RUNNING = 600  # s: a drawing takes 4 to 6 minutes, and nothing tells the server when the robot has put it on
THOUGHTS = 240  # s between two thoughts of his own
ASIDE = 90  # s that something overheard may still count
TURNS, MOST_TURNS = 4, 8  # What the keeper reads: more when the calls before were cancelled.


@dataclass(frozen=True)
class View:
    note: dict
    block: str  # "": nothing is open
    words: tuple
    decisions: tuple  # one per wish that is not over, see note.decide()
    quiet: bool = False  # He may answer with silence.


@dataclass(frozen=True)
class Job:
    messages: list
    base: notes.Note = field(repr=False)
    reply: str = ""
    said: str = ""  # by the child since the old note
    talk: str = ""  # all that the messages hold of the child


class Thread:
    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._note = notes.Note()
        self._frozen = None  # The note of this turn: whoever asks twice must read the same.
        self._call = None
        self._missed = 0  # turns that the keeper has not read
        self._thought_at = clock() - THOUGHTS
        self._taken = {}  # wish id -> when the child last took it up
        self._beside = []  # [when, words, whether the turn it fell into is over, whether the talker has read it]
        self._offered = set()  # wish ids of offers in this turn's request

    @property
    def note(self):
        return self._current()

    def _current(self):
        """The note without the wishes that time has let go."""
        now = self._clock()
        note = notes.let_go(self._note, *self._older(now, RUNNING, lambda wish: wish.state == "running"))
        return note if notes.runs(note) else notes.let_go(note, *self._older(now, SILENT, lambda wish: wish.state != "running"))

    def _older(self, now, seconds, which):
        return [wish.id for wish in self._note.wishes if which(wish) and now - self._taken.get(wish.id, now) > seconds]

    def _set(self, note):
        """A new note. A wish of this turn is young again, and so is one that waits for a drawing."""
        now, waits = self._clock(), notes.runs(note)
        self._note = note
        self._taken = {w.id: self._taken.get(w.id, now) if w.state == "running" or w.quiet > 0 and not waits else now for w in note.wishes}

    def view(self, *, sent=False, named=False):
        """What holds in this turn: the first look freezes it until the next event. sent: this goes to the model that talks.
        named: see note.block()"""
        with self._lock:
            note = self._frozen = self._frozen or self._current()
            decisions = tuple(notes.decide(note, wish) for wish in notes.active(note))
            if sent:
                self._offered |= {wish.id for wish, how in notes.shown(note) if how == "offer"}
                if note.thought:
                    self._thought_at = self._clock()
            beside = [part for part in self._beside if part[2] and self._clock() - part[0] <= ASIDE]
            for part in beside:
                part[3] = part[3] or sent
        return View(notes.data(note), notes.block(note, [part[1] for part in beside], named), note.words, decisions, bool(note.others) and not named)

    def overheard(self, text):
        """Words that came while Robi was thinking about the sentence before. They begin and change nothing, the talker reads them once, in the next turn."""
        with self._lock:
            self._beside.append([self._clock(), text, False, False])
            del self._beside[:-notes.BESIDE]

    def heard(self, text):
        """"answer", "part" or "", see note.settled()."""
        with self._lock:
            self._frozen = None
            self._next()  # Those that came when the turn was over already, but not heard yet.
            if self._call:
                self._call.cancel()
            return notes.settled(self._current(), text)

    def tools(self, calls):
        """calls: [(name, arguments as JSON text, result, whether it failed)]"""
        with self._lock:
            self._set(notes.tools(self._current(), calls))
            self._frozen = None  # What is said about the result must not rest on the old state.

    def over(self):
        """A turn is over, with or without a reply."""
        with self._lock:
            self._frozen = None
            self._beside = [part for part in self._beside if not part[3]]
            self._next()
            if self._call:
                self._call.cut()

    def _next(self):
        for part in self._beside:
            part[2] = True

    def replied(self, reply, talk, trivial=False):
        """talk: [("Child" | "Robi" | "Tool", text)] up to and with this reply. trivial: the child's words were a greeting, a command or the like."""
        self.over()
        with self._lock:
            before, offered, self._offered = self._current(), self._offered, set()
            said = next((text for who, text in reversed(talk) if who == "Child"), "")
            self._set(notes.replied(before, reply, said, offered))
            base = self._note
            if trivial and not notes.active(base) and not before.question and not base.question and not base.unclear:
                return None
            self._missed += 1
            last = keeper.last_turns(talk, min(MOST_TURNS, max(TURNS, self._missed)))
            heard = [text for who, text in last if who == "Child"]
            return Job(keeper.request(base, last, self._missed), base, reply, " ".join(heard[-self._missed:]), " ".join(heard))

    def run(self, job, ask):
        """"kept", "cut", or "late" when something newer is known. Blocks. An answer that cannot be used raises, and the old note stays.
        ask: see keeper.Call"""
        call = keeper.Call(ask, job.messages)
        with self._lock:
            if self._note is not job.base:
                return "late"
            self._call = call
        try:
            text = call.read()
            if text is None:
                return "cut"
            answer = keeper.parse(text)
            with self._lock:
                if self._note is not job.base:
                    return "late"
                self._set(notes.merge(job.base, answer, said=job.said, talk=job.talk, asked=job.reply, repeated=notes.asks_again(job.reply),
                                      thought=self._clock() - self._thought_at >= THOUGHTS))
                self._missed = 0
            return "kept"
        finally:
            with self._lock:
                if self._call is call:
                    self._call = None

    def leave(self):
        """The conversation is over. What wake() needs, as plain data, or None when there is nothing to keep."""
        self.over()
        with self._lock:
            if self._note == notes.Note():
                return None
            now = self._clock()
            return {"note": notes.data(self._note), "taken_ago": {str(key): now - at for key, at in self._taken.items()}, "missed": self._missed, "thought_ago": now - self._thought_at}

    @classmethod
    def wake(cls, left, ago, clock=time.monotonic):
        """left: from leave(), `ago` seconds before."""
        thread = cls(clock)
        if left and ago <= PICKED_UP:
            thread._note, thread._missed, thread._thought_at = replace(notes.load(left["note"]), aside=False, others=0), left["missed"], clock() - ago - left["thought_ago"]
            # Somebody has just called him, so the next sentence is for him.
            thread._taken = {int(key): clock() - ago - since for key, since in left["taken_ago"].items()}
        return thread
