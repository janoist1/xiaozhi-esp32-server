"""Try Mikrobi's behaviour without the robot. How-to: ai-robot/docs/SCENARIO_TESTS.md

  tools/scenarios/run.sh                         all scenarios
  tools/scenarios/run.sh quiz_question story     some of them
  tools/scenarios/run.sh --say "Mit tudsz?" --board     one conversation without checks
"""
import argparse
import asyncio
import os
import shutil
import sys
import time
from datetime import datetime

from . import HERE, ROOT
from .fakes import MODEL, Gateway, Services
from .people import PEOPLE, Session, report as people_report
from .scenario import CASES, Player, load
from .shots import Photographer


def arguments():
    parser = argparse.ArgumentParser(prog="run.sh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="scenario names (default: all)")
    parser.add_argument("--people", action="store_true", help="play sessions with simulated users (names: people.yaml, default all) and judge them")
    parser.add_argument("--list", action="store_true", help="list the scenarios and stop")
    parser.add_argument("--say", action="append", metavar="TEXT", help="say this in a fresh household (repeatable)")
    parser.add_argument("--board", action="store_true", help="with --say: a board is open")
    parser.add_argument("--repeat", type=int, default=1, help="play the scenarios that use the model this many times")
    parser.add_argument("--jobs", type=int, default=6, help="scenarios at the same time (default 6)")
    parser.add_argument("--speed", type=int, help="playback speed, 1 is the real robot (default: the scenario's own, else 10)")
    parser.add_argument("--shots", action="store_true", help="save board pictures at the steps marked with shot")
    parser.add_argument("--model", default=MODEL, help=f"default {MODEL}, the robot's own")
    return parser.parse_args()


def chosen(args):
    if args.say:
        steps = [{"say": text, "shot": True} for text in args.say]
        return [dict(name="say", steps=steps, board=args.board or args.shots)]
    files = {path.stem: path for path in sorted(CASES.glob("*.yaml"))}
    unknown = [name for name in args.names if name not in files]
    if unknown:
        raise SystemExit(f"No such scenario: {', '.join(unknown)}. There are: {', '.join(files)}")
    cases = [load(files[name]) for name in dict.fromkeys(args.names or files)]
    needy = [case["name"] for case in cases if (case.get("seed") or {}).get("chess")]
    if needy and not os.environ.get("CHESS_URL"):
        if args.names:
            raise SystemExit(f"{', '.join(needy)}: start the chess service and set CHESS_URL to its address.")
        print(f"Left out, because CHESS_URL is not set: {', '.join(needy)}")
    return [case for case in cases if case["name"] not in needy or os.environ.get("CHESS_URL")]


def report(results, took, folder, repeated, checked):
    results = sorted(results, key=lambda r: r.name)
    for r in results:
        first = [f"{t.first_s:.1f}{'*' * t.filler}" for t, _, _ in r.turns if t.first_s is not None]
        status = r.status if checked or r.status != "PASS" else "DONE"  # An improvised conversation expects nothing.
        print(f"{status:5} {r.name:24} {r.took_s:5.0f} s  {len(r.turns)} steps  {r.calls} model calls  "
              f"first sentence {' / '.join(first)} s")
        for problem in r.problems + ([r.error] if r.error else []):
            print(f"        {problem}" + (f"  [{r.owner}]" if r.owner else ""))
    turns = [t for r in results for t, _, _ in r.turns if t.said]
    spent = sum(t.total_s for t in turns)
    if turns:
        passed = f"{sum(r.status == 'PASS' for r in results)}/{len(results)} passed" if checked else "Not checked, played"
        print(f"\n{passed} in {took:.0f} s. {sum(r.calls for r in results)} model calls. "
              f"{len(turns)} exchanges, {spent / len(turns):.1f} s each ({took / len(turns):.1f} s with the parallel runs and start-up); "
              f"the robot would have talked {sum(t.speech_s for t in turns) / len(turns):.0f} s in each.")
        print("* a filler such as \"Hmm, gondolkodom\": the model needed longer. Times are from this Mac, not from the robot.")
    if repeated:
        for name in dict.fromkeys(r.name.split(".")[0] for r in results):
            same = [r for r in results if r.name.split(".")[0] == name]
            print(f"{sum(r.status == 'PASS' for r in same)}/{len(same)}  {name}" + ("" if any(r.calls for r in same) else "  (no model calls)"))
    print(f"Server: {ROOT}\nTranscripts: {folder}")


async def main():
    args = arguments()
    if args.list:
        for path in sorted(CASES.glob("*.yaml")):
            print(f"{path.stem:24} {load(path).get('about', '')}")
        return 0
    cases = [] if args.people else chosen(args)
    people = [name for name in args.names or PEOPLE] if args.people else []
    if unknown := [name for name in people if name not in PEOPLE]:
        raise SystemExit(f"No such person: {', '.join(unknown)}. There are: {', '.join(PEOPLE)}")
    folder = HERE.parents[1] / "tmp" / "scenarios" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    gateway = Gateway(args.model, parallel=args.jobs)
    services = Services(gateway)
    photographer = Photographer() if args.shots else None
    slots = asyncio.Semaphore(args.jobs)

    async def play(case):
        async with slots:
            result = await Player(case, folder, services, speed=args.speed or case.get("speed", 10), photographer=photographer).play()
            if result.status == "PASS":
                shutil.rmtree(folder / case["name"] / "sandbox")  # Kept after a failure, with the server's log and data.
            return result

    async def visit(name):
        async with slots:
            return await Session(name, folder, services, speed=args.speed or 30).play()

    async def rounds(case):
        first = await play(case)
        if not first.calls:
            return [first]  # Without the model a repeat would only show the same.
        return [first, *await asyncio.gather(*(play(dict(case, name=f"{case['name']}.{n}")) for n in range(2, args.repeat + 1)))]

    started = time.monotonic()
    try:
        await gateway.start(folder)
        await services.start()
        if photographer:
            await photographer.start()
        results = [r for some in await asyncio.gather(*(rounds(case) for case in cases)) for r in some]
        sessions = await asyncio.gather(*(visit(name if n == 1 else f"{name}.{n}") for name in people for n in range(1, args.repeat + 1)))
        about = gateway.about()
    finally:
        await gateway.stop()
        if services.runner:
            await services.stop()
        if photographer:
            await photographer.stop()
    if args.people:
        print(people_report(sessions, folder) + f"\n\n{time.monotonic() - started:.0f} s. Server: {ROOT}\nTranscripts: {folder}\n{about}")
        return 0
    if args.say:
        print((folder / "say" / "transcript.md").read_text(encoding="utf-8"))
    report(results, time.monotonic() - started, folder, args.repeat > 1, not args.say)
    print(about)
    for path in photographer.taken if photographer else ():
        print(path)
    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
