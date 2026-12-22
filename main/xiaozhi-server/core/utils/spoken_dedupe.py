"""ai-robot: drop the sentences of a tool's spoken reply that the model already said before the tool call.

A tool answering with Action.RESPONSE speaks its `response` after the model's streamed text. When the model
greets before the call and repeats the greeting in the tool's `reply` ("Szia, Peti! Én Mikrobi vagyok..."),
the robot said it twice. Sentences are compared without case, punctuation, emojis or extra spaces.
"""

import re
import unicodedata

MIN_WORDS = 3
_SENTENCE = re.compile(r"[^.!?…]+[.!?…]*")


def _norm(text):
    text = unicodedata.normalize("NFC", text or "").lower()
    text = "".join(c if (c.isalnum() or c.isspace()) else " " for c in text)
    return " ".join(text.split())


def unspoken_part(text, streamed):
    """`text` without the sentences already in `streamed`; "" when everything was said already."""
    if not text or not streamed:
        return text or ""
    said = _norm(streamed)
    if not said:
        return text
    whole = {_norm(s) for s in _SENTENCE.findall(streamed)}
    said = f" {said} "

    def repeated(sentence):
        n = _norm(sentence)
        # A short sentence ("Kész.") counts only as a whole streamed sentence, not as words inside a longer one.
        return n in whole or (len(n.split()) >= MIN_WORDS and f" {n} " in said)

    keep = [s for s in _SENTENCE.findall(text) if _norm(s) and not repeated(s)]
    return " ".join(s.strip() for s in keep)
