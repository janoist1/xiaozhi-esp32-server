"""What the server and the gateway need of the Raspberry Pi: one sample a minute, summed per day, at rest and while somebody talks.

data/admin/usage_machine.json: {"days": {"2026-12-25": {"talk": {"server_cpu": [samples, sum, smallest, largest], ...}, "rest": {...}, "adopted": 7}},
"last": {"ts": ts, "server_memory": 1, ...}}. adopted: answers that were begun early and taken (core/early_start.py); the gateway counts them as drafts.
Numbers only. The files are read on a worker thread, and whatever cannot be read (macOS, an old gateway) is left out."""
import asyncio
import http.client
import json
import logging
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from core.utils import llm_select, turn_record
from core.utils.history_store import atomic_json

log = logging.getLogger(__name__)
PATH = "data/admin/usage_machine.json"
EVERY = 60  # s between samples
SAVE_EVERY = 300  # s; a crash loses no more than this
KEEP_DAYS = 60
STALE = 3 * EVERY  # s; a longer gap between two counters is no longer "this minute"
TIMEOUT = 3
STATES = ("talk", "rest")
METRICS = (*(f"{who}_{what}" for who in ("server", "gateway") for what in ("memory", "cpu", "network")), "free", "load", "temperature", "disk")
CGROUP, PROC, THERMAL = Path("/sys/fs/cgroup"), Path("/proc"), Path("/sys/class/thermal/thermal_zone0/temp")

_lock = threading.Lock()
_write_lock = threading.Lock()
_data = None
_saved = _dirty = 0
_before = {}  # counters of the previous sample: {"server": (monotonic s, cpu_usec, network)}
_seen = 0  # connections of robots until the previous sample


# --- The store -------------------------------------------------------------------------------------------------------------

def _clean(raw):
    days = {}
    for day, item in raw["days"].items():
        date.fromisoformat(day)
        days[day] = {state: {name: [int(row[0]), *(float(n) for n in row[1:4])] for name, row in item.get(state, {}).items() if name in METRICS and len(row) == 4}
                     for state in STATES}
        days[day]["adopted"] = int(item.get("adopted", 0))
    return {"days": days, "last": {k: float(v) for k, v in raw["last"].items() if k in ("ts", *METRICS)}}


def _load():
    global _data
    if _data is None:
        try:
            _data = _clean(json.loads(Path(PATH).read_text(encoding="utf-8")))
        except FileNotFoundError:
            _data = {"days": {}, "last": {}}
        except Exception as exc:
            log.warning("Damaged usage file put aside (%s)", type(exc).__name__)
            _data = {"days": {}, "last": {}}
            try:
                os.replace(PATH, PATH + ".damaged")
            except OSError:
                pass
    return _data


def _today():
    days = _load()["days"]
    row = days.setdefault(date.today().isoformat(), {**{state: {} for state in STATES}, "adopted": 0})
    for old in sorted(days)[:-KEEP_DAYS]:
        del days[old]
    return row


def adopted():
    """An answer that was begun early has become the answer. Only memory."""
    global _dirty
    with _lock:
        _today()["adopted"] += 1
        _dirty += 1


def add(state, values):
    global _dirty
    with _lock:
        rows = _today()[state]
        for name, value in values.items():
            n, total, low, high = rows.get(name) or (0, 0, value, value)
            rows[name] = [n + 1, round(total + value, 2), min(low, value), max(high, value)]
        _load()["last"] = {"ts": int(time.time()), **values}
        _dirty += 1


def save(now=False):
    """At most every SAVE_EVERY seconds, or at once at the stop. Writes to the disk: never on the event loop."""
    global _saved, _dirty
    with _write_lock:
        with _lock:
            if not _dirty or not now and _saved and time.monotonic() - _saved < SAVE_EVERY:
                return
            snapshot, _dirty, _saved = json.loads(json.dumps(_data)), 0, time.monotonic()
        atomic_json(Path(PATH), snapshot)


def read():
    with _lock:
        return json.loads(json.dumps(_load()))


def reset_cache():
    """Tests / file edited by hand: read again on next access."""
    global _data, _saved, _dirty, _seen
    with _lock:
        _data, _saved, _dirty, _seen = None, 0, 0, 0
        _before.clear()


# --- One sample ------------------------------------------------------------------------------------------------------------

def _text(path):
    try:
        return path.read_text()
    except OSError:
        return ""


def _field(text, name):
    return next((int(line.split()[1]) for line in text.splitlines() if line.split(" ")[0] == name), None)


def container():
    """This container, in the words of the gateway's machine block (gateway/usage.py there)."""
    memory = _text(CGROUP / "memory.current").strip()
    lines = [line.split(":", 1) for line in _text(PROC / "net/dev").splitlines() if ":" in line]
    net = [counts.split() for name, counts in lines if name.strip() != "lo"]
    return {"memory": int(memory) if memory.isdigit() else None, "cache": _field(_text(CGROUP / "memory.stat"), "inactive_file"),
            "cpu_usec": _field(_text(CGROUP / "cpu.stat"), "usage_usec"), "network": sum(int(n[0]) + int(n[8]) for n in net) if net else None}


def _measured(who, machine, now):
    """Bytes of memory without the cache that the kernel gives back, percent of one core, and bytes per second."""
    found = {}
    if machine.get("memory") is not None:
        found["memory"] = max(0, machine["memory"] - (machine.get("cache") or 0))
    before, counters = _before.get(who), (now, machine.get("cpu_usec"), machine.get("network"))
    _before[who] = counters
    if before and 0 < now - before[0] <= STALE:
        for name, i, scale in (("cpu", 1, 1e4), ("network", 2, 1)):
            if None not in (before[i], counters[i]) and counters[i] >= before[i]:  # A smaller one: it was started again.
                found[name] = round((counters[i] - before[i]) / scale / (now - before[0]), 2)
    return {f"{who}_{name}": value for name, value in found.items()}


def _host():
    found = {}
    if (free := _field(_text(PROC / "meminfo"), "MemAvailable:")) is not None:
        found["free"] = free * 1024
    if load := _text(PROC / "loadavg").split():
        found["load"] = float(load[0])
    if (heat := _text(THERMAL).strip()).isdigit():
        found["temperature"] = int(heat) / 1000
    try:
        found["disk"] = shutil.disk_usage("data").free
    except OSError:
        pass
    return found


def gateway(config, days):
    """(state, answer) of the gateway's usage route: "ok", "none" (the model is not behind the gateway), "old" or "down". Blocking."""
    try:
        name = (config.get("selected_module") or {}).get("LLM")
        options = llm_select.effective(config, name)
        if not options.get(llm_select.KEEP_WARM):
            return "none", {}
        url = options["base_url"] if "base_url" in options else options.get("url")
        request = urllib.request.Request(f"{url.rstrip('/')}/usage?days={days}", headers={"Authorization": f"Bearer {options.get('api_key') or ''}"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            data = json.load(answer)
        known = isinstance(data, dict) and all(isinstance(data.get(key), dict) for key in ("days", "limits", "machine"))
        return ("ok", data) if known else ("old", {})
    except urllib.error.HTTPError as exc:
        exc.close()
        return "old" if exc.code == 404 else "down", {}
    except (KeyError, TypeError, AttributeError):
        return "none", {}
    except (OSError, ValueError, http.client.HTTPException):
        return "down", {}


def sample(config):
    """The state is that of the whole minute: a short talk between two samples counts as talk."""
    global _seen
    count, live = turn_record.activity()
    talk, _seen = live or count != _seen, count
    values = _measured("server", container(), time.monotonic())
    values.update(_measured("gateway", gateway(config, 0)[1].get("machine") or {}, time.monotonic()))
    values.update(_host())
    add("talk" if talk else "rest", values)


async def run(registry):
    """registry: whose config is the current one."""
    failed = ""

    def once():
        sample(registry.config)
        save()

    try:
        while True:
            try:
                await asyncio.to_thread(once)
                failed = ""
            except Exception as exc:
                if failed != type(exc).__name__:  # Once, not every minute.
                    failed = type(exc).__name__
                    log.warning("No usage sample (%s)", failed)
            await asyncio.sleep(EVERY)
    finally:
        try:
            await asyncio.to_thread(save, True)
        except Exception as exc:
            log.warning("Usage not saved (%s)", type(exc).__name__)
