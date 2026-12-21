"""Read-only hooks for robot paths. The optional listener publishes immutable snapshots."""


def robot_override(conn, key, default):
    scope = getattr(conn, "scope", None)
    settings = getattr(getattr(scope, "_registry", None), "admin_settings", None)
    if settings is None:
        return default
    return settings.override(scope.device_id, scope.household, key, default)


def display_name(registry, device, default):
    settings = getattr(registry, "admin_settings", None)
    return settings.override(device, None, "name", default) if settings else default


async def serve_admin_mcp(config, scopes, ota=None):
    import asyncio
    import logging
    from importlib import import_module

    try:
        if (config.get("admin_mcp") or {}).get("enabled") is not True:
            return
        server = await asyncio.to_thread(import_module, "core.admin_mcp.server")
        await server.serve(config, scopes, ota)
    except Exception as exc:
        logging.getLogger(__name__).warning("Admin MCP listener unavailable (%s)", type(exc).__name__)
