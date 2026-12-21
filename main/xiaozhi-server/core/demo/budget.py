"""Crash-conservative reservations. SQLite contains only anonymous day totals."""

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time as midnight, timedelta
from pathlib import Path
from threading import RLock
from typing import NamedTuple
from zoneinfo import ZoneInfo


class Units(NamedTuple):
    stt_ms: int = 0
    tts_chars: int = 0
    llm_tokens: int = 0
    llm_turns: int = 0


@dataclass(eq=False)
class Reservation:
    day: int
    limit: Units
    used: Units = Units()


class BudgetError(Exception):
    def __init__(self, reason="unavailable", retry=60):
        self.reason, self.retry = reason, retry


class DailyBudget:
    def __init__(self, settings, path="data/demo/usage.sqlite3", clock=time.time):
        limits = settings.daily
        self.limit = Units(limits.stt_seconds * 1000, limits.tts_chars,
                           limits.llm_tokens, limits.llm_turns)
        self.turn = Units(settings.utterance_s * 1000, settings.reply_chars,
                          settings.input_bytes + 256 + settings.output_tokens, 1)
        self.zone = ZoneInfo(limits.timezone)
        self.path = Path(path)
        self.clock = clock
        self.lock = RLock()
        self.held = set()
        self.failed = False

    def today(self):
        return datetime.fromtimestamp(self.clock(), self.zone).toordinal()

    def _transaction(self, operation):
        if self.failed:
            raise BudgetError()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS usage (
                    day INTEGER PRIMARY KEY, stt_ms INTEGER NOT NULL, tts_chars INTEGER NOT NULL,
                    llm_tokens INTEGER NOT NULL, llm_turns INTEGER NOT NULL, blocked INTEGER NOT NULL)""")
                return operation(db)
        except (OSError, sqlite3.Error, OverflowError):
            self.failed = True
            raise BudgetError() from None

    def reserve(self, *requests):
        """Debit all requests together, returning separately refundable holds."""
        def debit(db):
            now = self.clock()
            day = datetime.fromtimestamp(now, self.zone).date()
            key = day.toordinal()
            db.execute("DELETE FROM usage WHERE day < ?", (key - 1,))
            db.execute("INSERT OR IGNORE INTO usage VALUES (?,0,0,0,0,0)", (key,))
            row = db.execute("SELECT stt_ms,tts_chars,llm_tokens,llm_turns,blocked "
                             "FROM usage WHERE day=?", (key,)).fetchone()
            if any(type(n) is not int or n < 0 for n in row):
                raise sqlite3.DatabaseError
            need = [sum(column) for column in zip(*requests)]
            totals = [spent + n for spent, n in zip(row, need)]
            if row[-1] or any(n > cap for n, cap in zip(totals, self.limit)):
                held = [sum(h.limit[i] - h.used[i] for h in self.held if h.day == key)
                        for i in range(4)]
                if not row[-1] and all(n - h <= cap for n, h, cap in zip(totals, held, self.limit)):
                    raise BudgetError("full", 15)
                reset = datetime.combine(day + timedelta(days=1), midnight.min, self.zone)
                raise BudgetError("budget", reset.timestamp() - now)
            db.execute("UPDATE usage SET stt_ms=?,tts_chars=?,llm_tokens=?,llm_turns=? WHERE day=?",
                       (*totals, key))
            return tuple(Reservation(key, req) for req in requests)

        with self.lock:
            holds = self._transaction(debit)
            self.held.update(holds)
            return holds

    def report_tokens(self, hold, tokens):
        """Freeze this day immediately on a gateway overrun, even mid-playback."""
        with self.lock:
            if hold not in self.held:
                return
            if tokens > hold.limit.llm_tokens:
                extra = tokens - hold.limit.llm_tokens
                self._transaction(lambda db: db.execute(
                    "UPDATE usage SET llm_tokens=llm_tokens+?,blocked=1 WHERE day=?", (extra, hold.day)))
                hold.limit = hold.limit._replace(llm_tokens=tokens)
            hold.used = hold.used._replace(llm_tokens=tokens)

    def settle(self, hold):
        """Refund only units known not to have been used. Duplicate releases are inert."""
        def refund(db):
            delta = [used - cap for used, cap in zip(hold.used, hold.limit)]
            db.execute("""UPDATE usage SET stt_ms=stt_ms+?,tts_chars=tts_chars+?,
                       llm_tokens=llm_tokens+?,llm_turns=llm_turns+?,blocked=max(blocked,?)
                       WHERE day=?""", (*delta, int(max(delta) > 0), hold.day))

        with self.lock:
            if hold in self.held:
                self.held.remove(hold)
                self._transaction(refund)
