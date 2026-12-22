"""Which parts of a reply are in another language, so that a multilingual voice pronounces them properly.

The text itself stays plain: captions, history and other engines never see a mark. The caller sets
conn.foreign_speech = (sentence_id, locale, phrases) before it publishes the reply."""
import re


def multilingual(voice):
    """Only voices known to switch language within one request. Measured: en-US-AndrewMultilingualNeural."""
    return "Multilingual" in (voice or "")


def of_turn(conn, sentence_id, text):
    """(locale, phrases) when this segment contains one of the turn's foreign phrases, else None."""
    speech = getattr(conn, "foreign_speech", None)
    if not speech or sentence_id is None or speech[0] != sentence_id:
        return None
    found = tuple(p for p in speech[2] if _pattern((p,)).search(text))
    return (speech[1], found) if found else None


def _pattern(phrases):
    # Exact case: "a hat" and "Hat" must not turn into each other. Longest first.
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in sorted(phrases, key=len, reverse=True)) + r")(?!\w)")


def split(text, foreign, base):
    """[(locale, chunk)] in order. Bare punctuation stays with the chunk before it, so its pause is kept."""
    locale, phrases = foreign
    parts, at = [], 0
    for m in _pattern(phrases).finditer(text):
        parts += [(base, text[at:m.start()]), (locale, m.group())]
        at = m.end()
    parts.append((base, text[at:]))
    result = []
    for lang, chunk in parts:
        if re.search(r"\w", chunk):
            result.append((lang, chunk))
        elif result:
            result[-1] = (result[-1][0], result[-1][1] + chunk)
    return result
