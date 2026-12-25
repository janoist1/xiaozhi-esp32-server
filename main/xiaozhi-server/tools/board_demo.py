"""Run the board alone with a fictional lesson, with a game of chess against a chess service, or with the chooser of the LED bags, and an ephemeral
local link."""
import argparse
import asyncio
import json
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

# One content at a time, to look at it in every size of screen: --scene NAME.
SCENES = {
    "idle": [{"op": "clear"}],
    "title": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Kérdezhetek valamit?"}],
    "drawing": EXTRA[4],
    "quiz-picture": EXTRA[5],
    "quiz": [{"op": "clear"}, {"op": "quiz", "id": "quiz", "question": "Melyik állat alszik télen a barlangjában?", "choices": ["a medve", "a gólya", "a delfin"]}],
    "text": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Találós kérdés"},
             {"op": "markdown", "id": "question", "text": "Nappal alszik, éjjel lát,\nfán keresi vacsoráját."},
             {"op": "markdown", "id": "hint1", "text": "**1. tipp:** Nagy, kerek szeme van."}],
    "long": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Hogyan lesz az eső?"},
             *({"op": "markdown", "id": f"p{i}", "text": text} for i, text in enumerate([
                 "A nap felmelegíti a tengerek, a tavak és a folyók vizét. A víz egy része **láthatatlan párává** válik, és felszáll a levegőbe.",
                 "Odafent sokkal hidegebb van. A pára lehűl, és apró vízcseppek lesznek belőle. Sok millió ilyen csepp együtt: ez a **felhő**.",
                 "A cseppek ütköznek, összeolvadnak, és egyre nehezebbek lesznek. Amikor a levegő már nem tartja meg őket, **esni kezd az eső**.",
                 "Az esővíz patakokba, folyókba és a talajba jut, végül visszatér a tengerbe, és minden kezdődik elölről."]))],
    "tale": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Mese"}, {"op": "text", "id": "scene", "text": "🐻🌲 A medve elindul az erdőbe"}],
    "grid": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Memóriajáték"},
             {"op": "grid", "id": "cells", "columns": 4, "cells": ["1", "🐱", "3", "4", "5", "🍎", "7", "8", "9", "🐱", "11", "12"], "marked": [1, 5, 9]}],
    "tictactoe": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Amőba"},
                  {"op": "grid", "id": "cells", "columns": 3, "cells": ["X", "B1", "C1", "A2", "O", "C2", "A3", "B3", "X"], "marked": [0, 4, 8], "headers": True}],
    "countdown": [{"op": "clear"}, {"op": "text", "id": "title", "text": "Fogmosás"}, {"op": "countdown", "id": "clock", "ends": 0, "total": 150}],
    "countdown-drawing": [*EXTRA[4], {"op": "countdown", "id": "clock", "ends": 0, "total": 150}],
    "lesson": [op for frame in FRAMES for op in frame["ops"]],
    "math": EXTRA[0],
    "shapes": [{"op": "clear"}, *EXTRA[1]],
    "diagram": EXTRA[2],
}


def scene(name):
    """A clock runs from now."""
    return [{**op, "ends": int((time.time() + op["total"]) * 1000)} if op["op"] == "countdown" else op for op in SCENES[name]]


def new_game():
    """The robot is asleep here, so its moves are only shown."""
    from core.kids import chess

    key = chess._key(SimpleNamespace(device_id=DEVICE))
    chess.store.load(key)
    chess.store.swap(key, None, chess.Match(moved=time.time()))


async def show_bags(folder):
    """The four views of the chooser in turn, with the animations of a gallery folder and invented bags."""
    from core.board import bag_api, bag_show, bag_view as view

    index, size = json.loads((folder / "index.json").read_text(encoding="utf-8")), "64x64"
    titles = {item["id"]: item["title"] for item in index["items"]}

    def tile(key, title="", kind="picture"):
        picture = bag_api.Picture(key, titles[key], False, size, "demo:" + key)
        bag_api.keep(picture, (folder / size / f"{key}.gif").read_bytes())
        return view.Tile(bag_api.name(title or titles[key], "Kép"), kind, key, picture)

    lili, bence = bag_api.Bag("one", "Lili", size), bag_api.Bag("two", "Bence", size, True)
    topics = [tile(view.TOPICS[pack["id"]], pack["title"], "topic") for pack in index["packs"] if view.TOPICS.get(pack["id"]) in titles][:view.SIZE]
    pictures = [tile(item["id"]) for item in index["items"] if index["packs"][0]["id"] in item["packs"]][:view.SIZE]
    slots = tuple(bag_api.Slot(62 + n, t.value, False, t.name) for n, t in enumerate(pictures[:3]))
    ch = view.Chooser(None, bag=lili, state=bag_api.State(slots, frozenset({63})))
    busy = view.Page("gallery", bag_api.name(index["packs"][0]["title"], "Képek"), pictures, 1, 3, lili)
    conn = SimpleNamespace(device_id=DEVICE, session_id=None, turn_count=1)
    while True:
        for page in (view.bags([lili, bence]), view.Page("topics", view.NAME, topics, 1, 2, lili), busy, view.Page("bag", "Ez van rajta", pictures[:3], bag=lili)):
            while not hub.board(DEVICE).viewers:
                await asyncio.sleep(.1)
            ch.busy = (lili, pictures[3]) if page is busy else None
            if await bag_show.show(conn, ch, page) != "queued":
                raise RuntimeError("Demo batch failed")
            await asyncio.sleep(6)


async def main(port, host="127.0.0.1", chess_url="", only=None, bags=None):
    token = secrets.token_urlsafe(24)
    routes.links._tokens = {DEVICE: dict(token=token, binding=list(UNSCOPED))}
    board = hub.board(DEVICE)
    board.session = FRAMES[0]["session"]
    app = web.Application()
    config = {"chess": {"url": chess_url}} if chess_url else {}
    if bags:  # Nothing is asked from there: the pictures come from the folder.
        config["bag_board"] = {"url": "https://demo.invalid", "token": "demo"}
    routes.register(app, config=config)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
        print(f"http://127.0.0.1:{port}/board/{token}", flush=True)
        if chess_url:
            new_game()
            await asyncio.Future()
        if bags:
            board.reset()
            await show_bags(bags)
        steps = [(1, scene(only))] if only else [(f["turn"], f["ops"]) for f in FRAMES] + list(enumerate(EXTRA, 3))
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
    parser.add_argument("--scene", choices=SCENES, help="show only this")
    parser.add_argument("--bags", type=Path, metavar="FOLDER", help="the chooser of the LED bags, with the animations of this gallery folder")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        if args.chess:
            os.chdir(folder)  # The game is stored under data/.
        try:
            asyncio.run(main(args.port, args.host, args.chess, args.scene, args.bags and args.bags.resolve()))
        except KeyboardInterrupt:
            pass
