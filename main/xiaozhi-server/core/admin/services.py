"""Local application services shared by ingress and the robot's observation hooks."""
import logging
import threading
import time
from datetime import date
from pathlib import Path

from core import households
from core.board.kept import DrawingStore, Unreadable
from core.device_scope import private_logs, store_path
from core.learning.store import LearningStore
from core.utils.device_status import DeviceStatus
from core.utils.history_store import HistoryStore, valid_day
from core.utils.log_redact import safe_text
from core.utils.memory_digest import MemoryDigest
from plugins_func.functions import family_core

log = logging.getLogger(__name__)


class DrawingGone(Exception):
    """Somebody else has deleted it, by voice or on another page."""


class Services:
    def __init__(self, config, version="", scope=None):
        self.scope = scope
        self.config = config
        self.started = time.monotonic()
        self.version = version
        self.devices = DeviceStatus(config, store_path(config, "admin/devices.json"))
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._hourly, name="robi-housekeeping", daemon=True)
        self.voice = None
        self.learning = LearningStore(store_path(config, "learning.json"), scoped=bool(config.get("_scope_root")))
        self.drawings = DrawingStore(config)
        self.history = HistoryStore(config, self.devices)
        try:
            self.memories = MemoryDigest(config, self.history, path=store_path(config, "memories.json"), scope=scope)
            self.memories.busy = lambda: any(row["state"] == "talking" for row in self.devices.view().values())
            self.family = self.memories.family
            if self.history.voice_archive:
                from core.voiceid.service import VoiceService
                self.voice = VoiceService(config, self.history)
                self.family.on_forget = self.voice.profiles.delete
                self.family.on_rename = self.voice.profiles.rename
        except Exception:
            self.history.close()
            if self.history.voice_archive:
                self.history.voice_archive.close()
            raise

    def start(self):
        self.worker.start()

    def refresh(self, config, scope):
        self.memories.refresh(config, scope)
        self.scope = scope
        self.config = self.devices.config = self.history.config = config
        if self.voice:
            self.voice.config = config

    def _hourly(self):
        private_logs.set(bool(self.scope and not self.scope.legacy))
        cluster_at = time.monotonic() + 86400
        while not self.stop.is_set():
            if self.voice:
                try:
                    self.voice.archive.reconcile()
                except Exception:
                    log.exception("voiceid: archive reconciliation failed")
            self.learning.purge()
            try:
                self.history.housekeeping()
                self.memories.run()  # The digest rechecks its owner and settings before scanning.
            except Exception as exc:
                log.warning("Housekeeping failed (%s)", type(exc).__name__)
            if self.voice and self.voice.enabled and time.monotonic() >= cluster_at:
                try:
                    self.voice.clusters.run()
                except Exception:
                    log.exception("voiceid: clustering failed")
                cluster_at += 86400
            self.stop.wait(3600)

    def close(self):
        self.stop.set()
        if self.worker.is_alive():
            self.worker.join()
        if self.voice:
            self.voice.archive.stopping.set()
        self.history.close()
        if self.voice:
            self.family.on_forget = self.family.on_rename = None
            self.voice.close()
        self.devices.flush()

    def overview(self):
        ref = Path("/opt/ai-robot/FORK_REF")
        mem = store_path(self.config, "memories.json")
        days = self.history.days()
        devices = self.devices.view()
        setup = households._data(self.config) or {}
        if self.scope and self.scope._setup:
            devices = {k: v for k, v in devices.items() if k == self.scope.device_id}
        for device, info in setup.get("devices", {}).items():
            entry = devices.setdefault(device, {"online": 0, "turns_today": 0, "state": "offline"})
            entry.update(name=info.get("name", ""), household=info.get("household", "default"))
        return dict(version=self.version, fork=ref.read_text().strip()[:100] if ref.is_file() else "",
                    uptime=int(time.monotonic() - self.started), devices=devices,
                    history_bytes=sum(item["size"] for item in days),
                    memory_bytes=mem.stat().st_size if mem.exists() else 0,
                    today=date.today().isoformat())

    def prompts(self, query):
        """What the model was sent: of one turn, or the list of the day's turns."""
        history = self.history
        if "id" in query:
            return dict(calls=history.prompt(query["date"], query["id"]), thread=history.thread(query["date"], query["id"]))
        days = history.prompts.days()
        day = valid_day(query.get("date") or (days[0] if days else date.today().isoformat()))
        return dict(days=days, date=day, keep_days=history.prompts.keep_days, turns=history.prompt_turns(day))

    def turns(self, query):
        start = valid_day(query.get("from", date.today().isoformat()))
        end = valid_day(query.get("to", start))
        if end < start:
            raise ValueError("Invalid range")
        results = []
        needle = query.get("q", "").casefold()
        tool = query.get("tool", "").casefold()
        for day in self.history.dates():
            if start <= day <= end:
                for row in reversed(self.history.read(day)):
                    if any(query.get(k) and query[k] != row.get(k) for k in ("device_id", "household")):
                        continue
                    if needle and needle not in (row["user"] + " " + row["assistant"]).casefold():
                        continue
                    if tool:
                        calls = [c for c in row["tools"] if tool.replace(".", "_") in
                                 c["name"].casefold().replace(".", "_")]
                        if not calls:
                            continue
                        row["tools"] = calls
                    results.append(row)
        return results

    def families(self):
        setup = households._data(self.config) or {}
        names = set(setup.get("households", {})) | set(self.family.households()) | set(self.memories.list())
        names.update(info.get("household") or "default" for info in setup.get("devices", {}).values())
        return {h: [dict(m, age=family_core.current_age(m)) for m in self.family.members(h)]
                for h in sorted({str(name) for name in names or {"default"}})}  # A bare number in the YAML file is a name too.

    def member(self, method, body):
        household = household_name(body)
        if method == "DELETE":
            name = body["name"]
            if not isinstance(name, str) or not name.strip() or len(name) > family_core.MAX_NAME:
                raise ValueError("Invalid name")
            if not self.family.forget(household, name)[0]:
                raise KeyError("member")
        else:
            self.family.replace_member(household, body.get("original"), body)

    def kept_drawings(self):
        def of(household):
            try:
                rows = self.drawings.list(household)
                return dict(empty=self.drawings.empty(household), drawings=[
                    dict(id=row["id"], title=row["title"], date=row["date"], child=row["child"],
                         emojis=" ".join(part.split()[0] for part in row["op"]["parts"])) for row in reversed(rows)])
            except Unreadable:
                return dict(empty=False, unreadable=True, drawings=[])
        return {household: of(household) for household in dict.fromkeys([*self.families(), *self.drawings.households()])}

    def forget_drawings(self, body):
        household = household_name(body)
        if "id" in body:
            if not isinstance(body["id"], str):
                raise ValueError("Invalid drawing")
            if not self.drawings.delete(household, body["id"]):
                raise DrawingGone
        elif body.get("confirm") == "TÖRLÉS":
            self.drawings.delete_household(household)
        else:
            raise ValueError("Missing confirmation")

    def memory(self, action, body):
        household = household_name(body)
        if action == "reset":
            self.memories.reset(household, body["date"])
        elif action == "digest":
            self.memories.digest(household, body["date"], force=True)
        elif action == "today":
            self.memories.digest(household, date.today().isoformat(), force=True, partial=True)
        elif action == "fade":
            return self.memories.fade(household, force=True)
        elif action == "state":
            self.memories.mark(household, body["id"], body["action"])
        else:
            self.memories.change(household, body["id"], body if action == "PUT" else None)

    def memory_pages(self):
        entries = self.memories.list()
        return {h: dict(self.memories.page(h), digested_days=entries.get(h, {}).get("digested_days", []), closed=list(entries.get(h, {}).get("closed", {})))
                for h in dict.fromkeys([*self.families(), *entries])}


def household_name(body):
    name = body["household"]
    if not isinstance(name, str) or not name.strip() or len(name) > 100 or safe_text(name) != name:
        raise ValueError("Invalid household")
    return name
