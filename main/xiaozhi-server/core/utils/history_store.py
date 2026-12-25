"""Local turn log. Only the writer touches disk on behalf of voice turns."""
import gzip
import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

from core import households
from core.device_scope import checked_path, private_logs, store_path
from core.utils.log_redact import safe_payload, safe_text
from core.utils.prompt_log import PromptLog

log = logging.getLogger(__name__)


def local_ts():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def valid_day(day):
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("Invalid date")
    return day


def household_of(config, device):
    info = households.device_info(config, device)
    return info[1] if info else "default"


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as out:
        try:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


class HistoryStore:
    def __init__(self, config, devices=None):
        self.config = config
        options = config.get("history") or {}
        self.enabled = options.get("enabled", True)
        self.root = Path(options.get("dir") or "data/history")
        self.archive_after = int(options.get("archive_after_days", 3))
        self.max_days = int(options.get("max_days", 0))
        self.devices = devices
        # Keep deletion working if recording was switched off after collecting data.
        self.voice_archive = None
        if not config.get("_scope_root") and (config.get("voiceprint_local") or store_path(config, "voiceprint").is_dir()):
            from core.voiceid.archive import Archive
            self.voice_archive = Archive(config.get("voiceprint_local") or {})
        self.prompts = PromptLog(self.root, options, scoped=bool(config.get("_scope_root")))
        self.lock = threading.RLock()
        self.index = {}
        self.digests = {}
        self.pending = queue.Queue(256)
        self.worker = threading.Thread(target=self._write_loop, daemon=True, name="history")
        self.worker.start()

    def append(self, turn):
        try:
            if self.enabled or self.devices:
                self.pending.put_nowait(dict(turn, id=turn.get("id") or uuid.uuid4().hex,
                                             ts=turn.get("ts") or local_ts()))
        except Exception as exc:
            log.warning("History enqueue failed (%s)", type(exc).__name__)

    def _write_loop(self):
        private_logs.set(bool(self.config.get("_scope_root")))
        while True:
            turn = self.pending.get()
            try:
                if turn is None:
                    return
                device = turn.get("device_id", "")
                if "household" not in turn:
                    turn["household"] = household_of(self.config, device)
                if self.devices and device:
                    self.devices.turn(device, turn)
                if self.enabled:
                    self._write(turn)
            except Exception as exc:
                log.warning("History write failed (%s)", type(exc).__name__)
            finally:
                self.pending.task_done()

    def close(self):
        self.pending.put(None)
        self.worker.join()

    def _paths(self, day):
        name = valid_day(day) + ".jsonl"
        if self.config.get("_scope_root"):
            return checked_path(self.root, name), checked_path(self.root, "archive/" + name + ".gz")
        return self.root / name, self.root / "archive" / (name + ".gz")

    def _path(self, day):
        plain, archive = self._paths(day)
        return plain if plain.exists() or not archive.exists() else archive

    @staticmethod
    def _open(path, mode):
        return (gzip.open if path.suffix == ".gz" else open)(path, mode, encoding="utf-8")

    def _write(self, turn):
        # Allowlist turn fields. Never serialize connection objects, packets or audio.
        row = {key: turn[key] for key in ("id", "ts", "session_id", "latency", "flags") if key in turn}
        if isinstance(turn.get("voice"), dict):
            row["voice"] = {key: turn["voice"].get(key) for key in
                            ("name", "level", "score", "margin", "speech_s", "wait_ms")}
            snapshot = turn.get("_voice_turn")
            if snapshot:
                snapshot.audio_ready.wait(timeout=5)
                row["audio"] = snapshot.row["audio"]
            elif isinstance(turn.get("audio"), str):
                row["audio"] = turn["audio"]
        if isinstance(turn.get("kids"), dict):
            row["kids"] = {key: safe_text(value) if isinstance(value, str) else value for key, value in turn["kids"].items()
                           if key in ("mode", "age", "grade", "band", "source", "guess", "subject", "child", "item", "move")
                           and isinstance(value, (str, int, type(None)))}
        thread = turn.get("thread") or {}
        if thread:  # Numbers only. The note itself lies with the requests of the turn and goes with them.
            row["thread"] = {"mode": thread.get("mode"), "ms": thread.get("ms", [])}
        for key in ("device_id", "household", "user", "assistant"):
            row[key] = safe_text(turn.get(key, ""))
        row["tools"] = []
        for call in turn.get("tools", []):
            clean = safe_payload(call)
            # MCP maps dots to underscores. These public tool identifiers can look
            # like long base64 strings; keep the original spelling for filtering.
            name = call.get("name", "")
            if re.fullmatch(r"self[._]bag[._][a-z_]{1,32}", name):
                clean["name"] = name
            for key in ("result", "error"):
                if key in clean:
                    clean[key] = str(clean[key] if clean[key] is not None else "")[:400]
            row["tools"].append(clean)
        line = json.dumps(row, ensure_ascii=False) + "\n"
        with self.lock:
            day = row["ts"][:10]
            path = self._path(day)
            self.index.pop(day, None)
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._open(path, "at") as out:
                out.write(line)
            self.prompts.write(day, row["id"], turn.get("prompts"), thread if "note" in thread else None)

    def read(self, day):
        self.pending.join()
        with self.lock:
            return self._read_locked(day)

    def _read_locked(self, day):
        path = self._path(day)
        if not path.exists():
            return []
        rows = []
        with self._open(path, "rt") as source:
            for line in source:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not {"id", "ts", "household", "device_id", "user", "assistant", "tools"} <= row.keys():
                        raise ValueError("Invalid history record")
                    rows.append(row)
                except ValueError:
                    log.warning("Skipping malformed history line")
        return rows

    def prompt(self, day, turn_id):
        self.pending.join()
        with self.lock:
            return self.prompts.read(valid_day(day), turn_id)

    def thread(self, day, turn_id):
        self.pending.join()
        with self.lock:
            return self.prompts.thread(valid_day(day), turn_id)

    def prompt_turns(self, day):
        """The turns of the day whose requests were kept, newest first."""
        rows = self.read(day)
        with self.lock:
            kept = self.prompts.ids(day)
        return [dict(id=row["id"], ts=row["ts"], user=row["user"]) for row in reversed(rows) if row["id"] in kept]

    def dates(self):
        with self.lock:
            dates = set()
            for folder, suffix in ((self.root, ".jsonl"), (self.root / "archive", ".jsonl.gz")):
                if self.config.get("_scope_root"):
                    checked_path(folder, ".")
                for path in folder.glob("*" + suffix):
                    try:
                        dates.add(valid_day(path.name[:-len(suffix)]))
                    except ValueError:
                        pass
            return sorted(dates, reverse=True)

    def days(self):
        self.pending.join()
        results = []
        for day in self.dates():
            with self.lock:
                path = self._path(day)
                if not path.exists():
                    continue
                stat = path.stat()
                key = (stat.st_mtime_ns, stat.st_size, path)
                if self.index.get(day, (None,))[0] != key:
                    rows = self._read_locked(day)
                    self.index[day] = key, dict(date=day, count=len(rows), size=stat.st_size,
                                                archived=path.suffix == ".gz",
                                                devices=sorted({r["device_id"] for r in rows}),
                                                households=sorted({r["household"] for r in rows}))
                results.append(self.index[day][1])
        return results

    def digest(self, day, kind, make):
        """make(rows of the day), kept until the day's file changes. `kind` tells apart what is made from the same day."""
        with self.lock:
            path = self._path(day)
            if not path.exists():
                return make([])
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size, path)
            if self.digests.get((day, kind), (None,))[0] != key:
                self.digests[day, kind] = key, make(self._read_locked(day))
            return self.digests[day, kind][1]

    def delete_turn(self, day, turn_id):
        if not self.delete_matching(day, lambda row: row["id"] == turn_id):
            raise KeyError("turn")

    def delete_matching(self, day, matches):
        """Filter and rewrite under one lock, including mixed legacy days."""
        self.pending.join()
        with self.lock:
            path = self._path(day)
            rows = self._read_locked(day)
            keep, removed = [], set()
            for row in rows:
                if matches(row):
                    removed.add(row["id"])
                else:
                    keep.append(row)
            if not removed:
                return False
            if self.voice_archive:
                for turn_id in removed:
                    self.voice_archive.delete(day, turn_id)
            if not keep:
                self._remove(day)
                return True
            self.prompts.delete(day, removed)
            tmp = path.with_name(".rewrite" + path.suffix)
            if self.config.get("_scope_root"):
                checked_path(tmp.parent, tmp.name)
            try:
                with self._open(tmp, "wt") as out:
                    for row in keep:
                        out.write(json.dumps(row, ensure_ascii=False) + "\n")
                os.replace(tmp, path)
                self.index.pop(day, None)
            finally:
                tmp.unlink(missing_ok=True)
            return True

    def _remove(self, day):
        for path in self._paths(day):
            path.unlink(missing_ok=True)
        self.prompts.remove(day)
        self.index.pop(day, None)

    def delete_day(self, day):
        self.pending.join()
        with self.lock:
            if self.voice_archive:
                self.voice_archive.delete(valid_day(day), history_ids=(r["id"] for r in self._read_locked(day)))
            self._remove(day)

    def delete_all(self):
        self.pending.join()
        with self.lock:
            if self.voice_archive:
                self.voice_archive.delete()
            for day in {*self.dates(), *self.prompts.days()}:
                self._remove(day)

    def housekeeping(self, today=None):
        self.pending.join()
        with self.lock:
            self.prompts.expire(today or date.today())
        for day in self.dates():
            age = ((today or date.today()) - date.fromisoformat(day)).days
            try:
                with self.lock:
                    if self.max_days > 0 and age > self.max_days:
                        self._remove(day)
                        continue
                    plain, archive = self._paths(day)
                    if age <= self.archive_after or not plain.exists():
                        continue
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    tmp = archive.with_suffix(".tmp")
                    if self.config.get("_scope_root"):
                        checked_path(tmp.parent, tmp.name)
                    try:
                        with plain.open("rb") as source, gzip.open(tmp, "wb") as out:
                            shutil.copyfileobj(source, out)
                        os.replace(tmp, archive)
                        plain.unlink()
                    finally:
                        tmp.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("History archive failed (%s)", type(exc).__name__)
