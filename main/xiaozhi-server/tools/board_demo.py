"""Run the board alone with a fictional lesson, or with a game of chess against a chess service, and an ephemeral local link."""
import argparse
import asyncio
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.board import UNSCOPED, hub, routes

DEVICE = "demo"
# Exact v1 fixture from the offline mockup.
FRAMES = [
  {"v":1,"session":"lesson_demo","seq":1,"turn":1,"ops":[{"op":"clear"},{"op":"text","id":"title","text":"Törtek – 3. osztály"},{"op":"svg","id":"pizza","asset":"pizza4","alt":"Egy pizza négy egyenlő szeletre vágva."}]},
  {"v":1,"session":"lesson_demo","seq":2,"turn":1,"ops":[{"op":"markdown","id":"explain","text":"A pizzát **négy egyenlő részre** vágtuk. Mindegyik szelet ugyanolyan nagy."}]},
  {"v":1,"session":"lesson_demo","seq":3,"turn":1,"ops":[{"op":"highlight","target":"pizza","part":1},{"op":"text","id":"number","text":"1/4 = egy negyed"},{"op":"markdown","id":"explain","text":"A négy egyenlő részből **egy szelet** az egész pizza **egy negyede**."}]},
  {"v":1,"session":"lesson_demo","seq":4,"turn":2,"ops":[{"op":"quiz","id":"quiz","question":"Két szeletet ettél meg. Ez a pizza mekkora része?","choices":["Negyede","Fele","Az egész"]}]}
]
EXTRA = [
    [{"op": "clear"}, {"op": "text", "id": "title", "text": "Két negyed egy fél"},
     {"op": "math", "id": "fraction", "tex": r"\frac{1}{4} + \frac{1}{4} = \frac{1}{2}",
      "alt": "Egy negyed meg egy negyed egyenlő egy féllel."}],
    [{"op": "shape", "id": "left", "kind": "rect", "x": 50, "y": 260, "w": 450, "h": 480,
      "tone": "amber", "alt": "A téglalap bal fele sárga."},
     {"op": "shape", "id": "right", "kind": "rect", "x": 500, "y": 260, "w": 450, "h": 480,
      "tone": "mint", "alt": "A jobb fele zöld."}],
    [{"op": "clear"}, {"op": "text", "id": "title", "text": "Felezzük meg!"},
     {"op": "diagram", "id": "split", "nodes": [{"id": "a", "label": "Egy egész"},
       {"id": "b", "label": "Egy fél"}, {"id": "c", "label": "Egy fél"}],
      "edges": [{"from": "a", "to": "b"}, {"from": "a", "to": "c"}],
      "alt": "Egy egészet két egyforma félre bontunk."}],
    [{"op": "svg", "id": "circle", "asset": "halves", "alt": "Két egyforma félkör."},
     {"op": "highlight", "target": "circle", "part": 1}],
    [{"op": "clear"}, {"op": "draw", "id": "pic", "back": "meadow", "parts": ["🏠 55 58 50", "🐕 28 74 25 flip"], "alt": "Kutya a ház előtt"}],
    [{"op": "clear"}, {"op": "image", "id": "cover", "asset": "quiz-space", "alt": "Csillagvizsgáló"},
     {"op": "quiz", "id": "quiz", "question": "Melyik bolygón élünk?", "choices": ["a Földön", "a Marson", "a Jupiteren"]}],
]


def new_game():
    """The robot is asleep here, so its moves are only shown."""
    from core.kids import chess

    key = chess._key(SimpleNamespace(device_id=DEVICE))
    chess.store.load(key)
    chess.store.swap(key, None, chess.Match(moved=time.time()))


async def main(port, host="127.0.0.1", chess_url=""):
    token = secrets.token_urlsafe(24)
    routes.links._tokens = {DEVICE: dict(token=token, binding=list(UNSCOPED))}
    board = hub.board(DEVICE)
    board.session = FRAMES[0]["session"]
    app = web.Application()
    routes.register(app, config={"chess": {"url": chess_url}} if chess_url else None)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
        print(f"http://127.0.0.1:{port}/board/{token}", flush=True)
        if chess_url:
            new_game()
            await asyncio.Future()
        steps = [(f["turn"], f["ops"]) for f in FRAMES] + list(enumerate(EXTRA, 3))
        for turn, ops in steps:
            while not board.viewers:
                await asyncio.sleep(.1)
            if board.publish(turn, ops) != "queued":
                raise RuntimeError("Demo batch failed")
            await asyncio.sleep(1.5)
        await asyncio.Future()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8013)
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 inside Docker")
    parser.add_argument("--chess", default="", metavar="URL", help="a chess service: play by tapping")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        if args.chess:
            os.chdir(folder)  # The game is stored under data/.
        try:
            asyncio.run(main(args.port, args.host, args.chess))
        except KeyboardInterrupt:
            pass
