"""Read-only view of what the children's modes draw from. All texts shown to the owner are Hungarian."""
from datetime import date, timedelta

from core import kids
from core.kids import games, library, lines, listener as who
from core.learning import settings as learning_settings
from core.learning.catalog import SUBJECTS, grade_for_age
from plugins_func.functions import family_core

MAX_DAYS = 30
MAX_SESSIONS = 30
MAX_ENTRIES = 50  # items and ages shown of one session
SOURCES = {
    who.SAID: "a beszélő most mondta",
    who.EARLIER: "a beszélő korábban mondta ebben a beszélgetésben",
    who.PROFILE: "a tanulói profil évfolyamából",
    who.FAMILY: "a családi emlékezetből (Család fül)",
    who.ADULT: "ismert felnőtt",
    who.UNKNOWN: "nem ismert, ezért a legkisebbeknek való tartalom",
}
UNKNOWN_LESSON = "nem ismert, Mikrobi megkérdezi az évfolyamot"
UNKNOWN_BOARD = "nem ismert, ezért közepes szintről indult"
NO_RULES = "életkori szabály nélkül"
_MOVES = {"correct": "eltalálta", "reveal": "feladta, megfejtés elhangzott", "quiz_right": "eltalálta", "quiz_reveal": "nem találta el, megoldás elhangzott"}
_GAME_MOVES = {"game_won": "a gyerek nyert", "game_lost": "a robot nyert", "game_draw": "döntetlen", "game_reveal": "nem találta ki"}
_ROUND_MOVES = {"game_right": "jó válasz", "game_missed": "nem tudta, elhangzott a megoldás"}
_ROUTINE_MOVES = {"routine_start": "elkezdte", "routine_done": "végigcsinálta", "routine_stop": "abbahagyta", "timer": "időzítő", "timer_stop": "időzítő leállítva"}
KINDS = {"riddle": "riddle", "quiz": "quiz", "story": "tale", "learning": "topic", "game": "word", "language": "language", "routine": "routine"}  # mode -> prepared content
STATUSES = {library.PASS: "ellenőrizve, használja", library.FIX: "javításra vár, nem használja", library.DROP: "elvetve, nem használja",
            library.UNCHECKED: "ellenőrzésre vár, nem használja"}


def _content(mode, band):
    """All prepared items of a mode that this band can get, also those that wait for their check."""
    rows = library.listed(KINDS[mode])
    if mode == "learning":
        grades = {grade_for_age(age) for age in range(band["from"], band["to"] + 1)}
        return [r for r in rows if grades & set(range(r["grades"][0], r["grades"][1] + 1))]
    if mode == "routine" and band["from"] > 9:
        return [r for r in rows if r["band"] == "7-9"]  # Older ones who ask get these.
    return [r for r in rows if (kids.fits(band, r) if mode == "riddle" else r["band"] == band["id"])]


def _active(rows):
    return [r for r in rows if r["check"]["status"] == library.PASS]


def _mix(rows):
    """How much is Hungarian, from the wider world, or tied to no culture; and from where."""
    groups, places = dict(hu=0, world=0, general=0), {}
    for row in _active(rows):
        origin = library.origins()[row["origin"]]
        groups[origin["group"]] += 1
        if origin["group"] != "general":
            places[origin["label"]] = places.get(origin["label"], 0) + 1
    return dict(groups, places=sorted(places.items(), key=lambda p: -p[1]))


def _checks(rows):
    scores = [r["check"]["score"] for r in _active(rows)]
    return dict({status: sum(r["check"]["status"] == status for r in rows) for status in STATUSES},
                date=max((r["check"]["date"] for r in rows), default=""), score=round(sum(scores) / len(scores), 1) if scores else None)


def _on(value):
    return value is not False


def summary(services):
    data, options, config = kids.data(), kids.settings(services.config), services.config or {}
    known, names = [], {lang: item["name"] for lang, item in library.languages().items()}
    for household, members in services.families().items():
        profiles = {p["name"]: p for p in services.learning.children(household)}
        for member in members:
            grade = (profiles.pop(member["name"], None) or {}).get("grade")
            age = who.age_from_grade(grade) if grade else member["age"]
            if age is not None and age < data["adult_age"]:
                known.append(dict(household=household, name=member["name"], age=age, language=names.get(member.get(family_core.LANGUAGE), ""), band=kids.band_for(age)["id"],
                                  source=SOURCES[who.PROFILE if grade else who.FAMILY]))
        known += [dict(household=household, name=name, age=who.age_from_grade(p["grade"]), language="",
                       band=kids.band_for(who.age_from_grade(p["grade"]))["id"], source=SOURCES[who.PROFILE])
                  for name, p in profiles.items() if p["grade"]]
    return dict(
        enabled=_on(options.get("enabled", True)), ask=_on(options.get("ask_age", True)), children=known,
        questions={key: options for key, options in lines.catalog().items() if key.startswith("who.")},
        modes=dict(story=_on((config.get("story_mode") or {}).get("enabled", True)),
                   learning=_on(learning_settings(config).get("enabled", True)), riddle=True, quiz=_on(options.get("enabled", True)),
                   game=_on(options.get("enabled", True)), language=_on(options.get("enabled", True)), routine=_on(options.get("enabled", True))),
        bands=[dict({k: band[k] for k in ("id", "label", "language", "story", "avoid", "learning")},
                    content={mode: dict(active=len(_active(_content(mode, band))), mix=_mix(_content(mode, band))) for mode in KINDS})
               for band in data["bands"]],
        checks={mode: _checks(library.listed(kind)) for mode, kind in KINDS.items()},
        curriculum=dict(library.curriculum(), linked=sum(bool(t["curriculum"]) for t in library.active("topic")),
                        extra=sum(not t["curriculum"] for t in library.active("topic"))))


def items(services, query):
    """Browse the prepared content of one mode and band."""
    band = next((b for b in kids.data()["bands"] if b["id"] == query["band"]), None)
    mode = query["mode"]
    if band is None or mode not in KINDS:
        raise ValueError("Invalid selection")
    result = []
    for r in _content(mode, band):
        origin = library.origins()[r["origin"]]
        row = dict(id=r["id"], origin=origin["label"], group=origin["group"], source=r["source"], active=r["check"]["status"] == library.PASS,
                   check=dict(r["check"], text=STATUSES[r["check"]["status"]]))
        if mode == "learning":
            first, last = r["grades"]
            row.update(subject=SUBJECTS[r["subject"]]["name"], text=r["text"], curriculum=r["curriculum"],
                       level="óvodás" if last == 0 else f"{first}-{last}. osztály")
        elif mode == "game":
            row.update({k: r[k] for k in ("category", "word", "accept", "clues")})
        elif mode == "language":
            row.update(text=r["topic"], category=r["kind"], language=library.languages()[r["lang"]]["name"], words=r["words"])
        elif mode == "routine":
            row.update(title=r["name"], start=r["start"], end=r["end"], steps=[s["say"] + (f' ({s["seconds"]} mp)' if "seconds" in s else "") for s in r["steps"]])
        elif mode == "story":
            row.update({k: r[k] for k in ("title", "kind", "seed")})
        else:
            row.update({k: r[k] for k in ("question", "answer", "accept", "explanation")})
            row.update(wrong=r["wrong"]) if mode == "quiz" else row.update(hints=r["hints"], difficulty=r["difficulty"],
                                                                           picture=kids.pictures().get(r["id"], ""))
        result.append(row)
    return sorted(result, key=lambda r: not r["active"])


def sessions(services, query):
    """Recent connections that used one of the modes, newest first."""
    days = int(query.get("days", 7))
    if not 1 <= days <= MAX_DAYS:
        raise ValueError("Invalid range")
    known = {r["id"]: r for kind in ("riddle", "quiz", "tale", "word", "language", "routine") for r in library.listed(kind)}
    found = {}
    for back in range(days):  # Newest first, one day in memory at a time, until there are enough.
        day = (date.today() - timedelta(days=back)).isoformat()
        for row in sorted(services.turns({"from": day, "to": day}), key=lambda r: str(r.get("ts", "")), reverse=True):
            try:
                _session(row, known, found)
            except (TypeError, KeyError, AttributeError):
                continue  # One damaged row must not hide the others.
        if len(found) >= MAX_SESSIONS:
            break
    return sorted(found.values(), key=lambda e: e["ts"], reverse=True)[:MAX_SESSIONS]


def _session(row, known, found):
    used = row.get("kids")
    if not isinstance(used, dict) or used.get("mode") not in kids.MODES:
        return
    key = (row.get("session_id") or row["id"], used["mode"])
    if key not in found and len(found) >= MAX_SESSIONS:
        return
    entry = found.setdefault(key, dict(mode=used["mode"], ts=row["ts"], household=row["household"], ages=[], items=[]))
    entry["ts"] = min(entry["ts"], row["ts"])
    if used.get("source") and used.get("move") != "ask_age":
        unknown = UNKNOWN_LESSON if used["mode"] == "learning" else SOURCES[who.UNKNOWN]
        if used["mode"] == "story" and not used.get("band"):
            unknown = "nem ismert"
        elif used["mode"] == "game" and used.get("item") in games.NEEDS_BOARD:  # Until 2026-12-23 these began with the easiest level.
            unknown = "nem ismert" if used.get("band") == "4-6" else UNKNOWN_BOARD
        source = unknown if used["source"] == who.UNKNOWN else SOURCES.get(used["source"], "")
        age = dict(age=used.get("age"), band=used.get("band") or "", child=used.get("child") or "",
                   source=source + (" (a hangja alapján valószínű, de nem biztos)" if used.get("guess") else "")
                          + ("" if used.get("band") or used["mode"] != "story" else ", " + NO_RULES))
        if age not in entry["ages"] and len(entry["ages"]) < MAX_ENTRIES:
            entry["ages"].insert(0, age)
    if used.get("move") == "ask_age" and "Megkérdezte, ki van ott" not in entry["items"]:
        entry["items"].insert(0, "Megkérdezte, ki van ott")
    item = known.get(used.get("item"))
    if used["mode"] == "routine":
        text = _ROUTINE_MOVES.get(used.get("move"))
        if not text:
            return
        text = f'{item["name"]}: {text}' if item else text.capitalize()
    elif item and "title" in item:
        text = f'{item["id"]}: „{item["title"]}” vázlata alapján, élőben elmesélve'
    elif used["mode"] == "language":
        if not item or used.get("move") not in ("game", *_ROUND_MOVES):
            return
        name = f'{library.languages()[item["lang"]]["name"].capitalize()}, {item["id"]}: {item["topic"]}'
        text = name if used["move"] == "game" else f'{name}, {_ROUND_MOVES[used["move"]]}'
    elif used["mode"] == "game" and used.get("move") == "game":
        text = f'Szókitaláló, {item["id"]}: {item["word"]}' if item else games.NAMES.get(used.get("item"), "játék").capitalize()
    elif used["mode"] == "game" and used.get("move") in _GAME_MOVES:
        text = f'{item["word"] if item else games.NAMES.get(used.get("item"), "játék").capitalize()}: {_GAME_MOVES[used["move"]]}'
    elif item and used.get("move") in ("get_riddle", "quiz"):
        text = f'{item["id"]}: {item["question"]}'
    elif item and used.get("move") in _MOVES:
        text = f'{item["id"]}: {_MOVES[used["move"]]} ({item["answer"]})'
    elif used.get("subject") in SUBJECTS:
        text = "Tantárgy: " + SUBJECTS[used["subject"]]["name"]
    elif used["mode"] == "story" and used.get("move") != "ask_age":
        text = "Élőben kitalált mese erre: " + row["user"][:120]
    else:
        return
    if text not in entry["items"] and len(entry["items"]) < MAX_ENTRIES:
        entry["items"].insert(0, text)
