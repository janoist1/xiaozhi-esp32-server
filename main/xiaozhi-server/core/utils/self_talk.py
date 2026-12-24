"""ai-robot: keep the model's own reasoning out of speech, subtitles and history.

Seen once in about 285 scenario runs, behind a complete reply: "Wait, I must use only allowed emojis. <think>The user asks
...</think> 🙂 Szívesen! ..." and then the same reply again. Dropped are:
- everything between think tags;
- a tool call written as text, from its opening tag to its closing one: "<invoke name="x"></invoke></invoke>" (seen once in about 270 replies);
- an English sentence that BEGINS like self-talk ("Wait, I must", "Let me", "The user") AND names what only the model knows
  about ("allowed emojis", "tool call", "board_show"). One of the two is not enough, and neither are words such as "emoji",
  "tool" or "reply": language rounds say "Let me use the red tool!". A missed leak is better than a damaged reply;
- a sentence that begins like self-talk directly behind a dropped one;
- the few forms seen in which it talks ABOUT the task: "A cica is a new drawing, so it replaces the dog.", "Peti is already known, so
  just chat.", "The user is seven." Never with an "I", "you" or "we" in it, and not for somebody who speaks or learns English;
- after such a leak, the sentences that the child has already heard.
Text is held back only while a sentence may still turn out to be one of these, and no longer than _LONGEST; other replies are not delayed.
"""

import re
from difflib import SequenceMatcher

from core.utils.spoken_dedupe import MIN_WORDS, _norm

FALLBACK = "Hoppá, most belezavarodtam. Mondd el még egyszer, kérlek!"

_NAMES = ("think", "thinking", "thought", "thoughts", "reasoning", "reflection", "scratchpad")
_CALLS = ("function_calls", "function_call", "tool_calls", "tool_call", "tool_use", "tool_result", "invoke", "parameter")
_TAG = re.compile(rf"<(/?)(?:\w{{1,12}}:)?(?:({'|'.join(_NAMES)})|({'|'.join(_CALLS)}))(?:\s[^<>]{{0,200}}|/)?>", re.I)
_LONGEST = 240  # Characters of a tag, and of a sentence that waits.
_END = re.compile(r"[.!?…\n]+[\"”»)]*\s*")
_LEAD = re.compile(r"[^\w<]+")
_FILLERS = frozenset("wait hmm hm ok okay so no oh oops sorry actually now right but also first".split())
_OPENERS = tuple(tuple(words.split()) for words in (
    "must use", "must start", "must begin", "must reply", "i must", "i should", "i shouldn t", "i need to", "i have to", "i can only", "i ll", "i m supposed to", "i m not supposed to", "i used the wrong",
    "we must", "we should", "we need to", "need to", "let me", "calling", "the user", "the previous", "my previous", "my last", "that emoji", "this emoji"))
_INSIDE = re.compile(
    r"\b(?:allowed|invalid|whitelisted|wrong) emojis?\b|\bemojis? (?:is|are) not allowed\b|\bemoji (?:white)?list\b|\bemojis? from the list\b"
    r"|\bthe user (?:asks|asked|wants|wanted|said|says|is asking|is talking)\b|\btool calls?\b|\b[a-z]{3,}_[a-z]{3,}|\bsystem prompt\b|\bself-correction\b"
    r"|\bprevious (?:draft|reply|response)\b|\b(?:reply|respond|answer)(?: \w+){0,3} in hungarian\b", re.I)

_HEADS = ("is a new drawing", "is a new picture", "is already known")  # Behind "A cica", "The cat" or the name of whoever talks to the robot.
_THEREFORE = re.compile(r"\bso (?:it|this) replaces\b|\bso just\b")
_USER = re.compile(r"the user (?:is|was|has|seems|needs|likes|speaks|may|might|did|does|just|also|probably|already)\b")
_ADDRESSED = re.compile(r"\b(?:i|me|my|you|your|we|us|our|let|together)\b")
_ENGLISH = re.compile(r"\bangol|\b(?:hi|hello|the|my|your?|i am|i'm|tell|draw|sing|play|let's|what|where|how|who|can|please|thanks?|good (?:morning|evening|night|day))\b", re.I)


def _about_task(sentence, whole, names):
    """True: the model talks about its task. None: may still become that. False: no."""
    text = re.sub(r"\s+", " ", re.sub(r"[\"„“”]", "", sentence)).lower()
    if text.startswith("the user "):
        return bool(_USER.match(text) and not _ADDRESSED.search(text)) if whole else None
    first, gap, rest = text.partition(" ")
    if first in ("a", "the"):
        first, gap, rest = rest.partition(" ")
        if not gap:
            return None if not whole and (first.isalpha() or not first) else False
        if not first.isalpha():
            return False
    elif first not in names:
        return None if not whole and not gap and any(start.startswith(first) for start in names | {"the"}) else False
    if not rest.startswith(_HEADS):
        return None if not whole and any(head.startswith(rest) for head in _HEADS) else False
    if _ADDRESSED.search(text if whole else text.rpartition(" ")[0]):  # The last word may go on.
        return False
    return bool(_THEREFORE.search(rest)) if whole else None


def _names(conn):
    known = {getattr(getattr(conn, "kids_person", None), "name", None), *(getattr(conn, "system_introduced_speakers", None) or ())}
    return frozenset(name.lower().split()[0] for name in known if isinstance(name, str) and name.strip())


def _english(conn):
    """The user's last words were English or about it, or an English lesson or a language round is open."""
    if getattr(getattr(conn, "active_riddle", None), "kind", None) == "language" or getattr(getattr(conn, "lesson", None), "subject", None) == "angol":
        return True
    messages = getattr(getattr(conn, "dialogue", None), "dialogue", None) or ()
    return bool(_ENGLISH.search(next((m.content for m in reversed(messages) if m.role == "user" and isinstance(m.content, str)), "")))


def self_talk(conn):
    """The filter for one reply on this connection. Whatever is wrong with the state, the turn goes on."""
    try:
        return SelfTalk(None if _english(conn) else _names(conn))
    except Exception as e:
        conn.logger.bind(tag=__name__).warning(f"Self-talk filter without the conversation: {type(e).__name__}")
        return SelfTalk(None)


def _kind(tag):
    return "think" if tag[2] else tag[3].lower().rstrip("s")  # "<tool_calls>...</tool_call>" belong together.


def _may_be_tag(text):
    """Whether text, which begins with "<" and has no ">" yet, may still become one of the tags."""
    if len(text) > _LONGEST or ">" in text:
        return False
    name = re.match(r"\S*", text[1:].removeprefix("/").lower())[0]
    _, colon, rest = name.partition(":")
    if len(name) < len(text[1:].removeprefix("/")):  # Attributes follow.
        return (rest if colon else name) in _NAMES + _CALLS
    if colon:
        return any(tag.startswith(rest) for tag in _NAMES + _CALLS)
    return any(tag.startswith(name) for tag in _NAMES + _CALLS) or re.fullmatch(r"\w{1,12}", name) is not None  # Or a prefix, as in "<ns:invoke>".


def _opening(sentence):
    """True: begins like self-talk. None: may still become one. False: it does not."""
    words = re.findall(r"[^\W_]+", sentence.lower())
    open_word = bool(words) and sentence[-1].isalnum()  # The next piece may continue the last word.
    while words and words[0] in _FILLERS and not (open_word and len(words) == 1):
        words = words[1:]
    if not words:
        return None
    if open_word and len(words) == 1 and any(filler.startswith(words[0]) for filler in _FILLERS):
        return None
    for opener in _OPENERS:
        if tuple(words[:len(opener)]) == opener and not (open_word and len(words) == len(opener)):
            return True
        n = len(words)
        if n <= len(opener) and tuple(words[:-1]) == opener[:n - 1] and (opener[n - 1].startswith(words[-1]) if open_word else opener[n - 1] == words[-1]):
            return None
    return False


class SelfTalk:
    """push() the pieces of one reply, finish() at its end or before a tool call. Both return what may be spoken."""

    def __init__(self, names=frozenset()):
        self.names = names  # Of those who talk to the robot. None: _about_task() is off.
        self.held = ""
        self.said = ""
        self.dropped = 0  # Characters. Above 0 the reply had a leak.
        self.thinking = ""  # The tag that is open: finish() is needed, also when nothing is held.
        self._start = True  # At the beginning of a sentence.
        self._leaking = False  # The sentence before was self-talk.
        self._heard = ""  # What was said before the last leak. Only this may come again.

    def push(self, text):
        self.held += text or ""
        return self._take(False)

    def finish(self):
        text = self._take(True)
        self.thinking, self._start = "", True
        return text

    @property
    def lost(self):
        """The whole reply was self-talk, and the child heard nothing."""
        return bool(self.dropped) and not any(c.isalnum() for c in self.said)

    def _drop(self, n):
        self.dropped += n
        self.held = self.held[n:]

    def _leak(self, n):
        self._heard = self.said
        self._drop(n)

    def _repeated(self, sentence):
        new = _norm(sentence)
        for old in map(_norm, _END.split(self._heard)):
            if new and (new == old or len(new.split()) >= MIN_WORDS and SequenceMatcher(None, new, old).ratio() >= .8):
                return True
        return False

    def _take(self, last):
        out = []

        def keep(n):
            out.append(self.held[:n])
            self.said += self.held[:n]
            self.held = self.held[n:]

        while self.held:
            if self.thinking:
                # Only its own end closes it: "<think>I use </invoke> now.</think>". Reasoning may end under another name.
                end = next((tag for tag in _TAG.finditer(self.held) if tag[1] and _kind(tag) == self.thinking), None)
                if end:
                    self._drop(end.end())
                    self.thinking, self._start = "", True
                    continue
                angle = self.held.rfind("<")
                self._drop(angle if not last and angle >= 0 and _may_be_tag(self.held[angle:]) else len(self.held))
                break
            tag, end = _TAG.search(self.held), _END.search(self.held)
            if tag and tag.start() == 0:
                self.thinking = "" if tag[1] or tag[0].endswith("/>") else _kind(tag)
                self._leak(tag.end())
                continue
            stop = min([m for m in (tag and tag.start(), end and end.end()) if m is not None], default=None)
            angle = self.held.rfind("<")
            unfinished = not last and angle >= 0 and _may_be_tag(self.held[angle:])
            if unfinished and stop is not None and stop > angle:
                stop = None  # That line or sentence ends inside a tag.
            whole = stop is not None or last
            if stop is None:
                stop = angle if unfinished else len(self.held)
                if not stop:
                    break
            sentence = self.held[:stop]
            if self._start:
                if self._leaking and (closing := re.match(r"[\"”»)]+", self.held)):  # Of the dropped sentence; it came in a later piece.
                    self._drop(closing.end())
                    continue
                if self._heard and len(sentence) <= _LONGEST:
                    if not whole:
                        break
                    if self._repeated(sentence):
                        self._drop(stop)
                        continue
                lead = _LEAD.match(sentence)
                if lead:
                    keep(lead.end())
                    continue
                opening = _opening(sentence)
                about = self.names is not None and _about_task(sentence, whole, self.names)
                short = len(sentence) <= _LONGEST
                if short and not whole and (opening is not False or about is None):
                    break
                if short and (about or opening and (self._leaking or _INSIDE.search(sentence))):
                    self._leaking = True
                    self._leak(stop)
                    continue
                self._leaking = False
            keep(stop)
            self._start = whole
            if not whole:
                break
        return "".join(out)
