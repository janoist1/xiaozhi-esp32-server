"""ai-robot: Home Assistant voice control (lights, thermostat, temperatures) for the device's household.

The allowlist and the HA URL come from households.yaml (see home_control_core), the token from
plugins.home_control.tokens_file (default data/home_assistant.env, keys HA_TOKEN_<HOUSEHOLD> / HA_TOKEN).
The tool is offered only to devices whose household has a usable home_assistant block
(server_plugins.plugin_executor asks tool_description()). Replies are spoken directly (Action.RESPONSE),
so a command costs one LLM round.
"""

import asyncio
from urllib.parse import quote, urlsplit

import httpx
from config.logger import setup_logging
from core import households
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from . import home_control_core as core
from .departures_core import TokenFile

TAG = __name__
logger = setup_logging()
_tokens = TokenFile()
TIMEOUT = 4.0

# Placeholder schema for the registry; each connection gets its own from tool_description().
DESC = {
    "type": "function",
    "function": {
        "name": "home_control",
        "description": "Control this home's smart devices (Home Assistant).",
        "parameters": {
            "type": "object",
            "properties": {
                "device": {"type": "string"},
                "action": {"type": "string", "enum": list(core.ACTIONS)},
                "value": {"type": "number"},
            },
            "required": ["device", "action"],
        },
    },
}


def _config(conn):
    return getattr(conn, "common_config", None) or conn.config


def household_setup(config, device_id):
    """(household name, HomeConfig) for the device, or None if its household has no HA control."""
    info = households.device_info(config, device_id)
    if not info:
        return None
    dev, hh_name, hh, _ = info
    if config.get("_scope_root") and ("home_control" not in dev.get("grants", [])
                                      or not (hh.get("home_assistant") or {}).get("token_env")):
        return None
    cfg = core.parse_config(hh)
    return (hh_name, cfg) if cfg else None


def tool_description(conn):
    """This connection's schema (its own device enum), or None to hide the tool."""
    try:
        setup = household_setup(_config(conn), (conn.headers or {}).get("device-id"))
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"home_control setup failed ({type(exc).__name__})")
        return None
    return core.describe(setup[1]) if setup else None


def _check_url(url: str):
    # No credentials or query in the URL, so nothing secret can end up in a logged URL.
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("Invalid Home Assistant URL")


async def _request(method, url, token, payload=None):
    async with httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT, connect=2.0)) as client:
        return await client.request(
            method, url, json=payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )


def _prepare_request(config, device_id, device, action, value, scope):
    if scope and not scope.current():
        return core.UNAVAILABLE
    setup = household_setup(config, device_id)
    if not setup:
        return core.NOT_CONFIGURED
    hh_name, cfg = setup
    p = core.plan(cfg, device, action, value)
    if isinstance(p, str):
        return p

    settings = (config.get("plugins") or {}).get("home_control") or {}
    if config.get("_scope_root"):
        from core.device_scope import store_path
        settings = {"tokens_file": str(store_path(config, "home_assistant.env"))}
    try:
        tokens = _tokens.read(settings.get("tokens_file", "data/home_assistant.env"))
    except (OSError, UnicodeError) as exc:
        logger.bind(tag=TAG).warning(f"HA token file unavailable ({type(exc).__name__})")
        return core.UNAVAILABLE
    token = core.resolve_token(tokens, hh_name, cfg)
    if not token:
        logger.bind(tag=TAG).warning(f"No HA token for household {hh_name}")
        return core.UNAVAILABLE
    _check_url(cfg.url)
    return cfg, p, token


async def run(config, device_id, device, action, value=None, *, scope=None) -> str:
    prepared = await asyncio.to_thread(_prepare_request, config, device_id, device, action, value, scope)
    if isinstance(prepared, str):
        return prepared
    cfg, p, token = prepared

    entity = quote(p.device.entity, safe="._")
    if p.action in ("turn_on", "turn_off"):
        # Ask back instead of a no-op when the device is already in that state (ASR hears "le" as "be").
        if scope and not await asyncio.to_thread(scope.current):
            return core.UNAVAILABLE
        try:
            cur = await asyncio.wait_for(
                _request("GET", f"{cfg.url}/api/states/{entity}", token), timeout=TIMEOUT)
            if cur.status_code == 200:
                question = core.already(p, cur.json())
                if question:
                    logger.bind(tag=TAG).info(f"HA {p.service} {p.device.entity}: already in that state, asking back")
                    return question
        except (asyncio.TimeoutError, httpx.HTTPError, ValueError) as exc:
            logger.bind(tag=TAG).warning(f"HA pre-check failed ({type(exc).__name__}), switching anyway")
    if scope and not await asyncio.to_thread(scope.current):
        return core.UNAVAILABLE
    try:
        if p.service is None:
            resp = await asyncio.wait_for(
                _request("GET", f"{cfg.url}/api/states/{entity}", token), timeout=TIMEOUT)
        else:
            domain, service = p.service.split(".", 1)
            resp = await asyncio.wait_for(
                _request("POST", f"{cfg.url}/api/services/{domain}/{service}", token, p.data),
                timeout=TIMEOUT)
    except (asyncio.TimeoutError, httpx.HTTPError) as exc:
        logger.bind(tag=TAG).warning(f"HA request failed ({type(exc).__name__})")
        return core.UNAVAILABLE

    logger.bind(tag=TAG).info(
        f"HA {p.service or 'state'} {p.device.entity} {p.data.get('temperature', p.data.get('brightness_pct', ''))}"
        f" -> {resp.status_code}")
    if resp.status_code == 401:
        return core.UNAVAILABLE
    if resp.status_code == 404:
        return f"{core.cap(core.art(p.device.name))} {p.device.name} nem található az okosotthonban."
    if resp.status_code >= 400:
        return f"Nem sikerült: {core.art(p.device.name)} {p.device.name} nem fogadta el a kérést."
    if p.service is None:
        return core.status_text(p.device, resp.json())
    return core.confirm(p)


@register_function("home_control", DESC, ToolType.SYSTEM_CTL)
async def home_control(conn, device: str = "", action: str = "", value=None):
    try:
        text = await run(_config(conn), (conn.headers or {}).get("device-id"), device, action, value,
                         scope=getattr(conn, "scope", None))
    except Exception as exc:
        # The upstream executor would otherwise speak str(exc).
        logger.bind(tag=TAG).error(f"home_control failed ({type(exc).__name__})")
        text = core.UNAVAILABLE
    return ActionResponse(Action.RESPONSE, text, text)
