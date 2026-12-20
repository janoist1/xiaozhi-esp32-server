"""One local voice service, shared by all connections, owned by admin Services."""
import logging
import time
import uuid
from dataclasses import asdict

from core.utils.history_store import household_of, local_ts

from . import VoiceTurn
from .cluster import Clusters
from .decide import decide
from .engine import Engine
from .store import Profiles, encode
from .tracker import VoiceTracker

log = logging.getLogger(__name__)


class VoiceService:
    def __init__(self, config, history):
        self.config = config
        self.options = config.get("voiceprint_local") or {}
        self.enabled = self.options.get("enabled", False)
        self.engine = Engine(self.options)
        self.archive = history.voice_archive
        self.profiles = Profiles(self.options, self.archive, f"{self.engine.path.name}:512")
        self.history = history
        self.clusters = Clusters(self)
        if self.enabled:
            self.archive.start()
            self.engine.start(self.profiles.read)

    def close(self):
        self.archive.close()
        self.engine.pool.shutdown(wait=False, cancel_futures=True)

    def tracker(self):
        return VoiceTracker(self.engine, self.options)

    def active(self, device):
        # The first household profile needs the enrollment instructions too.
        return self.enabled and self.engine.extractor is not None

    async def recognize(self, conn, tracker, pcm):
        ts = local_ts()
        device = conn.device_id
        home = household_of(self.config, device)
        emb, wait, ready = await tracker.finish(pcm)
        profiles = self.profiles.centroids.get(home, {})
        now = time.monotonic()
        previous = getattr(conn, "voice_previous", None)
        d = decide(emb, profiles, tracker.speech_s, self.options,
                   previous[1:] if previous and previous[0] == home else None, now)
        log.info("voiceid: %s %s score=%.3f second=%.3f margin=%.3f speech=%.2fs wait=%.1fms ready_before_eot=%s",
                 d.name or "-", d.level, d.score, d.second, d.margin, tracker.speech_s, wait, ready)
        row = dict(id=uuid.uuid4().hex, ts=ts, household=home, device_id=device, decision=asdict(d),
                   speech_s=tracker.speech_s, audio=None, model=self.profiles.model,
                   emb=encode(emb) if emb is not None else None)
        return VoiceTurn(row, d, emb, wait, d.tag(bool(profiles)), tracker.jobs[-1][1] if tracker.jobs else None)

    def record(self, conn, turn, pcm, accepted):
        # Empty ASR results are archived, but do not consume a prompt note or enrollment turn.
        home, d = turn.row["household"], turn.decision
        if accepted and d.name and not d.carried:
            conn.voice_previous = (home, d.name, time.monotonic())
        profiles = self.profiles.centroids.get(home, {})
        saved = getattr(conn, "voice_saved", None) if accepted else None
        if saved and saved[0] == home and saved[1] in profiles:
            note = f"[hang: {saved[1]}, most mentve]"
            turn.tag = note if d.name == saved[1] else (note + " " + turn.tag).strip()
            conn.voice_saved = None
        session = getattr(conn, "voice_enrollment", None) if accepted else None
        result = session.add(turn) if session else None
        if session:
            if note := session.progress_tag(result):
                turn.tag = (turn.tag + " " + note).strip()
            if result != "collecting":
                conn.voice_enrollment = None

        def persist(record):
            if accepted:
                self.profiles.observe(record)
            if result == "complete" and session.save(self.profiles) and not session.auto:
                conn.voice_saved = (home, session.name)

        self.archive.enqueue(turn, pcm, persist)
