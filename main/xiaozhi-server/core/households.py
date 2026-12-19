"""ai-robot: households, per-device profiles, allowlist and usage limits (mounted as core/households.py).

Why: upstream xiaozhi hands a WebSocket token to anyone who POSTs to /xiaozhi/ota/, and runs every device on
the same modules. We want: only known devices; each device belongs to a household; a household has a profile
(which LLM/ASR/TTS module of .config.yaml it uses: own robot -> claude-bridge, other homes -> Claude API or
NanoGPT) and limits (ASR minutes, LLM calls), with usage counted per device and household.

Config (server.auth in .config.yaml):
  households_file: data/households.yaml      # preferred
  known_devices_file: data/known_devices.txt # legacy plain allowlist (one Device-Id per line), no profiles

households.yaml:
  profiles:                 # module names must exist in .config.yaml (LLM:, ASR:, TTS: sections)
    own:   {LLM: ClaudeBridgeLLM, ASR: AzureASR, TTS: AzureTTS}
    guest: {LLM: NanoGPTLLM}  # unset modules = the server default (selected_module)
  households:
    home: {profile: own, limits: {asr_minutes_per_day: 60, asr_minutes_per_month: 240, llm_calls_per_day: 300}}
  devices:                  # Device-Id = robot Wi-Fi MAC
    "aa:bb:cc:dd:ee:ff": {household: home, name: Robi}

The file is re-read when it changes (no restart). A missing/broken file refuses every device (fail closed).
Usage is kept in data/usage.json (daily and monthly buckets per device and household).
"""
import json
import os
import threading
import time

import yaml

_lock = threading.Lock()
_cache = {"path": None, "mtime": None, "data": None}
_usage_lock = threading.Lock()
MODULE_KINDS = ("LLM", "ASR", "TTS", "VLLM")


def normalize(device_id) -> str:
    return (device_id or "").strip().lower().replace("-", ":")


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def _auth(config):
    return (config.get("server", {}) or {}).get("auth", {}) or {}


def enabled(config) -> bool:
    a = _auth(config)
    return bool(a.get("households_file") or a.get("known_devices_file"))


def _load_txt(path):
    devices = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                devices[normalize(line.split()[0])] = {}
    return {"profiles": {}, "households": {}, "devices": devices}


def _load_yaml(path):
    with open(path, encoding="utf-8") as f:
        d = yaml.safe_load(f) or {}
    return {"profiles": d.get("profiles") or {}, "households": d.get("households") or {},
            "devices": {normalize(k): (v or {}) for k, v in (d.get("devices") or {}).items()}}


def _data(config):
    a = _auth(config)
    if a.get("households_file"):
        path, loader = _abs(a["households_file"]), _load_yaml
    elif a.get("known_devices_file"):
        path, loader = _abs(a["known_devices_file"]), _load_txt
    else:
        return None
    with _lock:
        try:
            mtime = os.stat(path).st_mtime
            if _cache["path"] != path or _cache["mtime"] != mtime:
                _cache.update(path=path, mtime=mtime, data=loader(path))
        except Exception:
            _cache.update(path=path, mtime=None, data={"profiles": {}, "households": {}, "devices": {}})
        return _cache["data"]


def is_known(config, device_id) -> bool:
    """True if no allowlist is configured, or the device is on it."""
    d = _data(config)
    return True if d is None else normalize(device_id) in d["devices"]


def device_info(config, device_id):
    """(device entry, household name, household entry, profile dict) or None for unknown/no allowlist."""
    d = _data(config)
    if d is None:
        return None
    dev = d["devices"].get(normalize(device_id))
    if dev is None:
        return None
    hh_name = dev.get("household") or "default"
    hh = d["households"].get(hh_name) or {}
    profile = dict(d["profiles"].get(hh.get("profile") or "", {}) or {})
    profile.update(dev.get("modules") or {})  # per-device override: devices.<id>.modules: {LLM: ...}
    return dev, hh_name, hh, profile


def private_config(common_config, device_id) -> dict:
    """xiaozhi `private_config` for this device: only the module kinds whose profile differs from the server
    default, in the shape connection._initialize_private_config_async expects. {} = use the defaults."""
    info = device_info(common_config, device_id)
    if not info:
        return {}
    _, _, _, profile = info
    sel = common_config.get("selected_module", {})
    # only the changed kinds: upstream's check_*_update/initialize_modules read selected_module.<kind> + <kind>
    out = {"selected_module": {}}
    changed = False
    for kind in MODULE_KINDS:
        name = profile.get(kind)
        if not name or name == sel.get(kind):
            continue
        if name not in (common_config.get(kind) or {}):
            raise ValueError(f"profile module {kind}:{name} is not defined in .config.yaml")
        out["selected_module"][kind] = name
        out[kind] = common_config[kind]
        changed = True
    return out if changed else {}


# ---------------------------------------------------------------- usage
def _usage_path():
    return os.path.join(os.getcwd(), "data", "usage.json")


def _read_usage():
    try:
        with open(_usage_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _bucket_keys():
    t = time.localtime()
    return time.strftime("%Y-%m-%d", t), time.strftime("%Y-%m", t)


def usage(config, device_id):
    """Current {day:{...}, month:{...}} counters of the device's household."""
    info = device_info(config, device_id)
    hh = f"household:{info[1]}" if info else "household:?"
    day, month = _bucket_keys()
    u = _read_usage()
    return {"day": u.get("day", {}).get(day, {}).get(hh, {}), "month": u.get("month", {}).get(month, {}).get(hh, {})}


def record(config, device_id, kind: str, amount: float):
    """Add `amount` to counter `kind` (asr_seconds, llm_calls) for the device and its household."""
    info = device_info(config, device_id)
    keys = [f"device:{normalize(device_id)}"] + ([f"household:{info[1]}"] if info else [])
    day, month = _bucket_keys()
    with _usage_lock:
        u = _read_usage()
        for scope, b in (("day", day), ("month", month)):
            buckets = u.setdefault(scope, {})
            for old in sorted(buckets)[:-62]:  # keep ~2 months of days / 5 years of months
                buckets.pop(old, None)
            for k in keys:
                c = buckets.setdefault(b, {}).setdefault(k, {})
                c[kind] = round(c.get(kind, 0) + amount, 2)
        tmp = _usage_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(u, f, separators=(",", ":"))
        os.replace(tmp, _usage_path())


def over_limit(config, device_id, kind: str):
    """Name of the exceeded limit for `kind` ('asr' or 'llm'), or None."""
    info = device_info(config, device_id)
    if not info:
        return None
    limits = info[2].get("limits") or {}
    u = usage(config, device_id)
    checks = {
        "asr": (("asr_minutes_per_day", "day", "asr_seconds", 60), ("asr_minutes_per_month", "month", "asr_seconds", 60)),
        "llm": (("llm_calls_per_day", "day", "llm_calls", 1), ("llm_calls_per_month", "month", "llm_calls", 1)),
    }[kind]
    for name, scope, counter, scale in checks:
        lim = limits.get(name)
        if lim is not None and u[scope].get(counter, 0) >= float(lim) * scale:
            return name
    return None


class MeteredLLM:
    """Per-connection proxy around a (possibly shared) LLM provider: counts calls, enforces llm limits."""

    def __init__(self, llm, config, device_id, logger, limit_text):
        self._llm, self._config, self._device_id, self._logger, self._limit_text = llm, config, device_id, logger, limit_text

    def __getattr__(self, name):
        return getattr(self._llm, name)

    def _gate(self):
        hit = over_limit(self._config, self._device_id, "llm")
        if hit:
            self._logger.warning(f"usage: {self._device_id} over {hit}, LLM call refused")
            return False
        record(self._config, self._device_id, "llm_calls", 1)
        return True

    def response(self, *a, **kw):
        if not self._gate():
            return iter([self._limit_text])
        return self._llm.response(*a, **kw)

    def response_with_functions(self, *a, **kw):
        if not self._gate():
            return iter([(self._limit_text, None)])
        return self._llm.response_with_functions(*a, **kw)


def meter_asr(asr, config, device_id, logger):
    """Wrap a per-connection ASR instance's handle_voice_stop: count seconds, drop audio over the limit."""
    if getattr(asr, "_ai_robot_metered", False):
        return asr
    orig = asr.handle_voice_stop

    async def handle_voice_stop(conn, asr_audio_task):
        hit = over_limit(config, device_id, "asr")
        if hit:
            logger.warning(f"usage: {device_id} over {hit}, ASR skipped")
            return
        # PCM 16 kHz mono 16-bit = 32000 bytes/s
        record(config, device_id, "asr_seconds", sum(len(c) for c in asr_audio_task) / 32000.0)
        return await orig(conn, asr_audio_task)

    asr.handle_voice_stop = handle_voice_stop
    asr._ai_robot_metered = True
    return asr
