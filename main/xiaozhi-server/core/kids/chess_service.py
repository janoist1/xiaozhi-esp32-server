"""The chess service: the only one that knows the rules (a separate program, reached by HTTP on this machine). It has no memory: every question holds the
whole game. Blocking, so only for the workers of a connection, never for the event loop."""
import re

import requests

_WAIT = {"position": 4, "move": 8, "judge": 2, "review": 20, "facts": 1, "hint": 3, "why": 1, "risk": 2}  # s; the engine answers one after the other
_CONNECT = 1


class Unavailable(Exception):
    """No answer, or none that can be trusted. The game stays as it was."""


class Illegal(Exception):
    """The service refuses these moves, so a stored game cannot go on."""


def _ask(url, what, moves, wait=None, **more):
    try:
        with requests.Session() as http:
            http.trust_env = False  # No proxy between two programs of one machine.
            reply = http.post(f"{url.rstrip('/')}/{what}", json={"moves": list(moves), **more}, timeout=(_CONNECT, wait or _WAIT[what]), allow_redirects=False)
            found = reply.json()
    except (requests.RequestException, ValueError) as exc:
        raise Unavailable(type(exc).__name__) from exc
    if reply.status_code == 400 and isinstance(found, dict) and found.get("error") == "illegal":
        raise Illegal
    if reply.status_code != 200 or not isinstance(found, dict):
        raise Unavailable(f"HTTP {reply.status_code}")
    return found


def _checked(what, right):
    if not right:
        raise Unavailable(f"{what}: unexpected answer")


def position(url, moves):
    found = _ask(url, "position", moves)
    legal = found.get("legal")
    _checked("position", found.get("turn") == "wb"[len(moves) % 2] and isinstance(found.get("fen"), str) and isinstance(legal, list) and "over" in found
             and all({"uci", "piece", "from", "to", "captures", "promotion", "castle", "en_passant"} <= m.keys() for m in legal) and bool(legal or found["over"]))
    return found


def facts(url, moves):
    """What the rules alone say about the position: material, attacks, dangers, captures."""
    found = _ask(url, "facts", moves)
    material, lost = found.get("material"), found.get("lost")
    _checked("facts", isinstance(material, dict) and {"w", "b", "ahead", "by"} <= material.keys() and isinstance(lost, dict) and {"w", "b"} <= lost.keys()
             and isinstance(found.get("pieces"), list) and all({"piece", "colour", "at", "attackers", "defenders", "danger"} <= p.keys() for p in found["pieces"])
             and isinstance(found.get("can_take"), list) and all({"piece", "from", "victim", "at"} <= m.keys() for m in found["can_take"]))
    return found


def _motives(what, found):
    """What a move is good for. An entry that is not understood is left out."""
    _checked(what, isinstance(motives := found.get("motives"), list))
    return [m for m in motives if isinstance(m, dict) and isinstance(m.get("kind"), str) and (m.get("piece") is None or m["piece"] in tuple("pnbrqk"))]


def hint(url, moves, legal):
    """(the best move for the side to move, one of the legal ones; what it is good for)."""
    found = _ask(url, "hint", moves)
    best = found.get("best")
    _checked("hint", move := next((m for m in legal if isinstance(best, dict) and m["uci"] == best.get("uci")), None))
    return move, _motives("hint", found)


def why(url, moves):
    """What the last move was good for."""
    return _motives("why", _ask(url, "why", moves))


def risk(url, moves):
    """What is really lost at once after the last move, perhaps in danger before it already: (), ("mate",) or (piece, its square, the taker, its square)."""
    found = _ask(url, "risk", moves)
    _checked("risk", "risk" in found)
    if (danger := found["risk"]) is None:
        return ()
    if isinstance(danger, dict) and danger.get("kind") == "mate_in_one":
        return ("mate",)
    by = danger.get("by") if isinstance(danger, dict) and danger.get("kind") == "piece" else None
    _checked("risk", isinstance(by, dict) and right_risk(answer := (danger.get("piece"), danger.get("at"), by.get("piece"), by.get("at"))))
    return answer


def right_risk(risk):
    """Whether these are the four parts of a piece in danger."""
    return all(isinstance(part, str) for part in risk) and bool(re.fullmatch("[pnbrq] [a-h][1-8] [pnbrqk] [a-h][1-8]", " ".join(risk)))


def answer(url, moves, level, legal):
    """The robot's move, one of the legal ones."""
    uci = _ask(url, "move", moves, level=level).get("uci")
    _checked("move", move := next((m for m in legal if m["uci"] == uci), None))
    return move


def judge(url, moves):
    found = _ask(url, "judge", moves)
    _checked("judge", found.get("kind") in ("best", "good", "slip", "mistake", "blunder"))
    return found


def review(url, moves, wait=None):
    found = _ask(url, "review", moves, wait)
    _checked("review", isinstance(found.get("moves"), list) and len(found["moves"]) == len(moves) and isinstance(found.get("turning_points"), list))
    return found
