"""One local voice service, shared by all connections, owned by admin Services."""
import asyncio
import logging
import time
import uuid
from dataclasses import asdict

from core.utils.history_store import local_ts

from . import VoiceTurn, household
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

    async def recognize(self, conn, tracker, pcm):
        ts = local_ts()
        device = conn.device_id
        home = household(conn, self.config)
        if home is None:
            return None
        emb, wait, ready = await tracker.finish(pcm)
        if self.engine.extractor is None:
            emb = None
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
        if saved:
            if not saved.cancelled and saved.home == home and saved.name in profiles:
                turn.tag = (turn.tag + f" [hangtanulás: kész, {saved.name} hangja mentve]").strip()
            conn.voice_saved = None
        session = getattr(conn, "voice_enrollment", None) if accepted else None
        complete = False
        if session and not session.pending:
            result = session.add(turn)
            if note := session.progress_tag(result):
                turn.tag = (turn.tag + " " + note).strip()
            if result == "complete":
                complete = session.pending = True
            elif result == "expired":
                conn.voice_enrollment = None

        def persist(record):
            try:
                self.profiles.attach_audio(record)
                if accepted:
                    self.profiles.observe(record)
            finally:
                if complete:
                    session.commit()

        if not self.archive.enqueue(turn, pcm, persist) and complete:
            # The archive is saturated. Keep the pending owner, but do not
            # wait for the profile lock or disk on the connection loop.
            asyncio.get_running_loop().run_in_executor(None, session.commit)
