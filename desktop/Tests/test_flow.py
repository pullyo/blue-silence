import subprocess
import tempfile
import unittest
from pathlib import Path
from ownerchef import flow


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.out = self.root.parent / "run"
        (self.root / "tests").mkdir(parents=True)
        self.calls = []
        self.ids = []
        self.files = []
        self.request = "fix return values"
        self.approve = lambda stage, info: True
        self.reject = False
        self.graph(3)

    def graph(self, n):
        for j in range(len(self.files), n):
            path = f"m{j}.py"
            self.files.append(path)
            (self.root / path).write_text("def f():\n    return 0\n")
            (self.root / f"tests/test_m{j}.py").write_text(
                f"import unittest, m{j}\nclass T(unittest.TestCase):\n    def test_f(self): self.assertEqual(m{j}.f(), 1)\n"
            )
            self.ids.append(f"test_m{j}.T.test_f")
        for cmd in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True)

    def model(self, role, body):
        path = body.get("path", role)
        self.calls.append(path)
        if role == "review":
            return dict(
                verdict="FAIL" if self.reject else "PASS",
                candidate_sha256=body["candidate_sha256"],
            )
        bad = path == "m1.py" and not body.get("failure")
        return dict(
            path=path,
            before="return 2" if "return 2" in body["source"] else "return 0",
            after="return 2" if bad else "return 1",
        )

    def go(self, **opts):
        return flow.run(
            self.root,
            self.out,
            self.request,
            self.files,
            self.ids,
            model=self.model,
            approve=self.approve,
            **opts,
        )

    def test_three_retry_affected_only(self):
        r = self.go()
        self.assertEqual(r["status"], "ACCEPTED")
        self.assertCountEqual(
            self.calls, ["m0.py", "m1.py", "m2.py", "m1.py", "review"]
        )
        self.assertEqual([t["passed"] for t in r["proofs"]], [2, 3])
        self.assertIn("return 0", (self.root / "m1.py").read_text())
        self.assertIn("return 1", (Path(r["artifact"]) / "m1.py").read_text())

    def test_eight_and_dependent(self):
        self.graph(8)
        (self.root / "m7.py").write_text("import m0\ndef f():\n    return 0\n")
        r = self.go()
        self.assertEqual(r["status"], "ACCEPTED")
        self.assertGreater(self.calls.index("m7.py"), self.calls.index("m0.py"))
        self.assertTrue(all(len(x) <= 2 for x in r["batches"]))
        self.assertEqual(r["proofs"][-1]["passed"], 8)

    def test_budget(self):
        self.assertEqual(self.go(budget=2)["status"], "BUDGET")
        self.assertLessEqual(len(self.calls), 2)

    def test_cannot_adopt_rejected(self):
        self.reject = True
        self.assertEqual(self.go()["status"], "REJECTED")

    def test_exact_suite(self):
        self.ids[1] = "test_missing.T.test_x"
        self.assertEqual(self.go()["status"], "SUITE_MISMATCH")
        self.assertNotIn("review", self.calls)

    def test_resume(self):
        self.approve = lambda stage, info: stage != "test"
        self.assertEqual(self.go()["status"], "PAUSED")
        self.approve = lambda *a: True
        self.assertEqual(self.go(resume=True)["status"], "ACCEPTED")
        self.assertEqual(self.calls.count("m0.py"), 1)

    def test_stale(self):
        self.approve = lambda stage, info: stage != "test"
        self.go()
        (self.root / "m1.py").write_text("x = 1")
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.go(resume=True)

    def test_high(self):
        self.request = "결제 로직 수정"
        self.assertEqual(self.go()["status"], "ACCEPTED")
        self.assertEqual(self.calls.count("review"), 2)

    def test_decline_plan(self):
        self.approve = lambda *a: False
        self.assertEqual(self.go()["status"], "PAUSED")
        self.assertFalse(self.calls)

    def test_cli_pause_status(self):
        import sys
        import json

        def cli(*args):
            return json.loads(
                subprocess.check_output(
                    [sys.executable, "blusil", "flow", *args],
                    input=b"NO\n",
                    stderr=subprocess.PIPE,
                )
            )

        r = cli(
            "run", self.out, self.root, "--request", "fix m0.py", "--test", self.ids[0]
        )
        self.assertEqual(r["status"], "PAUSED")
        self.assertEqual(cli("status", self.out)["id"], r["id"])
        self.assertEqual(cli("cancel", self.out)["status"], "CANCELLED")

    def test_pause_runtime(self):
        from ownerchef.flow_cli import Runtime
        import sys

        runtime = self.root.parent / "runtime"
        runtime.write_text(
            "#!"
            + sys.executable
            + '\nimport json,sys\nfor line in sys.stdin:\n r=json.loads(line)\n print(json.dumps(dict(r,status="ok",payload=dict(state="idle",changed=True))),flush=True)\n'
        )
        runtime.chmod(0o700)
        with Runtime(runtime) as obs:
            with self.assertRaisesRegex(ValueError, "RUNTIME"):
                self.go(observer=obs)

    def test_source_change_on_accept(self):
        def approve(stage, info):
            if stage == "accept":
                (self.root / "m0.py").write_text("x=0")
            return True

        self.approve = approve
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.go()

    def test_no_descendant_on_error(self):
        (self.root / "m2.py").write_text("import m0\ndef f(): return 0")
        previous = self.model

        def invalid(role, body):
            edit = previous(role, body)
            if body.get("path") == "m0.py":
                edit["path"] = "m1.py"
            return edit

        self.model = invalid
        with self.assertRaisesRegex(ValueError, "SCOPE"):
            self.go()
        self.assertNotIn("m2.py", self.calls)

    def test_eight_real_slots(self):
        from threading import Barrier

        self.graph(8)
        barrier = Barrier(8)
        previous = self.model

        def together(role, body):
            if role == "worker" and "failure" not in body:
                barrier.wait(timeout=3)
            return previous(role, body)

        self.model = together
        self.assertEqual(self.go()["status"], "ACCEPTED")

    def test_single_auto_inventory(self):
        self.request = "typo fix"
        self.files = ["m0.py"]
        for path in ["m1.py", "m2.py"]:
            (self.root / path).write_text("def f(): return 1")
        self.ids = None
        r = self.go()
        self.assertEqual(r["status"], "ACCEPTED")
        self.assertEqual(self.calls, ["m0.py"])
        self.assertEqual(r["proofs"][0]["passed"], 3)

    def test_unknown_name_blocks_before_execution(self):
        def broken(role, body):
            return dict(
                path=body["path"], before="return 0", after="return never_defined"
            )

        self.model = broken
        r = self.go()
        self.assertEqual(r["status"], "HOLD")
        self.assertFalse(r["proofs"])

    def test_cli_local_code_and_reasoning_roles(self):
        import argparse
        import json
        from unittest.mock import patch
        from ownerchef import flow_cli

        roles = []
        args = argparse.Namespace(
            root=self.root,
            output=self.out,
            request=self.request,
            file=self.files,
            test=self.ids,
            plan=None,
            history=None,
            jobs=2,
            action="run",
            backend="local",
            state=str(self.root.parent / "state"),
            runtime=None,
            budget=18,
            rounds=2,
        )

        def select(state, role):
            roles.append(role)

            def infer(packet):
                content = json.loads(packet)["specialist_request"]
                data = json.loads(content.split("\n")[-1])
                if role == "reasoning":
                    return json.dumps(
                        dict(verdict="PASS", candidate_sha256=data["candidate_sha256"])
                    )
                edit = self.model("worker", data)
                return json.dumps(
                    dict(calls=[dict(tool="project.replace", arguments=edit)])
                )

            return infer

        with (
            patch.object(flow_cli.setup_wizard, "infer_for", select),
            patch.object(flow_cli, "approvals", return_value=True),
        ):
            self.assertEqual(flow_cli.cli(args)["status"], "ACCEPTED")
        self.assertEqual(roles, ["code"] * 4 + ["reasoning"])

    def test_syntax_then_valid(self):
        previous = self.model
        self.request = "typo fix"
        self.files = ["m0.py"]
        for path in ["m1.py", "m2.py"]:
            (self.root / path).write_text("def f(): return 1")

        def typo(role, body):
            change = previous(role, body)
            if self.calls == ["m0.py"]:
                change["after"] = "return ("
            return change

        self.model = typo
        r = self.go()
        self.assertEqual(r["status"], "ACCEPTED")
        self.assertEqual(self.calls, ["m0.py", "m0.py"])

    def test_advisory_history_bound_to_source(self):
        old = self.out
        self.go()
        self.out = old.parent / "another"
        previous = self.model
        seen = []

        def remember(role, body):
            if role == "worker":
                seen.append(body["prior_run"])
            return previous(role, body)

        self.model = remember
        self.assertEqual(self.go(history=old)["status"], "ACCEPTED")
        self.assertEqual(seen[0]["failed_tests"], ["test_m1.T.test_f"])
        self.assertNotIn("edits", seen[0])
        (self.root / "m1.py").write_text("x=1")
        self.out = old.parent / "third"
        with self.assertRaisesRegex(ValueError, "STALE_HISTORY"):
            self.go(history=old)

    def test_cancel_mid_batch_ignores_dispatched_results(self):
        previous = self.model

        def stop(role, body):
            (self.out / "cancel").touch()
            return previous(role, body)

        self.model = stop
        r = self.go()
        self.assertEqual(r["status"], "CANCELLED")
        self.assertFalse(r["proofs"])

    def test_resume_changed_edit(self):
        self.approve = lambda stage, info: stage != "test"
        self.go()
        row = flow.read_state(self.out)
        row["edits"][0]["edit"]["after"] = "return 123"
        flow.write_state(self.out, row)
        with self.assertRaisesRegex(ValueError, "STALE_EDIT"):
            self.go(resume=True)

    def test_ambiguous_failure_holds(self):
        (self.root / "tests/test_m1.py").write_text(
            "import unittest,m0,m1\nclass T(unittest.TestCase):\n    def test_f(self): self.assertEqual(m1.f(),1)\n"
        )
        self.assertEqual(self.go()["status"], "HOLD")
        self.assertEqual(self.calls.count("m1.py"), 1)

    def test_codex_decline_before_worker(self):
        self.approve = lambda stage, info: stage != "send_workers"
        r = self.go(backend="codex")
        self.assertEqual(r["status"], "PAUSED")
        self.assertFalse(self.calls)

    def test_final_copy_mutation_blocks(self):
        def tamper(stage, info):
            if stage == "accept":
                (Path(info["folder"]) / "m0.py").write_text("return 0")
            return True

        self.approve = tamper
        with self.assertRaisesRegex(ValueError, "COPY_CHANGED"):
            self.go()

    def test_wrong_review_digest_is_not_a_pass(self):
        previous = self.model
        self.model = lambda role, data: (
            dict(verdict="PASS", candidate_sha256="0" * 64)
            if role == "review"
            else previous(role, data)
        )
        self.assertEqual(self.go()["status"], "REJECTED")

    def test_one_import_failure_cannot_skip_all_tests(self):
        (self.root / "tests/test_m0.py").write_text(
            "import unittest\nraise unittest.SkipTest('skip')\n"
        )
        self.assertEqual(self.go()["status"], "SUITE_MISMATCH")

    def test_codex_receipt_reuse_denied(self):
        from uuid import uuid4

        old = self.model

        def issue(role, packet):
            change = old(role, packet)
            thread = (
                first
                if role == "review" or packet.get("path") == "m0.py"
                else str(uuid4())
            )
            return change, dict(
                thread_id=thread,
                usage=dict(input_tokens=7, cached_input_tokens=0, output_tokens=2),
            )

        first = str(uuid4())
        self.model = issue
        with self.assertRaisesRegex(ValueError, "THREAD_REUSED"):
            self.go(backend="codex")

    def test_status_detects_artifact_drift(self):
        from ownerchef import flow_cli
        from argparse import Namespace

        r = self.go()
        args = Namespace(action="status", output=self.out)
        self.assertEqual(flow_cli.cli(args)["status"], "ACCEPTED")
        (Path(r["artifact"]) / "m0.py").write_text("x=0")
        self.assertEqual(flow_cli.cli(args)["status"], "COPY_CHANGED")
