"""One bounded writer for FLAC, turn vectors and profile updates."""
import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from core.utils.history_store import atomic_json, valid_day

log = logging.getLogger(__name__)


def lines(path):
    if path.exists():
        with path.open("rb") as source:
            for line in source:
                try:
                    yield json.loads(line)
                except ValueError:
                    log.warning("voiceid: malformed line in %s", path.name)


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as out:
        # A crash can leave a torn JSON record. Keep the recovered row on its own line.
        if out.tell():
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                out.write(b"\n")
        out.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))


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
        self._writing = set()
        self.stopping = threading.Event()
        self.revision = 0

    def start(self):
        self.worker = threading.Thread(target=self._run, name="voiceid-writer", daemon=True)
        self.worker.start()

    def close(self):
        if self.worker:
            self.stopping.set()
            self.pending.put(None)
            self.worker.join()

    def enqueue(self, turn, pcm, callback):
        try:
            self.pending.put_nowait((turn, pcm, callback, time.monotonic() + 2))
            return True
        except queue.Full:
            turn.audio_ready.set()
            log.warning("voiceid: archive queue full, dropped turn")
            return False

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
        with self.lock:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".voice-", suffix=".tmp", delete=False) as out:
                temp = Path(out.name)
            self._writing.add(temp)
        try:
            sf.write(temp, np.frombuffer(pcm, "<i2"), 16000, format="FLAC", subtype="PCM_16")
            os.replace(temp, path)
        finally:
            with self.lock:
                self._writing.discard(temp)
                temp.unlink(missing_ok=True)
        return relative

    def _run(self):
        while True:
            job = self.pending.get()
            try:
                if job is None:
                    return
                turn, pcm, callback, deadline = job
                row = turn.row
                try:
                    row["audio"] = self._flac(row, pcm)
                except Exception:
                    log.exception("voiceid: FLAC failed")
                finally:
                    turn.audio_ready.set()  # the history writer needs only the resolved audio path
                if turn.latest and row["emb"] is None:
                    from .store import encode
                    try:
                        timeout = 0 if self.stopping.is_set() else max(0, deadline - time.monotonic())
                        emb, _ = turn.latest.result(timeout=timeout)
                        if emb is not None:
                            row["emb"] = encode(emb)
                    except Exception as exc:
                        log.warning("voiceid: dropping late embedding (%s)", type(exc).__name__)
                with self.lock:
                    try:
                        append(self.turns / (row["ts"][:10] + ".jsonl"), row)
                    finally:
                        # Finish adaptation before the row can be corrected by an admin.
                        callback(row)
            except Exception:
                log.exception("voiceid: background write failed")
            finally:
                # Release references to the last connection and audio while idle.
                job = turn = callback = pcm = None
                self.pending.task_done()

    def days(self):
        days = []
        for path in self.turns.glob("????-??-??.jsonl"):
            if path.is_file() and not path.is_symlink():
                try:
                    days.append(valid_day(path.stem))
                except ValueError:
                    continue
        return sorted(days, reverse=True)

    def read(self, day):
        with self.lock:
            return list(lines(self.turns / (valid_day(day) + ".jsonl")))

    def _audio_days(self):
        for folder in self.audio.glob("????-??-??"):
            if folder.is_symlink() or not folder.is_dir():
                continue
            try:
                yield valid_day(folder.name)
            except ValueError:
                continue

    def _recordings(self, day):
        folder = self.audio / valid_day(day)
        if folder.is_symlink():
            return
        for path in folder.glob("*.flac"):
            try:
                checked = self.audio_path(day + "/" + path.name)
            except ValueError:
                continue
            if checked.is_file():
                yield checked, path.stem[7:]

    def _remove_temps(self, day, cutoff=None):
        # The writer registers its temporary path before handing it to libsndfile.
        # Both registration and cleanup use the archive lock.
        folder = self.audio.resolve() / valid_day(day)
        if folder.is_symlink():
            return
        for temp in folder.glob(".voice-*.tmp"):
            if temp in self._writing or temp.is_symlink() or not temp.is_file():
                continue
            if cutoff is None or temp.stat().st_mtime < cutoff:
                temp.unlink(missing_ok=True)

    def reconcile(self):
        """Recover recordings left between atomic FLAC publication and index append."""
        cutoff = time.time() - 3600
        for day in self._audio_days():
            if self.stopping.is_set():
                break
            with self.lock:
                indexed = {r["id"] for r in self.read(day)}
                for path, key in self._recordings(day):
                    if key in indexed or path.stat().st_mtime >= cutoff:
                        continue
                    # Never infer a household or speaker from a filename.
                    ts = f"{day}T{path.name[:2]}:{path.name[2:4]}:{path.name[4:6]}"
                    append(self.turns / (day + ".jsonl"), dict(
                        id=key, ts=ts, household="unknown", device_id="", model="", emb=None,
                        audio=day + "/" + path.name, speech_s=0,
                        decision=dict(level="unavailable", name="", score=0, second=0, margin=0, carried=False)))
                self._remove_temps(day, time.time() - 600)

    @staticmethod
    def _rewrite(path, rows):
        if not rows:
            path.unlink(missing_ok=True)
            return
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as out:
            try:
                for row in rows:
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.close()
                os.replace(out.name, path)
            finally:
                Path(out.name).unlink(missing_ok=True)

    def erase_person(self, home, key, samples, assigned, protected, delete_audio):
        """Under archive.lock. Keep transcripts and non-sample recordings by default."""
        from plugins_func.functions.family_core import _key

        def matches(name):
            return bool(name) and (key is None or _key(name) == key)

        self.revision += 1  # discard any clustering result built from pre-erasure vectors
        erased = set(samples) | assigned
        votes = self.root / "feedback.jsonl"
        feedback = list(lines(votes))
        for vote in feedback:
            if vote["household"] != home:
                continue
            if matches(vote.get("actual")):
                erased.add(vote["id"])
                vote["actual"] = ""
            if matches(vote.get("predicted")):
                vote["predicted"] = ""
        if feedback:
            self._rewrite(votes, feedback)

        sample_audio = {a for a in samples.values() if a and a not in protected}
        for audio in sample_audio:
            self.unlink(audio)
        for day in self.days():
            rows = self.read(day)
            changed = False
            for row in rows:
                if row["household"] != home:
                    continue
                decision = row["decision"]
                identified = matches(decision.get("name"))
                if not identified and row["id"] not in erased:
                    continue
                changed = True
                erased.add(row["id"])
                row["emb"] = None
                if identified:
                    decision["name"] = ""
                audio = row.get("audio")
                remove_match = delete_audio and identified and decision["level"] in ("sure", "probable")
                if audio and audio not in protected and (row["id"] in samples or remove_match):
                    if audio not in sample_audio:  # Includes older samples saved without a path.
                        self.unlink(audio)
                    row["audio"] = None
            if changed:
                self._rewrite(self.turns / (day + ".jsonl"), rows)

        clusters = self.root / "clusters.json"
        if clusters.exists():
            items = json.loads(clusters.read_text(encoding="utf-8"))
            atomic_json(clusters, [c for c in items if c["household"] != home or
                                   (not matches(c.get("assigned_to")) and erased.isdisjoint(c["turn_ids"]))])

    def delete(self, day=None, turn_id=None, history_ids=()):
        if day is not None:
            valid_day(day)
        self.pending.join()
        with self.lock:
            self.revision += 1
            removed = {turn_id} if turn_id else set(history_ids)
            for d in [day] if day else set(self.days()).union(self._audio_days()):
                path = self.turns / (valid_day(d) + ".jsonl")
                keep = []
                for row in lines(path):
                    if turn_id and row["id"] != turn_id:
                        keep.append(row)
                    else:
                        removed.add(row["id"])
                for recording, key in self._recordings(d):
                    if not turn_id or key == turn_id:
                        removed.add(key)
                        recording.unlink(missing_ok=True)
                if not turn_id:
                    self._remove_temps(d)
                self._rewrite(path, keep)

            clusters = self.root / "clusters.json"
            dismissed = self.root / "dismissed.json"
            votes = self.root / "feedback.jsonl"
            if day is None:
                for path in (clusters, dismissed, votes):
                    path.unlink(missing_ok=True)
                return
            if clusters.exists():
                items = json.loads(clusters.read_text(encoding="utf-8"))
                atomic_json(clusters, [c for c in items if removed.isdisjoint(c["turn_ids"])])
            if dismissed.exists():
                ids = json.loads(dismissed.read_text(encoding="utf-8"))
                atomic_json(dismissed, [key for key in ids if key not in removed])
            if votes.exists():
                self._rewrite(votes, [r for r in lines(votes) if r["id"] not in removed])
