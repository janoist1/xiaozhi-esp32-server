"""Run a fictional family portal on loopback with disposable local stores."""
import argparse
import asyncio
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from aiohttp import web

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import households
from core.board import assignment, hub, routes as board_routes
from core.device_scope import ScopeRegistry
from core.portal import Sessions, routes
from core.utils import memory_fade, tts_select
from core.utils.history_store import atomic_json
from tools.board_demo import FRAMES


NOTES = [  # days ago, importance, part of the day, text, more
    (1, 2, "délután", "Mira szeret pizzás példákkal számolni.", {}), (1, 1, "este", "Palkó a holdról kérdezett.", {}),
    (1, 2, "este", "Palkó új mesét kért a sárkányról.", dict(open=True)), (2, 2, "reggel", "Mira izgult a zongoraóra előtt.", {}),
    (5, 3, "", "Palkó levette a pótkerekeket a biciklijéről.", dict(pinned=True)), (6, 1, "", "Mira találós kérdéseket hallgatott.", {}),
    (6, 2, "", "Palkó rajzot ígért Robinak.", dict(open=True)),
]
OLDER = [  # texts of one week or month, and the short memories made from them: text, numbers of the texts
    ("W", 19, ["Mira elkezdett zongorázni.", "Mira eljátszotta a Boci, boci tarkát.", "Palkó a cápákról kérdezett.",
               "Palkó várat épített a homokozóban.", "Mira a szivárványról kérdezett."],
     [("Mira elkezdett zongorázni, és eljátszotta a Boci, boci tarkát.", (0, 1)), ("Palkó várat épített a homokozóban.", (3,))]),
    ("", 75, ["Palkó óvodás lett.", "Palkó eleinte sírt az óvodában.", "Mira kapott egy teknőst, Pötyinek hívják.", "Mira a vulkánokról kérdezett."],
     [("Palkó óvodás lett, eleinte sírt.", (0, 1)), ("Mira kapott egy teknőst, Pötyinek hívják.", (2,))]),
]

PLAYED = [  # days ago, hour, mode, move, answers
    (0, 9, "riddle", "get_riddle", ["Mi az? Négy lába van, mégsem jár."] * 3), (0, 10, "riddle", "correct", ["Eltaláltad!"] * 2),
    (1, 18, "story", None, ["Egyszer volt, hol nem volt, " * 30] * 6), (2, 17, "game", "chess", ["Huszár az f3-ra. Te jössz!"] * 12),
    (3, 16, "", "board", ["Nézd, itt egy űrhajó!"] * 5), (5, 18, "story", None, ["Élt egyszer egy sárkány, " * 30] * 4), (12, 17, "story", None, ["Hetedhét országon túl, " * 30] * 5),
]


def memories(today):
    def note(age, importance, text, **more):
        return dict(dict(id=text, date=(today - timedelta(days=age)).isoformat(), importance=importance, text=text, open=False, edited=False), **more)

    entry = dict(notes=[note(age, importance, text, when=when, **more) for age, importance, when, text, more in NOTES], digested_days=[], fade_log=[])
    for kind, age, texts, short in OLDER:
        notes = [note(age, 2, text) for text in texts]
        entry["notes"] += notes
        day = today - timedelta(days=age)
        period = "{}-W{:02}".format(*day.isocalendar()[:2]) if kind else day.isoformat()[:7]
        memory_fade.put(entry, period, notes, [dict(id=text, text=text, importance=2, of=[notes[i]["id"] for i in of],
                                                    mark=memory_fade.mark([notes[i] for i in of])) for text, of in short])
        entry["fade_log"].insert(0, dict(kind="done", at=f"{today - timedelta(days=age - 12)}T00:40:00", period=period, before=len(notes), after=len(short)))
    entry["fade_log"].append(dict(kind="nothing", at=f"{today - timedelta(days=4)}T00:40:00", until=f"{today}T00:40:00"))
    return entry


def fixture():
    home = "sample"
    setup = dict(devices={"sample": dict(name="Mikrobi a nappaliban", household=home, grants=["family_memory"])},
                 households={home: {}}, profiles={})
    registry = ScopeRegistry(dict(_households=setup, memories=dict(enabled=False), portal=dict(trusted_proxies=["127.0.0.1"])))
    registry.portal = Sessions(registry)
    scope = registry.resolve_robot("sample")
    service = registry.services_for(scope)
    today = date.today()
    service.devices.connect("sample", "")
    service.member("PUT", dict(household=home, name="Palkó"))
    service.learning.save_child(home, dict(name="Mira", grade=3, subjects=["matematika"]))
    service.learning.add_progress(home, "Mira", [dict(subject="matematika", topic="Törtek", status="practice")])
    service.memories.enabled = True  # Only for the page: the worker has had its turn, and there is no model here.
    atomic_json(service.memories.path, {"households": {home: memories(today)}})
    for age, hour, name, question, answer in [
        (1, 16, "Mira", "Melyik a legkisebb kétjegyű szám?", "A tíz. Mit kapsz, ha a kilenchez még egyet adsz?"),
        (0, 14, "", "Miért zöldek a levelek?", "A zöld színüket a klorofill adja."),
        (0, 16, "Mira", "Hány szelet egy fél pizza?", "Négy egyforma szeletből kettő együtt egy fél pizza."),
    ]:
        day = (today - timedelta(days=age)).isoformat()
        service.history.append(dict(device_id="sample", ts=f"{day}T{hour}:05:00", user=question, assistant=answer,
                                    voice=dict(name=name, level="sure" if name else "unknown")))
        households.record(service.config, "sample", "asr_seconds", 15, buckets=(day, day[:7]))
        households.record(service.config, "sample", "llm_calls", 1, buckets=(day, day[:7]))
        if not age:
            tts_select.record("sample", "sample", chars=len(answer))
    for age, start, mode, move, texts in PLAYED:
        begin = datetime.combine(today - timedelta(days=age), datetime.min.time()).replace(hour=start).astimezone()
        for i, text in enumerate(texts):
            service.history.append(dict(device_id="sample", session_id=f"{age}-{start}", ts=(begin + timedelta(seconds=70 * i)).isoformat(timespec="seconds"),
                                        user="Folytasd!", assistant=text, **(dict(kids=dict(mode=mode, item="chess" if move == "chess" else "", move=move)) if mode else {}),
                                        tools=[dict(name="board_show")] if move == "board" else []))
    service.history.pending.join()
    return registry, scope, registry.portal.issue(scope)


async def serve(port):
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    base = f"http://127.0.0.1:{port}"
    registry, scope, token = await asyncio.to_thread(fixture)
    code = registry.portal.status(scope)["code"]
    app = web.Application()
    board_routes.register(app, registry)
    routes._mount(app, registry, base, base)
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        print(f"{base}/portal/login#{token}", flush=True)
        board = hub.board(scope.device_id, assignment(scope))
        said = None
        while True:
            # What the robot would say at home. A new number as soon as the last one is used or over.
            if registry.portal.live(scope.device_id) is not said or not said:
                registry.portal.unblock(scope)
                said = registry.portal.number(scope)[0]
                print(f"Family code {code}, number {said.digits}, valid for 3 minutes", flush=True)
            if board.viewers and not board.seq:
                for frame in FRAMES:
                    board.publish(frame["turn"], frame["ops"])
            await asyncio.sleep(.2)
    finally:
        await runner.cleanup()
        await asyncio.to_thread(registry.close)


async def main(port):
    cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        try:
            os.chdir(folder)
            await serve(port)
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8014)
    args = parser.parse_args()
    try:
        asyncio.run(main(args.port))
    except KeyboardInterrupt:
        pass
