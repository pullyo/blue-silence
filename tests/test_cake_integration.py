import json
from pathlib import Path
import tempfile
import time
import unittest

from ownerchef import cake, worker
from ownerchef.contracts import BASE, Budget, Rejected, digest, validate
from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root
from test_cli import card


class CakeIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = state_root(self.base / "state")

    def spec(self, **kwargs):
        p = self.base / "spec.json"
        p.write_text(json.dumps(card(**kwargs)))
        return p

    def test_opt_in_controller_worker_scope_and_independent_verify(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            out = ctl.start(self.spec(cake_context=True))
            self.assertEqual(out["status"], "READY_TO_VERIFY")
            attempt = out["attempt_log"][0]
            evidence = attempt["cake_context"]
            self.assertEqual(evidence["snapshot_sha256"], digest(BASE))
            self.assertEqual(evidence["path"], "storage.txt")
            self.assertEqual(evidence["queries"], 2)
            self.assertFalse(evidence["execution_authority"])
            self.assertEqual(attempt["calls"], 3)
            self.assertEqual(attempt["cache_hits"], 1)
            scope = json.loads(ctl.attempt_rows("a")[0]["intent"])["feedback"]["cake_scope"]
            self.assertEqual(scope["permitted_paths"], ["storage.txt"])
            self.assertEqual(ctl.verify("a")["status"], "VERIFIED")

    def test_opt_in_does_not_bypass_exact_approval(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            out = ctl.start(self.spec(cake_context=True, requires_approval=True))
            self.assertEqual(out["status"], "WAITING_APPROVAL")
            self.assertEqual(out["attempts"], 0)
            request = ctl.approval_request("a", "a")
            ctl.approve("a", request["approval_id"])
            resumed = ctl.resume("a", approval_id=request["approval_id"])
            self.assertEqual(resumed["status"], "READY_TO_VERIFY")
            self.assertTrue(resumed["attempt_log"][0]["consumed"])
            self.assertEqual(ctl.verify("a")["status"], "VERIFIED")

    def test_no_opt_in_keeps_old_worker_path(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            result = ctl.start(self.spec())
            self.assertNotIn("cake_context", result["attempt_log"][0])

    def test_bad_scope_or_changed_snapshot_rejects_preview(self):
        c = card(cake_context=True)
        scope = cake.card_scope(dict(BASE), c, "a")
        changed = dict(BASE, **{"storage.txt": "changed\\n"})
        for tree, value in [(changed, scope), (dict(BASE), scope | {"permitted_paths": ["summary.txt"]})]:
            with self.subTest(value=value), self.assertRaises(Rejected):
                worker.cake_request(c, tree, {"cake_scope": value}, 1, 8000, time.time()+5)
        with self.assertRaises(Budget):
            worker.cake_request(c, dict(BASE), {"cake_scope": scope}, 1, 1, time.time()+5)

    def test_multifile_measured_combined_budget(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            result = ctl.start(self.spec(cake_context=True, allow_files=["storage.txt", "screen.txt"]))
            self.assertEqual(result["status"], "READY_TO_VERIFY")
            a = result["attempt_log"][0]
            e = a["cake_context"]
            self.assertEqual(e["expected_queries"], e["observed_queries"])
            self.assertEqual(e["expected_queries"], 2)
            self.assertGreater(e["exploration_bytes"], 0)
            self.assertGreater(e["delivered_context_bytes"], 0)
            self.assertEqual(e["combined_units"], e["exploration_bytes"] + e["delivered_context_bytes"])
            self.assertEqual(a["tokens"], e["combined_units"])
            self.assertLessEqual(a["tokens"], 8000)
            self.assertIsNone(e["model_input_tokens"])
            self.assertEqual(ctl.verify("a")["status"], "VERIFIED")

    def test_missing_or_wrong_receipt_metadata_rejected(self):
        original = worker.run
        for i, mode in enumerate(("missing", "queries", "bytes")):
            def mutate(*args, **kwargs):
                r = original(*args, **kwargs)
                if mode == "missing":
                    r.pop("cake_context", None)
                elif mode == "queries":
                    r["cake_context"]["observed_queries"] = 1
                else:
                    r["cake_context"]["delivered_context_bytes"] = 0
                return r
            with self.subTest(mode=mode), locked(self.root), connect(self.root) as db:
                out = Controller(db, self.root, run_worker=mutate).start(
                    self.spec(id=f"c{i}", cake_context=True))
                self.assertNotEqual(out["status"], "READY_TO_VERIFY")
                self.assertEqual(out["attempt_log"][0]["outcome"], "REJECTED")

    def test_shared_budget_blocks_before_patch(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            out = ctl.start(self.spec(cake_context=True, max_tokens=1400))
            self.assertEqual(out["status"], "BLOCKED")
            self.assertLessEqual(out["total_tokens"], 1400)
            self.assertNotIn("patch", out["attempt_log"][0])

    def test_exact_combined_boundary_and_empty_source(self):
        c = validate(card(cake_context=True))["cards"][0]
        feedback = {"cake_scope": cake.card_scope(BASE, c, "a")}
        measured = worker.expected_cake_accounting(c, BASE, feedback, 1, 8000, 12)
        units = measured["combined_units"]
        self.assertEqual(worker.expected_cake_accounting(c, BASE, feedback, 1, units, 12), measured)
        with self.assertRaises(Budget):
            worker.expected_cake_accounting(c, BASE, feedback, 1, units - 1, 12)
        empty = dict(BASE, **{"storage.txt": ""})
        feedback = {"cake_scope": cake.card_scope(empty, c, "a")}
        with self.assertRaises(Rejected):
            worker.cake_request(c, empty, feedback, 1, 8000, time.time() + 5)
