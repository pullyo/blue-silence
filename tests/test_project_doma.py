"""Real-worktree Doma preview and stale handoff regression tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ownerchef.store import connect, locked, state_root


class ProjectDomaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "out"
        self.out.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.files = {
            "calc.py": "def total_price(a,b):\n    return a+b\n",
            "app.py": "from calc import total_price\nprint(total_price(2,3))\n",
            "tests/test_calc.py": "import unittest\nfrom calc import total_price\n",
            "unrelated.py": "FLAG = True\n",
        }
        for path, content in self.files.items():
            dest = self.repo / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content)
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        (self.repo / "untracked.py").write_text("total_price = 0\n")

    def proposal(self, raw, *paths):
        offered = {c["path"]: c["candidate_id"]
                   for c in json.loads(raw)["project_plan_candidates"]}
        # Build JSON explicitly so a duplicate candidate ID remains a duplicate key.
        return "{" + ",".join(json.dumps(offered.get(path, "outside")) + ":" +
                               json.dumps("Fix calculation") for path in paths) + "}"

    def test_real_graph_cards_and_tests_are_evidence_not_writes(self):
        from ownerchef.project_doma import propose
        result = propose(self.repo, "total_price", infer=lambda raw: self.proposal(raw, "calc.py", "app.py"))
        self.assertEqual(result["mode"], "PREVIEW_ONLY")
        self.assertFalse(result["execution_authority"])
        cards = {c["write_scope"][0]: c for c in result["cards"]}
        self.assertEqual(cards["app.py"]["depends_on"], [cards["calc.py"]["card_id"]])
        self.assertIn("tests/test_calc.py", cards["calc.py"]["related_tests"])
        self.assertEqual(result["proposed_write_scope"], ["app.py", "calc.py"])
        self.assertLessEqual(result["model_input_bytes"], 8000)
        self.assertIn("UNKNOWN_RUNTIME_DEPENDENCIES", result["unknowns"])
        self.assertEqual((self.repo / "calc.py").read_text(), self.files["calc.py"])
        self.assertFalse(list(self.out.iterdir()))

    def test_multiline_goal_reaches_model_with_original_text_and_scope(self):
        from ownerchef.project_doma import propose
        goal = "calc.py\n\ttotal_price 수정 👩\u200d💻"
        def infer(raw):
            self.assertEqual(json.loads(raw)["request"], goal)
            return self.proposal(raw, "calc.py")
        result = propose(self.repo, goal, infer=infer)
        self.assertEqual(result["goal"], goal)
        self.assertEqual(result["proposed_write_scope"], ["calc.py"])
        self.assertFalse(result["execution_authority"])

    def test_model_generated_goals_and_clarification_remain_strict(self):
        from ownerchef.project_doma import propose
        for text in ("bad\ntext", "bad\ttext", "👩\u200d💻", "bad\u202etext", "bad\x1btext"):
            with self.subTest(text=text):
                def card(raw):
                    candidate = json.loads(raw)["project_plan_candidates"][0]["candidate_id"]
                    return json.dumps({candidate: text})
                with self.assertRaises(ValueError):
                    propose(self.repo, "calc.py total_price", infer=card)
                with self.assertRaises(ValueError):
                    propose(self.repo, "calc.py total_price",
                            infer=lambda _: json.dumps({"clarify": text}))

    def test_model_cannot_expand_scope(self):
        from ownerchef.project_doma import propose
        for path in ("untracked.py", "../outside.py", "tests/test_calc.py", "unrelated.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "SCOPE"):
                propose(self.repo, "total_price", infer=lambda raw: self.proposal(raw, path))

    def test_model_duplicate_path_denied(self):
        from ownerchef.project_doma import propose
        with self.assertRaises(ValueError):
            propose(self.repo, "total_price", infer=lambda raw: self.proposal(raw, "calc.py", "calc.py"))

    def test_changed_snapshot_during_proposal_denied(self):
        from ownerchef.project_doma import propose
        def infer(raw):
            (self.repo / "calc.py").write_text("changed")
            return self.proposal(raw, "calc.py")
        with self.assertRaisesRegex(ValueError, "STALE"):
            propose(self.repo, "total_price", infer=infer)

    def test_no_match_does_not_call_model(self):
        from ownerchef.project_doma import propose
        result = propose(self.repo, "xyzzynoresult", infer=lambda _: self.fail("model called"))
        self.assertEqual(result["status"], "NO_MATCH")
        self.assertEqual(result["cards"], [])

    def test_heuristic_cli_is_read_only_and_bounded(self):
        cli = Path(__file__).resolve().parents[1] / "blusil"
        proc = subprocess.run([sys.executable, "-B", str(cli), "project", "plan",
                               str(self.repo), "--request", "total_price", "--heuristic"],
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["mode"], "PREVIEW_ONLY")
        self.assertEqual(result["planner"], "lexical")
        self.assertEqual(result["proposed_write_scope"], ["app.py", "calc.py"])
        self.assertFalse(result["execution_authority"])
        self.assertEqual(result["model_input_bytes"], 0)

    def test_stale_preview_cannot_enter_edit_plan(self):
        from ownerchef.project_doma import propose
        from ownerchef.project_work import create
        result = propose(self.repo, "total_price", heuristic=True)
        (self.repo / "calc.py").write_text("changed")
        state = state_root(self.root / "state")
        with locked(state), connect(state) as db:
            with self.assertRaisesRegex(ValueError, "STALE"):
                create(db, self.repo, self.out, ["calc.py"], "fix total_price",
                       snapshot=result["snapshot_sha256"],
                       infer=lambda _: self.fail("must not call model"))
            self.assertEqual(db.execute("SELECT count(*) FROM project_jobs").fetchone()[0], 0)

    def test_console_scope_decline_has_no_side_effect(self):
        from ownerchef.console import project_plan_review
        from ownerchef.project_doma import propose
        class Board:
            def line(self, text):
                pass
            def _read_prompt(self, prompt):
                return "NO"
        state = self.root / "not-created"
        result = propose(self.repo, "total_price", heuristic=True)
        project_plan_review(Board(), state, self.repo, self.out, result)
        self.assertFalse(state.exists())
        self.assertFalse(list(self.out.iterdir()))

    def test_static_cycle_defers_preview(self):
        from ownerchef.project_doma import propose
        (self.repo / "calc.py").write_text("import app\ndef total_price(a,b):\n    return a+b\n")
        result = propose(self.repo, "total_price", heuristic=True)
        self.assertEqual(result["status"], "DEFERRED")
        self.assertIn("STATIC_DEPENDENCY_CYCLE", result["unknowns"])

    def test_approved_scope_still_requires_exact_edit_approval(self):
        from ownerchef.project_doma import propose
        from ownerchef.project_work import create, run
        preview = propose(self.repo, "total_price", infer=lambda raw: self.proposal(raw, "calc.py"))
        state = state_root(self.root / "state")
        with locked(state), connect(state) as db:
            result = create(db, self.repo, self.out, preview["proposed_write_scope"], "fix total_price",
                            snapshot=preview["snapshot_sha256"],
                            infer=lambda _: json.dumps({"calls": [{"tool": "project.replace",
                                "arguments": {"path": "calc.py", "before": "a+b", "after": "a*b"}}]}))
            self.assertEqual(result["status"], "WAITING_APPROVAL")
            self.assertFalse(list(self.out.iterdir()))
            with self.assertRaises(ValueError):
                run(db, result["id"], preview["preview_sha256"])
            applied = run(db, result["id"], result["approval"])
            self.assertEqual(applied["status"], "VERIFIED_COPY")
            self.assertEqual((Path(applied["receipt"]["artifact"]) / "calc.py").read_text(),
                             "def total_price(a,b):\n    return a*b\n")
            self.assertEqual((self.repo / "calc.py").read_text(), self.files["calc.py"])

    def test_explicit_filename_cannot_be_replaced_by_related_file(self):
        from ownerchef.project_doma import propose
        with self.assertRaisesRegex(ValueError, "SCOPE"):
            propose(self.repo, "calc.py total_price 수정", infer=lambda raw: self.proposal(raw, "app.py"))
        result = propose(self.repo, "calc.py total_price 수정", heuristic=True)
        self.assertEqual(result["proposed_write_scope"], ["calc.py"])

    def test_related_tests_include_exact_filename_hint(self):
        from ownerchef.project_doma import propose
        (self.repo / "tests/test_calc.py").write_text("import unittest\n")
        result = propose(self.repo, "calc.py total_price 수정", heuristic=True)
        self.assertEqual(result["cards"][0]["related_tests"], ["tests/test_calc.py"])

    def test_named_function_prefers_definition_over_earlier_mentions(self):
        from ownerchef.project_doma import propose
        (self.repo / "calc.py").write_text("# total_price is used later\n" + "\n" * 18 +
                                           "def total_price(a,b):\n    return a+b\n")
        result = propose(self.repo, "calc.py total_price 수정", heuristic=True)
        evidence = result["cards"][0]["source_ref"]
        self.assertLessEqual(evidence["first"], 20)
        self.assertGreaterEqual(evidence["last"], 21)
