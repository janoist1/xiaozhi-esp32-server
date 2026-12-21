"""Small, explicitly allowlisted MCP surface over the existing admin operations."""
import asyncio
import json
from datetime import datetime, timezone

import mcp_types as types
from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server

from core import households
from core.admin import audio
from core.admin.ota import _notify_poll
from core.admin_mcp.settings import GROUP, ROBOT, VERSION_SCHEMA, Refused, object_schema, release_id
from core.ota.store import HISTORY_LIMIT
from core.utils import turn_record
from core.utils.log_redact import safe_text

ID = {"type": "string", "minLength": 1, "maxLength": 100}
DEVICE = {"device": ID}
AUDIO = {key: {"type": "integer", "minimum": low, "maximum": high}
         for key, (low, high) in audio.FIELDS.items() if key in ("micpga", "miclevel", "post_gain_playback_db")}
AUDIO["micpga"]["multipleOf"] = 3
AUDIO["volume"] = {"type": "integer", "minimum": 0, "maximum": 100}


def tool(name, description, fields=None, required=(), *, write=False, **options):
    return types.Tool(name=name, description=description,
                      input_schema=object_schema(fields or {}, required=list(required), **options),
                      annotations=types.ToolAnnotations(read_only_hint=not write,
                                                        destructive_hint=write and name != "ota_upload_begin"))


def settings_tool(target, fields):
    name = "robot" if target == "device" else "group"
    changes = {k: {"anyOf": [schema, {"type": "null"}]} for k, schema in fields.items()}
    return tool(f"set_{name}_settings",
                f"Patch {name} overrides. Null clears a key. Merge feature flags. Report OTA results per robot.",
                {target: ID, **changes}, [target], minProperties=2, write=True)


TOOLS = {t.name: t for t in (
    tool("list_robots", "List admitted robots by device ID, name and household."),
    tool("robot_status", "Show firmware, boot slot, OTA state, last seen and live connection.", DEVICE, ["device"]),
    tool("list_releases", "List signed firmware versions and verification status."),
    tool("ota_history", "Latest OTA reports, optionally for one robot. Default 20.",
         dict(DEVICE, limit={"type": "integer", "minimum": 1, "maximum": HISTORY_LIMIT})),
    tool("get_settings", "Effective settings and sources for one device or household. Show OTA drift.",
         dict(DEVICE, group=ID), minProperties=1, maxProperties=1),
    settings_tool("device", ROBOT),
    settings_tool("group", GROUP),
    tool("set_audio", "Set live speaker volume (percent) or tuning (gain in dB). Requires an online robot.",
         {**DEVICE, **AUDIO}, ["device"], minProperties=2, write=True),
    tool("ota_upload_begin", "Create a single-use path for a signed raw tar POST within five minutes.", write=True),
    tool("arm_bootstrap", "Arm the eligible legacy robot for a forced bootstrap on its next boot.",
         dict(DEVICE, version=VERSION_SCHEMA), ["device", "version"], write=True),
    tool("offer_now", "Request the current eligible assignment and notify verified live sessions.",
         DEVICE, ["device"], write=True),
)}


def summary(release):
    return {key: release[key] for key in ("version", "board", "size", "sha256", "uploaded_at", "key_revoked",
                                          "admin_revoked", "signature_invalid", "board_verified") if key in release}


def result(data, error=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
                                structured_content=data, is_error=error)


async def set_audio(device, scope, changes):
    if any(type(value) is not int for value in changes.values()):
        raise Refused("Audio values must be integers")
    volume = changes.pop("volume", None)
    if changes:
        status = await audio.write(device, changes, scope)
        if not status["connected"]:
            raise Refused("Robot is offline")
        if not status["supported"] or "error" in status:
            raise Refused("Audio tuning unavailable or rejected")
    if volume is not None:
        try:
            await audio.set_volume(device, volume, scope)
        except ConnectionError:
            if not changes:
                raise Refused("Robot is offline") from None
            raise Refused("Tuning applied but robot went offline") from None
        except Exception:
            if changes:
                raise Refused("Tuning applied but speaker volume could not be confirmed") from None
            raise
        changes["volume"] = volume
    return {"ok": True, "applied": changes}


class Tools:
    def __init__(self, settings, scopes, audit, uploads):
        self.settings = settings
        self.scopes = scopes
        self.audit = audit
        self.uploads = uploads
        self.ota = settings.ota
        self.server = Server("Admin MCP", on_list_tools=self.list_tools, on_call_tool=self.call)

    async def list_tools(self, ctx, params):
        return types.ListToolsResult(tools=list(TOOLS.values()))

    async def call(self, ctx, params):
        ctx.request.state.dispatched = True
        name = params.name
        args = params.arguments or {}
        spec = TOOLS.get(name)
        try:
            if spec and spec.annotations.read_only_hint:
                return result(await self.run(spec, args.copy()))
            async with self.audit.attempt(ctx.request.client.host, name if spec else "unknown", args) as status:
                if not spec:
                    raise Refused("Unknown tool")
                if name not in ("set_robot_settings", "set_group_settings"):
                    await asyncio.to_thread(self.settings.check_file)
                data = await self.run(spec, args.copy())
                if data.get("ok") is False:
                    status.update(outcome="partial", error="PolicyFailure")
                    return result(data, True)
                return result(data)
        except Refused as exc:
            message = str(exc)
        except turn_record.AmbiguousTarget:
            message = "Multiple live sessions. Select a session in the admin UI."
        except (TimeoutError, asyncio.TimeoutError):
            message = "Robot did not answer"
        except audio.Unsupported:
            message = "Speaker volume unavailable"
        except Exception:
            message = "Operation failed"
        return result({"error": message}, True)

    def roster(self):
        data = households._data(self.settings.config) or {}
        scopes = self.scopes.scopes() if self.scopes else {}
        devices = {s.device_id: s for s in scopes.values()} if self.scopes else dict.fromkeys(data.get("devices", {}))
        return {d: (s, data["devices"][d].get("household") or "default",
                    safe_text(data["devices"][d].get("name") or d)[:100])
                for d, s in devices.items() if d in data["devices"]}, set(data.get("households", {}))

    def status(self, device, scope, row):
        info = {}
        if scope:
            try:
                info = self.scopes.services_for(scope).devices.view().get(device, {})
            except RuntimeError:
                pass  # Device observation may be in backoff while OTA remains available.
        seen = info.get("last_seen")
        timestamps = [e["received_at"] for e in row.get("history", [])]
        if row.get("boot_observed_at"):
            timestamps.append(row["boot_observed_at"])
        if timestamps and (not seen or max(timestamps) > datetime.fromisoformat(seen).timestamp()):
            seen = datetime.fromtimestamp(max(timestamps), timezone.utc).isoformat()
        return dict(device=device, version=row.get("running") or info.get("firmware"), slot=row.get("slot"),
                    ota_state=row.get("state"), last_seen=seen, online=bool(turn_record.live_sessions(device, scope)))

    async def run(self, spec, args):
        if not Draft202012Validator(spec.input_schema).is_valid(args):
            raise Refused("Invalid tool arguments")
        name, ota = spec.name, self.ota
        if not ota and name in ("ota_upload_begin", "list_releases", "ota_history", "offer_now", "arm_bootstrap"):
            raise Refused("OTA is disabled")
        if name == "ota_upload_begin":
            return self.uploads.begin()
        if name == "list_releases":
            return {"releases": [summary(r) for r in (await ota.workers.run(ota.view))["releases"]]}
        robots, groups = await asyncio.to_thread(self.roster)
        if name == "list_robots":
            return {"robots": [dict(device=d, group=g, name=self.settings.override(d, g, "name", label))
                               for d, (_, g, label) in sorted(robots.items())]}
        device = scope = label = None
        group = args.pop("group", None)
        if "device" in args:
            device = households.normalize(args.pop("device"))
            if not device or device not in robots:
                raise Refused("Unknown robot")
            scope, group, label = robots[device]
        members = [device] if device else [d for d, (_, g, _) in robots.items() if g == group]
        if group and group not in groups and not members:
            raise Refused("Unknown household")
        if name == "set_audio":
            return await set_audio(device, scope, args)
        if name in ("set_group_settings", "set_robot_settings"):
            return await self.settings.change(group, device, members, args)
        if name == "get_settings":
            values = self.settings.effective(group, device, label, isolated=bool(scope and not scope.legacy))
            if device and ota:
                view = await ota.workers.run(ota.view)
                row = view["devices"].get(device, {})
                versions = {r["sha256"]: r["version"] for r in view["releases"]}
                actual = dict(updates_enabled=bool(row.get("enabled")), release_channel=row.get("channel", "stable"),
                              pinned_version=versions.get(row.get("pin")))
                for key, value in actual.items():
                    if values[key]["value"] != value:
                        values[key]["applied"] = value
            return values
        if name == "robot_status":
            row = (await ota.workers.run(ota.view))["devices"].get(device, {}) if ota else {}
            return await asyncio.to_thread(self.status, device, scope, row)
        if name == "ota_history":
            limit = args.get("limit", 20)
            if type(limit) is not int:
                raise Refused("Expected an integer limit")
            rows = (await ota.workers.run(ota.view))["devices"]
            events = [dict(device=d, received_at=e["received_at"], state=e["state"], running=e["running"],
                           slot=e["slot"], target=e.get("target"), progress=e.get("progress"))
                      for d, row in rows.items() if d in robots and (not device or d == device)
                      for e in row.get("history", [])]
            return {"events": sorted(events, key=lambda e: e["received_at"], reverse=True)[:limit]}
        if not await ota.workers.run(ota.known, device):
            raise Refused("Unknown robot")
        if name == "arm_bootstrap":
            sha = release_id(await ota.workers.run(ota.view), args["version"])
            try:
                await ota.workers.run(ota.bootstrap, device, sha)
            except ValueError:
                raise Refused("Device or release is ineligible for bootstrap") from None
            return {"ok": True}
        if name == "offer_now":
            try:
                await ota.workers.run(ota.offer_now, device)
            except ValueError:
                raise Refused("No eligible assignment") from None
            return {"ok": True, "notified": await _notify_poll(ota, device)}
        raise Refused("Unknown tool")
