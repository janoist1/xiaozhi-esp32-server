"""ai-robot: which TTS engine and voice each device speaks with, plus per-engine usage metrics.

Selection (data/admin/tts_voices.json, written by the admin panel and the tts_voice tool):
    {"aa:bb:cc:dd:ee:ff": {"engine": "piper", "voice": "hu_HU-imre-medium", "by": "voice", "ts": 1766300000}}
No entry = the router's default. Read on every segment (cached in memory, file written atomically), so a
change applies from the next sentence without a restart, and it survives a restart.

Metrics (data/tts_metrics.json): per day, per device, per engine: chars, segments, errors, fallbacks,
cache hits and time to first audio (sum/count/max). Costs = chars x the engine's price_per_m. Flushed at most
every FLUSH_SECONDS, and on demand (admin view). Only counts and timings: no text is stored.
"""
import json
import os
import threading
import time

from core.households import normalize

SELECT_PATH = "data/admin/tts_voices.json"
METRICS_PATH = "data/tts_metrics.json"
FLUSH_SECONDS = 60
KEEP_DAYS = 62

_lock = threading.Lock()
_selection = None
_metrics = None
_dirty_at = None


# ---------------------------------------------------------------- selection
def _write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def selections():
    global _selection
    with _lock:
        if _selection is None:
            _selection = {k: v for k, v in _load(SELECT_PATH).items() if isinstance(v, dict) and v.get("engine")}
        return {k: dict(v) for k, v in _selection.items()}


def get(device_id):
    """{"engine", "voice"} for this device, or None (= default)."""
    if not device_id:
        return None
    return selections().get(normalize(device_id))


def set(device_id, engine, voice=None, by="admin"):  # noqa: A001 - module API: tts_select.set(...)
    device = normalize(device_id)
    if not device or len(device) > 64:
        raise ValueError("Invalid device")
    if not isinstance(engine, str) or not engine or len(engine) > 64:
        raise ValueError("Invalid engine")
    if voice is not None and (not isinstance(voice, str) or len(voice) > 128):
        raise ValueError("Invalid voice")
    selections()
    global _selection
    with _lock:
        data = dict(_selection)
        data[device] = {"engine": engine, "voice": voice, "by": by, "ts": int(time.time())}
        _write_json(SELECT_PATH, data)
        _selection = data
    return dict(data[device])


def clear(device_id):
    selections()
    global _selection
    with _lock:
        data = dict(_selection)
        if data.pop(normalize(device_id), None) is not None:
            _write_json(SELECT_PATH, data)
        _selection = data


def reset_cache():
    """Tests / file edited by hand: re-read on next access."""
    global _selection, _metrics, _dirty_at
    with _lock:
        _selection = _metrics = _dirty_at = None


# ---------------------------------------------------------------- metrics
_FIELDS = ("chars", "segments", "errors", "fallbacks", "cache_hits", "ttfa_ms_sum", "ttfa_n", "ttfa_ms_max")


def _metrics_data():
    global _metrics
    if _metrics is None:
        _metrics = _load(METRICS_PATH)
    return _metrics


def record(device_id, engine, chars=0, ttfa=None, error=False, fallback=False, cache_hit=False):
    """Count one segment (or one failed attempt) for device x engine, today."""
    global _dirty_at
    day = time.strftime("%Y-%m-%d")
    device = normalize(device_id) or "?"
    with _lock:
        data = _metrics_data()
        for old in sorted(data)[:-KEEP_DAYS]:
            data.pop(old, None)
        row = data.setdefault(day, {}).setdefault(device, {}).setdefault(engine, dict.fromkeys(_FIELDS, 0))
        row["chars"] += int(chars)
        row["segments"] += 0 if error else 1
        row["errors"] += int(bool(error))
        row["fallbacks"] += int(bool(fallback))
        row["cache_hits"] += int(bool(cache_hit))
        if ttfa is not None:
            ms = int(ttfa * 1000)
            row["ttfa_ms_sum"] += ms
            row["ttfa_n"] += 1
            row["ttfa_ms_max"] = max(row["ttfa_ms_max"], ms)
        now = time.monotonic()
        if _dirty_at is None:
            _dirty_at = now
        if now - _dirty_at >= FLUSH_SECONDS:
            _flush_locked()


def _flush_locked():
    global _dirty_at
    if _metrics is not None:
        try:
            _write_json(METRICS_PATH, _metrics)
        except OSError:
            pass
    _dirty_at = None


def flush():
    with _lock:
        if _dirty_at is not None:
            _flush_locked()


def daily_characters(device_id=None):
    """Only recorded totals for this device (None: for all), including unflushed segments."""
    device = normalize(device_id)
    totals = {}
    with _lock:
        for day, devices in _metrics_data().items():
            engines = devices.values() if device_id is None else [devices.get(device, {})]
            counts = [r["chars"] for rows in engines for r in rows.values() if "chars" in r]
            if counts:
                totals[day] = sum(counts)
    return totals


def summary(days=31, prices=None):
    """Totals per engine and per device x engine over the last `days` days, with a cost estimate (USD)."""
    prices = prices or {}
    with _lock:
        data = json.loads(json.dumps(_metrics_data()))
    per_engine, per_device = {}, {}
    for day in sorted(data)[-days:]:
        for device, engines in data[day].items():
            for engine, row in engines.items():
                for target in (per_engine.setdefault(engine, dict.fromkeys(_FIELDS, 0)),
                               per_device.setdefault(device, {}).setdefault(engine, dict.fromkeys(_FIELDS, 0))):
                    for key in _FIELDS:
                        if key == "ttfa_ms_max":
                            target[key] = max(target[key], row.get(key, 0))
                        else:
                            target[key] += row.get(key, 0)

    def finish(row, engine):
        row["ttfa_ms_avg"] = int(row["ttfa_ms_sum"] / row["ttfa_n"]) if row["ttfa_n"] else None
        price = prices.get(engine)
        row["cost_usd"] = round(row["chars"] * price / 1e6, 4) if price is not None else None
        return row

    return {"days": min(days, len(data)),
            "engines": {e: finish(r, e) for e, r in per_engine.items()},
            "devices": {d: {e: finish(r, e) for e, r in rows.items()} for d, rows in per_device.items()}}
