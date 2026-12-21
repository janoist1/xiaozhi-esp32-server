"""Route recognized speech to curated humor using only this socket's game state."""

import time

from core.utils import humor


class HumorRoute:
    def __init__(self, limit):
        self.limit = limit
        self.recent = {"jokes": [], "riddles": []}
        self.last = self.game = None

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
            self.game = self.last = None
            return None
        if self.game and self.game.expired:
            self.game = self.last = None

        if self.game:
            move = humor.route_riddle(self.game, text)
            self.game = move.game
            if move.text:
                return ("🤔" if self.game else "🙂"), move.text
            self.last = move.action if move.action in humor.HUMOR_TOOLS else None
        else:
            self.last = humor.requested_tool(text, self.last)
        if not self.last:
            return None

        kind = "jokes" if self.last == "tell_joke" else "riddles"
        recent = self.recent[kind]
        item = humor.pick_recent(kind, 4, recent, self._fits)
        if not item:
            self.last = None
            return "🙂", "Most nem találtam ilyet. Beszélgessünk?"
        self.recent[kind] = [key for key in recent if key != item["id"]] + [item["id"]]
        if kind == "jokes":
            return "😆", f'{item["setup"]}\n{item["punchline"]}'
        self.game = humor.Riddle(item, time.monotonic())
        return "🤔", item["question"]
