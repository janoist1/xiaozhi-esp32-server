"""Fixed sample conversations per mode and band with the live model, for the independent judge.

  python tools/kids_samples.py out.md [mode-band ...]     needs the `claude` CLI; no robot, no personal data

Uses the real prompt template and the real mode instructions. Riddles and quizzes need no model, so they are not here."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS

from jinja2 import Template

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import kids  # noqa: E402
from core.kids import library, listener as who, modes  # noqa: E402
from core.learning import lesson  # noqa: E402
from core.learning.catalog import grade_for_age  # noqa: E402

MODEL = "claude-sonnet-5-6"
AGES = {"4-6": 5, "7-9": 8, "10-13": 12, "14-16": 15}
TALES = {"4-6": "t003", "7-9": "t013", "10-13": "t021", "14-16": "t028"}  # prepared outlines
FREE = {"4-6": "Mesélj egy mesét egy elveszett kiskutyáról!", "10-13": "Mesélj egy mesét egy fiúról, aki a Holdon lakik!"}
LESSONS = {
    "4-6": ("matematika", ["Tanuljunk matekot!", "Hét!", "Nem tudom."]),
    "7-9": ("kornyezet", ["Tanuljunk környezetismeretet, az emberi testről!", "A tüdő pumpálja a vért.", "Akkor a szív!"]),
    "10-13": ("tortenelem", ["Tanuljunk töriből, a várakról!", "Dobó István védte meg.", "Kétszázezren voltak bent a várban."]),
    "14-16": ("magyar", ["Készüljünk magyarból, más népek eposzaira!", "A Gilgames görög eposz.", "Az örök életet keresi."]),
}


def template():
    text = (ROOT / "prompts/agent-prompt.txt").read_text(encoding="utf-8")
    return Template(text).render(base_prompt="", family="", language="Hungarian", current_time="17:30", today_date="2026-12-22",
                                 today_weekday="kedd", dynamic_context="", memories="", voice_active=False, emoji_enabled=False)


async def ask(system, history, limit=asyncio.Semaphore(5)):
    async with limit:
        prompt = "\n".join(f"{who_}: {text}" for who_, text in history) if len(history) > 1 else history[0][1]
        proc = await asyncio.create_subprocess_exec(
            "claude", "-p", "--model", MODEL, "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
            "--disable-slash-commands", "--system-prompt", system, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), 170)
        if proc.returncode:
            raise RuntimeError((err or out).decode()[-300:])
        return out.decode().strip()


async def tale(base, band, text, outline):
    listener = who.Listener("home", age=AGES[band["id"]], source=who.SAID)
    rules = modes.instruction(NS(listener=listener, outline=outline, request="", lead=""))
    return f"## Mese, {band['id']} év\n\nGyerek: {text}\n\nRobi: " + await ask(f"{base}\n{rules}", [("Child", text)])


async def teach(base, band):
    subject, turns = LESSONS[band["id"]]
    age, history = AGES[band["id"]], []
    for n, text in enumerate(turns, 1):
        state = NS(ending=False, child="", grade=grade_for_age(age), age=age, subject=subject, favourites=(), practised=(), homework="hints", turns=n)
        history.append(("Child", text))
        rules = lesson.instruction(state) + ("\nBelow is the conversation so far; give only the robot's next spoken reply." if n > 1 else "")
        history.append(("Robot", await ask(f"{base}\n{rules}", history)))
    return f"## Tanulás, {band['id']} év ({subject})\n\n" + "\n\n".join(f"{'Gyerek' if w == 'Child' else 'Robi'}: {t}" for w, t in history)


async def main(out, only):
    base, jobs = template(), {}
    outlines = {t["id"]: t for t in library.everything("tale")}
    for band in kids.data()["bands"]:
        key, outline = band["id"], outlines[TALES[band["id"]]]
        jobs[f"tale-{key}"] = lambda b=band, o=outline: tale(base, b, "Mesélj egy mesét!", o)
        jobs[f"lesson-{key}"] = lambda b=band: teach(base, b)
        if key in FREE:
            jobs[f"free-{key}"] = lambda b=band, k=key: tale(base, b, FREE[k], None)
    names = [n for n in jobs if not only or n in only]
    texts = await asyncio.gather(*(jobs[n]() for n in names), return_exceptions=True)
    Path(out).write_text("\n\n".join(f"<!-- {n} -->\n{t if isinstance(t, str) else 'HIBA: ' + repr(t)}" for n, t in zip(names, texts)), encoding="utf-8")
    print(len(names), "samples,", sum(not isinstance(t, str) for t in texts), "failed")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2:]))
