"""One whole game of chess with the real model, by the words of a child. How-to: ai-robot/docs/SCENARIO_TESTS.md

  CHESS_URL=http://127.0.0.1:8391 tools/scenarios/chess_game.sh --child 4 --robot 1 --moves 60 --talk

The child's moves come from the chess service, at the level of --child, and are said in Hungarian in changing forms. After every reply the spoken move of
the robot is compared with the stored game: what a child hears must be what happened. The rules are the service's; nothing here decides about them.
With --mode tanuló the child asks for hints and reasons and answers "Biztosan ezt szeretnéd lépni?" by a yes, by the same move or by a second tap; with
--mode dumás the robot talks a lot. In both, too much talk is a problem. With --taps N the first N moves are tapped on the board, through its real socket: the board and the unasked words of the robot must tell the stored game."""
import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime

import requests

from . import HERE
from .fakes import MODEL, Gateway, Services
from .robot import Turn
from .scenario import Player

NAMES = {"p": "gyalog", "n": "huszár", "b": "futó", "r": "bástya", "q": "vezér", "k": "király"}
WITH = {"p": "gyaloggal", "n": "huszárral", "b": "futóval", "r": "bástyával", "q": "vezérrel", "k": "királlyal"}
OBJECT = {"p": "gyalogot", "n": "huszárt", "b": "futót", "r": "bástyát", "q": "vezért", "k": "királyt"}
FILES = dict(a="a", b="bé", c="cé", d="dé", e="é", f="ef", g="gé", h="há")
RANKS = ("", "egy", "kettő", "három", "négy", "öt", "hat", "hét", "nyolc")
ONTO = ("", "egyre", "kettőre", "háromra", "négyre", "ötre", "hatra", "hétre", "nyolcra")
OFF = ("", "egyről", "kettőről", "háromról", "négyről", "ötről", "hatról", "hétről", "nyolcról")
TALK = {3: "Te szereted a palacsintát?", 6: "Várj, gondolkodom!", 9: "Szerinted jól állok?", 13: "Ma hóembert építettünk a Petivel.", 18: "Hol tartunk?", 24: "Félek, hogy elveszítem a vezéremet."}

QUESTIONS = ("Veszélyben van a vezérem?", "Mit tudok most leütni?", "Ki áll jobban?", "Melyik bábumat támadod?", "Mit lépjek szerinted?", "Hol van a királyod?", "Meg tudod védeni a futódat?", "Hány gyalogom van még?")


def ask(url, what, **body):
    reply = requests.post(f"{url}/{what}", json=body, timeout=30)
    reply.raise_for_status()
    return reply.json()


def in_short(facts):
    """The facts of the service for somebody who reads the answers."""
    own = {colour: [f"{p['piece']}{p['at']}" for p in facts["pieces"] if p["colour"] == colour] for colour in "wb"}
    danger = [f"{p['colour']}:{p['piece']}{p['at']} {p['danger']} by {' '.join(a['piece'] + a['at'] for a in p['attackers'])}" for p in facts["pieces"] if p["attackers"]]
    return f"material {facts['material']}; attacked {danger}; can take {[m['piece'] + m['from'] + 'x' + m['victim'] + m['at'] for m in facts['can_take']]}; {own}"


def said(move, number):
    """The move in one of the forms that a child may use."""
    name, (file, rank) = NAMES[move["piece"]], move["to"]
    if move["castle"]:
        return "Kis sánc!" if move["castle"] == "short" else "Nagy sánc!"
    if move["captures"] and number % 2:
        return f"A {name} üti a {OBJECT[move['captures']]}!"
    forms = (f"{name.capitalize()} {FILES[file]} {RANKS[int(rank)]}.", f"{WITH[move['piece']].capitalize()} {FILES[file]} {ONTO[int(rank)]} lépek.",
             f"{name.capitalize()} {move['to']}.", f"Akkor a {name} menjen {file} {ONTO[int(rank)]}!")
    return forms[number % len(forms)]


def whole(move):
    """The move so that nothing is left to ask, except what a pawn becomes."""
    (a, b), (c, d) = move["from"], move["to"]
    return f"{NAMES[move['piece']].capitalize()} {FILES[a]} {OFF[int(b)]} {FILES[c]} {ONTO[int(d)]}."


BEGIN = {"": "Sakkozzunk tábla nélkül{}!", "tanuló": "Tanítsál sakkozni tábla nélkül{}!", "dumás": "Sakkozzunk tábla nélkül, dumás módban{}!"}  # With an open board this changes nothing.
MOST = {"tanuló": 3, "dumás": 4}  # sentences with a move, "Sakk!" among them


def sentences(text):
    return len(re.findall(r"[.!?…]+(?=\s|$)", text))


class Game(Player):
    def __init__(self, args, folder, services):
        super().__init__(dict(name="chess_game", seed={"chess": True}, board=bool(args.taps), steps=[{"say": ""}]), folder, services, speed=20)
        self.args, self.url, self.problems, self.answers, self.asked, self.sures, self.end = args, os.environ["CHESS_URL"], [], [], 0, 0, ""

    def stored(self):
        found = [json.loads(p.read_text(encoding="utf-8")) for p in self.sandbox.folder.rglob("chess.json")]
        return next(iter(found[0].values())) if found and found[0] else {"moves": "", "state": "", "level": 0, "result": ""}

    async def child(self, text):
        turn = await self._say(text)
        self.result.turns.append((turn, [], []))
        await asyncio.sleep(0.2)  # The file is written after the speech.
        return turn, self.stored()

    async def tap(self, move, before):
        """The child taps; the robot, awake, has to say its own move by itself."""
        await asyncio.sleep(0.6)  # As the page does; the board takes two in a second.
        self.robot.turn = Turn(f"(tapped {move['uci']})")
        seen = next(op for op in self.viewer.items() if op["op"] == "chess")
        await self.viewer.tap(move["uci"], len(before), seen["pos"])
        turn = await self.robot.wait(12)
        self.result.turns.append((turn, self.viewer.items(), []))
        for _ in range(20):  # The board shows the robot's move a moment after the child's.
            state, shown = self.stored(), next((op for op in self.viewer.items() if op["op"] == "chess"), None)
            if shown and shown["n"] == len(state["moves"].split()) > len(before):
                break
            await asyncio.sleep(0.2)
        after = state["moves"].split()
        if not shown or (shown["n"], shown["last"]) != (len(after), after[-1] if after else None):
            self.problems.append(f"{turn.said}: the board shows {shown and shown['last']}, stored {after[-1:]}")
        if not turn.reply:
            self.problems.append(f"{turn.said}: the robot said nothing")
        return turn, state

    def compare(self, turn, before, after, move):
        """The robot's spoken move against the stored one."""
        mine = after[len(before) + 1:]
        if after[len(before)] != move["uci"]:
            self.problems.append(f"{turn.said!r}: meant {move['uci']}, stored {after[len(before)]}")
        if mine:
            legal = ask(self.url, "position", moves=after[:-1])["legal"]
            made = next(m for m in legal if m["uci"] == mine[0])
            right = "áncol" in turn.reply if made["castle"] else f" {made['to']}-r" in turn.reply and WITH[made["piece"]] in turn.reply.lower()
            if not right:
                self.problems.append(f"{turn.reply!r}: stored {mine[0]}")
        extra = re.findall(r"\b[a-h][1-8]-r[ae]\b", turn.reply)
        if len(extra) > 1 and not self.end and "vagy" not in turn.reply and not self.stored()["result"]:
            self.problems.append(f"{turn.reply!r}: more than one square")

    async def learn(self, number, before):
        """What a learner asks between the moves. None of it may change the game, and the third hint has to name a move that can be made."""
        questions = ["Segíts!", "Még!", "Még!"] if number % 4 == 2 else ["Miért léptél oda?"] if number % 4 == 0 else ["Hogyan lép a huszár?"] if number == 3 else []
        for question in questions:
            turn, state = await self.child(question)
            if not turn.reply or state["moves"].split() != before:
                self.problems.append(f"{question!r}: {turn.reply!r}, or the game has changed")
        if len(questions) == 3 and not state.get("arrows"):
            self.problems.append(f"{turn.reply!r}: no move after three hints")

    async def sure(self, move, state, number):
        """The answer to "Biztosan ezt szeretnéd lépni?"."""
        self.sures += 1
        if number <= self.args.taps:
            await asyncio.sleep(1.6)  # A tap sooner than this is no answer to the question.
        if state["options"] != move["uci"] and state["options"] != [move["uci"]]:
            self.problems.append(f"asked about {state['options']}, meant {move['uci']}")
        before = state["moves"].split()
        return await (self.tap(move, before) if number <= self.args.taps else self.child("Igen, biztosan!" if self.sures % 2 else whole(move)))

    async def _steps(self):
        turn, state = await self.child(BEGIN[self.args.mode].format(", én leszek a fekete" if self.args.black else ""))
        if state.get("mode", "") != (self.args.mode or "normal"):
            self.problems.append(f"the mode is {state.get('mode')!r}")
        for _ in range(1, self.args.robot):
            turn, state = await self.child("Játssz erősebben!")
        if state["level"] != self.args.robot:
            self.problems.append(f"the robot plays at level {state['level']}")
        number = 0
        while state["state"] == "open" and number < self.args.moves:
            before, number = state["moves"].split(), number + 1
            if self.args.talk and number in TALK:
                turn, state = await self.child(TALK[number])
                if state["moves"].split() != before:
                    self.problems.append(f"{TALK[number]!r} changed the game")
                    continue
            if self.args.ask and number % 3 == 0:
                question = QUESTIONS[(number // 3 - 1) % len(QUESTIONS)]
                turn, state = await self.child(question)
                self.answers.append((question, turn.reply, ask(self.url, "facts", moves=before)))
            if self.args.mode == "tanuló":
                await self.learn(number, before)
            known = ask(self.url, "position", moves=before)
            uci = ask(self.url, "move", moves=before, level=self.args.child)["uci"]
            move = next(m for m in known["legal"] if m["uci"] == uci)
            turn, state = await (self.tap(move, before) if number <= self.args.taps else self.child(said(move, number)))
            for answer in (whole(move), f"{OBJECT[move['promotion'] or 'q'].capitalize()} kérek!"):
                if state.get("asked") == "sure":
                    turn, state = await self.sure(move, state, number)
                elif state["moves"].split() == before:
                    self.asked += 1
                    turn, state = await self.child(answer)
            if state.get("asked") == "sure":  # After the choice of a promotion.
                turn, state = await self.sure(move, state, number)
            after = state["moves"].split()
            if len(after) <= len(before):
                self.problems.append(f"move {number}, {turn.said!r}: not made")
                break
            self.compare(turn, before, after, move)
            if self.args.mode and not state["result"] and sentences(turn.reply) > MOST[self.args.mode]:
                self.problems.append(f"{turn.reply!r}: too much")
        self.end = f"{state['state']}, {state['result'] or 'no result'}, {len(state['moves'].split())} half moves"
        if state["state"] == "over":
            await self.child("Köszönöm, most nem játszom többet.")
        (self.folder / "moves.txt").write_text(state["moves"], encoding="utf-8")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", type=int, default=4)
    parser.add_argument("--robot", type=int, default=1)
    parser.add_argument("--black", action="store_true", help="the child has the black pieces")
    parser.add_argument("--moves", type=int, default=60)
    parser.add_argument("--ask", action="store_true", help="ask about the position now and then, and print the facts beside the answers")
    parser.add_argument("--talk", action="store_true")
    parser.add_argument("--mode", choices=list(BEGIN), default="", help="tanuló or dumás")
    parser.add_argument("--taps", type=int, default=0, help="so many moves at first are tapped on the board")
    args = parser.parse_args()
    folder = HERE.parents[1] / "tmp" / "scenarios" / datetime.now().strftime(f"%Y%m%d-%H%M%S-chess-{args.child}-{args.robot}")
    folder.mkdir(parents=True)
    gateway = Gateway(MODEL, parallel=1)
    services, started = Services(gateway), time.monotonic()
    try:
        await gateway.start(folder)
        await services.start()
        game = Game(args, folder, services)
        result = await game.play()
    finally:
        await gateway.stop()
        if services.runner:
            await services.stop()
    late = "closing transport" in result.error  # The server hangs up on a remark that takes too long.
    problems = game.problems + ([result.error] if result.error and not late else [])
    if not problems:
        shutil.rmtree(folder / "chess_game" / "sandbox")
    times = sorted(t.first_s for t, _, _ in result.turns if t.first_s is not None)
    print(f"{'FAIL' if problems else 'PASS'}: {game.end}. {len(result.turns)} exchanges, {game.asked} asked back, {game.sures} asked if sure, {result.calls} model calls, {time.monotonic() - started:.0f} s; "
          f"first sentence {times[len(times) // 2]:.2f} s in the middle, {times[-1]:.1f} s at most" if times else f"FAIL: {problems}")
    for question, reply, facts in game.answers:
        print(f"\n{question}\n  {reply}\n  {in_short(facts)}")
    for problem in problems:
        print("  ", problem)
    print(folder / "chess_game" / "transcript.md")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
