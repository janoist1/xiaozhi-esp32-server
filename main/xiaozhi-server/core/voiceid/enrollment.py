"""Conversation-scoped enrollment. Tool calls use the initiating turn snapshot."""
import logging
import math
import threading
import time

from plugins_func.functions import family_core

from . import current, on_loop, owner
from .decide import unit
from .store import decode, sample

log = logging.getLogger(__name__)


class Enrollment:
    def __init__(self, profiles, home, name, auto=False):
        self.home, self.name, self.auto = home, name, auto
        self.profiles = profiles
        self.options = profiles.options
        self.conn = None
        self.pending = self.retry = self.cancelled = False
        self.token = profiles.token(home, name)
        self.start = time.monotonic()
        # Only protect in-memory changes against admin corrections. The audio
        # loop never acquires the profile store's disk-write lock.
        self.samples_lock = threading.Lock()
        self.rows = []
        self.total = 0
        self.vector = None
        self.attempts = 0

    def valid(self):
        return (not self.cancelled and self.token == self.profiles.token(self.home, self.name)
                and (self.conn is None or (
                    not getattr(self.conn, "voice_closed", False)
                    and getattr(self.conn, "session_id", None) == self.session_id
                    and self.conn.voice_enrollment is self)))

    def profile_changed(self, profiles, renamed):
        # Called under the profile lock. A rename also moves a pending save.
        if self.cancelled:
            return
        if renamed:
            self.name = renamed
            self.token = profiles.token(self.home, renamed)
            return
        self.cancelled = True

        def clear():
            for attr in ("voice_enrollment", "voice_saved"):
                if getattr(self.conn, attr, None) is self:
                    setattr(self.conn, attr, None)

        on_loop(self.conn, clear)

    def remove_samples(self, ids):
        """Called under the store lock, serialized with save() and reassign()."""
        with self.samples_lock:
            keep = [r for r in self.rows if r["id"] not in ids]
            if len(keep) == len(self.rows):
                return
            lost_intro = self.auto and self.rows[0]["id"] in ids
            self.rows = keep
            self.total = sum(r["speech_s"] for r in keep)
            self.vector = sum(decode(r["emb"]) for r in keep) if keep else None
            self.retry = self.retry and self.ready()
            if not keep or lost_intro:
                # A passive session must stay anchored to the self-introduction.
                self.profile_changed(self.profiles, None)

    def ready(self):
        prefix = "auto" if self.auto else "enroll"
        return (len(self.rows) >= self.options.get(prefix + "_min_turns", 3 if self.auto else 2)
                and self.total >= self.options.get(prefix + "_min_s", 8))

    def timed_out(self):
        timeout = self.options.get("auto_timeout_s", 600) if self.auto else self.options.get("enroll_timeout_s", 120)
        return time.monotonic() - self.start > timeout

    def add(self, turn):
        """Return collecting, expired, refused, or complete."""
        with self.samples_lock:
            return self._add(turn)

    def _add(self, turn):
        opts = self.options
        if not self.valid() or turn.row["household"] != self.home:
            return "expired"
        prefix = "auto" if self.auto else "enroll"
        if self.timed_out() or self.attempts > opts.get(prefix + "_next_turns", 10 if self.auto else 4):
            return "expired"
        self.attempts += 1
        if self.retry:
            return "complete"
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
        return "complete" if self.ready() else "collecting"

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
        with profiles.lock:
            # An admin correction can predate registration of a delayed tool.
            owned = {s["id"] for key, p in profiles.read().get(self.home, {}).items()
                     if key != family_core._key(self.name) for s in p["samples"]}
            self.remove_samples(owned)
            if not self.valid() or not self.ready() or (self.retry and self.timed_out()):
                return False
            # Snapshot only after acquiring the lock: a correction may have
            # removed a row while this completion was waiting on the writer.
            rows = [sample(r, "auto" if self.auto else "enroll") for r in self.rows]
            return profiles.add(
                self.home, self.name, rows, replace=True, only_new=self.auto, token=self.token)

    def commit(self):
        """Keep the session pending until the writer succeeds or the owner cancels it."""
        try:
            saved = self.save(self.profiles)
        except Exception:
            log.exception("voiceid: enrollment save failed, retrying on next accepted turn")

            def retry():
                if self.valid():
                    self.retry = self.ready()
                    self.pending = False

            on_loop(self.conn, retry)
            return

        def publish():
            if self.valid():
                if not saved and not self.ready():
                    self.pending = False  # corrected while queued, collect more speech
                    return
                self.conn.voice_enrollment = None
                if saved and not self.auto:
                    self.conn.voice_saved = self

        on_loop(self.conn, publish)


def start(conn, profiles, turn, name, auto=False):
    if turn is None or turn.embedding is None:
        return "Most nem hallottam a hangodat. Kérlek, próbáld újra!"
    home = turn.row["household"]
    origin = turn.origin if turn.origin is not None else owner(conn)
    versions = turn.versions if turn.versions is not None else profiles.generation
    stale = "Kérlek, próbáld újra!"
    if not current(conn, origin) or home != getattr(conn, "voice_household", home) or not home:
        return stale
    name = family_core._clean(name, family_core.MAX_NAME)
    if not name or "[" in name or "]" in name:
        return "Kérdezd meg, hogy hívják!"
    if auto:
        existing = getattr(conn, "voice_enrollment", None)
        if existing and (not existing.auto or family_core._key(existing.name) == family_core._key(name)):
            return
        if family_core._key(name) in profiles.read().get(home, {}):
            return
    session = Enrollment(profiles, home, name, auto)
    if session.token != profiles.token(home, name, versions):
        return stale
    result = session.add(turn)
    if result in ("refused", "expired"):
        return "Most más hangját ismerem fel. Kérdezd meg kedvesen, ki beszél, és ne ígérj mentést!"
    if not auto:
        family = family_core.configured_store(getattr(conn, "common_config", None) or conn.config)
        if not any(family_core._key(m["name"]) == family_core._key(name) for m in family.members(home)):
            ok, status = family.remember(home, name, source="introduced")
            if not ok:
                return status

    def install():
        if not current(conn, origin) or not session.valid():
            return
        existing = getattr(conn, "voice_enrollment", None)
        if existing and ((existing.pending and not existing.retry) or (auto and not existing.auto)):
            return
        session.conn = conn
        session.session_id = origin[1]
        conn.voice_enrollment = session

    with profiles.lock:
        if not current(conn, origin) or not session.valid():
            return stale
        profiles.sessions.add(session)
        on_loop(conn, install)
    return "Kérd meg, hogy mondjon még két-három mondatot bármiről. A hangját még tanulod."
