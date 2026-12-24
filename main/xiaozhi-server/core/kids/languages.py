"""English and German words for Hungarian children: three words or sentences a round, then a question about each.

The robot says the foreign part; the child answers in Hungarian or by position, because the recogniser hears Hungarian only.
Repeating aloud is an invitation and is never judged. A round lives in conn.active_riddle like the spoken games."""
import logging
import random
import re
import time
from dataclasses import dataclass, field, replace

from core import kids
from core.agent_policy import allowed
from core.kids import games, library, listener as who, played, quiz, wish
from core.kids.lines import of as lines_of
from core.learning import phrases
from core.utils import humor, spoken_history
from core.utils.stop_phrases import fold
from plugins_func.functions import family_core

log = logging.getLogger(__name__)
KIND = "language"
_ASK_LANGUAGE = "Angolul vagy németül tanuljunk?"
_REVERSED = ("10-13", "14-16")  # These also pick the foreign word by position.
_NAMES = {"en": re.compile(r"\b(?:angol(?:ul|t|ra|os(?:at)?|oz\w*)?|englisch|english)\b"), "de": re.compile(r"\b(?:nemet(?:ul|et|re|ez\w*)?|deutsch)\b")}
_ANY = re.compile(r"\b(?:(?:idegen ?)?nyelv(?:et|eket|ul)|idegen szavakat)\b")
_ASK = frozenset("tanuljunk tanulni tanulhatnank tanulhatunk tanulnal tanits tanitanal gyakoroljunk gyakorolni jatsszunk kerek kerunk johet angolozzunk "
                 "nemetezzunk angolozni nemetezni".split())
_FILLERS = _ASK | frozenset("a az egy egyet nehany par meg most akkor inkabb na jo gyere hat velem veled egyutt szeretnek szeretnenk akarok akarunk engem minket "
                            "nekem kicsit uj szot szavakat szavakra szo kifejezest mondatot mondatokat legyen is ujra robi mikrobi ma".split())

_MORE = frozenset("harom harmat haromhoz tanuljunk tanulhatunk".split())
_SCHOOL = re.compile(r"\b(?:hazi|lecke|dolgozat|temazaro|feladat|nyelvtan|iskola|suli|ora)\w*")


@dataclass(frozen=True)
class Choose(games.Live):
    """The robot has asked which language."""
    @property
    def item(self):
        return dict(id=KIND, lang="")


@dataclass(frozen=True)
class Round(games.Live):
    lesson: dict = field(default_factory=dict, repr=False)
    order: tuple = ()       # which word is asked when
    at: int = 0
    right: int = 0
    asked: quiz.Quiz | None = field(default=None, repr=False)

    kind = KIND

    @property
    def item(self):
        return self.lesson

    @property
    def word(self):
        return self.lesson["words"][self.order[self.at]]

    @property
    def backwards(self):
        return self.asked.item["answer"] == self.word["say"]


# --- What was asked for --------------------------------------------------------------------------------------------------

def _named(words):
    """(language or "", the words without its name)"""
    for lang, name in _NAMES.items():
        if name.search(words):
            return lang, name.sub(" ", words)
    return "", words


def requested(text):
    """"language:en" for "tanuljunk angolul", "language" when none is named, None for anything else, also for homework."""
    words = wish.short(humor.request_words(humor._transcript(text)))
    lang, rest = _named(words)
    if not lang:
        rest, count = _ANY.subn(" ", words)
        if not count:
            return None
    if not set(words.split()) & _ASK or not set(rest.split()) <= _FILLERS:
        return None
    return f"{KIND}:{lang}" if lang else KIND


def undecided(conn, text):
    """"Kérlek szépen, tanuljunk angolul!": a wish to learn a language in other words than requested() knows. The learning mode would take it;
    the model chooses better between a round and a lesson. School work stays a lesson."""
    text = humor._transcript(text)
    return bool(_named(humor.request_words(text))[0] and phrases.starts(text) and not requested(text) and not _SCHOOL.search(phrases._spoken(text))
                and getattr(conn, "lesson", None) is None and speakable(conn))


def _switch(text):
    """The language in "Angolul!", "Inkább a németet.", or ""."""
    lang, rest = _named(humor.request_words(humor._transcript(text)))
    return lang if lang and set(rest.split()) <= _FILLERS else ""


_BARE = re.compile(r"\b(?:angolul|nemetul)\b|\blegyen (?:\w+ ){0,2}angol(?:os)?\b")  # "legyen német" sounds like "nemet".
_OPEN_QUESTION = re.compile(  # The whole question: not "Mit szeretnél a születésnapodra?".
    r"(?:(?:na|jo|szia|akkor|most|es|szoval|hat|ma) )*(?:mit (?:szeretnel|szeretnetek|csinaljunk|jatsszunk|tanuljunk)(?: (?:most|ma|inkabb|velem|egyutt|jatszani|csinalni|tanulni))*"
    r"|mihez (?:van|lenne) (?:most |ma )?kedved(?: most| ma)?|miben segit\w*(?: (?:most|ma|neked))*|(?:(?:angolul|nemetul|vagy) ){1,3}tanuljunk)")


def bare(conn, text):
    """"language:en" for "Angolul!" or "Angolul szeretnék!", when nothing is open that it could belong to; else the model decides."""
    lang = "" if "?" in text or not _BARE.search(fold(text)) else _switch(text)
    return f"{KIND}:{lang}" if lang and fits(conn) else None


def idle(conn):
    """Whether nothing is open that a word or two could belong to. A finished game has only offered another round."""
    from core.kids import state

    game, question = (getattr(conn, name, None) for name in ("active_riddle", "kids_question"))
    return not (getattr(conn, "lesson", None) or getattr(conn, "story_active", False) or game and not game.expired and not state.finished(game)
                or question and not question.expired)


def fits(conn, kind=""):
    """Whether the bare name of a mode is a wish now: as the first words, or after a question that leaves the choice open or names the mode.
    After anything else ("Mit játszottatok az oviban?", "Mesélj, mi volt ma!") it may be an answer."""
    if not idle(conn) or (said := spoken_history.last_reply(conn)) is None:
        return False
    if not said:  # A new connection. The conversation may go on from before.
        messages = getattr(getattr(conn, "dialogue", None), "dialogue", ())
        said = next((m.content for m in reversed(messages) if m.role == "assistant" and isinstance(m.content, str) and m.content
                     and not getattr(m, "is_temporary", False)), "")
    if not (asked := re.findall(r"[^.!?…]*\?", said)):
        return not said or not getattr(conn, "turn_count", 0)  # A greeting.
    return bool(_OPEN_QUESTION.fullmatch(last := fold(asked[-1]))) or bool(kind) and wish.names(last, kind)


def is_request(wanted):
    return wanted.partition(":")[0] == KIND


def speakable(conn):
    """Whether the robot's present voice can pronounce another language. Without it the ordinary lesson takes over."""
    check = getattr(getattr(conn, "tts", None), "speaks_foreign", None)
    try:
        return bool(check and check())
    except Exception as exc:
        log.warning("Voice check failed (%s)", type(exc).__name__)
        return False


# --- The child's language ------------------------------------------------------------------------------------------------

def _member(services, listener):
    key = family_core._key(listener.name)
    return next((m for m in services.family.members(listener.household) if family_core._key(m["name"]) == key), None)


def _profile_allowed(conn, listener):
    return listener.certain and listener.named and listener.household and allowed(conn, "server_plugin", "family_memory")


def resolve(conn, services, wanted, listener):
    """Fill in the language this child chose before."""
    if ":" in wanted:
        return wanted
    lang = None if who.changes(conn, listener) else getattr(conn, "kids_language", None)
    if _profile_allowed(conn, listener):
        stored = (_member(services, listener) or {}).get(family_core.LANGUAGE)
        lang = stored if stored in library.languages() else None
    return f"{wanted}:{lang}" if lang else wanted


def save(conn, services, wanted, listener):
    """Remember the language for this conversation, and with the profile of a child we know for sure."""
    lang = wanted.partition(":")[2]
    if not lang:
        return
    conn.kids_language = lang
    if not _profile_allowed(conn, listener) or listener.person.relayed:
        return
    try:
        member = _member(services, listener)
        if (member or listener.profile) and (member or {}).get(family_core.LANGUAGE) != lang:  # Not a stranger who only plays.
            if not services.family.set_language(listener.household, listener.name, lang):
                log.warning("Language not saved: the family store refused the entry")
    except Exception as exc:
        log.warning("Language not saved (%s)", type(exc).__name__)


# --- A round ---------------------------------------------------------------------------------------------------------------

def start(conn, request, *, rng=random):
    """(move, PickCommit) for a games.Request."""
    band, lang = request.band or kids.band_for(None), request.wanted.partition(":")[2]
    if not lang:
        return humor.RiddleMove("game_menu", _ASK_LANGUAGE, Choose(band=band)), None
    lesson, remember = played.draw(conn, KIND, [r for r in library.active(KIND) if r["lang"] == lang and r["band"] == band["id"]], rng=rng)
    if not lesson:
        return humor.RiddleMove("game_menu", "Ehhez most nincs hozzád való anyagom. Kérsz egy találós kérdést?", games.Offer()), None
    order = list(range(len(lesson["words"])))
    rng.shuffle(order)
    game = _ask(Round(band=band, lines=lines_of(conn), lesson=lesson, order=tuple(order)), rng)

    def activate():
        conn.last_humor, conn.story_active = None, False
        now = time.monotonic()
        conn.active_riddle = replace(game, started=now, asked=replace(game.asked, started=now))
    return humor.RiddleMove("game", f"{_teach(game)} {_question(game)}", game), humor.PickCommit(activate, remember, lesson)


def _ask(game, rng):
    """The question about the current word. Older children get the middle one the other way round."""
    words, word = game.lesson["words"], game.word
    given, wanted = ("means", "say") if game.at == 1 and game.lesson["band"] in _REVERSED else ("say", "means")
    options = [w[wanted] for w in words]
    rng.shuffle(options)
    item = dict(id=game.lesson["id"], question=word[given], answer=word[wanted], accept=word["accept"] if wanted == "means" else [], explanation="")
    # Its texts are not used here, so it keeps lines of its own.
    return replace(game, asked=quiz.Quiz(item, tuple(options), time.monotonic(), streak=game.asked.streak if game.asked else 0), unclear=0)


def _pair(word, band):
    text = word["say"]
    if plural := word.get("plural"):
        text += f", {'ha több van,' if band == '4-6' else 'többes számban'} {plural}"
    return f"{text}, azaz {_inside(word['means'])}"


def _inside(meaning):
    return meaning[:1].lower() + meaning[1:]


def _teach(game):
    lesson = game.lesson
    name = library.languages()[lesson["lang"]]["name"]
    # Few sentences: each one is a request to the speech service.
    return (f"Három új {name} {lesson['kind']} jön, a téma: {lesson['topic']}! {'. '.join(_pair(w, lesson['band']) for w in lesson['words'])}. "
            f"{game.lines.say('lang.repeat')} {', '.join(w['say'] for w in lesson['words'])}!")


def _options(game):
    """By position whenever the choices are foreign or whole sentences."""
    left = [o for i, o in enumerate(game.asked.options) if i != game.asked.gone]
    if not game.backwards:
        left = [_inside(o) for o in left]
        if game.lesson["kind"] not in ("mondat", "szólás"):
            text = f"{', '.join(left[:-1])} vagy {left[-1]}?"
            return text[0].upper() + text[1:]
    return ", ".join(f"{n} {o}" for n, o in zip(("Az első", "a második", "a harmadik"), left)) + "."


def _question(game):
    given = game.asked.item["question"]
    return (f"Melyik jelenti azt, hogy {_inside(given)}? " if game.backwards else f"Mit jelent az, hogy {given}? ") + _options(game)


def _next(game, lead, rng):
    """After an answer: the next word, or the end of the round."""
    lead = f"{lead} {_pair(game.word, game.lesson['band'])}."
    if game.at + 1 < len(game.order):
        game = _ask(replace(game, at=game.at + 1), rng)
        return f"{lead} {_question(game)}", game
    count = {0: "Ezeket majd még gyakoroljuk!", 1: "Egyet már tudsz a háromból!", 2: "Kettőt már tudsz a háromból!"}.get(game.right, "Mind a hármat tudod, szuper!")
    return f"{lead} {count} {game.lines.say('lang.more')}", replace(game, over=True)


def reminder(game):
    return lambda: _options(game)


def route(game, transcript, *, rng=random):
    """One move in a round, or the reply to "Angolul vagy németül?". "ordinary" ends it. No I/O or state changes."""
    move, text = humor.RiddleMove, humor._transcript(transcript)
    lang = _switch(text)
    if lang and (isinstance(game, Choose) or lang != game.lesson["lang"]):
        return move("game", game=games.Request(wanted=f"{KIND}:{lang}"))
    said = set(" ".join(re.sub(r"\b(?:koszonom|koszi)\b", "", humor.request_words(text)).split()).split())
    if said & quiz._NO and said <= quiz._NO | quiz._TURN_FILLERS and (isinstance(game, Choose) or game.over):
        return move("game_end", game.lines.say("game.end") if game.kind else "Rendben, akkor máskor tanulunk.")
    if isinstance(game, Choose):
        return move("ordinary")
    if game.over:
        if quiz.agrees(said, _MORE | {"szo", "szot"}) or said == {"meg"} or quiz.goes_on(text, _MORE):
            return move("game", game=games.again(game))
        return move("ordinary")
    if humor._REPEAT.fullmatch(humor.request_words(text)):
        return move("game_repeat", (_teach(game) + " " if game.at == 0 and game.asked.gone is None else "") + _question(game), game)
    step = quiz.route(replace(game.asked, unclear=game.unclear >= games.MAX_UNCLEAR), text)
    say = game.lines.say
    if step.action == "quiz_right":
        text, after = _next(replace(game, right=game.right + 1, asked=step.game), quiz.praise(replace(step.game, lines=game.lines)), rng)
        return move("game_right", text, after)
    if step.action == "quiz_reveal":
        text, after = _next(replace(game, asked=step.game), say("quiz.giveup" if game.asked.gone is None else "quiz.out"), rng)
        return move("game_missed", text, after)
    if step.action == "quiz_wrong":
        game = replace(game, asked=step.game, unclear=0)
        return move("game_wrong", f"{say('quiz.wrong')} {_options(game)}", game)
    if step.action == "quiz_unclear":  # Without talk it was understood: the choice that was tried before.
        return move("game_unclear", f"{say('quiz.unclear' if step.talk else 'quiz.tried')} {_options(game)}", replace(game, unclear=game.unclear + 1), step.talk)
    if step.action == "quiz_wait":
        return move("game_wait", say("game.wait"), game)
    if step.action == "quiz_end":
        return move("game_end", say("game.end"))
    return step  # Another mode, or an ordinary turn.


def speech(game):
    """(locale, phrases) of a round, for the pronunciation."""
    if not isinstance(game, Round):
        return None
    phrases = [p for w in game.lesson["words"] for p in (w["say"], w.get("plural")) if p]
    return library.languages()[game.lesson["lang"]]["locale"], tuple(phrases)


def ops(game):
    """The open question, never its answer; at the end all three."""
    title = f"{library.languages()[game.lesson['lang']]['name'].capitalize()}: {game.lesson['topic']}"
    head = [{"op": "clear"}, {"op": "text", "id": "title", "text": title}]
    if game.over:
        rows = [f"**{w['say']}**{' (' + w['plural'] + ')' if w.get('plural') else ''}: {_inside(w['means'])}" for w in game.lesson["words"]]
        return head + [{"op": "markdown", "id": f"word{i}", "text": row} for i, row in enumerate(rows, 1)]
    return head + [{"op": "quiz", "id": "question", "question": _question(game).partition("?")[0] + "?", "choices": list(game.asked.options)}]
