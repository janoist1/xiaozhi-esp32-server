"""Bind a verified wire ID to a trusted allowlist snapshot and one set of stores.

The data mount itself may be a symlink. Below it only server-generated paths
are accepted. Back up admin/legacy-owner.json together with the legacy files.
"""
import hashlib
import json
import os
import tempfile
import threading
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from core import households
from core.agent_policy import AgentPolicy, LOCAL_TOOLS

private_logs = ContextVar("private_robot_logs", default=False)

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


def _pin(data_root, candidate):
    """Publish a complete file without replacing an earlier selection, even on a race."""
    path = checked_path(data_root, "admin/legacy-owner.json")
    if not path.exists() and candidate:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8") as tmp:
            json.dump(dict(zip(("device_id", "household", "profile"), candidate)), tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    owner = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(owner, dict) or set(owner) != {"device_id", "household", "profile"}:
        raise ValueError("Invalid owner marker")
    return _identity(owner["device_id"], owner["household"], owner["profile"])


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

    @property
    def policy(self):
        if self.legacy:
            return AgentPolicy(legacy=True)
        return AgentPolicy(grants=frozenset(self._setup["devices"][self.device_id]["grants"]))

    def current(self):
        """Recheck grants and ownership without retargeting any existing worker."""
        fresh = self._registry.resolve_robot(self.device_id)
        return bool(fresh and fresh.key == self.key and fresh._setup == self._setup)

    def path(self, relative):
        return checked_path(self.root, relative)


class ScopeRegistry:
    def __init__(self, config, data_root="data", tmp_root="tmp", version=""):
        self.config = config
        self.data = Path(data_root).resolve()
        self.tmp = Path(tmp_root).resolve()
        self.version = version
        self._services = {}
        self._lock = threading.Lock()
        self.owner = None
        self.pinned = False
        data = households._data(config)
        if data is None:
            return  # Unconfigured installations keep the original unscoped mode.
        candidate = None
        try:
            if len(data["devices"]) == 1:
                candidate = _entry(data, next(iter(data["devices"])))[0]
            self.owner = _pin(self.data, candidate)
            self.pinned = True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            # A single configured robot can still run on a read-only or broken
            # installation. Never promote another device on a later reload.
            self.owner = candidate

    def resolve_robot(self, device_id):
        return self._resolve(households._data(self.config), households.normalize(device_id))

    def _resolve(self, data, device):
        if data is None:
            return RobotScope(device, "default", "default", True, self.data, self.tmp,
                              "legacy", self, None)
        if device not in data["devices"] or not self.owner:
            return None
        try:
            identity, dev, hh, modules = _entry(data, device)
            _, home, profile = identity
            legacy = identity == self.owner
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
                selected = {**self.config.get("selected_module", {}), **modules}
                for kind, supported in (("ASR", ("azure", "azure_stream")), ("TTS", ("azure",)),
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
            return RobotScope(*identity, legacy, root, scratch, key, self, _snapshot(setup))
        except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
            return None

    def scopes(self):
        data = households._data(self.config) or {}
        return {s.key: s for device in data.get("devices", {}) if (s := self._resolve(data, device))}

    def services_for(self, scope):
        from core.admin.services import Services

        key = scope.key if scope else "legacy"
        with self._lock:
            if scope and not scope.current():
                raise ValueError("Stale robot assignment")
            if key not in self._services:
                config = project_config(self.config, scope) if scope else self.config
                svc = Services(config, self.version, scope=scope)
                svc.start()
                self._services[key] = svc
            svc = self._services[key]
            if scope and scope._setup and scope._setup != svc.scope._setup:
                # The identity owns the stores. A change to grants, names or
                # limits invalidates old sockets, but must not fork the stores.
                svc.config = project_config(self.config, scope)
                svc.scope = scope
            return svc

    def close(self):
        for svc in self._services.values():
            svc.close()


def services_for(scope):
    return scope._registry.services_for(scope)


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
    # No provider-specific account defaults, private prompts, mounted paths or voices.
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
