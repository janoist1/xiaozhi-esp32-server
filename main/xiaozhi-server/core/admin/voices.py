"""Admin projections intentionally omit embeddings and internal sample records."""
from collections import Counter
from datetime import datetime, timedelta

from core.utils.history_store import local_ts
from core.voiceid.archive import append, lines


def summary(service):
    voice = service.voice
    if not voice:
        return {"enabled": False}
    profiles = voice.profiles
    archive = voice.archive
    homes = {}

    def household(home):
        return homes.setdefault(home, dict(people=[], recent=[], clusters=[], feedback=dict(correct=0, wrong=0, missed=0)))

    for home, people in profiles.read().items():
        for p in people.values():
            samples = p["samples"]
            household(home)["people"].append(dict(
                name=p["name"], count=len(samples), seconds=sum(s["speech_s"] for s in samples),
                sources=Counter(s["source"] for s in samples), created=p["created"], updated=p["updated"],
                stats=p["stats"], model=p["model"], mismatch=p["model"] != profiles.model or
                any(s.get("model", p["model"]) != profiles.model for s in samples)))
    for c in voice.clusters.read():
        household(c["household"])["clusters"].append({k: c[k] for k in ("id", "size", "start", "end", "texts")})
    cutoff = datetime.now().astimezone() - timedelta(days=7)
    with archive.lock:
        votes = {r["id"]: r for r in lines(archive.root / "feedback.jsonl")
                 if datetime.fromisoformat(r["ts"]) >= cutoff}
    for vote in votes.values():
        household(vote["household"])["feedback"][vote["result"]] += 1
    count = 0
    for day in archive.days():
        texts = {r["id"]: r["user"] for r in service.history.read(day)}
        for r in reversed(archive.read(day)):
            audio = r.get("audio")
            household(r["household"])["recent"].append(dict(
                id=r["id"], ts=r["ts"], decision=r["decision"], text=texts.get(r["id"], ""),
                speech_s=r["speech_s"], can_assign=bool(r["emb"] and r["model"] == profiles.model),
                audio=audio if audio and archive.audio_path(audio).is_file() else None,
                feedback=votes.get(r["id"], {}).get("result")))
            count += 1
            if count == 50:
                break
        if count == 50:
            break
    size, days = 0, set()
    for path in archive.audio.glob("????-??-??/*.flac"):
        if not path.is_symlink() and not path.parent.is_symlink():
            try:
                size += path.stat().st_size
                days.add(path.parent.name)
            except FileNotFoundError:
                pass
    free = archive.free_gb()
    return dict(enabled=voice.enabled, ready=bool(voice.engine.extractor), homes=homes,
                archive=dict(bytes=size, days=len(days), free=free, low=free < archive.minimum,
                             enabled=archive.enabled))


def change(service, action, home, body):
    voice = service.voice
    if not voice:
        raise ValueError("disabled")
    name = body.get("name")
    if action == "delete":
        if "name" in body:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name")
            voice.profiles.delete(home, name, delete_audio=body.get("delete_audio") is True)
        elif body.get("confirm") == "TÖRLÉS":
            voice.profiles.delete(home)
        else:
            raise ValueError("confirmation")
    elif action == "rebuild":
        voice.profiles.rebuild(home, body["name"], voice.engine)
    elif action == "cluster":
        voice.clusters.run()
    elif action == "dismiss":
        voice.clusters.resolve(home, body["id"])
    else:
        if action == "assign" or body.get("kind") == "person":
            if not name or not any(m["name"] == name for m in service.family.members(home)):
                raise ValueError("member")
        if action == "assign":
            voice.clusters.resolve(home, body["id"], name)
        else:
            feedback(voice, home, body)


def feedback(voice, home, body):
    archive = voice.archive
    with archive.lock:
        row = next((r for r in archive.read(body["date"]) if r["id"] == body["id"] and r["household"] == home), None)
        if not row:
            raise KeyError("turn")
        predicted = row["decision"]["name"]
        kind = body["kind"]
        if kind == "person":
            actual = body["name"]
            voice.profiles.reassign(home, [row], actual)
        elif kind in ("correct", "unknown"):
            actual = predicted if kind == "correct" else ""
            if kind == "unknown":
                voice.profiles.reassign(home, [row])
        else:
            raise ValueError("kind")
        result = "correct" if actual == predicted else ("wrong" if predicted else "missed")
        append(archive.root / "feedback.jsonl", dict(id=row["id"], ts=local_ts(), household=home,
                                                    predicted=predicted, actual=actual, result=result))
