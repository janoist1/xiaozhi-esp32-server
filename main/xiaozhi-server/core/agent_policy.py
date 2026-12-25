"""Physical robot capabilities. Never infer permission from a sanitized tool alias."""
from dataclasses import dataclass

LOCAL_TOOLS = ("handle_exit_intent", "story_tempo", "firmware_update", "start_mode", "parent_sign_in")
HUMOR_TOOLS = ("tell_joke", "get_riddle")
CHESS_TOOLS = ("chess_start", "chess_move", "chess_undo", "chess_hint", "chess_set", "chess_review", "chess_stop")  # Only with a chess service, see core/kids/chess.py.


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
        if raw_name in ("board_keep", "bag_board"):
            raw_name = "board_show"  # One grant for the board and all that is on it.
        if source in ("http", "detect") and raw_name == "departures":
            return "get_departures" in self.grants
        return source == "server_plugin" and (
            raw_name in LOCAL_TOOLS or raw_name in HUMOR_TOOLS or raw_name in CHESS_TOOLS or raw_name in self.grants
        )


def allowed(conn, source, raw_name):
    scope = getattr(conn, "scope", None)
    return scope is None or (scope.policy.allows(source, raw_name) and scope.current())


def isolated(conn):
    scope = getattr(conn, "scope", None)
    return scope is not None and not scope.legacy
