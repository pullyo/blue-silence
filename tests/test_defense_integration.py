"""Controller integration of committed archive references and per-card search budget."""
from pathlib import Path
import tempfile
import unittest

from ownerchef.controller import Controller
from ownerchef.search_ledger import SearchBudgetExceeded
from ownerchef.store import connect, locked, purge_unreferenced_results, state_root

ROOT = Path(__file__).resolve().parents[1]


class DefenseIntegration(unittest.TestCase):
    def test_archive_pinned_and_search_only_budget_does_not_block_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp) / "state")
            with locked(root), connect(root) as db:
                ctl = Controller(db, root, context_demo=True)
                result = ctl.start(ROOT / "examples/settings-demo.json")
                self.assertEqual(result["status"], "READY_TO_VERIFY")
                output = next(a["context_output"] for a in result["attempt_log"] if "context_output" in a)
                self.assertEqual(output["result_ref"], output["stored_ref"])
                event = db.execute("SELECT count(*) FROM context_compaction_events").fetchone()[0]
                self.assertEqual(event, 1)
                self.assertEqual(purge_unreferenced_results(db, job_id="settings"), 0)
                args = ("settings", "summary", "turn-1", "fixture_demo_marker")
                first = ctl.search_context_for_card(*args)
                self.assertEqual(first["no_new_count"], 0)
                self.assertEqual(len(first["results"]), 1)
                for count in range(1, 7):
                    response = ctl.search_context_for_card(*args)
                    self.assertEqual(response["no_new_count"], count)
                    self.assertEqual(bool(response["hint"]), count >= 3)
                with self.assertRaisesRegex(SearchBudgetExceeded, "SEARCH_BUDGET_EXCEEDED"):
                    ctl.search_context_for_card(*args)
                self.assertEqual(ctl.search_context_for_card(
                    "settings", "screen", "turn-1", "fixture_demo_marker")["no_new_count"], 0)
                self.assertEqual(ctl.verify("settings")["status"], "VERIFIED")
