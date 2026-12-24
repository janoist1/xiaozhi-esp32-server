"""ai-robot: keep the model's own reasoning out of speech, subtitles and history.

Seen once in about 285 scenario runs, behind a complete reply: "Wait, I must use only allowed emojis. <think>The user asks
...</think> 🙂 Szívesen! ..." and then the same reply again. Dropped are:
- everything between think tags;
- a tool call written as text, from its opening tag to its closing one: "<invoke name="x"></invoke></invoke>" (seen once in about 270 replies);
- an English sentence that BEGINS like self-talk ("Wait, I must", "Let me", "The user") AND names what only the model knows
  about ("allowed emojis", "tool call", "board_show"). One of the two is not enough, and neither are words such as "emoji",
  "tool" or "reply": language rounds say "Let me use the red tool!". A missed leak is better than a damaged reply;
- a sentence that begins like self-talk directly behind a dropped one;
- while no foreign speech goes on (foreign_talk): an English sentence, apart from a few names and quoted words, that both names a
  drawing, a reply or the like and reasons about it: "A cica is a new drawing, so it replaces the dog." When in doubt it is said;
- after such a leak, the sentences that the child has already heard.
Text is held back only while a sentence may still turn out to be one of these, so other replies are not delayed.
"""

import re
from difflib import SequenceMatcher

from core.utils.spoken_dedupe import MIN_WORDS, _norm

FALLBACK = "Hoppá, most belezavarodtam. Mondd el még egyszer, kérlek!"

_NAMES = ("think", "thinking", "thought", "thoughts", "reasoning", "reflection", "scratchpad")
_CALLS = ("function_calls", "function_call", "tool_calls", "tool_call", "tool_use", "tool_result", "invoke", "parameter")
_TAG = re.compile(rf"<(/?)(?:\w{{1,12}}:)?(?:({'|'.join(_NAMES)})|({'|'.join(_CALLS)}))(?:\s[^<>]{{0,200}}|/)?>", re.I)
_LONGEST = 240  # Characters of a tag.
_END = re.compile(r"[.!?…\n]+[\"”»)]*\s*")
_LEAD = re.compile(r"[^\w<]+")
_FILLERS = frozenset("wait hmm hm ok okay so no oh oops sorry actually now right but also first".split())
_OPENERS = tuple(tuple(words.split()) for words in (
    "must", "i must", "i should", "i shouldn t", "i need to", "i have to", "i can only", "i ll", "i m supposed to", "i m not supposed to", "i used the wrong",
    "we must", "we should", "we need to", "need to", "let me", "calling", "the user", "the previous", "my previous", "my last", "that emoji", "this emoji"))
_INSIDE = re.compile(
    r"\b(?:allowed|invalid|whitelisted|wrong) emojis?\b|\bemojis? (?:is|are) not allowed\b|\bemoji (?:white)?list\b|\bemojis? from the list\b"
    r"|\bthe user (?:asks|asked|wants|wanted|said|says|is asking|is talking)\b|\btool calls?\b|\b[a-z]{3,}_[a-z]{3,}|\bsystem prompt\b|\bself-correction\b"
    r"|\bprevious (?:draft|reply|response)\b|\b(?:reply|respond|answer)(?: \w+){0,3} in hungarian\b", re.I)

# Of these words an English sentence about the task is mostly made. Hardly any is also a Hungarian word.
_ENGLISH = frozenset("""
    about after again allowed already also an and another any answer answered are ask asked asking asks avoid because been before begin being board but by call can child
    clear comfort could did different differently do does don draw drawing drawn emoji emojis first for from give given good greet greeting had have he her his how hungarian
    i if instead into it its just keep keeps kid known last like mention my name need needs new next nothing now of old one only other our picture praise previous question
    react replace replaces reply request respond response said same say says sentence she short should show simple since so something speak start stay still talk tell than that
    the their them then there these they this to tool tools turn use used user wait want wanted wants was we were what when which will with without word words would yes yet you your
    must know knows not""".split())
_EITHER = frozenset("a is be me no on in at as or has am s t d m ll re ve".split())  # Also Hungarian words, or the ends of "it's" and "don't".
# How such a sentence begins: only these words may wait, and the name of whoever talks to the robot ("Peti is already known, so just chat").
_STARTS = frozenset("a an the this that it i we they he she my so since because if must need already new drawing no".split())
_THING = re.compile(
    r"\b(?:the|an?|my|this|that|new|old|previous|another|same|short) (?:\w+ )?(?:drawing|picture|board|reply|response|answer|emojis?|tools?|turn)\b"
    r"|\balready (?:known|introduced|greeted|asked|said|answered|drawn)\b|\bin hungarian\b", re.I)
_REASONS = re.compile(
    r"\breplaces? (?:the|it|this|that)\b|\bso (?:just|only|no need)\b"
    r"|\b(?:i|we|it) (?:must|should|need to|have to)(?: not| just| only)? (?:be|reply|respond|answer|draw|call|use|keep|ask|say|speak|greet|react|praise|comfort"
    r"|mention|avoid|start|show|clear|stay|give|tell)\b", re.I)
_USER = re.compile(r"\bthe user\b", re.I)
_QUOTED = re.compile(r"\"[^\"]*(?:\"|$)|[„“][^”“]*(?:[”“]|$)")
# Only English is ever dropped, so other languages need no mention here.
_LANGUAGE = re.compile(r"\b(?:angol|amerikai|idegen ?nyelv|nyelvtan|(?:le)?ford[ií]t|magyarul|engli)", re.I)
_RECENT = 12  # Messages.


def _words(text):
    return re.findall(r"[^\W\d_]+", text.lower())


def _quoting(said):
    return said.count('"') % 2 == 1 or said.count("„") + said.count("“") > said.count("”")


def foreign_talk(conn):
    """Whether English is being spoken, taught or asked for: then an English sentence belongs to the reply."""
    if getattr(getattr(conn, "active_riddle", None), "kind", None) == "language" or getattr(getattr(conn, "lesson", None), "subject", None) == "angol":
        return True
    recent = [m for m in getattr(getattr(conn, "dialogue", None), "dialogue", None) or () if not getattr(m, "is_temporary", False)][-_RECENT:]
    for message in recent:
        text = getattr(message, "content", None)
        if not isinstance(text, str) or message.role not in ("user", "assistant"):
            continue
        if _LANGUAGE.search(text):
            return True
        if message.role == "user":  # "Hello, what is your name?", or one English sentence in a Hungarian line.
            for sentence in _END.split(text):
                words = _words(sentence)
                if len({w for w in words if w in _ENGLISH}) >= 2 and sum(w in _ENGLISH or w in _EITHER for w in words) * 2 >= len(words):
                    return True
    return False


def _talkers(conn):
    names = {getattr(getattr(conn, "kids_person", None), "name", None), *(getattr(conn, "system_introduced_speakers", None) or ())}
    return frozenset(words[0] for name in names if isinstance(name, str) and (words := _words(name)))


def self_talk(conn):
    """The filter for one reply on this connection."""
    return SelfTalk(foreign_talk(conn), _talkers(conn))


def _reasoning(sentence, whole, names=frozenset()):
    """True: an English sentence about the task. None: may still become one. False: it is not, or not surely."""
    text = _QUOTED.sub(" ", sentence)
    words = _words(text)
    while words and words[0] in _FILLERS:  # "Hmm, the child"
        text = text[text.lower().index(words[0]) + len(words[0]):].lstrip(" ,.:;-–")
        words = words[1:]
    starts = _STARTS | names
    if words and words[0] not in starts and (whole or len(words) > 1 or not text[-1:].isalpha() or not any(w.startswith(words[0]) for w in starts)):
        return False
    open_word = words.pop() if words and not whole and text[-1:].isalpha() else ""
    known = sum(w in _ENGLISH for w in words)
    unknown = sum(w not in _ENGLISH and w not in _EITHER for w in words)
    if open_word and not any(w.startswith(open_word) for w in _ENGLISH | _EITHER):
        unknown += 1
    if unknown > max(1, known):
        return False
    if not whole:
        # Speech may be cut at a comma, so a sentence waits longer than that only when it is English.
        return None if known >= 2 or not re.search(r"[,;:~]", text) else False
    if known < max(3, 2 * unknown):
        return False
    return bool(_USER.search(text) or _INSIDE.search(text) or known > 3 and _THING.search(text) and _REASONS.search(text))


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

    def __init__(self, foreign=False, names=frozenset()):
        self.foreign, self.names = foreign, names  # foreign_talk(): only the clear signs count.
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
                if self._heard:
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
                foreign = self.foreign or _quoting(self.said) or _LANGUAGE.search(self.said)
                reasoning = False if foreign else _reasoning(sentence, whole, self.names)
                if not whole and (opening is not False or reasoning is None):
                    break
                if reasoning or opening and (self._leaking or _INSIDE.search(sentence)):
                    self._leaking = True
                    self._leak(stop)
                    continue
                self._leaking = False
            keep(stop)
            self._start = whole
            if not whole:
                break
        return "".join(out)
