"""Conversation-scoped enrollment. Tool calls use the initiating turn snapshot."""
import logging
import math
import time

from plugins_func.functions import family_core

from .decide import unit
from .store import sample

log = logging.getLogger(__name__)


class Enrollment:
    def __init__(self, profiles, home, name, auto=False):
        self.home, self.name, self.auto = home, name, auto
        self.options = profiles.options
        self.token = profiles.token(home, name)
        self.start = time.monotonic()
        self.rows = []
        self.total = 0
        self.vector = None
        self.attempts = 0

    def add(self, turn):
        """Return collecting, expired, refused, or complete."""
        opts = self.options
        if turn.row["household"] != self.home:
            return "expired"
        if not self.auto and (time.monotonic() - self.start > opts.get("enroll_timeout_s", 120)
                              or self.attempts > opts.get("enroll_next_turns", 4)):
            return "expired"
        self.attempts += 1
        decision = turn.decision
        other = decision.level == "sure" and family_core._key(decision.name) != family_core._key(self.name)
        if other and self.attempts == 1:
            return "refused"
        emb = turn.embedding
        seconds = turn.row["speech_s"]
        if self.auto and self.attempts == 1 and (seconds < opts.get("auto_intro_s", 1.5) or emb is None):
            return "expired"  # never seed an unanchored session with the next speaker
        if other or emb is None or any(r["id"] == turn.row["id"] for r in self.rows):
            return "collecting"
        if self.vector is not None and float(unit(self.vector) @ emb) < opts.get("enroll_consistency", .50):
            log.info("voiceid: inconsistent enrollment sample skipped")
            return "collecting"
        self.vector = emb if self.vector is None else self.vector + emb
        self.rows.append(turn.row)
        self.total += seconds
        prefix = "auto" if self.auto else "enroll"
        if (len(self.rows) >= opts.get(prefix + "_min_turns", 3 if self.auto else 2)
                and self.total >= opts.get(prefix + "_min_s", 8)):
            return "complete"
        return "collecting"

    def progress_tag(self, result):
        if self.auto:
            return ""
        if result == "expired":
            return "[hangtanulás: nem sikerült]"
        if result == "collecting":
            remaining = max(1, math.ceil(self.options.get("enroll_min_s", 8) - self.total))
            return f"[hangtanulás: még kb. {remaining} mp beszéd kell]"
        return ""

    def save(self, profiles):
        rows = [sample(r, "auto" if self.auto else "enroll") for r in self.rows]
        return profiles.add(self.home, self.name, rows, replace=True, only_new=self.auto, token=self.token)


def start(conn, profiles, turn, name, auto=False):
    if turn is None or turn.embedding is None:
        return "Most nem hallottam a hangodat. Kérlek, próbáld újra!"
    home = turn.row["household"]
    name = family_core._clean(name, family_core.MAX_NAME)
    if not name or "[" in name or "]" in name:
        return "Kérdezd meg, hogy hívják!"
    if auto:
        current = getattr(conn, "voice_enrollment", None)
        if current and (not current.auto or family_core._key(current.name) == family_core._key(name)):
            return
        if family_core._key(name) in profiles.read().get(home, {}):
            return
    session = Enrollment(profiles, home, name, auto)
    result = session.add(turn)
    if result in ("refused", "expired"):
        return "Most más hangját ismerem fel. Kérdezd meg kedvesen, ki beszél, és ne ígérj mentést!"
    if not auto:
        family = family_core.configured_store(getattr(conn, "common_config", None) or conn.config)
        if not any(family_core._key(m["name"]) == family_core._key(name) for m in family.members(home)):
            ok, status = family.remember(home, name, source="introduced")
            if not ok:
                return status
    conn.voice_enrollment = session
    return "Kérd meg, hogy mondjon még két-három mondatot bármiről. A hangját még tanulod."
