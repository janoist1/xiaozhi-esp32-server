"""Layered preferences. The OTA database remains authoritative for delivery."""
import asyncio
import json
import logging
from pathlib import Path

from jsonschema import Draft202012Validator

from core import households
from core.ota.release import BOARD, VERSION, unique_object, version_tuple
from core.ota.store import CHANNELS
from core.utils.history_store import atomic_json
from core.utils.log_redact import safe_text

log = logging.getLogger(__name__)
FLAGS = ("humor", "story_mode")
POLICY = {"updates_enabled", "release_channel", "pinned_version"}
VERSION_SCHEMA = {"type": "string", "pattern": "^" + VERSION.pattern + "$"}
GROUP = {
    "content_age": {"type": "integer", "minimum": 4, "maximum": 14},
    "features": {"type": "object", "additionalProperties": False, "minProperties": 1,
                 "properties": {flag: {"type": "boolean"} for flag in FLAGS}},
    "updates_enabled": {"type": "boolean"},
    "release_channel": {"enum": list(CHANNELS)},
}
ROBOT = dict(GROUP, name={"type": "string", "minLength": 1, "maxLength": 64},
             pinned_version=VERSION_SCHEMA)


class Refused(Exception):
    """Only fixed, public messages are safe to return to a caller."""


def object_schema(fields, **options):
    return dict(type="object", properties=fields, additionalProperties=False, **options)


def _validate(values, fields):
    if not Draft202012Validator(object_schema(fields)).is_valid(values):
        raise Refused("Invalid settings")
    if "content_age" in values and type(values["content_age"]) is not int:
        raise Refused("Expected an integer age")
    if "pinned_version" in values and version_tuple(values["pinned_version"]) is None:
        raise Refused("Invalid version")
    name = values.get("name")
    if name is not None and (not name.strip() or not name.isprintable() or safe_text(name) != name):
        raise Refused("Invalid display name")


def release_id(view, version):
    if version is None:
        return None
    for release in view["releases"]:
        if release["version"] == version:
            return release["sha256"]
    raise Refused("Unknown release version")


def apply_policy(store, device, changes):
    # Serialize read/merge/write with ingress policy edits, including downgrade consent.
    with store._lock:
        view = store.view()
        row = view["devices"].get(device)
        if row is None or not store.known(device):
            raise Refused("Robot unavailable")
        enabled = changes.get("updates_enabled", bool(row.get("enabled")))
        channel = changes.get("release_channel", row.get("channel", "stable"))
        pin = (release_id(view, changes["pinned_version"]) if "pinned_version" in changes else row.get("pin"))
        target = pin or view["channels"][BOARD][channel]
        downgrade = bool(enabled and target and target == row.get("downgrade_sha"))
        store.policy(device, enabled, channel, pin, allow_downgrade=downgrade)


class Settings:
    def __init__(self, directory, config, ota):
        self.path = Path(directory) / "settings.json"
        self.config = config
        self.ota = ota
        self.lock = asyncio.Lock()
        try:
            self.data = self._load()
        except Exception:
            self.data = None
            log.warning("Admin MCP settings unavailable. Repair settings.json and restart.")

    def _load(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if self.path.is_symlink():
                raise
            return {"group": {}, "robot": {}}
        data = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(data, dict) or set(data) != {"group", "robot"}:
            raise ValueError()
        for layer, schema in (("group", GROUP), ("robot", ROBOT)):
            for key, values in data[layer].items():
                if not key.strip() or (layer == "robot" and households.normalize(key) != key):
                    raise ValueError()
                _validate(values, schema)
        return data

    def override(self, device, group, key, default):
        data = self.data
        if data is None:
            return default
        for layer, target in (("robot", device), ("group", group)):
            values = data[layer].get(target, {})
            if key in FLAGS:
                values = values.get("features", {})
            if key in values:
                return values[key]
        return default

    def effective(self, group, device=None, name="", *, isolated=False):
        data = self.data
        if data is None:
            raise Refused("Settings file unavailable")
        flags = {"story_mode": isolated or (self.config.get("story_mode") or {}).get("enabled", True) is not False,
                 "humor": True}
        defaults = dict(content_age=4, features=flags, updates_enabled=False, release_channel="stable")
        if device:
            defaults.update(name=name or device, pinned_version=None)
        result = {k: dict(value=v, source="default") for k, v in defaults.items()}
        sources = dict.fromkeys(FLAGS, "default")
        for layer, target in (("group", group), ("robot", device)):
            for key, value in data[layer].get(target, {}).items():
                if key == "features":
                    flags.update(value)
                    sources.update(dict.fromkeys(value, layer))
                    value = flags
                result[key] = dict(value=value, source=layer)
        result["features"]["sources"] = sources
        return result

    def check_file(self):
        # Never overwrite a corrupt or externally edited file, even mid-session.
        try:
            if self.data is None or self._load() != self.data:
                raise ValueError()
        except Exception:
            raise Refused("Settings file unavailable or changed. Check it and restart.") from None

    def _save(self, layer, target, changes):
        self.check_file()
        values = self.data[layer].get(target, {}).copy()
        for key, value in changes.items():
            if value is None:
                values.pop(key, None)
            elif key == "features":
                values[key] = {**values.get(key, {}), **value}
            else:
                values[key] = value
        _validate(values, GROUP if layer == "group" else ROBOT)
        data = {**self.data, layer: {**self.data[layer], target: values}}
        atomic_json(self.path, data)
        self.data = data

    async def change(self, group, device, members, changes):
        async with self.lock:
            keys = POLICY.intersection(changes)
            if keys and self.ota is None:
                raise Refused("OTA is disabled")
            if changes.get("pinned_version"):
                release_id(await self.ota.workers.run(self.ota.view), changes["pinned_version"])
            await asyncio.to_thread(self._save, "robot" if device else "group", device or group, changes)
            results = {}
            for robot in members if keys else ():
                effective = self.effective(group, robot)
                patch = {key: effective[key]["value"] for key in keys
                         if device or effective[key]["source"] != "robot"}
                if not patch:
                    results[robot] = {"skipped": "Robot override"}
                    continue
                try:
                    await self.ota.workers.run(apply_policy, self.ota, robot, patch)
                    results[robot] = {"applied": patch}
                except Exception as exc:
                    results[robot] = {"error": type(exc).__name__}
            return {"saved": True, "policy": results, "ok": not any("error" in r for r in results.values())}
