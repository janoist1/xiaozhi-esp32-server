"""Xiaozhi server plugin for the household's HomeStop display."""

import asyncio
import hashlib
import time
from urllib.parse import urlsplit

import httpx
from config.logger import setup_logging
from core import households
from plugins_func.register import Action, ActionResponse, ToolType, register_function

from . import departures_core as core

TAG = __name__
logger = setup_logging()
_tokens = core.TokenFile()
_cache = core.BoardCache()

DESC = {
    "type": "function",
    "function": {
        "name": "get_departures",
        "description": (
            "Call when the user asks when the next bus, tram, metro or HÉV arrives "
            "or departs, or whether they can catch it (e.g. 'mikor jön a busz', "
            "'mikor megy a villamos', 'elérem még a 7-est'). "
            "Omit unspecified filters. With no filters, use the household's main stop."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "stop": {"type": "string", "description": "Spoken stop name or part of it."},
                "route": {"type": "string", "description": "Line, e.g. 7, M3 or 4-6."},
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                    "default": 2,
                    "description": "Number of upcoming departures.",
                },
            },
            "required": [],
        },
    },
}


async def _fetch(base_url: str, token: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=2.0)) as client:
        return await client.get(
            base_url + "/api/v1/display/board",
            headers={"Authorization": f"Bearer {token}"},
        )


async def _lookup_board(base_url, token, namespace=None):
    # Reject credentials and query strings before HTTP clients can log a URL.
    url = urlsplit(base_url)
    if (
        url.scheme not in ("https", "http")
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
    ):
        raise ValueError("Invalid HomeStop base URL")

    key = hashlib.sha256(f"{base_url}\0{token}".encode()).hexdigest()
    if namespace:
        key = (namespace, key)
    snapshot = _cache.get(key)
    if snapshot is None:
        try:
            # HTTPX timeouts are per phase, so cap the entire operation too.
            response = await asyncio.wait_for(_fetch(base_url, token), timeout=3.0)
            if response.status_code == 401:
                _cache.discard(key)
                logger.bind(tag=TAG).warning("HomeStop authorization failed (401)")
                return core.INVALID_TOKEN
            response.raise_for_status()
            board = core.parse_board(response.json())
            _cache.put(key, board)
            snapshot = core.Snapshot(board, age=0, stale=False)
        except (asyncio.TimeoutError, httpx.HTTPError, ValueError) as exc:
            logger.bind(tag=TAG).warning(f"HomeStop board fetch failed ({type(exc).__name__})")
            snapshot = _cache.get(key, allow_stale=True)
            if snapshot is None:
                return core.UNAVAILABLE

    return snapshot


def _board_settings(config, device_id):
    settings = (config.get("plugins") or {}).get("get_departures") or {}
    info = households.device_info(config, device_id)
    name, household = (info[1], info[2]) if info else ("", {})
    root = config.get("_scope_root")
    if root:
        if not household.get("homestop_token_env") or "get_departures" not in info[0].get("grants", []):
            return None
        from core.device_scope import store_path
        settings = {"tokens_file": str(store_path(config, "homestop.env"))}
    try:
        tokens = _tokens.read(settings.get("tokens_file", "data/homestop.env"))
    except (OSError, UnicodeError) as exc:
        logger.bind(tag=TAG).warning(f"HomeStop token file unavailable ({type(exc).__name__})")
        return None

    token = core.resolve_token(tokens, name, household)
    if not token:
        logger.bind(tag=TAG).warning("No HomeStop display configured")
        return None
    base_url = settings.get("base_url", "https://homestop.dev").rstrip("/")
    return base_url, token, root


async def _load_board(config, device_id, *, scope=None):
    settings = await asyncio.to_thread(_board_settings, config, device_id)
    if settings is None:
        return core.NO_TOKEN
    if scope and not await asyncio.to_thread(scope.current):
        return core.UNAVAILABLE
    return await _lookup_board(*settings)


async def _departures(conn, stop, route, count):
    config = getattr(conn, "common_config", None) or conn.config
    board = await _load_board(config, conn.headers.get("device-id"), scope=getattr(conn, "scope", None))
    if isinstance(board, core.Snapshot):
        return core.result_text(board, time.time(), stop, route, count)
    return board


# ai-robot: share household resolution and the HomeStop cache with the voice tool.
async def get_scheduled_departures(config, device_id, stop="", route="", *, scope=None):
    try:
        board = await _load_board(config, device_id, scope=scope)
        if isinstance(board, core.Snapshot):
            return board.stale, core.scheduled_rows(board, time.time(), stop, route)
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"Scheduled HomeStop lookup failed ({type(exc).__name__})")
    return None
# end ai-robot


@register_function("get_departures", DESC, ToolType.SYSTEM_CTL)
async def get_departures(conn, stop: str = "", route: str = "", count: int = 2):
    try:
        text = await _departures(conn, stop, route, count)
    except Exception as exc:
        # The upstream executor otherwise returns str(exc) to the user.
        logger.bind(tag=TAG).error(f"HomeStop lookup failed ({type(exc).__name__})")
        text = core.UNAVAILABLE
    return ActionResponse(Action.REQLLM, text, None)
