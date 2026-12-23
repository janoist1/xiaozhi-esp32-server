"""Sentences whose digits only the robot may get: the sign-in number of the family portal (core/portal/voice.py).

The turn's own ID says so. The voice code cuts a sentence into segments and hands them through several threads; the ID goes with every piece,
and nothing has to be registered or cleaned up. Only the voice service and the message to the robot get the text as it is."""
import re
import uuid

_MARK = "private-"


def new_sid():
    return _MARK + uuid.uuid4().hex


def private(sid):
    return isinstance(sid, str) and sid.startswith(_MARK)


def clean(sid, text):
    """The text for logs, records and memories."""
    return re.sub(r"\d(?:[\d\s,.]*\d)?", "…", text) if private(sid) and isinstance(text, str) else text


def cause(sid, exc):
    """An error for the log. A service may repeat what it was asked to say."""
    return type(exc).__name__ if private(sid) else exc
