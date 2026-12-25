"""Walks through recorded talks and shows what the thread note would have held and made of each turn. Nothing is sent to a robot, nothing is written.

  python tools/thread_replay.py data/history/2027-03-09.jsonl                 with the model of a local gateway
  python tools/thread_replay.py *.jsonl --figures                             only the table per day, no model

The talks go to the model at --url, one small call per turn: use one that may read them. The output quotes the talks, so keep it where they are.
Robi's old replies stay as they were, so this shows what he would have known, not where the talk would have gone."""
import argparse
import json
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.thread_note import Thread, figures, note as notes  # noqa: E402

VERBS = {"act": "acts", "ask": "asks", "next": "begins it after the running one", "left": "says what is still needed", "check": "makes sure first", "offer": "may offer it once", "rest": "keeps quiet about it",
         "say": "says that it cannot work", "wait": "leaves it running"}


def read(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass  # Cut off by a power loss.
    return [row for row in rows if isinstance(row, dict)]


def calls_of(row):
    return [(call.get("name") or "", json.dumps(call.get("arguments"), ensure_ascii=False), str(call.get("result") or ""), False) for call in row.get("tools") or ()]


def model(url, name):
    def ask(messages, opened):
        body = json.dumps({"model": name, "messages": messages}).encode()
        request = urllib.request.Request(url.rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json", "Authorization": "Bearer replay"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            yield json.load(answer)["choices"][0]["message"]["content"]
    return ask


def replay(rows, ask, say=print):
    """Counter of what happened. rows: of one conversation, in order."""
    thread, talk, found = Thread(), [], Counter()
    for row in rows:
        if row.get("kids") or not row.get("user"):  # Games and tales have their own thread.
            continue
        said, reply = row["user"], row.get("assistant") or ""
        settled = thread.heard(said)
        view = thread.view(sent=True)
        note = view.note
        say(f"\n{(row.get('ts') or '')[11:19]}  Child: {said}" + (f"   [{settled}]" if settled else ""))
        for wish, how in zip([w for w in note["wishes"] if w["state"] != "done"], view.decisions):
            say(f"    held: {wish['want']} ({', '.join(wish['known'])})" + (f", missing: {wish['missing']}" if wish["missing"] else "") + f" -> {VERBS[how]}")
            found[how] += 1
        if note["unclear"]:
            say(f"    not understood before: {note['unclear']}; " + next(line for line in view.block.splitlines() if "were not understood" in line).split(": ", 1)[1])
        found["block"] += bool(view.block)
        found["say it again, avoided"] += bool(note["unclear"]) and notes.asks_again(reply)
        found["turns"] += 1
        say(f"          Robi: {reply}")
        thread.tools(calls_of(row))
        talk += [("Child", said[:300]), *(("Tool", f"{name}({arguments}) -> {result}"[:600]) for name, arguments, result, _ in calls_of(row)), ("Robi", reply[:300])]
        job = thread.replied(reply, talk) if reply else None
        if job and ask:
            began = time.monotonic()
            try:
                found["kept"] += thread.run(job, ask) == "kept"
            except (OSError, ValueError, KeyError) as exc:
                found["not kept"] += 1
                say(f"    keeper: {type(exc).__name__}")
            found["ms"] += round((time.monotonic() - began) * 1000)
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="claude-sonnet-5-6")
    parser.add_argument("--figures", action="store_true", help="only the table per day, without a model")
    parser.add_argument("--turns", type=int, default=0, help="stop after about this many turns")
    args = parser.parse_args()
    found = Counter()
    for path in args.paths:
        rows, sessions = read(path), {}
        for row in rows:
            sessions.setdefault((row.get("device_id"), row.get("session_id")), []).append(row)
        for session in [] if args.figures else sessions.values():
            if not args.turns or found["turns"] < args.turns:
                print("\n" + "=" * 100)
                found += replay(session, model(args.url, args.model))
        print(f"\n{Path(path).name}: {json.dumps(figures.of_day(rows))}")
    if found["turns"]:
        print(f"\n{found['turns']} turns, {found['block']} with something open. Per open wish: " + ", ".join(f"{text} {found[how]}" for how, text in VERBS.items()))
        print(f"Repeated \"say it again\" it would have avoided: {found['say it again, avoided']}. Keeper: {found['kept']} notes, {found['not kept']} failed, "
              f"{found['ms'] / 1000 / max(1, found['kept'] + found['not kept']):.1f} s each.")


if __name__ == "__main__":
    main()
