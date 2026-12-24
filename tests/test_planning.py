"""Pure proposal display tests; no execution authority."""
import copy
import unittest
from unittest.mock import patch

from ownerchef.approval_gate import authorize_action, review_plan_preview
from ownerchef.cake import Exploration, build_map
from ownerchef.contracts import BASE, EDITABLE, Rejected, canonical, digest
from ownerchef.planning import build_plan_preview


class PlanningPreviewTests(unittest.TestCase):
    def make_proposal(self):
        def card(card_id, path, depends=()):
            return {
                "card_id": card_id, "goal": "Review synthetic text",
                "read_scope": [path], "write_scope": [path],
                "depends_on": list(depends),
                "verification_conditions": ["fixture-ready"],
                "unknowns": [],
                "estimated_budget": {
                    "max_bytes": 8000, "max_calls": 2, "max_seconds": 30},
            }
        return {
            "schema_version": "planning-preview/v1",
            "plan_id": "demo", "revision": 1, "goal": "Review synthetic docs",
            "observation_id": "obs1",
            "cards": [card("storage", "storage.txt"),
                      card("summary", "summary.txt", ("storage",))],
        }

    def build(self, proposal=None, scope=EDITABLE, tree=None, graph=None):
        return build_plan_preview(dict(BASE) if tree is None else tree, scope,
                                  self.make_proposal() if proposal is None else proposal,
                                  graph=graph)

    def test_preview_is_read_only_deterministic_and_nonauthorizing(self):
        raw = self.make_proposal()
        tree = dict(BASE)
        before = copy.deepcopy(raw)
        result = self.build(raw, tree=tree)
        self.assertEqual(raw, before)
        self.assertEqual(tree, BASE)
        self.assertEqual(result, self.build(raw))
        self.assertEqual(result["mode"], "PREVIEW_ONLY")
        self.assertEqual(result["status"], "PROPOSED")
        self.assertIs(result["execution_authority"], False)
        self.assertEqual(result["snapshot_sha256"], digest(tree))
        self.assertEqual(result["cards"][0]["verification_conditions"][0]["review_status"],
                         "UNCONFIRMED")
        self.assertLessEqual(len(canonical(result).encode()), 8000)

    def test_partial_scope_or_unknowns_defer(self):
        raw = self.make_proposal()
        result = self.build(raw, scope=("storage.txt", "summary.txt"))
        self.assertEqual(result["status"], "DEFERRED")
        self.assertEqual(result["coverage_status"], "PARTIAL")
        self.assertNotIn("screen.txt", canonical(result))
        raw["cards"][0]["unknowns"] = ["Unknown synthetic relationship"]
        self.assertEqual(self.build(raw)["status"], "DEFERRED")

    def test_rejects_protected_outside_scope_and_arbitrary_commands(self):
        for key, value in [
            ("write_scope", ["tests/contract.txt"]),
            ("write_scope", ["/tmp/example"]),
            ("read_scope", ["README.txt"]),
            ("verification_conditions", ["sh -c arbitrary"]),
            ("verify_cmd", "fixture-ready"),
            ("execution_authority", True),
        ]:
            with self.subTest(key=key, value=value):
                raw = self.make_proposal()
                raw["cards"][0][key] = value
                with self.assertRaises(Rejected):
                    self.build(raw)
        with self.assertRaises(Rejected):
            self.build(scope=("storage.txt",))

    def test_rejects_missing_fields_and_invalid_dependencies(self):
        for edit in (
            lambda raw: raw["cards"][0].pop("estimated_budget"),
            lambda raw: raw["cards"][0].update(depends_on=["absent"]),
            lambda raw: raw["cards"][0].update(depends_on=["summary"]),
            lambda raw: raw["cards"][1].update(card_id="storage"),
            lambda raw: raw.update(schema_version="task-spec/v1"),
        ):
            raw = self.make_proposal()
            edit(raw)
            with self.assertRaises(Rejected):
                self.build(raw)

    def test_limits(self):
        for key, value in (("max_bytes", 8001), ("max_bytes", 1), ("max_calls", True),
                           ("max_calls", 7), ("max_seconds", 301)):
            raw = self.make_proposal()
            raw["cards"][0]["estimated_budget"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(Rejected):
                self.build(raw)
        raw = self.make_proposal()
        raw["goal"] = "가" * 601
        with self.assertRaises(Rejected):
            self.build(raw)
        raw = self.make_proposal()
        raw["cards"] *= 5
        with self.assertRaises(Rejected):
            self.build(raw)

    def test_graph_is_rederived_and_scope_checked(self):
        tree = dict(BASE)
        e = Exploration(build_map(tree, EDITABLE), job_id="demo", card_id="preview",
                        attempt_id="a1", observation_id="obs1")
        graph = e.graph_map(tree)
        self.assertEqual(self.build(graph=graph), self.build())
        stale = copy.deepcopy(graph)
        graph["nodes"][0]["source_ref"] = "forged"
        with self.assertRaises(Rejected):
            self.build(graph=graph)
        changed = dict(tree, **{"storage.txt": "new"})
        with self.assertRaises(Rejected):
            self.build(tree=changed, graph=stale)

    def test_overlapping_path_proposal_never_grants_execution(self):
        raw = self.make_proposal()
        raw["cards"][1]["read_scope"] = ["storage.txt"]
        raw["cards"][1]["write_scope"] = ["storage.txt"]
        result = self.build(raw)
        self.assertEqual(result["status"], "DEFERRED")
        self.assertFalse(result["execution_authority"])

    def test_read_write_relationship_is_only_an_unknown_for_review(self):
        raw = self.make_proposal()
        raw["cards"][1]["read_scope"].append("storage.txt")
        result = self.build(raw)
        self.assertEqual(result["status"], "DEFERRED")
        self.assertIn("UNKNOWN_READ_WRITE_RELATIONSHIP", result["unknowns"])
        self.assertFalse(result["execution_authority"])

    def test_review_helper_never_returns_execution_approval(self):
        raw = self.make_proposal()
        reviewed = review_plan_preview(dict(BASE), EDITABLE, raw)
        self.assertEqual(reviewed["decision"], "REVIEW_REQUIRED")
        self.assertFalse(reviewed["execution_authority"])
        self.assertNotIn("approved", reviewed)
        with patch("ownerchef.planning.build_plan_preview", side_effect=RuntimeError):
            self.assertEqual(review_plan_preview(dict(BASE), EDITABLE, raw)["decision"],
                             "DENY")
        changed = self.make_proposal()
        changed["execution_authority"] = True
        self.assertEqual(review_plan_preview(dict(BASE), EDITABLE, changed)["decision"],
                         "DENY")
        self.assertEqual(authorize_action("planning-preview/v1", ["storage.txt"], "demo")
                         ["decision"], "DENY")

    def test_preview_has_no_executor_or_io_dependency(self):
        with patch("builtins.open", side_effect=AssertionError("unexpected file I/O")),                 patch("subprocess.run", side_effect=AssertionError("unexpected execution")),                 patch("sqlite3.connect", side_effect=AssertionError("unexpected db")):
            self.assertFalse(self.build()["execution_authority"])


if __name__ == "__main__":
    unittest.main()
