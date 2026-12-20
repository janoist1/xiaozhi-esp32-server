"""Pure speaker scoring. A carry never renews its own expiry."""
from dataclasses import dataclass

import numpy as np


def unit(vector):
    x = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(x)
    if x.ndim != 1 or not np.isfinite(norm) or norm == 0:
        raise ValueError("Invalid speaker vector")
    return x / norm


@dataclass(frozen=True)
class VoiceDecision:
    level: str
    name: str = ""
    score: float = 0.
    second: float = 0.
    margin: float = 0.
    carried: bool = False

    def tag(self, active=True):
        if not active:
            return ""
        if self.level == "unknown":
            return "[hang: ismeretlen]"
        if self.name:
            return f"[hang: {'talán ' if self.level == 'probable' else ''}{self.name}]"
        return ""


def decide(embedding, profiles, speech_s, options, previous=None, now=0):
    short = speech_s < options.get("min_speech_s", 1.)
    if embedding is None:
        return VoiceDecision("too_short" if short else "unavailable")
    scores = sorted(((round(float(embedding @ centroid), 7), name) for name, centroid in profiles.items()),
                    reverse=True)
    if not scores:
        return VoiceDecision("too_short" if short else "unknown")
    best, name = scores[0]
    second = scores[1][0] if len(scores) > 1 else 0.
    margin = round(best - second, 7)
    probable = options.get("probable_threshold", .45)
    carried = False
    if not short and best >= options.get("sure_threshold", .55) and margin >= options.get("sure_margin", .10):
        level = "sure"
    elif not short and best >= probable and margin >= options.get("probable_margin", .06):
        level = "probable"
    elif (previous and previous[0] == name and 0 <= now - previous[1] <= options.get("carry_s", 90)
          and best >= probable - options.get("carry_discount", .05)):
        level, carried = "probable", True
    else:
        level, name = ("too_short" if short else "unknown"), ""
    return VoiceDecision(level, name, best, second, margin, carried)
