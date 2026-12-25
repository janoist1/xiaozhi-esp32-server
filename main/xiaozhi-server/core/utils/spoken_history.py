"""ai-robot: after an abort, the LLM history keeps only what the robot actually said.

The LLM writes a whole story in seconds, the device plays it for minutes. A reply is put into
conn.dialogue as soon as it is generated, so after a barge-in the history held the full story and
the LLM later claimed it had finished it. Here the sentences that really went out (the
sentence_start messages, sent in step with the audio) are tracked per turn; on abort the turn's
assistant text is cut back to them and gets INTERRUPTED at the end.

Matching is sequential and tolerant: spoken segments are looked up in the folded (lowercase,
no accents, letters/digits only) text of the turn's assistant messages, in order. Segments that
are not in the history (thinking fillers) are skipped. Tool-call and tool messages are kept.
"""

import time

from core.utils.stop_phrases import fold

INTERRUPTED = "[félbeszakítva]"
_OPENING = 16  # letters: more than "Jó!" or "Rendben!", which a preamble may say too


def _compact(text):
    return "".join(fold(text or "").split())


def spoken(conn, text):
    """Called for every sentence_start sent to the device."""
    if not text:
        return
    sid = getattr(conn, "sentence_id", None)
    turn = getattr(conn, "_spoken_turn", None)
    if turn is None or turn["sid"] != sid:
        turn = conn._spoken_turn = {"sid": sid, "texts": []}
    turn["texts"].append(text.strip())


def spoken_texts(conn, sid):
    turn = getattr(conn, "_spoken_turn", None)
    return list(turn["texts"]) if turn and turn["sid"] == sid else []


def began(conn, sid, text):
    """Whether the start of text went out in this turn, perhaps after a filler or a preamble, even inside the same segment."""
    return _compact(text)[:_OPENING] in _compact(" ".join(spoken_texts(conn, sid)))


def finished(conn, sid):
    """Called when the last audio of turn sid was played: conn.heard_reply is what was said, and when."""
    if getattr(conn, "broken_speech", None) == sid:  # The voice failed inside a sentence: its caption went out, but not all of its words.
        conn.heard_reply = None
        return
    if not getattr(conn, "client_abort", False):
        said = " ".join(spoken_texts(conn, sid))
        if (getattr(conn, "heard_reply", None) or ())[:2] == (sid, said):
            return  # A wake word without a reply ends the old turn again. That makes an old question no newer.
        conn.heard_reply = (sid, said, time.monotonic())


def heard_last(conn, sid, text, seconds):
    """Whether text ended the reply of turn sid, which was heard to its end just now, with nothing between it and the current turn."""
    heard, said, at = getattr(conn, "heard_reply", None) or (None, "", 0)
    return (heard == sid == getattr(conn, "previous_sentence_id", None) and _compact(said).endswith(_compact(text))
            and time.monotonic() - at <= seconds)


def captions(conn):
    """The robot's last words so far, whether the model or the server chose them, "" before the first ones."""
    turn = getattr(conn, "_spoken_turn", None) or {"texts": ()}
    return " ".join(text if text.endswith((",", ".", "!", "?", "…", ":", ";")) else f"{text}." for text in turn["texts"])  # Captions lose their full stops.


def last_reply(conn):
    """What the robot said last, also when the server answered without the model: "" before its first words, None when it was not heard to its end
    or another turn went by without a word."""
    if (turn := getattr(conn, "_spoken_turn", None)) is None:
        return ""
    heard, said, _ = getattr(conn, "heard_reply", None) or (None, "", 0)
    if heard != turn["sid"] or heard != getattr(conn, "previous_sentence_id", None) or said != " ".join(turn["texts"]):
        return None
    return captions(conn)


def on_abort(conn):
    """Called from handleAbortMessage, before the speaking state is cleared."""
    conn.heard_reply = None
    sid = getattr(conn, "sentence_id", None)
    if sid is None:
        return
    conn._spoken_aborted_sid = sid
    if getattr(conn, "client_is_speaking", False):
        truncate(conn, sid)


def after_put(conn, sid, unfinished=False):
    """Called after a reply of turn `sid` is put into the dialogue: an abort may have come first. unfinished: the model was still
    writing, so the reply was cut even when all of it so far was heard."""
    if sid is not None and getattr(conn, "_spoken_aborted_sid", None) == sid:
        truncate(conn, sid)
        if unfinished and (replies := _turn_replies(conn.dialogue)) and not replies[-1].content.rstrip().endswith(INTERRUPTED):
            replies[-1].content = f"{replies[-1].content.rstrip()} {INTERRUPTED}"


def _turn_replies(dialogue):
    """The assistant text messages after the last user message (the current turn)."""
    messages = dialogue.dialogue
    start = 0
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].role == "user":
            start = i + 1
            break
    return [m for m in messages[start:]
            if m.role == "assistant" and m.tool_calls is None and isinstance(m.content, str)]


def truncate(conn, sid):
    if getattr(conn, "_playback_only_sid", None) == sid:
        return  # This turn has no dialogue entry. The last replies belong to an earlier turn.
    dialogue = getattr(conn, "dialogue", None)
    if dialogue is None:
        return
    replies = [m for m in _turn_replies(dialogue) if not m.content.rstrip().endswith(INTERRUPTED)]
    if not replies:
        return
    folded = [_compact(m.content) for m in replies]
    assigned = [[] for _ in replies]
    positions = [0] * len(replies)
    current = 0
    for text in spoken_texts(conn, sid):
        needle = _compact(text)
        if not needle:
            continue
        for i in range(current, len(replies)):
            at = folded[i].find(needle, positions[i] if i == current else 0)
            if at >= 0:
                current = i
                assigned[i].append(text)
                positions[i] = at + len(needle)
                break
    for i, message in enumerate(replies):
        if positions[i] >= len(folded[i]):
            continue  # played to the end (or nothing to say, e.g. only an emoji)
        said = " ".join(assigned[i]).strip()
        message.content = f"{said} {INTERRUPTED}" if said else INTERRUPTED
