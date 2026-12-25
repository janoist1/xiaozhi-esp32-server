"""What the robot uses (tab "Fogyasztás"): Claude from the gateway, speech from the counters of the households, the Raspberry Pi from
core/usage_machine.py. Server-wide and numbers only: no words, no names. See ai-robot/docs/USAGE.md."""
import logging
import math
import time
from datetime import date, timedelta

from core import households, usage_machine
from core.utils import tts_select

log = logging.getLogger(__name__)
DAYS, WEEKS = 14, 8
PARTS = {"answer": "Válaszok", "dropped": "Eldobott gondolatok", "memory": "Emlékezet", "chess": "Sakk", "thread": "Fonal", "refresh": "Készenlét", "other": "Egyéb"}
TOKENS = {"input": "Új szöveg", "cache_read": "Újra felhasznált szöveg", "cache_write": "Eltárolt szöveg", "output": "Claude válasza"}
UNMARKED = "-"  # The gateway's name for calls without a purpose: every program but this server.
MACHINE = {  # metric -> (label, unit, whether the smallest value is the interesting one)
    "server_memory": ("Robot szerver: memória", "bytes", False), "server_cpu": ("Robot szerver: processzor", "percent", False),
    "server_network": ("Robot szerver: hálózat", "rate", False), "gateway_memory": ("Claude-átjáró: memória", "bytes", False),
    "gateway_cpu": ("Claude-átjáró: processzor", "percent", False), "gateway_network": ("Claude-átjáró: hálózat", "rate", False),
    "free": ("Szabad memória a gépen", "bytes", True), "load": ("A gép terhelése", "number", False),
    "temperature": ("Hőmérséklet", "celsius", False), "disk": ("Szabad hely a lemezen", "bytes", True)}
GATEWAY = {"none": "A robot most nem a Claude-átjárón át gondolkodik, ezért itt nincs mit mérni.",
           "old": "Az átjáró régebbi változat, még nem méri a fogyasztást. A frissítése után itt lesznek a számok.",
           "down": "Az átjáró most nem érhető el, ezért a Claude számai nem látszanak."}
FRESH = 600  # s; an older sample says nothing about now
FULL = 80  # %
_MONTHS = ("jan.", "febr.", "márc.", "ápr.", "máj.", "jún.", "júl.", "aug.", "szept.", "okt.", "nov.", "dec.")
_WEEKDAYS = ("hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap")


def periods(by, today):
    """[(label, days as ISO dates)], newest first."""
    if by == "day":
        found = [today - timedelta(days=n) for n in range(DAYS)]
        return [({0: "Ma", 1: "Tegnap"}.get(n) or f"{_MONTHS[d.month - 1]} {d.day}., {_WEEKDAYS[d.weekday()]}", [d.isoformat()]) for n, d in enumerate(found)]
    if by != "week":
        raise ValueError("Unknown period")
    result = []
    for n in range(WEEKS):
        first = today - timedelta(days=today.weekday() + 7 * n)
        last = first + timedelta(days=6)
        end = f"{last.day}." if last.month == first.month else f"{_MONTHS[last.month - 1]} {last.day}."
        name = "Ez a hét" if not n else "Múlt hét" if n == 1 else f"{first.isocalendar()[1]}. hét"
        result.append((f"{name} ({_MONTHS[first.month - 1]} {first.day}–{end})", [(first + timedelta(days=i)).isoformat() for i in range(7)]))
    return result


# --- Claude ----------------------------------------------------------------------------------------------------------------

def _split(row, adopted):
    """The drafts of one day as (calls, usd) that became answers, and that were dropped. Only a whole one can have become an answer; which one it
    was the gateway cannot know, so each counts at the average price of the whole ones."""
    whole = row["calls"] - row["dropped"]
    used = min(adopted, whole)
    usd = (row["usd"] - row["usd_dropped"]) * used / whole if whole else 0
    return (used, usd), (row["calls"] - used, row["usd"] - usd)


def claude(days, numbers, adopted):
    """The robot's calls of these days, by what they were for. others: calls of other programs through the same gateway."""
    parts, tokens, others = {name: [0, 0.0] for name in PARTS}, dict.fromkeys(TOKENS, 0), [0, 0.0]

    def count(target, calls, usd):
        target[0] += calls
        target[1] += usd

    for day in days:
        for purpose, row in (numbers.get(day) or {}).get("purposes", {}).items():
            if purpose == UNMARKED:
                count(others, row["calls"], row["usd"])
                continue
            for name in TOKENS:
                tokens[name] += row[name]
            if purpose == "draft":
                used, wasted = _split(row, adopted.get(day, 0))
                count(parts["answer"], *used)
                count(parts["dropped"], *wasted)
            else:
                name = "memory" if purpose.startswith("memory") else purpose if purpose in PARTS else "other"
                count(parts[name], row["calls"], row["usd"])
    calls, usd = (sum(part[i] for part in parts.values()) for i in (0, 1))
    by = 1 if usd else 0  # Without a known price the calls are compared.
    whole = usd or calls
    return {"calls": calls, "usd": round(usd, 4), "others": {"calls": others[0], "usd": round(others[1], 4)},
            "parts": [{"label": label, "calls": parts[name][0], "usd": round(parts[name][1], 4), "share": round(100 * parts[name][by] / whole, 1) if whole else 0}
                      for name, label in PARTS.items()],
            "tokens": [{"label": label, "count": tokens[name]} for name, label in TOKENS.items()]}


def windows(limits, now):
    """How full the windows of the subscription were at the last answer. One that has begun again since is not known yet."""
    found = {}
    for name in ("five_hour", "week"):
        if row := limits.get(name):
            over = bool(row["resets"]) and row["resets"] <= now
            found[name] = {"full": None if over else round(100 * row["full"]), "at": row["at"], "resets": None if over else row["resets"]}
    return found


def share(limits, week_usd, now):
    """The robot's part of a whole weekly window in percent, or None without an estimate of what such a week is worth (`usage.week_usd`)."""
    row = limits.get("week")
    if not row or type(week_usd) not in (int, float) or not 0 < week_usd < math.inf:
        return None
    return 0 if row["resets"] and row["resets"] <= now else round(100 * row["usd"] / week_usd, 1)


# --- Speech ----------------------------------------------------------------------------------------------------------------

def _stores(config, scopes):
    """[(configuration that finds the counters, device or None)]: each robot after the first one has a file of its own."""
    found = [] if scopes is None else [({**({} if s.legacy else {"_scope_root": str(s.root)}), "_households": s._setup}, s.device_id)
                                       for s in scopes.scopes().values() if s._setup]
    return found or [({}, None)]


def _counters(stores):
    """(seconds of recognised speech by day, the largest part of a household's daily calls that is used up, in percent)"""
    seconds, spent, files = {}, 0, set()
    for config, device in stores:
        try:
            if (path := households._usage_path(config)) not in files:
                files.add(path)
                for day, rows in households._read_usage(config).get("day", {}).items():
                    seconds[day] = seconds.get(day, 0) + sum(row.get("asr_seconds", 0) for key, row in rows.items() if key.startswith("device:"))
            limit = device and (households.device_info(config, device)[2].get("limits") or {}).get("llm_calls_per_day")
            if limit:
                spent = max(spent, 100 * households.usage(config, device)["day"].get("llm_calls", 0) / float(limit))
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            log.warning("Counters of a robot left out (%s)", type(exc).__name__)
    return seconds, spent


# --- The Raspberry Pi ------------------------------------------------------------------------------------------------------

def machine(days, numbers):
    """One row for each metric that was measured: at rest and while somebody talked, the average and the extreme value."""
    rows = []
    for metric, (label, unit, low) in MACHINE.items():
        row = {"label": label, "unit": unit, "low": low}
        for state in usage_machine.STATES:
            found = [values for day in days if (values := numbers.get(day, {}).get(state, {}).get(metric))]
            row[state] = {"average": round(sum(v[1] for v in found) / sum(v[0] for v in found), 2),
                          "extreme": min(v[2] for v in found) if low else max(v[3] for v in found)} if found else None
        if row["talk"] or row["rest"]:
            rows.append(row)
    return rows


# --- The page --------------------------------------------------------------------------------------------------------------

def _number(value):
    return f"{value:.1f}".replace(".", ",")


def warnings(limits, spent, last):
    checks = (
        ((limits.get("week") or {}).get("full"), lambda v: v > FULL, lambda v: f"A heti Claude-keret {v}%-a elfogyott."),
        ((limits.get("five_hour") or {}).get("full"), lambda v: v > FULL, lambda v: f"Az 5 órás Claude-keret {v}%-a elfogyott."),
        (spent, lambda v: v > FULL, lambda v: f"Egy háztartás a napi hívásai {round(v)}%-át elhasználta. 100%-nál Robi aznap már nem válaszol."),
        (last.get("free"), lambda v: v < 2**30, lambda v: f"Kevés a szabad memória a Raspberry Pi-n: {round(v / 2**20)} MB."),
        (last.get("disk"), lambda v: v < 10 * 2**30, lambda v: f"Kevés a szabad hely a lemezen: {_number(v / 2**30)} GB."),
        (last.get("temperature"), lambda v: v > 75, lambda v: f"Meleg a Raspberry Pi: {round(v)} °C."))
    return [text(value) for value, met, text in checks if value is not None and met(value)]


def view(config, scopes, by):
    today, now = date.today(), time.time()
    chosen = periods(by, today)
    state, answer = usage_machine.gateway(config, usage_machine.KEEP_DAYS)
    numbers, limits = answer.get("days", {}), answer.get("limits", {})
    measured = usage_machine.read()
    adopted = {day: row["adopted"] for day, row in measured["days"].items()}
    seconds, spent = _counters(_stores(config, scopes))
    characters = tts_select.daily_characters()
    last = measured["last"] if now - measured["last"].get("ts", 0) <= FRESH else {}
    full = windows(limits, now)

    def used(days):
        return claude(days, numbers, adopted) if state == "ok" else None

    return {"by": by, "warnings": warnings(full, spent, last), "problem": GATEWAY.get(state),
            "today": used([today.isoformat()]), "week": used(periods("week", today)[0][1]), "windows": full,
            "share": share(limits, (config.get("usage") or {}).get("week_usd"), now),
            "now": [{"label": MACHINE[name][0], "unit": MACHINE[name][1], "value": last[name]} for name in ("free", "disk", "temperature") if name in last],
            "speech": bool(characters),
            "periods": [{"label": label, "claude": used(days), "minutes": round(sum(seconds.get(day, 0) for day in days) / 60, 1),
                         "characters": sum(characters.get(day, 0) for day in days), "machine": machine(days, measured["days"])} for label, days in chosen]}
