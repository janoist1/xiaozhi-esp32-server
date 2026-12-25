"""What the model was sent for each turn, for the owner's admin page. Kept for a few days, deleted together with the turn.

One compressed file a day. Long texts that repeat (the fixed rules, the tools) are written once a day and referred to by their hash.
"""
import gzip
import hashlib
import json
import logging
import os
from datetime import date

from core.device_scope import checked_path
from core.utils.log_redact import redact

log = logging.getLogger(__name__)
KEEP_DAYS = 14
SHARED_FROM = 2000  # Characters. Shorter texts are not worth a reference.


class PromptLog:
    """Used by HistoryStore only, under its lock."""

    def __init__(self, root, options=None, scoped=False):
        self.root, self.scoped = root / "prompts", scoped
        self.keep_days = int((options or {}).get("prompt_days", KEEP_DAYS))  # 0: nothing is kept.
        self.written = (None, set())  # The day and the shared texts its file already has.

    def path(self, day):
        name = date.fromisoformat(day).isoformat() + ".jsonl.gz"
        return checked_path(self.root, name) if self.scoped else self.root / name

    def write(self, day, turn_id, calls, thread=None):
        if self.keep_days <= 0 or not calls:
            return
        path = self.path(day)
        if self.written[0] != day or not path.exists():
            self.written = (day, set())
        lines, known = [], self.written[1]

        def share(value):
            text = json.dumps(value, ensure_ascii=False)
            if len(text) < SHARED_FROM:
                return value
            key = hashlib.sha256(text.encode()).hexdigest()[:16]
            if key not in known:
                known.add(key)
                lines.append({"part": key, "value": value})
            return {"part": key}

        rows = []
        for call in calls:
            messages = [dict(m, content=share(m["content"])) if isinstance(m.get("content"), str) else m for m in redact(call["messages"])]
            rows.append(dict(call, messages=messages, tools=share(call["tools"])))
        lines.append({"id": turn_id, "calls": rows, **({"thread": redact(thread)} if thread else {})})
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with gzip.open(path, "at", encoding="utf-8") as out:
                out.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
        except OSError:
            self.written = (None, set())
            raise

    def _lines(self, day):
        path, lines = self.path(day), []
        if path.exists():
            try:
                with gzip.open(path, "rt", encoding="utf-8") as source:
                    for line in source:
                        lines.append(json.loads(line))
            except (OSError, EOFError, ValueError):  # Cut off by a power loss: what is before it can still be shown.
                log.warning("Prompt log of %s is damaged", day)
        return lines

    def ids(self, day):
        return {line["id"] for line in self._lines(day) if "id" in line}

    def read(self, day, turn_id):
        """The requests of a turn as they were sent, oldest first. None when they were not kept."""
        lines = self._lines(day)
        parts = {line["part"]: line["value"] for line in lines if "part" in line}

        def whole(value):
            return parts.get(value["part"]) if isinstance(value, dict) and "part" in value else value

        for line in lines:
            if line.get("id") == turn_id:
                return [dict(call, tools=whole(call["tools"]), messages=[dict(m, content=whole(m.get("content"))) for m in call["messages"]])
                        for call in line["calls"]]
        return None

    def thread(self, day, turn_id):
        """The thread note of a turn (core/thread_note), or None."""
        return next((line.get("thread") for line in self._lines(day) if line.get("id") == turn_id), None)

    def delete(self, day, turn_ids):
        lines = self._lines(day)
        keep = [line for line in lines if "id" in line and line["id"] not in turn_ids]
        if not keep:
            return self.remove(day)
        text = json.dumps(keep)
        keep = [line for line in lines if "part" in line and line["part"] in text] + keep  # A text only the deleted turns had goes too.
        path = self.path(day)
        tmp = path.with_name(".rewrite.gz")
        try:
            with gzip.open(tmp, "wt", encoding="utf-8") as out:
                out.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in keep))
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
            self.written = (None, set())

    def remove(self, day):
        self.path(day).unlink(missing_ok=True)
        self.written = (None, set())

    def days(self):
        return sorted((path.name.split(".")[0] for path in self.root.glob("[0-9]*.jsonl.gz")), reverse=True)

    def expire(self, today):
        for day in self.days():
            if (today - date.fromisoformat(day)).days >= max(self.keep_days, 0):
                self.remove(day)
