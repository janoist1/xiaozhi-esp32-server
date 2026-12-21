"""Physical robot capabilities. Never infer permission from a sanitized tool alias."""
import asyncio
from dataclasses import dataclass

LOCAL_TOOLS = ("handle_exit_intent", "story_tempo")


@dataclass(frozen=True)
class AgentPolicy:
    legacy: bool = False
    demo: bool = False
    grants: frozenset = frozenset()

    def allows(self, source, raw_name):
        if self.demo:
            return False
        if self.legacy:
            return True
        source = getattr(source, "value", source)
        if source in ("http", "detect") and raw_name == "departures":
            return "get_departures" in self.grants
        return source == "server_plugin" and (raw_name in LOCAL_TOOLS or raw_name in self.grants)


def allowed(conn, source, raw_name):
    scope = getattr(conn, "scope", None)
    return scope is None or (scope.policy.allows(source, raw_name) and scope.current())


async def allowed_async(conn, source, raw_name):
    if getattr(conn, "scope", None) is None:
        return True
    return await asyncio.to_thread(allowed, conn, source, raw_name)


def isolated(conn):
    scope = getattr(conn, "scope", None)
    return scope is not None and not scope.legacy
