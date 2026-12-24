"""A chess service without chess: it answers from recorded positions (fixtures/chess_positions.json) over real HTTP on a free port.
A game that a test needs and that is not recorded fails loudly instead of being guessed."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

POSITIONS = json.loads((Path(__file__).parent / "fixtures" / "chess_positions.json").read_text(encoding="utf-8"))


def position(moves):
    """The recorded answer of POST /position, or None."""
    if (known := POSITIONS.get(" ".join(moves))) is None:
        return None
    legal = []
    for uci, san, kind in (entry.split(":") for entry in known["legal"].split()):
        flag = kind[2:]
        legal.append(dict(uci=uci, san=san, piece=kind[0], to=uci[2:4], captures=None if kind[1] == "-" else kind[1], promotion=uci[4:] or None,
                          castle={"s": "short", "l": "long"}.get(flag), en_passant=flag == "e", **{"from": uci[:2]}))
    return dict(fen=known["fen"], turn="wb"[len(moves) % 2], check=known["check"], over=known["over"], winner=known["winner"], san=known["san"].split(), legal=legal)


class Service:
    """plays: the robot's next moves. kinds: /judge of a move, by its UCI. down: how many of the next requests to `path` fail (True: all)."""

    def __init__(self):
        self.plays, self.kinds, self.turning, self.best = [], {}, [], {}
        self.asked, self.down, self.before = [], {}, None
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                try:
                    status, answer = service.answer(self.path.strip("/"), body)
                except Exception as exc:
                    status, answer = 500, dict(error=f"{type(exc).__name__}: {exc}")
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def answer(self, what, body):
        moves = body["moves"]
        self.asked.append((what, " ".join(moves), body.get("level")))
        if self.before:
            self.before(what)
        if left := self.down.get(what):
            self.down[what] = left if left is True else left - 1
            return 503, dict(error="busy")
        found = position(moves)
        if found is None:
            for n in range(len(moves)):
                here = position(moves[:n])
                if here and moves[n] not in {m["uci"] for m in here["legal"]}:
                    return 400, dict(error="illegal", at=n)
            raise LookupError(f"not recorded: {moves}")
        if what == "position":
            return 200, found
        if what == "move":
            if found["over"]:
                return 409, dict(error="over")
            uci = self.plays.pop(0)
            return 200, dict(uci=uci, san="")
        if what == "judge":
            return 200, dict(kind=self.kinds.get(moves[-1], "good"), loss_cp=0, best=None, threat=None, mate_in=None)
        rows = [dict(uci=uci, san=san, kind=self.kinds.get(uci, "good"), loss_cp=0, best=self.best.get(uci)) for uci, san in zip(moves, found["san"])]
        return 200, dict(moves=rows, turning_points=self.turning, accuracy=dict(w=80, b=60))
