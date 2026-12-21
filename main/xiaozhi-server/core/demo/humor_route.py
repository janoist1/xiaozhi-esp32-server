"""Route recognized speech to curated humor using only this socket's game state."""

import time

from core.utils import humor

_YES = {"igen", "kerek", "jo", "persze"}
_NO = {"nem", "nem kerek", "ne aruld el"}


class HumorRoute:
    def __init__(self, limit):
        self.limit = limit
        self.recent = {"jokes": [], "riddles": []}
        self.last = self.game = self.pending = None

    def _fits(self, item):
        if "setup" in item:
            return len(item["setup"]) + 1 + len(item["punchline"]) <= self.limit
        # Only start a game if its hints and eventual reveal also fit.
        replies = (item["question"], *item["hints"], humor.riddle_reveal(item))
        return all(len(text) <= self.limit for text in replies)

    def reply(self, text):
        """Return (emoji, speech) for a local turn, or None for ordinary chat."""
        if text.lstrip().startswith("{"):
            # Public speech is never a robot's JSON transcript envelope.
            self.game = self.last = self.pending = None
            return None
        if self.game and self.game.expired:
            self.game = self.last = self.pending = None

        # Only the very next utterance can answer a server-made offer.
        offer, self.pending = self.pending, None
        if offer or self.game:
            words = humor.request_words(text)
            if offer and words in _NO:
                return "🙂", "Rendben, tippelj tovább!" if self.game else "Rendben!"
            if words in _YES:
                if not offer:
                    self.game = self.last = None
                    return None
                if offer in humor.HUMOR_TOOLS:
                    return self._start(offer)
                if offer == "give_up":
                    return "🤔", "Ha feladod, mondd, hogy feladom."
                text = "Segíts!"

        if self.game:
            move = humor.route_riddle(self.game, text)
            self.game = move.game
            if move.action == "wrong":
                if self.game.hints_given < len(self.game.item["hints"]):
                    self.pending = "hint"
                elif len(move.text) > self.limit:
                    return "🤔", "Tippelj újra! Ha feladod, mondd, hogy feladom."
            elif move.action == "no_hints":
                self.pending = "give_up"
            if move.text:
                return ("🤔" if self.game else "🙂"), move.text
            request = move.action
        else:
            request = humor.requested_tool(text, self.last)
        if request not in humor.HUMOR_TOOLS:
            self.last = None
            return None
        return self._start(request)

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
        self.game = humor.Riddle(item, time.monotonic())
        return "🤔", item["question"]
