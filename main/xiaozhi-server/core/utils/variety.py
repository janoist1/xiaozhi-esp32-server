"""One rule against repetition for the model's replies, read from the dialogue itself. The server's own lines follow core/kids/lines.py."""
import json
import re

_REPLIES = 4
_OPENING = 3  # words
_BESIDE_DRAWING = ("Tessék!", "Íme!")  # Not "Kész is van!": after it the model often drew first and spoke only in a second call, over a second later.


def _content(message):
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else ""


def _drew(turn):
    """Whether the board tool drew something in this turn."""
    for message in turn:
        for call in getattr(message, "tool_calls", None) or ():
            called = call.get("function", {}) if isinstance(call, dict) else {}
            if called.get("name") == "board_show" and '"draw"' in str(called.get("arguments", "")).replace("\\", ""):
                return True
    return False


# The model takes the example turns before the talk for an earlier meeting, and a newcomer heard "De jó, hogy újra itt vagy".
_HELLO = re.compile(r"\b(?:szi(?:a|asztok|ó)|szerusz|szervusz|hell[oó]|hali|jó (?:reggelt|napot|estét))\b", re.IGNORECASE)
FIRST = 'These are the first words of a new talk; nothing above them was said by this person. Greet without "újra", "megint" or "ismét", unless they say that you have met.'


def _first(text):
    return next(iter(re.findall(r"\w+", text.casefold())), "")


def introduces(text):
    return bool(re.search(r"\b(?:Mikrobi|Robi) vagyok\b", text or ""))


def note(dialogue, met=False, first=False):
    """A few words for the dynamic end of the prompt, or "". dialogue: the messages, the user's present one last or followed by tool calls.
    met: the server's own line has introduced the robot already. first: no turn went before, not even one that the server answered."""
    turns = []
    for message in dialogue:
        if getattr(message, "is_temporary", False):  # Built-in examples and reminders: nobody said them.
            continue
        if message.role == "user":
            turns.append([])
        elif turns:
            turns[-1].append(message)
    if first and not met and len(turns) == 1 and not turns[0] and _HELLO.search(_content(next(m for m in reversed(dialogue) if m.role == "user"))):
        return FIRST
    met = met or any(introduces(_content(m)) for turn in turns for m in turn if m.role == "assistant")
    once = "You have said your own name already: do not introduce yourself again, not even to somebody new." if met else ""
    openings = []
    for turn in turns[:-1][-_REPLIES:]:
        said = next((words for m in turn if m.role == "assistant" and (words := [w for w in _content(m).split() if any(map(str.isalnum, w))])), None)
        if said:
            openings.append(" ".join(said[:_OPENING])[:40])
    if not openings:
        return once
    text = f"Your last replies began (data): {json.dumps(openings, ensure_ascii=False)}. Begin differently, and repeat no sentence of yours word for word."
    rounds = 0
    for turn in reversed(turns[:-1]):
        if not _drew(turn):
            break
        rounds += 1
    if rounds >= 2:
        used = set(map(_first, openings))
        fresh = " or ".join(f'"{words}"' for words in _BESIDE_DRAWING if _first(words) not in used)
        text += (f" You have just made {rounds} drawings in a row. If this is one more, say at most a few words, {f'such as {fresh}, ' if fresh else ''}"
                 "or one remark about the picture; no announcement.")
    return f"{text} {once}".strip()
