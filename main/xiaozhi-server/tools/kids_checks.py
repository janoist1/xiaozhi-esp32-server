"""Move the children's content through its independent check (rubric: docs/KIDS_CONTENT_RUBRIC.md).

  python tools/kids_checks.py export out.jsonl [riddle|quiz|tale|topic ...]   items without a valid check
  python tools/kids_checks.py import results.jsonl                             {"id", "digest", "status", "score", "note"} per line
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import kids  # noqa: E402
from core.kids import library  # noqa: E402

PATH = kids.ASSETS / "checks_hu.json"


def export(out, kinds):
    # Text and digest come from one reading of the file: a later edit cannot get this approval.
    rows = [dict({k: v for k, v in item.items() if k not in ("check", "quality")}, content=kind, digest=item["check"]["digest"],
                 **(dict(spoken_origin=library.spoken_origin(item)) if kind == "tale" else {}))
            for kind in kinds or library.KINDS for item in library.everything(kind)
            if item["check"]["status"] == library.UNCHECKED]
    Path(out).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    print(len(rows), "items")


def import_(results):
    data = json.loads(PATH.read_text(encoding="utf-8"))
    current = {raw["id"]: library.digest(raw) for kind in library.KINDS for raw in library._load(library.KINDS[kind])["items"]}
    stale = 0
    for line in Path(results).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["status"] not in (library.PASS, library.FIX, library.DROP) or not 0 <= row["score"] <= 10:
            raise ValueError(f"Invalid result {row}")
        if row["status"] != library.PASS and not row.get("note"):
            raise ValueError(f"Reason missing {row['id']}")
        if current.get(row["id"]) != row["digest"]:
            stale += 1  # The text changed after the checker read it.
            continue
        data["items"][row["id"]] = dict(digest=row["digest"], status=row["status"], date=row.get("date") or date.today().isoformat(),
                                        score=row["score"], note=row.get("note", ""))
    data["items"] = {key: value for key, value in sorted(data["items"].items()) if key in current}
    text = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in data["items"].items())
    PATH.write_text(f'{{\n "version": 1,\n "rubric": {json.dumps(data["rubric"])},\n "items": {{\n{text}\n }}\n}}\n', encoding="utf-8")
    print(len(data["items"]), "checks,", stale, "stale results ignored")


if __name__ == "__main__":
    {"export": lambda a: export(a[0], a[1:]), "import": lambda a: import_(a[0])}[sys.argv[1]](sys.argv[2:])
