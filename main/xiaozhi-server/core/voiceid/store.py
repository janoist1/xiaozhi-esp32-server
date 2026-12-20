"""Profile persistence. Publish immutable-by-convention centroid snapshots for the audio loop."""
import base64
import copy
import json
import threading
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

    def token(self, home, name):
        return self.generation.get((home, None), 0), self.generation.get((home, _key(name)), 0)

    def add(self, home, name, samples, replace=False, token=None, only_new=False):
        with self.lock:
            if token is not None and token != self.token(home, name):
                return False
            dim = int(self.model.rsplit(":", 1)[1])
            if not samples or any(s["model"] != self.model or not s["emb"] or len(decode(s["emb"])) != dim
                                  for s in samples):
                raise ValueError("Incompatible samples")
            data = copy.deepcopy(self.read())
            people = data.setdefault(home, {})
            key = _key(name)
            old = people.get(key)
            if old and only_new:
                return False
            now = local_ts()
            p = people.setdefault(key, dict(name=name, created=now, model=self.model, samples=[],
                                             stats=dict(last_seen=None, sure=0, probable=0)))
            if replace:
                p["samples"] = []
            elif p["model"] != self.model:
                raise ValueError("Rebuild or replace the old profile first")
            by_id = {s["id"]: s for s in p["samples"] + samples}
            p.update(model=self.model, updated=now, samples=self._limit(list(by_id.values())))
            self._save(data)
            return True

    def _limit(self, samples):
        adapt = [s for s in samples if s["source"] == "adapt"]
        fixed = [s for s in samples if s["source"] != "adapt"]
        count = self.options.get("max_adapt", 40)
        return fixed[-self.options.get("max_enroll", 20):] + (adapt[-count:] if count else [])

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

    def delete(self, home, name=None):
        with self.lock:
            data = copy.deepcopy(self.read())
            people = data.get(home, {})
            key = _key(name) if name is not None else None
            removed = list(data.pop(home, {}).values()) if key is None else [people.pop(key, None)]
            self.generation[home, key] = self.generation.get((home, key), 0) + 1
            if not any(removed):
                return False
            self._save(data)
        for profile in removed:
            for s in profile["samples"]:
                if s.get("audio"):
                    self.archive.unlink(s["audio"])
        return True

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
