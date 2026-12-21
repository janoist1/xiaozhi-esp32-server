"""Route recognized speech to curated humor using only this socket's game state."""

import random
import re
import time

from core.demo.turns import QUESTION_WORDS
from core.utils import humor

_HINT = re.compile(r"\b(?:sugj|segits|segitseg(?:et)?|tipp(?:et)?)\b")
_GIVE_UP = re.compile(r"\b(?:feladom|nem tudom|mondd? meg|aruld el|mi a megfejtes)\b")
_QUESTIONS = set(map(humor.fold, QUESTION_WORDS))
_AGES = "het nyolc kilenc tiz tizenegy tizenket tizenharom tizennegy".split()
_AGE = re.compile(r"\b([0-9]{1,2}|" + "|".join(_AGES) + r") ?eves\b")

_PRAISE = ("Ügyes vagy!", "Eltaláltad!", "Szép munka!")
_ENCOURAGE = ("Most másra gondoltam. Segítsek?", "Próbáld újra! Súgjak?", "Jó tipp! Kérsz egy kis segítséget?")
_REVEAL = ("A megfejtés:", "Elárulom:", "A helyes válasz:")
_REVEAL_OVERHEAD = max(map(len, _REVEAL)) + 3  # Two spaces and a possible final period.


def _age(text, request):
    for sentence in re.split(r"[.!?…]", text):
        words = humor.fold(sentence)
        match = _AGE.search(words)
        if match and request in humor.requested_tools(words):
            age = match[1]
            return max(4, int(age)) if age.isdigit() else 7 + _AGES.index(age)
    return 4


class HumorRoute:
    def __init__(self, limit):
        self.limit = limit
        self.recent = {"jokes": [], "riddles": []}
        self.last = self.game = None
        self.misses = 0

    def _fits(self, item):
        if "setup" in item:
            return len(item["setup"]) + 1 + len(item["punchline"]) <= self.limit
        # Only start a game if even the longest reveal fits in a later turn.
        reveal = _REVEAL_OVERHEAD + len(item["answer"]) + len(item["explanation"])
        return max(reveal, len(item["question"]), *map(len, item["hints"])) <= self.limit

    def reply(self, text):
        """Return (emoji, speech) for a local turn, or None for ordinary chat."""
        words = humor.fold(text)
        # A hint or surrender can mention the current riddle by name.
        if self.game and _HINT.search(words):
            return self._answer("hint", text)
        if self.game and _GIVE_UP.search(words):
            return self._answer("give_up", text)

        requests = humor.requested_tools(words, self.last)
        if requests:
            self.game = None
            self.misses = 0
            self.last = "tell_joke" if "tell_joke" in requests else "get_riddle"
            kind = "jokes" if self.last == "tell_joke" else "riddles"
            item = humor.pick_recent(kind, _age(text, self.last), self.recent[kind], self._fits)
            if not item:
                self.last = None
                return "🙂", "Most nem találtam ilyet. Beszélgessünk?"
            if kind == "jokes":
                return "😆", f'{item["setup"]}\n{item["punchline"]}'
            self.game = humor.Riddle(item, time.monotonic())
            return "🤔", item["question"]

        if not self.game:
            self.last = None
            return None

        tokens = words.split()
        if (len(tokens) >= 4 and _QUESTIONS.intersection(tokens)
                and not humor.correct_guess(self.game.item, text)):
            self.game = self.last = None
            self.misses = 0
            return None
        return self._answer("guess", text)

    def _answer(self, action, text):
        _, speech, self.game = humor.judge(
            self.game, action, text, praise=random.choice(_PRAISE),
            encourage=random.choice(_ENCOURAGE), reveal_prefix=random.choice(_REVEAL))
        if not self.game:
            self.misses = 0
        elif action == "guess" and humor.fold(text):
            self.misses += 1
        return ("🤔" if self.game else "🙂"), speech
