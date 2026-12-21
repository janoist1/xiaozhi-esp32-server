"""Small, coalesced device snapshots. Live socket counts never survive restart."""
import json
import logging
import threading
from contextvars import copy_context
from datetime import date, datetime, timedelta
from pathlib import Path

from core import households
from core.utils.history_store import atomic_json, household_of, local_ts
from core.utils.log_redact import safe_text

log = logging.getLogger(__name__)
# The robot keeps a WebSocket only while it talks; between wake-ups it is idle with no connection.
# Seen (OTA check at boot, connect, disconnect) within this window = asleep, waiting for the wake word.
IDLE_WINDOW = timedelta(hours=24)


def _parse(ts):
    try:
        value = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return value if value.tzinfo else value.astimezone()


def device_state(row, now=None):
    """(state, last_seen): talking (socket open), idle (seen recently, waiting for the wake word) or offline."""
    seen = [t for t in (_parse(row.get(k)) for k in ("last_ota", "last_connect", "last_disconnect")
                        if row.get(k)) if t]
    last = max(seen) if seen else None
    if row.get("online"):
        return "talking", last
    now = now or datetime.now().astimezone()
    if last and now - last <= IDLE_WINDOW:
        return "idle", last
    return "offline", last


class DeviceStatus:
    def __init__(self, config, path="data/admin/devices.json"):
        self.config = config
        self.path = Path(path)
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        self.timer = None
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            for entry in self.data.values():
                entry["online"] = 0
        except FileNotFoundError:
            self.data = {}
        except Exception:
            log.warning("Cannot restore device snapshot")
            self.data = {}

    def snapshot(self):
        today = date.today().isoformat()
        with self.lock:
            return {key: dict(item, turns_today=item.get("turns_today", 0)
                              if item.get("last_turn", "")[:10] == today else 0)
                    for key, item in self.data.items()}

    def view(self, now=None):
        """snapshot() plus state and last_seen for the panel (not persisted)."""
        rows = self.snapshot()
        for row in rows.values():
            state, last = device_state(row, now)
            row.update(state=state, last_seen=last.isoformat(timespec="seconds") if last else None)
        return rows

    def flush(self):
        with self.writer:
            with self.lock:
                if self.timer:
                    self.timer.cancel()
                    self.timer = None
            try:
                if self.config.get("_scope_root"):
                    from core.device_scope import store_path
                    store_path(self.config, "admin/devices.json")
                atomic_json(self.path, self.snapshot())
            except Exception:
                log.warning("Cannot persist device snapshot")

    def _update(self, device, change=0, **fields):
        try:
            device = households.normalize(device)
            if not device:
                return
            household = household_of(self.config, device)
            with self.lock:
                row = self.data.setdefault(safe_text(device), {})
                if "last_turn" in fields:
                    count = row.get("turns_today", 0) if (
                        row.get("last_turn", "")[:10] == fields["last_turn"][:10]) else 0
                    row["turns_today"] = count + 1
                row.update(fields, household=household, online=max(0, row.get("online", 0) + change))
                if self.timer is None:
                    self.timer = threading.Timer(5, copy_context().run, args=(self.flush,))
                    self.timer.daemon = True
                    self.timer.start()
        except Exception:
            log.warning("Cannot update device snapshot")

    def ota(self, device, firmware, board, ip):
        self._update(device, last_ota=local_ts(), firmware=safe_text(firmware)[:100],
                     board=safe_text(board)[:100], ip=safe_text(ip)[:80])

    def connect(self, device, ip):
        self._update(device, 1, last_connect=local_ts(), ip=safe_text(ip)[:80])

    def disconnect(self, device, code=None, side=None):
        self._update(device, -1, last_disconnect=local_ts(), close_code=code, close_side=side)

    def turn(self, device, row):
        self._update(device, last_turn=row["ts"], latency=row.get("latency", {}))
