"""One bounded writer for FLAC, turn vectors and profile updates."""
import json
import logging
import os
import queue
import re
import shutil
import threading
import time
from pathlib import Path

from core.utils.history_store import atomic_json, valid_day

log = logging.getLogger(__name__)


def lines(path):
    if path.exists():
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    yield json.loads(line)
                except ValueError:
                    log.warning("voiceid: malformed line in %s", path.name)


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


class Archive:
    def __init__(self, options):
        self.root = Path(options.get("dir", "data/voiceprint"))
        self.turns = self.root / "turns"
        cfg = options.get("archive") or {}
        self.enabled = cfg.get("enabled", True)
        self.audio = Path(cfg.get("dir", "data/audio"))
        self.minimum = cfg.get("min_free_gb", 5)
        self.warn_at = 0
        self.lock = threading.RLock()
        self.pending = queue.Queue(max(1, cfg.get("queue_size", 32)))
        self.worker = None
        self.revision = 0

    def start(self):
        self.worker = threading.Thread(target=self._run, name="voiceid-writer", daemon=True)
        self.worker.start()

    def close(self):
        if self.worker:
            self.pending.put(None)
            self.worker.join()

    def enqueue(self, turn, pcm, callback):
        try:
            self.pending.put_nowait((turn, pcm, callback))
        except queue.Full:
            turn.audio_ready.set()
            log.warning("voiceid: archive queue full, dropped turn")

    def audio_path(self, relative):
        if not isinstance(relative, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]{6}_[a-f0-9]{32}\.flac", relative):
            raise ValueError("Invalid archive path")
        valid_day(relative[:10])
        path = self.audio.resolve() / relative
        if path.resolve() != path:
            raise ValueError("Symlink in archive")
        return path

    def unlink(self, relative):
        self.audio_path(relative).unlink(missing_ok=True)

    def free_gb(self):
        folder = self.audio.absolute()
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        return shutil.disk_usage(folder).free / 1e9

    def _flac(self, row, pcm):
        if not self.enabled or not pcm:
            return
        if self.free_gb() < self.minimum:
            if time.monotonic() >= self.warn_at:
                log.warning("voiceid: low disk space, audio archive paused")
                self.warn_at = time.monotonic() + 3600
            return
        import numpy as np
        import soundfile as sf

        ts = row["ts"]
        relative = f"{ts[:10]}/{ts[11:19].replace(':', '')}_{row['id']}.flac"
        path = self.audio_path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(path, np.frombuffer(pcm, "<i2"), 16000, subtype="PCM_16")
        return relative

    def _run(self):
        while True:
            job = self.pending.get()
            try:
                if job is None:
                    return
                turn, pcm, callback = job
                row = turn.row
                try:
                    row["audio"] = self._flac(row, pcm)
                except Exception:
                    log.exception("voiceid: FLAC failed")
                finally:
                    turn.audio_ready.set()  # the history writer needs only the resolved audio path
                # A missed live deadline must not discard the vector for later analysis.
                if turn.latest and row["emb"] is None:
                    from .store import encode
                    emb, _ = turn.latest.result()
                    if emb is not None:
                        row["emb"] = encode(emb)
                try:
                    with self.lock:
                        append(self.turns / (row["ts"][:10] + ".jsonl"), row)
                finally:
                    callback(row)
            except Exception:
                log.exception("voiceid: background write failed")
            finally:
                # Release references to the last connection and audio while idle.
                job = turn = callback = pcm = None
                self.pending.task_done()

    def days(self):
        return sorted((p.stem for p in self.turns.glob("????-??-??.jsonl")), reverse=True)

    def read(self, day):
        with self.lock:
            return list(lines(self.turns / (valid_day(day) + ".jsonl")))

    def delete(self, day=None, turn_id=None):
        self.pending.join()
        with self.lock:
            self.revision += 1
            # Derived clusters contain sample texts. Preserve unrelated groups.
            clusters = self.root / "clusters.json"
            if day is None:
                clusters.unlink(missing_ok=True)
            elif clusters.exists():
                items = json.loads(clusters.read_text(encoding="utf-8"))
                removed = {turn_id} if turn_id else {r["id"] for r in self.read(day)}
                atomic_json(clusters, [c for c in items if removed.isdisjoint(c["turn_ids"])])
            for d in [valid_day(day)] if day else self.days():
                path = self.turns / (valid_day(d) + ".jsonl")
                keep = []
                for row in lines(path):
                    if turn_id and row["id"] != turn_id:
                        keep.append(row)
                    elif row.get("audio"):
                        self.unlink(row["audio"])
                if keep:
                    temp = path.with_suffix(".rewrite")
                    with temp.open("w", encoding="utf-8") as out:
                        for row in keep:
                            out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    os.replace(temp, path)
                else:
                    path.unlink(missing_ok=True)
