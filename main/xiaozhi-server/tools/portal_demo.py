"""Run a fictional family portal on loopback with disposable local stores."""
import argparse
import asyncio
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from aiohttp import web

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import households
from core.board import assignment, hub, routes as board_routes
from core.device_scope import ScopeRegistry
from core.portal import Sessions, routes
from core.utils import tts_select
from core.utils.history_store import atomic_json
from tools.board_demo import FRAMES


def fixture():
    home = "sample"
    setup = dict(devices={"sample": dict(name="Mikrobi a nappaliban", household=home)},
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
    notes = [dict(id="sample", text="Mira szeret pizzás példákkal számolni.",
                  importance=2, date=today.isoformat(), edited=False)]
    atomic_json(service.memories.path, {"households": {home: dict(notes=notes, digested_days=[])}})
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
