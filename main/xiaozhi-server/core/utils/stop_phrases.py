"""ai-robot: spot stop phrases said over the robot's own speech (server-side barge-in).

Pure text logic, no I/O. The microphone stream during playback still carries an echo of the
robot's voice, which Azure transcribes too, often in the same transcript as the child's words.
A stop phrase therefore counts only when the robot is not saying it itself: it is missing from
the recently sent TTS text, also as the start of longer words ("csend" in "csendes"). In a
partial transcript the last word may be cut ("ez reggeli csend" becomes "csendes" a moment
later), so a phrase at the very end of a partial counts only when the next partial still ends
with it or carries on after it. is_echo() tells whether a transcript is mostly the robot's own
sentence (for logs and metrics).
"""

import re
import unicodedata
from collections import deque

DEFAULT_STOP_PHRASES = (
    "figyelj robi", "figyelj mikrobi", "mikrobi", "robi",
    "állj", "állj meg", "álljál meg", "elég", "elég lesz", "hagyd abba", "fejezd be",
    "stop", "várj", "várjál",
)
# Not "csend"/"csönd": stories say "csendes", "csendben" all the time, and the echo of those came
# back from Azure as "csend" (2026-12-20, two false stops in one test).

# A transcript at least this much made of words the robot just said is its own echo.
ECHO_WORD_SHARE = 0.6


def fold(text: str) -> str:
    """Lowercase, no accents, words separated by single spaces."""
    text = "".join(c for c in unicodedata.normalize("NFD", text or "") if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


class StopSpotter:
    def __init__(self, phrases=None, tts_window=4):
        phrases = phrases or DEFAULT_STOP_PHRASES
        # Longest first, so "figyelj robi" is reported instead of "robi".
        self.phrases = sorted({fold(p) for p in phrases if fold(p)}, key=len, reverse=True)
        self.spoken = deque(maxlen=tts_window)
        self._tail = None  # phrase that ended the previous partial, waiting for confirmation

    def add_spoken(self, text: str):
        folded = fold(text)
        if folded:
            self.spoken.append(folded)

    def clear(self):
        self.spoken.clear()
        self._tail = None

    def _spoken_text(self) -> str:
        return " " + " ".join(self.spoken) + " "

    def is_echo(self, folded: str) -> bool:
        words = folded.split()
        if len(words) < 3:
            return False
        spoken_words = set(self._spoken_text().split())
        return sum(w in spoken_words for w in words) / len(words) >= ECHO_WORD_SHARE

    def _said_by_robot(self, phrase: str, spoken: str) -> bool:
        """The phrase, or longer words starting with its words, is in the recent TTS text."""
        pattern = " " + " ".join(re.escape(w) + "[a-z0-9]*" for w in phrase.split()) + " "
        return re.search(pattern, spoken) is not None

    def match(self, transcript: str, final: bool = True):
        """The stop phrase in this transcript, or None (also None for the robot's own words)."""
        folded = fold(transcript)
        tail, self._tail = self._tail, None
        if not folded:
            return None
        padded, spoken = f" {folded} ", self._spoken_text()
        for phrase in self.phrases:
            if f" {phrase} " not in padded or self._said_by_robot(phrase, spoken):
                continue
            at_end = padded.endswith(f" {phrase} ") and padded.count(f" {phrase} ") == 1
            if final or not at_end or tail == phrase:
                return phrase
            self._tail = phrase  # maybe a cut word: wait for the next partial
            return None
        return None
