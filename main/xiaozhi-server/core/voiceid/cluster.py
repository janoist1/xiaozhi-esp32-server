"""Offline, household-local grouping. Never send voice data to a naming service."""
import json
import threading
import uuid
from collections import defaultdict
from datetime import date, timedelta

import numpy as np

from core.utils.history_store import atomic_json
from .decide import unit
from .store import decode, encode, sample


def groups(rows, profiles, options):
    from scipy.cluster.hierarchy import fcluster, linkage

    minimum = options.get("cluster_min_turns", 5)
    if len(rows) < max(2, minimum):
        return
    matrix = np.stack([decode(r["emb"]) for r in rows])
    tree = linkage(matrix, method="average", metric="cosine")
    labels = fcluster(tree, options.get("cluster_distance", .45), criterion="distance")
    members = defaultdict(list)
    for i, label in enumerate(labels):
        members[label].append(i)
    for indices in members.values():
        if len(indices) < minimum:
            continue
        center = unit(matrix[indices].mean(axis=0))
        if any(center @ v >= options.get("probable_threshold", .45) for v in profiles.values()):
            continue
        # Order by representativeness for later human assignment.
        indices.sort(key=lambda i: float(matrix[i] @ center), reverse=True)
        yield center, [rows[i] for i in indices]


class Clusters:
    def __init__(self, service):
        self.svc = service
        self.archive = service.archive
        self.path = self.archive.root / "clusters.json"
        self.dismissed = self.archive.root / "dismissed.json"
        self.lock = threading.Lock()

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def run(self):
        with self.lock:
            revision = self.archive.revision
            options = self.svc.options
            start = date.today() - timedelta(days=options.get("cluster_days", 30) - 1)
            ignored = set(json.loads(self.dismissed.read_text())) if self.dismissed.exists() else set()
            candidates = defaultdict(list)
            texts = {}
            profiles = self.svc.profiles
            profiles.read()
            for day in self.archive.days():
                if day < start.isoformat():
                    break
                rows = [r for r in self.archive.read(day)
                        if r["decision"]["level"] == "unknown" and r["emb"] and r["model"] == profiles.model
                        and r["speech_s"] >= options.get("cluster_min_s", 1.5) and r["id"] not in ignored]
                if not rows:
                    continue
                texts.update({r["id"]: r["user"][:200] for r in self.svc.history.read(day)})
                for row in rows:
                    candidates[row["household"]].append(row)
            result = []
            for home, rows in candidates.items():
                for center, members in groups(rows, profiles.centroids.get(home, {}), options):
                    ids = [r["id"] for r in members]
                    times = [r["ts"] for r in members]
                    # TODO: optional name suggestions from these sample texts, with human approval.
                    result.append(dict(household=home, id=uuid.uuid4().hex, turn_ids=ids, size=len(ids),
                                       start=min(times), end=max(times), centroid=encode(center),
                                       texts=[texts[k] for k in ids if texts.get(k)][:5]))
            with self.archive.lock:
                if revision == self.archive.revision:
                    atomic_json(self.path, result)

    def resolve(self, home, cluster_id, name=None):
        with self.lock, self.archive.lock:
            items = self.read()
            item = next((x for x in items if x["household"] == home and x["id"] == cluster_id), None)
            if not item:
                raise KeyError("cluster")
            ids = item["turn_ids"]
            if name:
                best = ids[:self.svc.options.get("cluster_samples", 10)]
                rows = {r["id"]: r for day in self.archive.days() if item["start"][:10] <= day <= item["end"][:10]
                        for r in self.archive.read(day) if r["household"] == home and r["id"] in best}
                self.svc.profiles.add(home, name, [sample(rows[i], "admin") for i in best])
            else:
                ignored = set(json.loads(self.dismissed.read_text())) if self.dismissed.exists() else set()
                atomic_json(self.dismissed, sorted(ignored.union(ids)))
            items.remove(item)
            atomic_json(self.path, items)
