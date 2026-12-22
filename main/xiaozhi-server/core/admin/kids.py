"""Read-only view of what the children's modes draw from. All texts shown to the owner are Hungarian."""
from datetime import date, timedelta

from core import kids
from core.kids import listener as who
from core.learning import settings as learning_settings
from core.learning.catalog import BANDS, SUBJECTS, grade_for_age
from core.utils import humor, story_mode

MAX_DAYS = 30
MAX_SESSIONS = 30
SOURCES = {
    who.SAID: "a gyerek most mondta",
    who.EARLIER: "a gyerek korábban mondta ebben a beszélgetésben",
    who.PROFILE: "a tanulói profil évfolyamából",
    who.FAMILY: "a családi emlékezetből (Család fül)",
    who.ADULT: "ismert felnőtt",
    who.UNKNOWN: "nem ismert, ezért a legkisebbeknek való tartalom",
}
UNKNOWN_LESSON = "nem ismert, Mikrobi megkérdezi az évfolyamot"
_MOVES = {"correct": "eltalálta", "reveal": "feladta, megfejtés elhangzott"}


def _grades(band):
    """The learning catalogue's two-year groups that ages of this band use."""
    grades = {grade_for_age(age) for age in range(band["from"], band["to"] + 1)}
    return [group for group in BANDS if grades & set(range(group[0], group[1] + 1))]


def _topics(band):
    return [dict(id=f"{key}:{first}", subject=subject["name"], text=topic,
                 level="óvodás" if last == 0 else f"{first}-{last}. osztály")
            for key, subject in SUBJECTS.items() for first, last in _grades(band) for topic in subject["topics"][(first, last)]]


def _riddles(band):
    return [r for r in humor._catalog("riddles") if kids.fits(band, r)]


def _on(value):
    return value is not False


def summary(services):
    data, options, config = kids.data(), kids.settings(services.config), services.config or {}
    known = []
    for household, members in services.families().items():
        profiles = {p["name"]: p for p in services.learning.children(household)}
        for member in members:
            grade = (profiles.pop(member["name"], None) or {}).get("grade")
            age = who.age_from_grade(grade) if grade else member["age"]
            if age is not None and age < data["adult_age"]:
                known.append(dict(household=household, name=member["name"], age=age, band=kids.band_for(age)["id"],
                                  source=SOURCES[who.PROFILE if grade else who.FAMILY]))
        known += [dict(household=household, name=name, age=who.age_from_grade(p["grade"]),
                       band=kids.band_for(who.age_from_grade(p["grade"]))["id"], source=SOURCES[who.PROFILE])
                  for name, p in profiles.items() if p["grade"]]
    return dict(
        enabled=_on(options.get("enabled", True)), ask=_on(options.get("ask_age", True)), questions=data["ask"], children=known,
        modes=dict(story=_on((config.get("story_mode") or {}).get("enabled", True)),
                   learning=_on(learning_settings(config).get("enabled", True)), riddle=True),
        bands=[dict({k: band[k] for k in ("id", "label", "language", "story", "avoid", "learning")},
                    riddles=len(_riddles(band)), topics=len(_topics(band))) for band in data["bands"]],
        totals=dict(riddles=len(humor._catalog("riddles")),
                    topics=sum(len(t) for s in SUBJECTS.values() for t in s["topics"].values())))


def items(services, query):
    """Browse the prepared content of one mode and band."""
    band = next((b for b in kids.data()["bands"] if b["id"] == query["band"]), None)
    if band is None or query["mode"] not in ("riddle", "learning"):
        raise ValueError("Invalid selection")
    if query["mode"] == "learning":
        return _topics(band)
    pictures = kids.pictures()
    return [dict({k: r[k] for k in ("id", "question", "answer", "accept", "hints", "explanation", "difficulty")},
                 picture=pictures.get(r["id"], "")) for r in _riddles(band)]


def sessions(services, query):
    """Recent connections that used one of the modes, newest first."""
    days = int(query.get("days", 7))
    if not 1 <= days <= MAX_DAYS:
        raise ValueError("Invalid range")
    riddles = {r["id"]: r for r in humor._catalog("riddles")}
    start, found = (date.today() - timedelta(days=days - 1)).isoformat(), {}
    for row in services.turns({"from": start, "to": date.today().isoformat()}):  # newest first within each day
        used = row.get("kids")
        if not isinstance(used, dict) or used.get("mode") not in kids.MODES:
            continue
        key = (row.get("session_id") or row["id"], used["mode"])
        entry = found.setdefault(key, dict(mode=used["mode"], ts=row["ts"], household=row["household"], ages=[], items=[]))
        entry["ts"] = min(entry["ts"], row["ts"])
        if used.get("source") and used.get("move") != "ask_age":
            unknown = UNKNOWN_LESSON if used["mode"] == "learning" else SOURCES[who.UNKNOWN]
            source = unknown if used["source"] == who.UNKNOWN else SOURCES.get(used["source"], "")
            age = dict(age=used.get("age"), band=used.get("band") or "", child=used.get("child") or "",
                       source=source + (" (a hangja alapján valószínű, de nem biztos)" if used.get("guess") else ""))
            if age not in entry["ages"]:
                entry["ages"].insert(0, age)
        if used.get("move") == "ask_age" and "Megkérdezte a nevet és az életkort" not in entry["items"]:
            entry["items"].insert(0, "Megkérdezte a nevet és az életkort")
        item = riddles.get(used.get("item"))
        if item and used.get("move") == "get_riddle":
            text = f'{item["id"]}: {item["question"]}'
        elif item and used.get("move") in _MOVES:
            text = f'{item["id"]}: {_MOVES[used["move"]]} ({item["answer"]})'
        elif used.get("subject") in SUBJECTS:
            text = "Tantárgy: " + SUBJECTS[used["subject"]]["name"]
        elif used["mode"] == "story" and used.get("move") != "ask_age":
            text = "Élőben kitalált mese erre: " + row["user"][:120]
        else:
            continue
        if text not in entry["items"]:
            entry["items"].insert(0, text)
    return sorted(found.values(), key=lambda e: e["ts"], reverse=True)[:MAX_SESSIONS]
