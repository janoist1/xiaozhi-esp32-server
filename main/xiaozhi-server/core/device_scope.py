"""Bind a verified wire ID to a trusted allowlist snapshot and one set of stores.

The data mount itself may be a symlink. Below it only server-generated paths
are accepted. Back up admin/legacy-owner.json together with the legacy files.
"""
import hashlib
import json
import logging
import os
import stat
import tempfile
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from core import households
from core.log_privacy import private_logs
from core.agent_policy import AgentPolicy, LOCAL_TOOLS

log = logging.getLogger(__name__)
SERVICE_RETRY_SECONDS = 5

REPIN = "python3 -m core.device_scope --pin-legacy-owner ORIGINAL_DEVICE_ID"
PROMPT = Path(__file__).resolve().parents[1] / "prompts/isolated-robot-hu.txt"


def checked_path(root, relative):
    root, relative = Path(root), Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid store path")
    path = root / relative
    if path.resolve() != path.absolute():
        raise ValueError("Symlink in store path")
    return path


def store_path(config, relative):
    root = config.get("_scope_root")
    return checked_path(root, relative) if root else Path("data") / relative


def _snapshot(value):
    """Keep nested grants and module choices immutable as well as the owner tuple."""
    if isinstance(value, dict):
        return MappingProxyType({k: _snapshot(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_snapshot(v) for v in value)
    return value


def _plain(value):
    if isinstance(value, MappingProxyType):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    return value


def _identity(device, home, profile):
    for value in (device, home, profile):
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ValueError("Invalid owner")
    if households.normalize(device) != device:
        raise ValueError("Unnormalized owner")
    return device, home, profile


def _entry(data, device):
    dev, home, hh, modules = households.device_info({"_households": data}, device)
    profile = hh.get("profile") or "default"
    return _identity(device, home, profile), dev, hh, modules


def _settings(entry):
    # Only these top-level labels are cosmetic. Nested names can select HA entities.
    return {k: v for k, v in entry.items() if k not in ("name", "display_name", "description")}


def _behavior(config, dev, hh, selected):
    # Compare before projection so new allowlist settings invalidate by default.
    # Retain no extra household data or provider credentials on the scope.
    defaults = config.get("selected_module") or {}
    providers = {kind: config[kind].get(name) for kind, name in selected.items()
                 if isinstance(config.get(kind), dict) and isinstance(name, str)}
    memories = config.get("memories")
    digest_llm = (memories.get("llm") if isinstance(memories, dict) else None) or defaults.get("LLM")
    digest_options = (config.get("LLM") or {}).get(digest_llm) if isinstance(digest_llm, str) else None
    settings = (_settings(dev), _settings(hh), selected, providers, memories, digest_llm, digest_options)
    try:
        encoded = json.dumps(settings, sort_keys=True, default=repr)
    except TypeError:
        # YAML can mix numeric and string keys, which JSON cannot sort.
        encoded = repr(settings)
    return hashlib.sha256(encoded.encode()).digest()


def _isolated_setup(dev, hh):
    """Project only explicit device grants with their required household bindings."""
    requested = dev.get("grants", [])
    if not isinstance(requested, list):
        raise ValueError("Invalid device grants")
    home = {k: hh[k] for k in ("profile", "limits") if k in hh}
    grants = []
    if "family_memory" in requested:
        grants.append("family_memory")
    ha = hh.get("home_assistant") or {}
    if "home_control" in requested and isinstance(ha.get("token_env"), str) and ha["token_env"].strip():
        from plugins_func.functions.home_control_core import parse_config
        if parse_config(hh):
            home["home_assistant"] = {k: ha[k] for k in ("url", "devices", "token_env")}
            grants.append("home_control")
    selector = hh.get("homestop_token_env")
    if "get_departures" in requested and isinstance(selector, str) and selector.strip():
        home["homestop_token_env"] = selector
        grants.append("get_departures")
    device = {k: dev[k] for k in ("name", "household", "modules") if k in dev}
    return dict(device, grants=grants), home


def _read_owner(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Invalid owner marker file")

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Conflicting owner marker fields")
        return fields

    owner = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    # Older markers include the initial household and profile as metadata.
    if not isinstance(owner, dict) or set(owner) not in ({"device_id"}, {"device_id", "household", "profile"}):
        raise ValueError("Invalid owner marker")
    device = owner["device_id"]
    if not isinstance(device, str) or not device or households.normalize(device) != device:
        raise ValueError("Invalid owner ID")
    return device


def _pin(path, device):
    """Publish a complete file without replacing a concurrent selection."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8") as tmp:
        json.dump({"device_id": device}, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            return _read_owner(path)
    return device


def _has_devices(root):
    try:
        return any(checked_path(root, "devices").iterdir())
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError, ValueError):
        return True  # Cannot prove this was a single-robot installation.


@dataclass(frozen=True)
class RobotScope:
    device_id: str
    household: str
    profile: str
    legacy: bool
    root: Path
    scratch: Path
    key: str
    _registry: object = field(repr=False, compare=False)
    _setup: MappingProxyType | None = field(repr=False, compare=False)
    _behavior: bytes = field(default=b"", repr=False)

    @property
    def policy(self):
        if self.legacy:
            return AgentPolicy(legacy=True)
        return AgentPolicy(grants=frozenset(self._setup["devices"][self.device_id]["grants"]))

    def current(self):
        """Recheck the effective configuration without retargeting existing work."""
        fresh = self._registry.resolve_robot(self.device_id)
        return fresh == self and fresh.policy == self.policy

    def path(self, relative):
        return checked_path(self.root, relative)


# Fail closed if the eligibility refresher has not published for this long.
SNAPSHOT_MAX_AGE = 30


class ScopeRegistry:
    def __init__(self, config, data_root="data", tmp_root="tmp", version=""):
        self.config = config
        self.data = Path(data_root).resolve()
        self.tmp = Path(tmp_root).resolve()
        self.version = version
        self._services = {}
        self._retry_after = {}
        self._lock = threading.RLock()
        self.owner = None
        self.pinned = False
        self._blocked = False
        self.refresh_eligibility()

    def refresh_eligibility(self, interval=2):
        """Build complete, immutable HTTP decisions off-loop, including path checks."""
        # The refresher normally republishes every interval / 2. The longer expiry only
        # fails closed when refreshing has stalled, so slow I/O never denies a robot.
        expires = time.monotonic() + max(interval, SNAPSHOT_MAX_AGE)
        try:
            data = self._allowlist()
            if data is None and not households.enabled(self.config):
                entries = None
            else:
                entries = MappingProxyType({
                    device: self._resolve(data, device) for device in data["devices"]
                })
        except Exception as exc:
            log.error("Cannot refresh robot eligibility (%s)", type(exc).__name__)
            entries = {}
        # An empty mapping also covers missing or broken files from households._data.
        self._eligibility = expires, entries

    def resolve_ota_cached(self, device_id):
        """No filesystem or reload lock. Only an unconfigured allowlist admits all."""
        expires, entries = self._eligibility
        device = households.normalize(device_id)
        if entries is None:
            return self._resolve(None, device), False
        if time.monotonic() >= expires:
            return None, True
        scope = entries.get(device)
        return scope, scope is None or not scope.legacy

    def _allowlist(self):
        data = households._data(self.config)
        if data is not None and not self.owner and not self._blocked:
            with self._lock:
                if not self.owner and not self._blocked:
                    self._bootstrap(data)
        return data

    def _bootstrap(self, data):
        # Only the trusted list can nominate an owner, including after a late mount.
        devices = data["devices"]
        candidate = next(iter(devices)) if len(devices) == 1 else None
        try:
            path = checked_path(self.data, "admin") / "legacy-owner.json"
            try:
                self.owner = _read_owner(path)
                self.pinned = True
                return
            except FileNotFoundError:
                # A restored store or quarantine is evidence of a previous owner.
                try:
                    quarantine = any(p.name.startswith(path.name + ".corrupt-") for p in path.parent.iterdir())
                except FileNotFoundError:
                    quarantine = False
                except OSError:
                    quarantine = True  # Cannot prove this is a fresh install.
                if quarantine or _has_devices(self.data) or len(devices) > 1:
                    self._blocked = True
                    log.error("Missing legacy owner. Stop the server and re-pin offline with %s", REPIN)
                elif candidate:
                    self.owner = _pin(path, candidate)
                    self.pinned = True
                return
            except (OSError, ValueError):
                path.rename(path.with_name(f"{path.name}.corrupt-{time.time_ns()}"))
            log.error("Legacy owner marker quarantined. Stop the server and re-pin offline with %s", REPIN)
        except (OSError, ValueError, RuntimeError) as exc:
            log.error("Cannot establish legacy owner (%s). Check the marker and re-pin offline with %s",
                      type(exc).__name__, REPIN)

        # Never persist an inferred replacement for a broken marker. If other
        # stores exist an apparent sole candidate could be a different robot.
        if _has_devices(self.data) or len(devices) > 1:
            self._blocked = True
        else:
            self.owner = candidate

    def resolve_robot(self, device_id):
        return self._resolve(self._allowlist(), households.normalize(device_id))

    def _private_device(self, data, device):
        return data is not None and device in data["devices"] and device != self.owner

    def private_device(self, device_id):
        return self._private_device(self._allowlist(), households.normalize(device_id))

    def resolve_ota(self, device_id):
        """Decide privacy from the same allowlist snapshot, even for an invalid profile."""
        data = self._allowlist()
        device = households.normalize(device_id)
        return self._resolve(data, device), self._private_device(data, device)

    def _resolve(self, data, device):
        if data is None:
            return RobotScope(device, "default", "default", True, self.data, self.tmp,
                              "legacy", self, None)
        if device not in data["devices"] or not self.owner:
            return None
        try:
            identity, dev, hh, modules = _entry(data, device)
            _, home, profile = identity
            modules = _settings(modules)
            selected = {**(self.config.get("selected_module") or {}), **modules}
            behavior = _behavior(self.config, dev, hh, selected)
            legacy = device == self.owner
            if not legacy:
                if not self.pinned or self.config.get("read_config_from_api"):
                    return None
                if dev.get("household") and home not in data["households"]:
                    return None
                if "profile" in hh and (hh["profile"] != profile or not isinstance(data["profiles"].get(profile), dict)):
                    return None
                if "modules" in dev and not isinstance(dev["modules"], dict):
                    return None
                for kind, name in modules.items():
                    if kind not in households.MODULE_KINDS or name not in self.config.get(kind, {}):
                        return None
                for kind, supported in (("ASR", ("azure", "azure_stream")), ("TTS", ("azure", "multi")),
                                        ("LLM", ("openai",)), ("VAD", ("silero",))):
                    name = selected.get(kind)
                    if name and self.config[kind][name].get("type", name) not in supported:
                        return None
                dev, hh = _isolated_setup(dev, hh)
            profiles = data["profiles"]
            setup = {"devices": {device: dev}, "households": {home: hh},
                     "profiles": {profile: profiles[profile]} if hh.get("profile") and profile in profiles else {}}
            key, root, scratch = "legacy", self.data, self.tmp
            if not legacy:
                canonical = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
                key = hashlib.sha256(canonical.encode()).hexdigest()
                root = checked_path(self.data, "devices/" + key)
                scratch = checked_path(self.tmp, "devices/" + key)
            return RobotScope(*identity, legacy, root, scratch, key, self, _snapshot(setup), behavior)
        except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
            return None

    def scopes(self):
        data = self._allowlist() or {}
        return {s.key: s for device in data.get("devices", {}) if (s := self._resolve(data, device))}

    def services_for(self, scope):
        key = scope.key if scope else "legacy"
        with self._lock:
            if scope and not scope.current():
                raise ValueError("Stale robot assignment")
            if key not in self._services:
                if time.monotonic() < self._retry_after.get(key, 0):
                    raise RuntimeError("Robot admin services in backoff")
                svc = None
                try:
                    from core.admin.services import Services
                    config = project_config(self.config, scope) if scope else self.config
                    svc = Services(config, self.version, scope=scope)
                    svc.start()
                except Exception:
                    self._retry_after[key] = time.monotonic() + SERVICE_RETRY_SECONDS
                    if svc:
                        svc.close()
                    raise
                self._retry_after.pop(key, None)
                self._services[key] = svc
            svc = self._services[key]
            if scope and scope._setup and (scope != svc.scope or scope._setup != svc.scope._setup):
                # Refresh admin metadata without replacing any store or socket snapshot.
                svc.refresh(project_config(self.config, scope), scope)
            return svc

    def close(self):
        for svc in self._services.values():
            svc.close()


def services_for(scope):
    """Observation is optional on the robot path. Never substitute another store."""
    try:
        return scope._registry.services_for(scope)
    except Exception as exc:
        log.warning("Robot admin services unavailable (%s)", type(exc).__name__)
        return None


def _multi_tts_defaults(section):
    """Project synthesis defaults only. No private instructions, overrides or cache paths."""
    fields = ("type", "default", "fallback", "cooldown_seconds", "robot_fx",
              "first_segment_min_chars", "first_segment_force_chars", "soft_segment_max_chars")
    result = {k: deepcopy(section[k]) for k in fields if k in section}
    engine_fields = ("type", "voice", "voices", "rate", "pitch", "normalize", "first_audio_timeout",
                     "api_key", "region", "speak_lang", "backend", "model_dir", "num_threads",
                     "url", "token", "engine", "read_timeout", "base_url", "model")
    result["engines"] = {name: {k: deepcopy(cfg[k]) for k in engine_fields if k in (cfg or {})}
                         for name, cfg in (section.get("engines") or {}).items()}
    return result


def project_config(config, scope):
    """A plain, independently copyable connection config. Never copy a service into it."""
    if scope.legacy:
        result = deepcopy(config)
        if scope._setup is not None:
            result["_households"] = _plain(scope._setup)
        return result

    _, _, _, modules = households.device_info({"_households": scope._setup}, scope.device_id)
    selected = {**config.get("selected_module", {}), **modules}
    result = {k: deepcopy(config[k]) for k in (
        "close_connection_no_voice_time", "tts_timeout", "tool_call_timeout",
        "tts_audio_send_delay", "enable_wakeup_words_response_cache",
    ) if k in config}
    hello = config.get("xiaozhi") or {}
    result.update(
        xiaozhi={k: deepcopy(hello[k]) for k in ("type", "version", "transport", "audio_params") if k in hello},
        system_error_response="Most nem sikerült, próbáljuk újra!",
        _scope_root=str(scope.root), _households=_plain(scope._setup),
        server={"auth": {}}, prompt=PROMPT.read_text(encoding="utf-8").strip(),
        exit_commands=[], wakeup_words=["mikrobi"], end_prompt={"enable": False},
        delete_audio=True, read_config_from_api=False, barge_in={"enabled": False, "record": False},
        plugins={"family_memory": {"file": str(scope.path("family.json"))}},
        history={"dir": str(scope.path("history"))},
        selected_module={"Intent": "function_call"},
        Intent={"function_call": {"type": "function_call", "functions": [*LOCAL_TOOLS, *sorted(scope.policy.grants)]}},
    )
    result.setdefault("enable_wakeup_words_response_cache", False)
    if "home_control" in scope.policy.grants:
        result["plugins"]["home_control"] = {"tokens_file": str(scope.path("home_assistant.env"))}
    if "get_departures" in scope.policy.grants:
        result["plugins"]["get_departures"] = {"tokens_file": str(scope.path("homestop.env"))}
    for section, keys in (("history", ("enabled", "archive_after_days", "max_days")),
                          ("memories", ("enabled", "max_chars"))):
        options = config.get(section) or {}
        result.setdefault(section, {}).update({k: options[k] for k in keys if k in options})
    # Explicit projection for the stateless providers supported on the robot server.
    # Keep private prompts, recording paths and per-device overrides out of the projection.
    allowed = {
        "LLM": "type api_key model_name base_url url timeout max_tokens temperature top_p thinking",
        "ASR": "type api_key region language max_turn_s final_wait_ms segmentation_silence_ms",
        "TTS": "type api_key region voice speak_lang language rate pitch",
    }
    for kind, fields in allowed.items():
        name = selected.get(kind)
        if not name:
            continue
        options = config[kind][name]
        if kind == "TTS" and options.get("type", name) == "multi":
            entry = _multi_tts_defaults(options)
        else:
            entry = {k: deepcopy(options[k]) for k in fields.split() if k in options}
        if kind != "LLM":
            entry.update(output_dir=str(scope.scratch), isolated=True)
        result["selected_module"][kind] = name
        result[kind] = {name: entry}
    name = selected.get("Memory")
    if name and config["Memory"][name].get("type", name) == "mem_local_short":
        result["selected_module"]["Memory"] = name
        result["Memory"] = {name: {"type": "mem_local_short", "llm": None,
                                    "_scope_root": str(scope.root)}}
    return result


def _repin(device_id):
    """Offline recovery only. Never replace a marker or infer the original ID."""
    device = households.normalize(device_id)
    path = checked_path(Path("data").resolve(), "admin/legacy-owner.json")
    if not device or device == "original_device_id" or path.exists() or _pin(path, device) != device:
        raise ValueError("Check the original device ID and existing owner marker")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Restore a missing owner marker with the server stopped.")
    parser.add_argument("--pin-legacy-owner", required=True, metavar="ORIGINAL_DEVICE_ID")
    try:
        _repin(parser.parse_args().pin_legacy_owner)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
