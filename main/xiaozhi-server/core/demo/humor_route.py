"""Route recognized speech to curated humor using only this socket's game state."""

import re
import time
from dataclasses import replace

from core.utils import humor

_HINT_REPLY = re.compile(r"(igen|nem) kerek(?: (?:egy )?tippet)?")
_POLITE_VERBS = re.compile(r"\b(?:mondasz|meselsz)\b")


class HumorRoute:
    def __init__(self, limit, clock=time.monotonic):
        self.limit = limit
        self.clock = clock
        self.recent = {"jokes": [], "riddles": []}
        self.last = self.game = self.pending = None
        # Set for one turn when the model must judge an unclear riddle reply.
        self.context = None

    @property
    def is_riddle_reply(self):
        # An unmatched riddle offers a joke but leaves no game to repeat.
        return self.last == "get_riddle" or self.pending == "tell_joke"

    def _fits(self, item):
        if "setup" in item:
            return len(item["setup"]) + 1 + len(item["punchline"]) <= self.limit
        # Only start a game if its hints and eventual reveal also fit.
        replies = (item["question"], *item["hints"], humor.riddle_reveal(item))
        return all(len(text) <= self.limit for text in replies)

    def reply(self, text):
        """Return (emoji, speech) for a local turn, or None for ordinary chat."""
        self.context = None
        if text.lstrip().startswith("{"):
            # Public speech is never a robot's JSON transcript envelope.
            self.game = self.last = self.pending = None
            return None
        if self.game:
            now = self.clock()
            if self.game.expired_at(now):
                self.game = self.last = self.pending = None
            else:
                # Offer replies also count as moves. Ordinary chat clears the game below.
                self.game = replace(self.game, last_move=now)

        # Only the very next utterance can answer a server-made offer.
        offer, self.pending = self.pending, None
        words = humor.request_words(text)
        if offer:
            if offer == "hint" and (reply := _HINT_REPLY.fullmatch(words)):
                words = reply[1]
            if words in humor.OFFER_NO:
                return "🙂", "Rendben, tippelj tovább!" if self.game else "Rendben!"
            if words in humor.OFFER_YES:
                if offer in humor.HUMOR_TOOLS:
                    return self._start(offer)
                text = "Segíts!"

        if self.game:
            move = humor.route_riddle(self.game, text)
            self.game = move.game
            if move.action == "open":
                self.context = humor.riddle_context(self.game)
            if move.action == "wrong":
                retry = move.text
                if self.game.hints_given < len(self.game.item["hints"]):
                    self.pending = "hint"
                    retry += " Kérsz egy tippet?"
                if len(retry) > self.limit:
                    retry = "Tippelj újra, vagy mondd, hogy feladom!"
                    if self.pending:
                        retry += " Súgjak?"
                return "🤔", retry
            if move.text:
                return ("🤔" if self.game else "🙂"), move.text
            request = move.action
        else:
            request = humor.requested_tool(text, self.last)
        # Match the demo's extra polite forms through the same full-request check.
        if _POLITE_VERBS.search(words):
            request = humor.requested_tool(_POLITE_VERBS.sub("mondanal", words))
        if request not in humor.HUMOR_TOOLS:
            if not self.game:
                self.last = None
            return None
        self.context = None
        return self._start(request)

    def judged(self, spoken):
        """End the game if the model's reply gave the answer, as after a garbled guess."""
        if self.context and self.game and humor.names_answer(self.game.item, spoken):
            self.game = None  # "Másikat!" still starts another riddle.

    def _start(self, request):
        kind = "jokes" if request == "tell_joke" else "riddles"
        recent = self.recent[kind]
        item = humor.pick_recent(kind, 4, recent, self._fits)
        if not item:
            self.last = None
            if kind == "riddles":
                self.pending = "tell_joke"
                return "🙂", "Most nem találtam ilyet. Kérsz egy viccet?"
            return "🙂", "Most nem találtam ilyet. Beszélgessünk?"
        self.last = request
        self.recent[kind] = [key for key in recent if key != item["id"]] + [item["id"]]
        if kind == "jokes":
            return "😆", f'{item["setup"]}\n{item["punchline"]}'
        self.game = humor.Riddle(item, self.clock())
        return "🤔", item["question"]
