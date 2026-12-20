"""ai-robot: spot stop phrases said over the robot's own speech (server-side barge-in).

Pure text logic, no I/O. The microphone stream during playback still carries an echo of the
robot's voice, which Azure transcribes too, often in the same transcript as the child's words.
A stop phrase therefore counts only when the robot is not saying it itself: it is missing from
the recently sent TTS text. is_echo() tells whether a transcript is mostly the robot's own
sentence (for logs and metrics).
"""

import re
import unicodedata
from collections import deque

DEFAULT_STOP_PHRASES = (
    "figyelj robi", "figyelj mikrobi", "mikrobi", "robi",
    "állj", "állj meg", "álljál meg", "elég", "elég lesz", "hagyd abba", "fejezd be",
    "csend", "csendet", "csönd", "stop", "várj", "várjál",
)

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

    def add_spoken(self, text: str):
        folded = fold(text)
        if folded:
            self.spoken.append(folded)

    def clear(self):
        self.spoken.clear()

    def _spoken_text(self) -> str:
        return " " + " ".join(self.spoken) + " "

    def is_echo(self, folded: str) -> bool:
        words = folded.split()
        if len(words) < 3:
            return False
        spoken_words = set(self._spoken_text().split())
        return sum(w in spoken_words for w in words) / len(words) >= ECHO_WORD_SHARE

    def match(self, transcript: str):
        """The stop phrase in this transcript, or None (also None for the robot's own words)."""
        folded = fold(transcript)
        if not folded:
            return None
        padded, spoken = f" {folded} ", self._spoken_text()
        for phrase in self.phrases:
            if f" {phrase} " in padded and f" {phrase} " not in spoken:
                return phrase
        return None
