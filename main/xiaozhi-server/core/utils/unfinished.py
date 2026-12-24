"""When it is uncertain whether the child has finished, the reply is only a few words: a short interruption costs little, a long one the whole story.

The doubt is read from the words, with the same judgement that ends the turn (core/providers/asr/turn_end.py), so nothing has to be carried over
from the recogniser. Games, lessons and tales have their own patience and get no hint."""
from core.kids import state
from core.providers.asr import turn_end
from core.utils import humor

TELLS_FROM = 4  # words: "Rajzolni szeretek." is an answer, and a shy child needs the next question

CUT = ("The user's last sentence is probably cut off: they were still talking. Say two to five words that let them go on, for example \"Igen? Mondd csak!\" or "
       "\"És mi történt?\". Do not guess the rest, no new topic, no advice. If it is clearly a request, do it as usual.")
TELLING = ("The user is telling something and may not have finished. If more seems to come, only show in a few words that you listen, at most with a tiny "
           "\"És aztán?\". If the story or thought is complete, give it your real reaction. No new topic, no advice.")
GOES_ON = "Their sentence before was cut off, and this may be the rest of it: take the two as one."


def doubt(text):
    """"cut", "telling" or ""."""
    text = humor._transcript(text) or ""  # Without the name of the voice.
    kind = turn_end.classify(text)
    if kind == "incomplete":
        return "cut"
    return "telling" if kind == "complete" and len(text.split()) >= TELLS_FROM and turn_end.tells(text) else ""


def note(conn, dialogue):
    """A few words for the dynamic end of the prompt, or "". Only reads."""
    if state.open_game(conn) or getattr(conn, "lesson", None) or getattr(conn, "story_active", False) or getattr(conn, "kids_question", None):
        return ""
    said = [m for m in dialogue if not getattr(m, "is_temporary", False) and m.role in ("user", "assistant", "tool")]
    if not said or said[-1].role != "user" or not isinstance(getattr(said[-1], "content", None), str):  # Behind a tool the model tells its result.
        return ""
    now = {"cut": CUT, "telling": TELLING}.get(doubt(said[-1].content), "")
    before = next((m for m in reversed(said[:-1]) if m.role == "user"), None)
    if before is not None and isinstance(getattr(before, "content", None), str) and doubt(before.content) == "cut":
        return f"{GOES_ON} {now}".strip()
    return now
