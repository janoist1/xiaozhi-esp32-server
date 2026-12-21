"""SQLite reservations, failures, crash holds and local day boundaries."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

from tests.ai_robot_paths import load_module

f = load_module("demo_fakes", "a1_fakes")
Units, BudgetError = f.budget.Units, f.budget.BudgetError


class Budget(f.Case):
    def test_last_turn_race_refund_duplicate_and_crash(self):
        self.setup_service(daily={"llm_turns": 1})
        ledger = self.ledger
        self.assertEqual(ledger.turn, Units(15000, 360, 9692, 1))
        def reserve(_):
            try:
                return ledger.reserve(ledger.turn)[0]
            except BudgetError as exc:
                self.assertEqual(exc.reason, "full")
        with ThreadPoolExecutor(8) as executor:
            winner, = filter(None, executor.map(reserve, range(16)))
        restarted = f.budget.DailyBudget(self.settings, self.path, self.clock)
        with self.assertRaises(BudgetError) as denied:
            restarted.reserve(ledger.turn)
        self.assertEqual(denied.exception.reason, "budget")
        winner.used = Units(stt_ms=80)
        ledger.settle(winner)
        ledger.settle(winner)
        hold, = restarted.reserve(ledger.turn)
        hold.used = Units(llm_turns=1, llm_tokens=10000)
        restarted.settle(hold)
        with self.assertRaises(BudgetError):
            restarted.reserve(Units(stt_ms=1))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM usage").fetchone()[1:], (80, 0, 10000, 1, 1))
            self.assertTrue(all(row[2] == "INTEGER" for row in db.execute("PRAGMA table_info(usage)")))

    def test_overrun_denies_admission_before_settlement(self):
        hold, = self.ledger.reserve(self.ledger.turn)
        hold.used = Units(llm_turns=1)
        self.ledger.report_tokens(hold, 10000)
        with self.assertRaises(f.admission.Denied) as denied:
            self.service.mint()
        self.assertEqual(denied.exception.reason, "budget")
        self.ledger.settle(hold)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT llm_tokens,blocked FROM usage").fetchone(), (10000, 1))

    def test_token_reservation_tracks_overrides(self):
        self.assertEqual(self.settings.daily.llm_tokens, 1500000)
        self.setup_service(input_bytes=12000, output_tokens=300)
        self.assertEqual(self.ledger.turn.llm_tokens, 12000 + 256 + 300)

    def test_midnight_and_dst(self):
        self.setup_service(daily={"llm_turns": 1})
        for month, day, hours in [(3, 29, 23), (10, 25, 25)]:
            self.clock.now = datetime(2026, month, day, tzinfo=self.ledger.zone).timestamp()
            mint = self.service.mint()
            lease = self.service.claim(mint["device_id"], mint["client_id"], mint["websocket"]["token"])
            yesterday = lease.turn.day
            self.clock.advance(hours * 3600)
            turn = self.service.begin_turn(lease)
            self.assertEqual(turn.day, yesterday + 1)
            self.assertEqual(lease.goodbye.day, yesterday)
            turn.used = Units(llm_turns=1)
            self.service.release(lease)
            with self.assertRaises(f.admission.Denied) as denied:
                self.service.mint()
            self.assertEqual(denied.exception.reason, "budget")
            self.assertEqual(denied.exception.retry, 86400)
            self.clock.now = datetime(2026, month, day, tzinfo=self.ledger.zone).timestamp()
            debit, = self.ledger.reserve(self.ledger.turn)
            debit.used = self.ledger.turn
            self.ledger.settle(debit)
            with self.assertRaises(BudgetError) as problem:
                self.ledger.reserve(self.ledger.turn)
            self.assertEqual(problem.exception.retry, hours * 3600)

    def test_storage_errors_fail_closed_and_free_slot(self):
        mint = self.service.mint()
        lease = self.service.claim(mint["device_id"], mint["client_id"], mint["websocket"]["token"])
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError()):
            self.service.release(lease)
        self.assertFalse(self.service.active or self.ledger.held)
        with self.assertRaises(f.admission.Denied) as denied:
            self.service.mint()
        self.assertEqual((denied.exception.reason, denied.exception.retry), ("unavailable", 60))

    def test_mint_requires_goodbye_and_turn(self):
        self.setup_service(daily={"tts_chars": self.settings.reply_chars - 1 + len(f.config.GOODBYE)})
        with self.assertRaises(f.admission.Denied) as denied:
            self.service.mint()
        self.assertEqual(denied.exception.reason, "budget")
        self.assertFalse(self.service.pending or self.ledger.held)
