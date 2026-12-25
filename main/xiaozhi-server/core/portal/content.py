"""Small public projections. Never return raw history, device or admin records."""
import re
from collections import Counter
from datetime import date, timedelta
from itertools import islice

from core import households
from core.learning.catalog import SUBJECTS
from core.utils.history_store import valid_day
from core.portal import activity
from plugins_func.functions.family_core import _key

PAGE_SIZE = 20
MAC = re.compile(r"(?i)\b(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}\b")


def conversation_text(text, row):
    # A spoken reply can repeat identifiers picked up in a tool result.
    for key in ("device_id", "session_id", "audio"):
        value = row.get(key)
        if isinstance(value, str) and value and value in text:
            text = re.sub(r"(?<!\w)" + re.escape(value) + r"(?!\w)", "…", text)
    return MAC.sub("…", text)


def belongs(row, scope):
    return (row["household"] == scope.household
            and households.normalize(row["device_id"]) == scope.device_id)


def speaker(row):
    voice = row.get("voice") or {}
    name = voice.get("name")
    if voice.get("level") == "sure" and isinstance(name, str) and name.strip():
        return name.strip()
    return "Valaki"


def turns(service, scope, day):
    return [r for r in service.history.read(day)
            if belongs(r, scope) and not (r.get("flags") or {}).get("wake")]


def recent(service, scope, days):
    for day in days:
        rows = turns(service, scope, day)
        for row in sorted(reversed(rows), key=lambda r: r["ts"], reverse=True):
            yield dict(id=row["id"], date=day, time=row["ts"][11:16], person=speaker(row),
                       user=conversation_text(row["user"], row),
                       assistant=conversation_text(row["assistant"], row))


def history(service, scope, query):
    page = int(query.get("page", 1))
    if not 1 <= page <= 1000000:
        raise ValueError()
    person, needle = query.get("person", ""), query.get("q", "")
    if not isinstance(person, str) or not isinstance(needle, str):
        raise ValueError()
    person = _key(person)
    needle = needle.strip().casefold()
    service.history.pending.join()
    days = [valid_day(query["date"])] if query.get("date") else service.history.dates()
    found = (r for r in recent(service, scope, days)
             if (not person or person == _key(r["person"]))
             and needle in (r["user"] + " " + r["assistant"]).casefold())
    items = list(islice(found, (page - 1) * PAGE_SIZE, page * PAGE_SIZE + 1))
    return dict(items=items[:PAGE_SIZE], more=len(items) > PAGE_SIZE)


def delete_history(service, scope, body):
    store = service.history
    if set(body) in ({"date", "id"}, {"date"}):
        day = valid_day(body["date"])
        if not store.delete_matching(day, lambda r: belongs(r, scope)
                                     and ("id" not in body or r["id"] == body["id"])):
            raise KeyError()
    elif body == {"confirm": "TÖRLÉS"}:
        store.pending.join()
        for day in store.dates():
            if not scope.current():
                raise ValueError()
            store.delete_matching(day, lambda r: belongs(r, scope))
    else:
        raise ValueError()


def minutes(counters):
    if "asr_seconds" in counters:
        return round(counters["asr_seconds"] / 60, 2)


def day_summary(service, scope):
    """activity.summary() of a day of this family, kept while the day does not change."""
    def make(rows):
        return activity.summary([r for r in rows if belongs(r, scope) and not (r.get("flags") or {}).get("wake")])
    return lambda day: service.history.digest(day, "portal:" + scope.key, make)


def remembers(service, scope):
    """How the robot's memory stands, in a few numbers and its two freshest memories."""
    page = service.memories.page(scope.household)
    kept = [n for n in page["notes"] if n["group"] != "silent"]
    return dict(count=len(kept), pinned=sum(n["pinned"] for n in kept), short=sum(bool(n["sources"]) for n in kept),
                tidied=page["log"][0]["when"] if page["log"] else None,
                latest=[dict(when=n["when"], text=n["text"]) for n in kept[:2]])


def overview(service, scope, _):
    today = date.today().isoformat()
    device = scope.device_id
    info = service.devices.view().get(device, {})
    name = scope._setup["devices"][device].get("name")
    if not isinstance(name, str) or not name.strip() or households.normalize(name) == device or MAC.search(name):
        name = "Mikrobi"
    rows = turns(service, scope, today)
    counts = Counter(_key(speaker(row)) for row in rows if speaker(row) != "Valaki")
    children = [dict(name=c["name"], turns=counts[_key(c["name"])])
                for c in service.learning.children(scope.household)]
    latest = [dict(date=r["date"], time=r["time"], person=r["person"], topic=r["user"][:160])
              for r in islice(recent(service, scope, service.history.dates()), 3)]
    result = dict(name=name, state=info.get("state", "offline"), last_seen=info.get("last_seen"),
                  turns=len(rows), children=children, latest=latest)
    topics = {(_key(r["child"]), _key(r["topic"])) for r in service.learning.progress(scope.household)}
    result["activity"] = activity.overview(day_summary(service, scope), service.history.dates(), len(topics))
    result["memory"] = remembers(service, scope)
    speech = minutes(households.usage(service.config, device)["day"])
    if speech is not None:
        result["minutes"] = speech
    return result


def usage(service, scope, _):
    today = date.today()
    month = today.strftime("%Y-%m")
    first = min(today.replace(day=1), today - timedelta(days=13))
    data = households._read_usage(service.config)
    counts, seconds = {}, {}
    service.history.pending.join()
    summary = day_summary(service, scope)
    for day in service.history.dates():
        if first.isoformat() <= day <= today.isoformat():
            if (found := summary(day))["turns"]:
                counts[day], seconds[day] = found["turns"], sum(found["seconds"].values())

    def total(values, key):
        recorded = [n for day, n in values.items() if day.startswith(key) and day <= today.isoformat()]
        return sum(recorded) if recorded else None

    def period(kind, key):
        meters = data.get(kind, {}).get(key, {}).get("household:" + scope.household, {})
        spent = total(seconds, key)
        return dict(date=key, turns=total(counts, key), together=None if spent is None else activity.minutes(spent), minutes=minutes(meters),
                    llm_calls=meters.get("llm_calls"))

    return dict(month=period("month", month),
                days=[period("day", (today - timedelta(days=i)).isoformat()) for i in range(14)])


def memories(service, scope, _):
    return service.memories.page(scope.household)


def update_memory(service, scope, body):
    service.memory("PUT", dict(household=scope.household, id=body["id"], text=body["text"]))


def mark_memory(service, scope, body):
    service.memory("state", dict(household=scope.household, id=body["id"], action=body["action"]))


def delete_memory(service, scope, body):
    service.memory("DELETE", dict(household=scope.household, id=body["id"]))


def children(service, scope, _):
    home = scope.household
    profiles = [{k: c[k] for k in ("name", "grade", "subjects", "enabled", "homework")}
                for c in service.learning.children(home)]
    known = {_key(c["name"]) for c in profiles}
    names = [m["name"] for m in service.families().get(home, []) if _key(m["name"]) not in known]
    progress = [{k: r[k] for k in ("id", "child", "topic", "day", "status")}
                for r in service.learning.progress(home)]
    return dict(children=profiles, names=names, progress=progress,
                subjects={key: item["name"] for key, item in SUBJECTS.items()})


def save_child(service, scope, body):
    original = body.pop("original", None)
    service.learning.save_child(scope.household, body, original)


def delete_child(service, scope, body):
    service.learning.delete_child(scope.household, body["name"])


def delete_progress(service, scope, body):
    service.learning.delete_progress(scope.household, body["id"])


def settings(service, scope, _):
    archive = service.history.voice_archive
    return dict(voice=bool(service.voice and service.voice.enabled), recordings=bool(archive and archive.enabled))


ACTIONS = {
    ("GET", "overview"): overview,
    ("GET", "history"): history,
    ("POST", "history/search"): history,
    ("DELETE", "history"): delete_history,
    ("GET", "memories"): memories,
    ("PUT", "memories"): update_memory,
    ("PUT", "memories/state"): mark_memory,
    ("DELETE", "memories"): delete_memory,
    ("GET", "children"): children,
    ("PUT", "children"): save_child,
    ("DELETE", "children"): delete_child,
    ("DELETE", "progress"): delete_progress,
    ("GET", "usage"): usage,
    ("GET", "settings"): settings,
}
