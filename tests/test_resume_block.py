import json
from pathlib import Path
import tempfile
import unittest

from ownerchef.controller import Controller
from ownerchef.resume_block import block_bytes, build_resume_block
from ownerchef.store import connect, locked, search_context, state_root

ROOT = Path(__file__).resolve().parents[1]


class ResumeBlockTests(unittest.TestCase):
    def test_bound_preserves_priority_and_counts_truncation(self):
        cards = [f"card-{i:042d}" for i in range(300)]
        refs = list(range(1000, 300, -1))
        result = build_resume_block("settings", "RUNNING", cards, {cards[0]},
                                    {cards[1]: "NO_RECEIPT"}, refs, omitted_refs=9)
        self.assertLessEqual(block_bytes(result), 2048)
        self.assertEqual(result["cards"][:2], [
            {"id": cards[0], "status": "READY_TO_VERIFY"},
            {"id": cards[1], "status": "RUNNING"},
        ])
        self.assertEqual(result["omitted_cards"], len(cards) - len(result["cards"]))
        self.assertEqual(result["stored_refs"], refs[:len(result["stored_refs"])])
        self.assertEqual(result["omitted_refs"], 9 + len(refs) - len(result["stored_refs"]))

    def test_explicit_synthetic_demo_archives_and_feeds_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp) / "state")
            with locked(root), connect(root) as db:
                current = Controller(db, root, context_demo=True).start(
                    ROOT / "examples/settings-demo.json")
                self.assertEqual(current["status"], "READY_TO_VERIFY")
                outputs = [a["context_output"] for a in current["attempt_log"] if "context_output" in a]
                self.assertEqual(len(outputs), 1)
                output = outputs[0]
                self.assertGreater(output["raw_bytes"], 16384)
                self.assertLess(output["returned_bytes"], 8000)
                self.assertEqual(current["resume_block"]["stored_refs"], [output["stored_ref"]])
                self.assertEqual(current["resume_block_bytes"], block_bytes(current["resume_block"]))
                summary = db.execute("SELECT intent FROM attempts WHERE card='summary'").fetchone()
                feedback = json.loads(summary["intent"])["feedback"]
                self.assertEqual(feedback["synthetic_output"], {"trust": "untrusted", "data": output})
                self.assertEqual(len(search_context(db, "settings", "fixture_demo_marker")), 1)
                verified = Controller(db, root).verify("settings")
                self.assertEqual(verified["status"], "VERIFIED")
                self.assertTrue(all(c["status"] == "VERIFIED" for c in verified["resume_block"]["cards"]))
                print(f"fixture demo: {output['raw_bytes']} → {output['returned_bytes']} bytes, "
                      f"saved {output['saved_pct']}%, bookmark {current['resume_block_bytes']} bytes")
