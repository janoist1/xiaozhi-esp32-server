"""How well a day went, from its turns alone, so that days before and after the switch can be compared. The words of the replies tell, so these are estimates.

A turn: {"session_id", "ts" (ISO), "user", "assistant", "tools": [{"name", "result"}], "thread": {"mode", "ms"}}"""
from . import note as notes


def acted(row):
    """Whether a tool did what was wanted."""
    return any(notes.outcome(call.get("name") or "", call.get("result"), False)[0] in ("done", "running") for call in row.get("tools") or ())


def of_day(rows):
    """turns, unclear: "say it again" replies, twice: such a reply right after another, back: questions for a missing piece, done: wishes that a tool fulfilled,
    taken: turns each took, with the questions right before it, calls and seconds: of the keeper, on average, modes: of the switch."""
    found = {"turns": 0, "unclear": 0, "twice": 0, "back": 0, "done": 0}
    taken, ms, modes, sessions = 0, [], set(), {}
    for row in sorted(rows, key=lambda row: row.get("ts") or ""):
        if not row.get("user"):
            continue
        reply, thread = row.get("assistant") or "", row.get("thread") or {}
        again, back = notes.asks_again(reply), notes.asks_back(reply)
        asked, before = sessions.get(row.get("session_id"), (0, False))  # (questions right before, whether the last was "say it again")
        found["turns"] += 1
        found["unclear"] += again
        found["twice"] += again and before
        found["back"] += back
        if acted(row):
            found["done"] += 1
            taken += asked + 1
            asked = 0
        else:
            asked = asked + 1 if again or back else 0
        sessions[row.get("session_id")] = asked, again
        ms += thread.get("ms") or ()
        modes.add(thread.get("mode") or "off")
    return {**found, "taken": round(taken / found["done"], 1) if found["done"] else None, "calls": len(ms),
            "seconds": round(sum(ms) / len(ms) / 1000, 1) if ms else None, "modes": sorted(modes)}
