"""One small note of what the child is trying to say or get in this conversation, and what follows from it.

A Note never changes; everything here returns a new one. What is known for sure (tools(), replied()) is written without a model and wins over what the
keeper (keeper.py) reads out of the talk."""
import re
import unicodedata
from dataclasses import asdict, dataclass, replace

STATES = ("open", "asked", "running", "done", "impossible")
KINDS = ("object", "bag", "who", "other")  # of the missing piece
MOST = 3  # wishes
SHOWN = 2  # of them to the one who talks
QUIET = 3  # turns after which a wish that nobody has taken up is let go
WORDS = 10  # likely words for the recogniser
BESIDE = 3  # overheard pieces that are kept
OTHERS = 2  # turns: people who talk to each other say a word to him in between, or something that sounds like it
QUIET_MARK = "…"


@dataclass(frozen=True)
class Wish:
    id: int
    want: str
    known: tuple = ()
    missing: str = ""  # the one most important piece
    kind: str = ""
    doubt: tuple = ()  # words that may be misheard
    state: str = "open"
    why: str = ""  # impossible, or how the last try failed
    asks: int = 0  # how often Robi has asked for something missing
    sure: bool = False  # the server itself has set the state
    shaky: bool = False  # from a sentence that was mostly unclear
    quiet: int = 0  # turns since the child took it up, 0: in the last one, -1: in the one that is going on
    waits: bool = False  # the tool has refused it only because another drawing ran
    offered: bool = False  # Robi was told once to ask whether it is still wanted


@dataclass(frozen=True)
class Note:
    about: str = ""
    wishes: tuple = ()
    question: str = ""  # Robi's, still open
    unclear: int = 0  # sentences in a row that were not understood
    excused: bool = False  # he has said so since the last clear sentence
    aside: bool = False  # the last sentence was not meant for Robi
    others: int = 0  # so many more turns he may answer with silence, see QUIET_MARK
    expect: str = ""  # what kind of words come next
    words: tuple = ()
    thought: str = ""  # Robi's own
    gone: tuple = ()  # what the last wishes that were let go wanted
    lost: str = ""  # "lost": he has said that he lost the thread, "found": and that he has it again (or the chance is over)


def data(note):
    """As plain JSON, and back with load()."""
    return asdict(note)


def load(found):
    wishes = tuple(Wish(**{**wish, "known": tuple(wish["known"]), "doubt": tuple(wish["doubt"])}) for wish in found["wishes"])
    return Note(**{**found, "wishes": wishes, "words": tuple(found["words"]), "gone": tuple(found["gone"])})


def fold(text):
    """Lowercase, no accents, words separated by single spaces."""
    text = "".join(c for c in unicodedata.normalize("NFD", text or "") if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def active(note):
    return [wish for wish in note.wishes if wish.state != "done"]


def _missing(note, quiet=0):
    """The fresh wish that lacks something. quiet: how old it may be."""
    return next((wish for wish in note.wishes if wish.missing and wish.state in ("open", "asked") and wish.quiet <= quiet), None)


# --- What is sure without a model ---------------------------------------------------------------------------------

_AGAIN = re.compile(r"\b(?:nem (?:ertettem|hallottam|ertem)(?! egyet)|(?:mond\w*|ismetel\w*|elmond\w*|megismetel\w*) (?:\w+ ){0,2}?(?:meg ?egyszer|ujra)|hogy mondtad|mit mondtal)\b")
_BACK = re.compile(r"\b(?:melyik\w*|milyen\w* (?:\w+ ){0,2}?(?:legyen|szeretn\w*|ker\w*|rajzol\w*|tegy\w*|gondol\w*)|mire gondol\w*|hogy erte\w*|mit (?:szeretnel|rajzoljak|tegyek|varazsoljak|kersz)|kinek a|kie|ugye|jol ertem|erre gondol\w*|azt szeretned)\b")
_REFUSED = re.compile(r"\b(?:elfogyott|limit|quota|holnap (?:ujra|megint|folytat\w*))\b")
_NOT_DONE = re.compile(r"^(?:most tul sok|nem|nincs|meg egy\w*|error|hiba|sajnos)\b|\b(?:nem sikerult|nem talal\w*|failed|not found|nincs beallitva)\b")
_STARTS = {"self_bag_magic"}  # The result says only that it has begun.
_BEGUN = re.compile(r"(?:elindit|elindul|elkezd|true$)")  # Its result, only then has it begun. Another question or excuse is no beginning.
_BUSY = re.compile(r"\b(?:mar fut egy|elobb az elozot)\b")  # It refuses a drawing only until the one before is on its bag.
_ENDED = re.compile(r"\b(?:varazslat kesz|nem fut|nincs futo|megszakitott\w*|felteszem)\b")  # What its tools say when nothing is being drawn any more.
_PUTS = re.compile(r"_bag_(?:show_anim|play|magic)$")  # They put a picture on a bag.
_NO_NAME = {"", "a", "az", "egy", "ez", "erre", "arra", "melyik", "sajat", "uj"}
# After fold(): the imperative ("rajzolj", "állítsd", "tedd", "olvass", "legyen", "csináljunk"), the infinitive, and the words for wanting.
_REQUEST = re.compile(r"\b(?!(?:kedd|rossz)\b)(?:\w+(?:[^aeiou\W]j|[jsz]d|dd|ts|ss|ssz|zz)|\w*(?:[^aeiou\W]j|ss|ts|zz)(?:el|al|en|on|unk|uk|ak|ek|etek|atok)|\w+gy(?:el|en)|\w{3,}ni|"
                      r"hivd|ird|kerd|vard|add|mondd|szeretn\w*|ker(?:ek|em|unk|nek|nem|juk)|akar\w*|kell\w*|johet\w*|mehet\w*|lehet\w*|tud(?:sz|nal|od|nad)|inkabb|megis|hadd)\b")
_THREAD = re.compile(r"\bfonal(?:at|am|amat|ak|ba|lal|unk)?\b")
_EXCUSE = re.compile(r"\b(?:nem|alig|rosszul) (?:\w+ )?(?:hall\w*|ert(?:em|ettem))\b")
_WAIVED = re.compile(r"(?:(?:nem|jo|na|hat|ja|akkor|robi) )*(?:mindegy|hagyjuk|hagyd|nem kell|megsem|megse|inkabb ne|nem fontos)(?: (?:mar|akkor|most|robi|koszi|koszonom))*")
_READS = re.compile(r"get_|_list|search|status|contents|scan|camera|direct_answer|exit_intent|family_memory|voice_profile")  # They fulfil no wish of several sentences.


def asks_again(reply):
    """Whether it only says that it did not understand."""
    return bool(_AGAIN.search(fold(reply)))


def asks_back(reply):
    """Whether it asks for a piece of what the child wants, as far as the words tell. "Say it again" is not such a question."""
    return "?" in reply and not asks_again(reply) and bool(_BACK.search(fold(reply)))


def outcome(name, result, failed):
    """("done" | "running" | "refused" | "failed" | "", reason) of a tool call. "": it only looked something up."""
    whole = " ".join(str(result or "").split())
    text = whole[:160]
    if _REFUSED.search(fold(text)):
        return "refused", text
    if _READS.search(name):
        return "", ""
    if failed or "?" in whole or _NOT_DONE.search(fold(text)) or name in _STARTS and not _BEGUN.match(fold(text)):
        return "failed", text
    return "running" if name in _STARTS else "done", ""


_SMALL = {"egy", "meg", "hat", "igen", "nem", "legyen", "kerek", "szeretnek", "szeretnem", "robi", "mikrobi", "azt", "ezt", "kep", "kepet"}


def _words(*texts):
    """The folded words that tell what is wanted. Whose bag does not: two wishes may be about the same one."""
    return {word for text in texts for word in re.sub(r"(?:\w+ )?\btask\w*", " ", fold(text)).split() if len(word) > 2 and word not in _SMALL}


def _same(one, other):
    """Two forms of a word: "királynő", "királynőt", "királynős"."""
    shorter = min(len(one), len(other))
    return one[:max(3, shorter - 1)] == other[:max(3, shorter - 1)] and abs(len(one) - len(other)) <= 5


def _among(word, words):
    return any(_same(word, other) for other in words)


def _bag(text):
    """The first word of a bag's name: "Panni táskája" and "Panni" are "panni". "" without one."""
    found = re.search(r"(\w+) task\w*", fold(text))
    return found.group(1) if found and found.group(1) not in _NO_NAME else ""


def _meant(note, name, arguments):
    """The unfinished wish that a call is for: by a common word, or for a picture by the bag, because the gallery has titles of its own."""
    said = _words(re.sub(r'"bag":\s*"[^"]*"|"\w+":', " ", arguments))
    waiting = sorted((w for w in active(note) if w.state != "running"), key=lambda w: w.quiet)
    for wish in [*waiting, *(w for w in active(note) if w.state == "running")]:
        if any(_among(word, said) for word in _words(wish.want, *wish.known)):
            return wish
    if not said or not _PUTS.search(name):
        return None
    named = re.search(r'"bag":\s*"([^"]+)"', arguments)
    bag = _bag(f"{named.group(1)} taska") if named else ""
    for wish in waiting:
        own = next(filter(None, map(_bag, (wish.want, *wish.known))), "")
        if bag and own and _same(bag, own) or not bag and not own and wish.quiet <= 0:
            return wish
    return None


def tools(note, calls):
    """calls: [(name, arguments as text, result, failed)] of a turn."""
    for name, arguments, result, failed in calls:
        state, why = outcome(name, result, failed)
        if name.startswith("self_bag_magic") and state != "running" and _ENDED.search(fold(str(result or ""))):
            note = _ended(note)
        if not state or name.startswith("self_bag_magic") and name not in _STARTS:
            continue
        if state == "running":  # Only one runs at a time: the one before has ended.
            note = _ended(note)
        wish, waits = _meant(note, name, arguments or ""), name in _STARTS and bool(_BUSY.search(fold(str(result or ""))))
        if wish is None:
            if state in ("refused", "running") or waits:  # Nothing but a tool knows these.
                want = " ".join(re.findall(r'"\w+":\s*"([^"]+)"', arguments or ""))[:80] or name
                state = {"refused": "impossible", "failed": "open"}.get(state, state)
                note = replace(note, wishes=_fit([Wish(_next_id(note), want, state=state, why="" if waits else why, sure=not waits, waits=waits, quiet=-1), *note.wishes]))
            continue
        new = {"done": dict(state="done", missing="", why="", sure=True), "running": dict(state="running", missing="", why="", sure=True, waits=False),
               "refused": dict(state="impossible", missing="", why=why, sure=True), "failed": dict(why=why)}[state]
        if waits:
            new = dict(why="", waits=True, shaky=False)
        elif state == "failed" and re.search(r"[Mm]elyik\w*[^.!?]*\?", str(result)):  # It only wants to know whose.
            new = dict(why="", missing="melyik táskára", kind="bag", asks=wish.asks if wish.kind == "bag" else 0)
        note = replace(note, wishes=tuple(replace(w, **new, quiet=-1) if w is wish else w for w in note.wishes))
    return note


def _ended(note):
    return replace(note, wishes=tuple(replace(w, state="done") if w.state == "running" else w for w in note.wishes))


def let_go(note, *ids):
    """Without a word. The keeper is told, so that it does not find them again in the turns it reads."""
    gone = tuple(wish.want for wish in note.wishes if wish.id in ids and wish.state != "done")
    return replace(note, wishes=tuple(wish for wish in note.wishes if wish.id not in ids), gone=(*gone, *note.gone)[:MOST]) if ids else note


def replied(note, reply, said="", offered=()):
    """Robi's reply to `said` is on its way: what he asked, whether he only asked to hear it again, and what he has said about the thread. Every wish is a turn
    older now, and one that nobody has taken up for QUIET turns is let go; while a drawing runs the others wait for it, and that does not count.
    offered: ids of the wishes that he was told to offer."""
    if _WAIVED.fullmatch(fold(said)):
        note = let_go(note, *(wish.id for wish in active(note) if wish.state != "running" and wish.quiet <= 0))
    most = 1 if runs(note) else QUIET
    note = replace(note, wishes=tuple(replace(w, quiet=min(w.quiet + 1, most), offered=w.offered or w.id in offered) for w in note.wishes))
    note = let_go(note, *(w.id for w in note.wishes if w.quiet >= QUIET and w.state != "running" and w.id not in offered))  # An offer waits for its answer.
    asked = [part.strip() for part in re.findall(r"[^.!?…]+\?", reply or "")]
    question, wish, wishes = asked[-1][-120:] if asked else "", _missing(note, 1), note.wishes
    if question and wish and asks_for(reply, wish.kind):
        wishes = tuple(replace(w, asks=w.asks + 1, state="asked") if w is wish else w for w in wishes)
    lost, words = note.lost, fold(reply)
    if thread := _THREAD.search(words):
        lost = "found" if lost else "lost"
    return replace(note, wishes=wishes, question=question, unclear=note.unclear + asks_again(reply or ""), expect="", words=(), thought="", lost=lost,
                   excused=note.excused or asks_again(reply or "") or bool(thread and lost == "lost" or _EXCUSE.search(words)))


def asks_for(reply, kind):
    """Whether the question in a reply is for a missing piece of this kind. "Say it again?" and "And you?" are not."""
    if "?" not in reply or asks_again(reply):
        return False
    question = fold(" ".join(re.findall(r"[^.!…]+\?", reply)))
    return bool(re.search(r"\b(?:task\w*|melyik\w*|kie|kinek)\b" if kind == "bag" else r"\b(?:mi|mit|mire|ki|kit|kinek|kie|milyen\w*|melyik\w*|hova|ugye)\b", question))


def runs(note):
    """Whether a drawing may still be going on. Only a tool begins it, and mostly nobody tells when it is ready."""
    return any(wish.state == "running" for wish in note.wishes)


def _next_id(note):
    return max((wish.id for wish in note.wishes), default=0) + 1


def _fit(wishes):
    """The first MOST: unfinished ones before those that are over, then the freshest."""
    return tuple(sorted(wishes, key=lambda wish: (wish.state == "done", wish.state != "running" and wish.quiet))[:MOST])


# --- What the keeper has read out of the talk ----------------------------------------------------------------------------

def _text(value, most):
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def _texts(value, count, most):
    found = (_text(item, most) for item in value) if isinstance(value, list) else ()
    return tuple(item for item in found if item)[:count]


def _quoted(quote, talk):
    """Whether these really are words of the child, most of them: only then somebody has asked for something."""
    words, said = fold(quote).split(), set(fold(talk).split())
    return bool(words) and 2 * sum(word in said for word in words) >= len(words)


def _requests(quote):
    """Whether these words can ask for something: by their form, or as the short answer to a question ("Egy kutyásat!")."""
    words = fold(quote)
    return bool(_REQUEST.search(words)) or len(words.split()) <= 3


def _again(want, wishes):
    """One of these wishes under other words: all that is wanted in the shorter one is in the other."""
    words = _words(want)
    for wish in wishes:
        other = _words(wish if isinstance(wish, str) else wish.want)
        short, long = sorted((words, other), key=len)
        if short and all(_among(word, long) for word in short):
            return wish


def merge(note, answer, *, said, talk, asked="", repeated=False, thought=True):
    """The keeper's answer over the note it was asked about. said: what the child has said since that note, talk: all that the keeper has read of the child.
    asked: Robi's last reply. repeated: it was "say it again", already counted. thought: one may be voiced now.
    Raises ValueError when the answer cannot be used: then the old note stays."""
    if not isinstance(answer, dict) or not isinstance(answer.get("wishes"), list) or answer.get("heard") not in ("yes", "unclear", "aside"):
        raise ValueError("No note")
    old, wishes, heard, gone = {wish.id: wish for wish in note.wishes}, [], answer["heard"], []
    fresh = _next_id(note)
    for item in answer["wishes"] if heard != "aside" else ():  # A television wishes for nothing, and takes nothing away.
        if not isinstance(item, dict) or not (want := _text(item.get("want"), 80)):
            continue
        before = old.pop(item.get("id"), None) if type(item.get("id")) is int else None
        if before is None and (same := _again(want, old.values())):
            before = old.pop(same.id)
        now, clear = item.get("now") is True, heard == "yes" and item.get("clear") is not False
        quote = _text(item.get("asked"), 120)
        clear = clear and (before is not None or _requests(quote))
        if before is None:  # Only what was asked for, and nothing that was let go unless the child comes back to it.
            if not now or not _quoted(quote, talk) or _again(want, note.gone) and not any(_among(w, _words(said)) for w in _words(want)):
                continue
        quiet = 0 if now else before.quiet
        if before and before.sure and not (before.state == "running" and item.get("state") == "done"):  # The child has seen it.
            wishes.append(replace(before, want=want, quiet=quiet))
            continue
        if item.get("state") == "waived":
            gone.append(want)
            continue
        state = item.get("state") if item.get("state") in STATES else "open"
        why = _text(item.get("why"), 160) or (before.why if before else "")
        if state == "running" or state == "impossible" and not _REFUSED.search(fold(why)):  # Those that nothing but a tool knows.
            state = "open"
        over = state in ("done", "impossible")
        missing = "" if over else _text(item.get("missing"), 60)
        kind = item.get("kind") if missing and item.get("kind") in KINDS else "other" if missing else ""
        asks = max(before.asks if before and before.kind == kind else 0, int(state == "asked" and asks_for(asked, kind)))
        wishes.append(Wish(before.id if before else fresh, want, _texts(item.get("known"), 6, 40), missing, kind, _texts(item.get("doubt"), 4, 30),
                           state if over else "asked" if asks else "open", "" if state == "done" else why, asks,
                           quiet=quiet, offered=before.offered if before else False, waits=bool(before and before.waits and not over), shaky=not clear and (before is None or before.shaky) or bool(before and before.shaky and not now)))
        fresh += before is None
    wishes += [wish for wish in old.values() if wish.sure and wish.state in ("running", "impossible") or wish.state != "done" and (wish.waits or runs(note)) or heard == "aside"]
    unclear = {"yes": note.unclear if repeated else 0, "unclear": note.unclear + (not repeated), "aside": note.unclear}[heard]
    return replace(note, about=_text(answer.get("about"), 80) if heard == "yes" else note.about, wishes=_fit(wishes), unclear=unclear, aside=heard == "aside", others=OTHERS if heard == "aside" else max(0, note.others - 1),
                   excused=note.excused and (heard != "yes" or repeated),
                   expect=_text(answer.get("expect"), 40), words=_texts(answer.get("words"), WORDS, 30), gone=(*gone, *note.gone)[:MOST],
                   thought=_text(answer.get("thought"), 120) if thought and not unclear else "")


# --- What the talker reads -----------------------------------------------------------------------------------------------

def decide(note, wish):
    """What the rules make of a wish. The one that the last sentences were about: "act", "ask", "left" (asked already) or "check"
    (not certain). An older one: "offer", once and when nothing else is open, or "rest". Any: "next" (after the drawing that runs), "say" (cannot work), "wait" (begun) or "" (over)."""
    if wish.state in ("impossible", "running", "done"):
        return {"impossible": "say", "running": "wait", "done": ""}[wish.state]
    if wish.waits and not wish.missing:
        return "next"
    if wish.quiet > 0:
        busy = note.unclear or note.aside or runs(note) or any(w.quiet <= 0 and w.state in ("open", "asked") for w in note.wishes)
        return "rest" if busy or wish.offered else "offer"
    if wish.shaky:
        return "check"
    return "act" if not wish.missing else "left" if wish.asks else "ask"


def shown(note):
    """[(wish, decision)] of the freshest wishes that the talker reads about."""
    told = [(wish, how) for wish in active(note) if (how := decide(note, wish)) != "rest"]
    return sorted(told, key=lambda pair: pair[0].quiet)[:SHOWN]


_RULE = {
    "act": "Only if their words now ask for it or go on with it: do it at once and say in the same breath what you understood. If they talk of something else, leave it.",
    "ask": 'Still missing: {missing}. If their words now name it, also inside a correction, do it and ask nothing. If they go on with this wish without naming it, ask ONE '
           "short question for just this piece, naming what you already know. If they talk of something else, leave it.",
    "left": "Still missing: {missing}, and you have asked for it. If their words now name it, do it and ask nothing. If they give or correct another piece, say that you have it, and in "
            "one short sentence that only this is still needed. A different wish (\"Én ... akarok!\") does not replace this one: another child may have said it. If they talk of something else, leave it.",
    "check": "Not certain: never do it on this alone. If their words now ask for it, do it; if they seem to wait for it, ask once whether they want it.",
    "offer": 'They have gone on to something else: do not do it. If your reply leaves room, you may ask once at its end whether they still want it ("... is szerettél volna?").',
    "next": "They have asked for this, and it waits until the drawing before is on its bag. When their words show that it is there, such as joy or thanks for the picture, or they ask for "
            "this again, begin this one now with the tool, without a question, and say so; the tool knows whether it can. Until then you remember it: at most ask them to tell you when the other is there.",
    "say": "This cannot work now: {why}. If they want it, say so at once, before any question about details.",
    "wait": "You have begun this; nobody tells you when it is ready. Do not begin it again, and do not say that it is still being drawn: if they ask, look with the tool. It holds back no "
            "other wish: call the tool for that one, which knows whether it has to wait.",
}
_HEAD = ("What you hold of this talk from the sentences before (data, may be misheard). Their words now come first: a correction replaces that piece and starts nothing "
         "anew, something new is answered as usual, a wish they wave off is dropped, and a story they tell is listened to without a question. "
         "Before you change anything, never choose for them what they have not said, such as the picture or whose bag: ask one short question.")
_UNCLEAR = "Their words before were not understood. If these are unclear too, do not ask to hear them again, do not say that it is loud, and tell no joke or riddle instead: "
_HOLD = 'say what you hold as a guess to confirm: "{want}, ugye?"'
_EITHER = 'offer the two likeliest readings of what they said in one short question: "..., vagy ...?"'
_SORRY = "say once, in new words of your own, that you did not hear it well{lost}, and no more."
_LOST = ' or have lost the thread ("elvesztettem a fonalat")'
_SHORT = "you have already said that you did not understand, so not again; answer in a few words{about}."
_FOUND = 'You said that you had lost the thread. If it is clear again now, you may say "Na, felvettem a fonalat!".'
_ASIDE = "The sentence before was probably not meant for you (television, others talking). If this one is not either, ask nothing about it: a word or two is enough."
_OTHERS = ("People near you are talking to each other, and what was said just before was probably not meant for you. Their words now are meant for you if they speak to you, ask you something, wish for "
           f"something you can do, or answer what you have just asked, also in the middle of other talk: then reply as usual, only to that part. If nothing in them is, reply with {QUIET_MARK} alone, "
           "no word, no emoji and no tool: you stay quiet and go on listening. In doubt, reply as usual.")
_THOUGHT = "A thought of your own (data): {thought!r}. Say it at the end of your reply only if it fits and helps them; else leave it."

_BESIDE = ("While you were thinking about the sentence before, somebody also said (data, uncertain, may be a piece or meant for others): {words}. You have not answered that. If it "
           "fits their words now, such as a correction or a piece that was missing, use it and do not ask for it again. If their words now do not go on with it, leave it. Never begin or "
           "change anything because of it alone.")


def _instead(note):
    """What to do in place of a second "say it again"."""
    if wish := next((wish for wish, how in shown(note) if how in ("act", "ask", "left", "check")), None):
        return (_EITHER if note.unclear > 1 else _HOLD.format(want=wish.want)) + "."
    if note.excused:
        return _SHORT.format(about=f", or stay with what you talked of: {note.about}" if note.about else "")
    return _SORRY.format(lost="" if note.lost else _LOST)


def block(note, beside=(), named=False):
    """The lines for the moment layer, "" when nothing is open or doubtful. beside: words overheard while Robi was thinking.
    named: they say his name now, so silence is no answer."""
    lines = []
    for wish, how in shown(note):
        known = f"; known: {', '.join(wish.known)}" if wish.known else ""
        doubt = f"; perhaps misheard: {', '.join(wish.doubt)}" if wish.doubt else ""
        failed = f" The last try failed: {wish.why}. If that names another way, such as drawing it, offer that." if wish.why and wish.state != "impossible" and how != "next" else ""
        name = {"check": "Perhaps they want", "offer": "Earlier they wanted"}.get(how, "They want")
        lines.append(f"- {name}: {wish.want}{known}{doubt}.{failed} " + _RULE[how].format(missing=wish.missing, why=wish.why or "it was refused"))
    if note.others and not named:
        lines.append(f"- {_OTHERS}")
    elif note.aside:
        lines.append(f"- {_ASIDE}")
    elif note.unclear:
        lines.append(f"- {_UNCLEAR}{_instead(note)}")
    elif note.lost == "lost":
        lines.append(f"- {_FOUND}")
    if beside:
        lines.append("- " + _BESIDE.format(words=", then ".join(f"\"{words}\"" for words in beside)))
    if note.thought:
        lines.append("- " + _THOUGHT.format(thought=note.thought))
    return "\n".join(["<thread>", _HEAD, *lines, "</thread>"]) if lines else ""


# --- The end of a turn ---------------------------------------------------------------------------------------------------

def settled(note, text):
    """Robi has asked for the missing piece. "answer": it stands at the end of these words. "part": they only name what is known already, so it may still come. Else ""."""
    wish = _missing(note)
    if not note.question or not wish or not wish.asks:
        return ""
    said = fold(text).split()
    if not said or len(said) > 6:
        return ""
    for word in map(fold, note.words):
        count = len(word.split())
        end = " ".join(said[-count:])
        if len(word) > 2 and len(said) >= count and end.startswith(word) and len(end) <= len(word) + 6:  # "kutya": "kutyát", "kutyásat"
            return "answer"
    content, known = _words(text), _words(wish.want, *wish.known)
    names_bag = wish.kind != "bag" and any(word.startswith("task") for word in said)
    return "part" if wish.kind in ("object", "bag") and (content or names_bag) and all(_among(word, known) for word in content) else ""
