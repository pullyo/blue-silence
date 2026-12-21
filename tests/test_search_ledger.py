import sqlite3
import unittest

from ownerchef.search_ledger import SearchBudgetExceeded, SearchLedger, SearchPage


class SearchLedgerTests(unittest.TestCase):
    def test_warning_and_refusal_do_not_call_reader_again(self):
        ledger = SearchLedger()
        calls = []

        def reader():
            calls.append(True)
            return [{"entry_id": 10}]

        self.assertEqual(ledger.run("a", "card", reader)["no_new_count"], 0)
        for attempt in range(1, 7):
            outcome = ledger.run("a", "card", reader)
            self.assertEqual(outcome["no_new_count"], attempt)
            self.assertEqual(bool(outcome["hint"]), attempt >= 3)
        with self.assertRaisesRegex(SearchBudgetExceeded, "^SEARCH_BUDGET_EXCEEDED$"):
            ledger.run("a", "card", reader)
        self.assertEqual(len(calls), 7)
        self.assertEqual(ledger.run("b", "card", reader)["no_new_count"], 0)
        self.assertEqual(ledger.run("a", "other-card", reader)["no_new_count"], 0)

    def test_new_id_resets_streak(self):
        ledger = SearchLedger()
        for _ in range(4):
            ledger.run("t", "c", list)
        result = ledger.run("t", "c", lambda: [{"stored_ref": "new"}])
        self.assertIsNone(result["hint"])
        self.assertEqual(result["no_new_count"], 0)

    def test_transient_and_incomplete_do_not_change_seen_or_streak(self):
        ledger = SearchLedger()

        def fail():
            raise sqlite3.OperationalError("busy")

        ledger.run("t", "c", list)
        for reader in (fail, lambda: SearchPage([{"id": 1}], complete=False)):
            result = ledger.run("t", "c", reader)
            self.assertFalse(result["complete"])
            self.assertEqual(result["no_new_count"], 1)
        result = ledger.run("t", "c", lambda: [{"id": 1}])
        self.assertEqual(result["no_new_count"], 0)
        self.assertEqual(result["transient_failures"], 2)

    def test_seen_cap_does_not_turn_unretained_repeats_into_new_results(self):
        ledger = SearchLedger(max_seen=1)
        ledger.run("t", "c", lambda: [{"id": 1}])
        for count in range(1, 7):
            self.assertEqual(
                ledger.run("t", "c", lambda: [{"id": 2}])["no_new_count"], count
            )
        with self.assertRaises(SearchBudgetExceeded):
            ledger.run("t", "c", list)
