"""Read-only views. Keep credentials, raw configuration files and cloud responses private."""
import asyncio
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from core import households
from core.utils.log_redact import OPAQUE, SENSITIVE, safe_text

MASK = "••••"
MAC = re.compile(r"(?i)\b([\da-f]{2}[:-][\da-f]{2})[:-][\da-f]{2}[:-][\da-f]{2}[:-]([\da-f]{2}[:-][\da-f]{2})\b")


def mask(value):
    if isinstance(value, dict):
        # Keep descriptive keys such as asr_minutes_per_month readable.
        return {MAC.sub(r"\1:**:**:\2", str(k)): MASK if SENSITIVE.search(str(k)) else mask(v)
                for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [mask(item) for item in value]
    if value is None or isinstance(value, bool):
        return value
    text = str(value)
    if OPAQUE.search(text) or safe_text(text) != text:
        return MASK
    if isinstance(value, (int, float)):
        return value
    return MAC.sub(r"\1:**:**:\2", text)


def settings(config):
    # Provider configs can carry credentials under arbitrary names. Show names only.
    view = {k: config[k] for k in ("selected_module", "limits", "max_output_size",
                                    "tool_call_timeout") if k in config}
    # Only what is in use: the merged config also carries every upstream default (Chinese weather/news
    # plugins, dozens of providers) that this robot never calls.
    functions = ((config.get("Intent") or {}).get("function_call") or {}).get("functions") or []
    view["functions"] = list(functions)
    plugins = config.get("plugins") or {}
    view["plugins"] = {name: plugins[name] for name in functions if name in plugins}
    setup = households._data(config) or {}
    selected = config.get("selected_module") or {}
    for kind in households.MODULE_KINDS:
        used = {selected.get(kind)} | {(p or {}).get(kind) for p in (setup.get("profiles") or {}).values()}
        view[kind] = [name for name in (config.get(kind) or {}) if name in used]
    view["history"] = {"enabled": True, "dir": "data/history", "archive_after_days": 3,
                       "max_days": 0, **(config.get("history") or {})}
    view["memories"] = {"enabled": True, "max_chars": 1500,
                        "llm": (config.get("selected_module") or {}).get("LLM"),
                        **(config.get("memories") or {})}
    view["admin"] = {"taska_env": "data/taska.env", **(config.get("admin") or {})}
    view["admin"]["port"] = int(os.getenv("AI_ROBOT_ADMIN_PORT") or view["admin"].get("port", 8099))
    view["prompt_length"] = len(config.get("prompt") or "")
    view["households.yaml"] = households._data(config) or {}
    view["usage"] = households._read_usage(config)
    if config.get("_scope_root"):
        view["admin"].pop("taska_env", None)
    return mask(view)


def log_tail(query, path=Path("tmp/server.log")):
    count = max(1, min(int(query.get("n", 300)), 3000))
    level = query.get("level", "").upper()
    contains = query.get("q", "").casefold()
    if not path.is_file():
        return []
    with path.open("rb") as source:
        source.seek(0, 2)
        start = max(0, source.tell() - 2 * 1024 * 1024)
        source.seek(start)
        if start:
            source.readline()
        lines = source.read().decode("utf-8", "replace").splitlines()[-count:]
    result = []
    for line in lines:
        clean = safe_text(line)
        if contains in clean.casefold() and (not level or re.search(r"\b" + re.escape(level) + r"\b", clean)):
            result.append(clean)
    return result


def _taska_config(config):
    path = Path((config.get("admin") or {}).get("taska_env") or "data/taska.env")
    if not path.is_file():
        return None, None
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("TASKA_TOKEN", "TASKA_API"):
            values[key.strip()] = value.strip().strip("'\"")
    return values.get("TASKA_API") or "https://taska-api.istvan.io", values.get("TASKA_TOKEN")


async def jobs(config):
    base, token = await asyncio.to_thread(_taska_config, config)
    if not token:
        return {"configured": False, "jobs": []}
    url = urlsplit(base)
    if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError("Invalid cloud URL")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
        async with client.get(base.rstrip("/") + "/v1/jobs?limit=30", allow_redirects=False,
                              headers={"Authorization": "Bearer " + token}) as response:
            if response.status != 200:
                raise RuntimeError("Cloud unavailable")
            payload = await response.json()
    items = payload.get("jobs", payload.get("items", [])) if isinstance(payload, dict) else payload
    fields = ("id", "job_id", "created_at", "created", "status", "state", "description", "prompt", "bag", "title")
    rows = [{k: safe_text(str(job[k]).replace(token, MASK))[:300] for k in fields
             if isinstance(job.get(k), (str, int, float))} for job in items[:30] if isinstance(job, dict)]
    return {"configured": True, "jobs": rows}
