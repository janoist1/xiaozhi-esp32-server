"""Profile persistence. Publish immutable-by-convention centroid snapshots for the audio loop."""
import base64
import copy
import json
import threading
import weakref
from datetime import datetime
from pathlib import Path

import numpy as np

from core.utils.history_store import atomic_json, local_ts
from plugins_func.functions.family_core import _key

from .decide import unit


def encode(embedding):
    return base64.b64encode(np.asarray(embedding, dtype="<f4").tobytes()).decode("ascii")


def decode(value):
    return np.frombuffer(base64.b64decode(value, validate=True), dtype="<f4")


def sample(row, source):
    return dict(id=row["id"], ts=row["ts"], speech_s=row["speech_s"], source=source,
                emb=row["emb"], audio=row.get("audio"), model=row["model"])


def centroid(samples, model):
    vectors = [decode(s["emb"]) * (.5 if s["source"] == "adapt" else 1.)
               for s in samples if s.get("model", model) == model]
    if vectors:
        return unit(np.sum(vectors, axis=0))


class Profiles:
    def __init__(self, options, archive, model):
        self.options = options
        self.path = Path(options.get("profiles_path", archive.root / "profiles.json"))
        self.archive = archive
        self.model = model
        self.lock = threading.RLock()
        self.version = None
        self.data = {}
        self.centroids = {}
        # A queued completion cannot recreate a profile after a concurrent forget.
        self.generation = {}
        self.sessions = weakref.WeakSet()

    def _version(self):
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size, st.st_ino
        except FileNotFoundError:
            return None

    def _publish(self, data, version):
        index = {}
        for home, people in data.items():
            for profile in people.values():
                if profile["model"] != self.model:
                    continue
                center = centroid(profile["samples"], self.model)
                if center is not None and len(center) == int(self.model.rsplit(":", 1)[1]):
                    index.setdefault(home, {})[profile["name"]] = center
        self.data, self.version, self.centroids = data, version, index

    def read(self, model=None):
        with self.lock:
            version = self._version()
            if self.version != version or model and self.model != model:
                data = json.loads(self.path.read_text(encoding="utf-8")) if version else {}
                self.model = model or self.model
                self._publish(data, version)
            return self.data

    def _save(self, data):
        atomic_json(self.path, data)
        self._publish(data, self._version())

    def token(self, home, name, generation=None):
        versions = self.generation if generation is None else generation
        return versions.get((home, None), 0), versions.get((home, _key(name)), 0)

    def _invalidate(self, home, key, renamed=None):
        # Copy on write: tools hold the immutable version map from their input turn.
        versions = self.generation.copy()
        for k in {key, _key(renamed)} if renamed else (key,):
            versions[home, k] = versions.get((home, k), 0) + 1
        self.generation = versions
        for session in list(self.sessions):
            if session.home == home and (key is None or _key(session.name) == key):
                session.profile_changed(self, renamed)

    def rename(self, home, original, name, save_family):
        """FamilyStore holds its write lock. Roll back the profile if its family edit fails."""
        with self.lock:
            old, new = _key(original), _key(name)
            before = self.read()
            people = before.get(home, {})
            if old != new and new in people:
                raise ValueError("Voice profile already exists")
            if old in people:
                data = copy.deepcopy(before)
                profile = data[home].pop(old)
                profile.update(name=name, updated=local_ts())
                data[home][new] = profile
                self._save(data)
            try:
                save_family()
            except Exception:
                if old in people:
                    self._save(before)
                raise
            self._invalidate(home, old, name)

    def reassign(self, home, rows, name=None, cluster_ids=()):
        """Correct a turn or cluster with one atomic write. Unknown leaves the recording archived."""
        with self.lock:
            data = copy.deepcopy(self.read())
            people = data.setdefault(home, {})
            ids = {row["id"] for row in rows}
            for key, profile in list(people.items()):
                if name and key == _key(name):
                    continue
                if profile.get("cluster_turn_ids"):
                    profile["cluster_turn_ids"] = [i for i in profile["cluster_turn_ids"] if i not in ids]
                samples = profile["samples"]
                keep = [s for s in samples if s["id"] not in ids]
                if not keep:
                    del people[key]
                elif len(keep) != len(samples):
                    profile.update(samples=keep, updated=local_ts())
            if name:
                self._merge(people, name, [sample(row, "admin") for row in rows])
                if cluster_ids:
                    # Assignment removes the cluster. Retain its IDs for erasure,
                    # including members outside the ten representative samples.
                    profile = people[_key(name)]
                    profile["cluster_turn_ids"] = sorted(set(profile.get("cluster_turn_ids", ())).union(cluster_ids))
            self._save(data)
            for session in list(self.sessions):
                if session.home == home:
                    session.remove_samples(ids)

    def add(self, home, name, samples, replace=False, token=None, only_new=False):
        with self.lock:
            if token is not None and token != self.token(home, name):
                return False
            data = copy.deepcopy(self.read())
            people = data.setdefault(home, {})
            if only_new and _key(name) in people:
                return False
            self._merge(people, name, samples, replace)
            self._save(data)
            return True

    def _merge(self, people, name, samples, replace=False):
        dim = int(self.model.rsplit(":", 1)[1])
        if not samples or any(s["model"] != self.model or not s["emb"] or len(decode(s["emb"])) != dim
                              for s in samples):
            raise ValueError("Incompatible samples")
        now = local_ts()
        p = people.setdefault(_key(name), dict(name=name, created=now, model=self.model, samples=[],
                                               stats=dict(last_seen=None, sure=0, probable=0)))
        if replace:
            p["samples"] = []
        elif p["model"] != self.model:
            raise ValueError("Rebuild or replace the old profile first")
        by_id = {s["id"]: s for s in p["samples"] + samples}
        p.update(model=self.model, updated=now, samples=self._limit(list(by_id.values())))

    def _limit(self, samples):
        adapt = [s for s in samples if s["source"] == "adapt"]
        fixed = [s for s in samples if s["source"] != "adapt"]
        count = self.options.get("max_adapt", 40)
        return fixed[-self.options.get("max_enroll", 20):] + (adapt[-count:] if count else [])

    def attach_audio(self, row):
        """A queue-full enrollment can reach disk before a previous sample's FLAC."""
        if not row.get("audio"):
            return
        with self.lock:
            data = self.read()
            home = row["household"]
            missing = [(key, i) for key, p in data.get(home, {}).items()
                       for i, s in enumerate(p["samples"]) if not s.get("audio") and s["id"] == row["id"]]
            if missing:
                data = copy.deepcopy(data)
                for key, i in missing:
                    data[home][key]["samples"][i]["audio"] = row["audio"]
                self._save(data)

    def observe(self, row):
        d = row["decision"]
        if not d["name"]:
            self.read()  # refresh hand edits on the writer thread
            return
        with self.lock:
            data = copy.deepcopy(self.read())
            p = data.get(row["household"], {}).get(_key(d["name"]))
            if not p or p["model"] != row["model"]:
                return
            stats = p["stats"]
            stats[d["level"]] += 1
            stats["last_seen"] = row["ts"]
            opts = self.options
            if (d["level"] == "sure" and d["score"] >= opts.get("adapt_threshold", .62)
                    and d["margin"] >= opts.get("adapt_margin", .15)
                    and row["speech_s"] >= opts.get("adapt_min_s", 2) and row["emb"]):
                last = next((s["ts"] for s in reversed(p["samples"]) if s["source"] == "adapt"), None)
                elapsed = (datetime.fromisoformat(row["ts"]) - datetime.fromisoformat(last)) if last else None
                if elapsed is None or elapsed.total_seconds() >= opts.get("adapt_interval_s", 300):
                    p["samples"] = self._limit(p["samples"] + [sample(row, "adapt")])
                    p["updated"] = row["ts"]
            self._save(data)

    def delete(self, home, name=None, *, delete_audio=False):
        # Drain queued recordings before erasure. Match the writer/feedback lock
        # order, and never wait for the queue while holding either lock.
        self.archive.pending.join()
        with self.archive.lock, self.lock:
            data = copy.deepcopy(self.read())
            people = data.get(home, {})
            key = _key(name) if name is not None else None
            if key is None:
                removed = list(data.pop(home, {}).values())
            else:
                removed = [people.pop(key)] if key in people else []
            if removed:
                self._save(data)
            self._invalidate(home, key)
            protected = {s.get("audio") for group in data.values() for p in group.values() for s in p["samples"]}
            samples = {s["id"]: s.get("audio") for p in removed for s in p["samples"]}
            assigned = {i for p in removed for i in p.get("cluster_turn_ids", ())}
            self.archive.erase_person(home, key, samples, assigned, protected, delete_audio)
            return bool(removed)

    def rebuild(self, home, name, engine):
        """Admin thread. Submit one at a time so live jobs can interleave."""
        import soundfile as sf
        from .tracker import trim

        p = self.read()[home][_key(name)]
        rebuilt = []
        for s in p["samples"]:
            path = self.archive.audio_path(s["audio"]) if s.get("audio") else None
            if path and path.is_file():
                pcm, rate = sf.read(path, dtype="int16")
                if rate != 16000 or pcm.ndim != 1:
                    continue
                job = engine.submit(trim(pcm.tobytes()))
                emb = job.result()[0] if job else None
                if emb is not None:
                    rebuilt.append(dict(s, emb=encode(emb), model=self.model))
        with self.lock:
            if not rebuilt or self.read().get(home, {}).get(_key(name)) != p:
                raise ValueError("No audio or profile changed")
            self.add(home, name, rebuilt, replace=True)
