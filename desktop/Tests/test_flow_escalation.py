"""Synthetic model adapters and actual unittest evidence for finite escalation."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from ownerchef import flow, flow_tools


class EscalatingFlow(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp) / "repo"
        self.out = Path(self.temp) / "out"
        (self.root / "tests").mkdir(parents=True)
        self.paths = ["first.py", "second.py", "third.py"]
        self.ids = []
        for name in self.paths:
            stem = Path(name).stem
            (self.root / name).write_text("def f():\n    return 0\n")
            (self.root / f"tests/test_{stem}.py").write_text(
                f"import unittest, {stem}\nclass T(unittest.TestCase):\n"
                f"    def test_f(self): self.assertEqual({stem}.f(), 1)\n"
            )
            self.ids.append(f"test_{stem}.T.test_f")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        self.calls = []
        self.approvals = []
        self.policy = {
            "profiles": [
                {"name": "code", "quality": 1, "price": 1},
                {"name": "reasoning", "quality": 2, "price": 3},
            ],
            "limit": 30,
            "escalation": True,
        }
        self.fail_strong = False
        self.transport_failure = False
        self.runtime_failure = False
        self.reject_external = False
        self.pause_third_test = False

    def model(self, role, data, profile):
        path = data.get("path")
        self.calls.append((role, path, profile))
        if role == "review":
            return {"candidate_sha256": data["candidate_sha256"], "verdict": "PASS"}
        if self.transport_failure:
            raise ValueError("MODEL_TRANSPORT_TIMEOUT")
        before = next(
            text for text in ("return 0", "return 2", "return 3")
            if text in data["source"]
        )
        if path != "second.py":
            after = "return 1"
        elif self.runtime_failure:
            after = "raise RuntimeError('environment unavailable')"
        elif profile == "code":
            after = "return 3" if "failure" in data else "return 2"
        else:
            after = "return 2" if self.fail_strong else "return 1"
        return {"path": path, "before": before, "after": after}

    def approve(self, stage, info):
        self.approvals.append((stage, info))
        if stage == "send_workers" and self.reject_external:
            return False
        if stage == "test" and self.pause_third_test:
            return len([x for x in self.approvals if x[0] == "test"]) < 3
        return True

    def run_flow(self, **options):
        return flow.run(
            self.root, self.out, "correct return values", self.paths, self.ids,
            model=self.model, approve=self.approve, policy=self.policy, **options,
        )

    def workers(self, path="second.py"):
        return [profile for role, p, profile in self.calls
                if role == "worker" and p == path]

    def test_same_assertion_after_bounded_repair_steps_up_once(self):
        row = self.run_flow()
        self.assertEqual(row["status"], "ACCEPTED")
        self.assertEqual(self.workers(), ["code", "code", "reasoning"])
        self.assertEqual(self.workers("first.py"), ["code"])
        self.assertEqual(self.workers("third.py"), ["code"])
        self.assertEqual([p["passed"] for p in row["proofs"]], [2, 2, 3])
        self.assertEqual(len(row["escalations"]), 1)
        step = row["escalations"][0]
        self.assertEqual((step["path"], step["from"], step["to"]), ("second.py", "code", "reasoning"))
        self.assertEqual(step["attempt"], 3)
        self.assertEqual(row["calls"], sum(r["count"] for r in row["routes"]))
        self.assertEqual(row["spent"], sum(r["price"] * r["count"] for r in row["routes"]))
        self.assertEqual((self.root / "second.py").read_text(), "def f():\n    return 0\n")
        self.assertIn("return 1", (Path(row["artifact"]) / "second.py").read_text())

    def test_no_downgrade_after_escalated_failure(self):
        self.fail_strong = True
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_EXHAUSTED")
        self.assertEqual(self.workers(), ["code", "code", "reasoning"])
        self.assertEqual(len(row["escalations"]), 1)

    def test_price_budget_holds_before_stronger_dispatch(self):
        self.policy["limit"] = 7
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_INSUFFICIENT_PRICE_BUDGET")
        self.assertEqual(self.workers(), ["code", "code"])
        self.assertLessEqual(row["spent"], 7)

    def test_call_budget_holds_before_stronger_dispatch(self):
        row = self.run_flow(budget=5)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_INSUFFICIENT_CALL_BUDGET")
        self.assertEqual(self.workers(), ["code", "code"])
        self.assertLessEqual(row["calls"], 5)

    def test_no_declared_stronger_profile_holds(self):
        self.policy["profiles"][0]["quality"] = 2
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_NO_STRONGER_PROFILE")
        self.assertEqual(self.workers(), ["code", "code"])

    def test_invalid_stronger_proposal_cannot_trigger_another_retry(self):
        original = self.model
        def malformed(role, data, selected):
            value = original(role, data, selected)
            if role == "worker" and selected == "reasoning":
                value["after"] = "return ("
            return value
        self.model = malformed
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_INVALID_PROPOSAL")
        self.assertEqual(self.workers(), ["code", "code", "reasoning"])

    def test_round_cap_holds_without_extra_calls(self):
        row = self.run_flow(rounds=2)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_ROUND_LIMIT")
        self.assertEqual(self.workers(), ["code", "code"])

    def test_denied_external_step_up_does_not_send_or_charge(self):
        self.policy["profiles"][1]["name"] = "codex"
        self.reject_external = True
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_EXTERNAL_NOT_APPROVED")
        self.assertEqual(self.workers(), ["code", "code"])
        self.assertFalse(any(profile == "codex" for _, _, profile in self.calls))
        self.assertEqual(len([x for x in self.approvals if x[0] == "send_workers"]), 1)
        self.assertEqual(row["spent"], 4)

    def test_transport_failure_never_escalates(self):
        self.transport_failure = True
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_MODEL_UNVERIFIED")
        self.assertEqual(row["attempt"], 1)
        self.assertEqual(row["escalations"], [])
        self.assertTrue(all(profile == "code" for _, _, profile in self.calls))

    def test_runtime_error_never_escalates(self):
        self.runtime_failure = True
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_UNPROVEN_FAILURE")
        self.assertEqual(self.workers(), ["code"])
        self.assertEqual(row["escalations"], [])

    def test_pause_resume_preserves_tiers_and_does_not_repeat_stronger_worker(self):
        self.pause_third_test = True
        paused = self.run_flow()
        self.assertEqual(paused["status"], "PAUSED")
        self.assertEqual(self.workers(), ["code", "code", "reasoning"])
        self.pause_third_test = False
        row = self.run_flow(resume=True)
        self.assertEqual(row["status"], "ACCEPTED")
        self.assertEqual(self.workers(), ["code", "code", "reasoning"])
        self.assertEqual(len(row["escalations"]), 1)

    def test_tampered_ledger_does_not_resume_worker(self):
        self.pause_third_test = True
        self.run_flow()
        row = flow.read_state(self.out)
        row["escalations"][0]["to"] = "code"
        flow.write_state(self.out, row)
        self.pause_third_test = False
        before = list(self.calls)
        with self.assertRaisesRegex(ValueError, "ESCALATION"):
            self.run_flow(resume=True)
        self.assertEqual(self.calls, before)

    def test_different_assertion_after_repair_does_not_escalate(self):
        (self.root / "second.py").write_text("def f(x):\n    return 0\n")
        (self.root / "tests/test_second.py").write_text(
            "import unittest, second\nclass T(unittest.TestCase):\n"
            "    def test_one(self): self.assertEqual(second.f(1), 2)\n"
            "    def test_two(self): self.assertEqual(second.f(2), 3)\n"
        )
        self.ids.remove("test_second.T.test_f")
        self.ids.extend(["test_second.T.test_one", "test_second.T.test_two"])
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_DIFFERENT_FAILURE")
        self.assertEqual(self.workers(), ["code", "code"])
        self.assertEqual(row["escalations"], [])

    def test_tampered_pending_scope_cannot_reopen_successful_file(self):
        self.pause_third_test = True
        self.run_flow()
        row = flow.read_state(self.out)
        row["pending"] = ["first.py"]
        flow.write_state(self.out, row)
        self.pause_third_test = False
        before = list(self.calls)
        with self.assertRaisesRegex(ValueError, "ESCALATION"):
            self.run_flow(resume=True)
        self.assertEqual(self.calls, before)

    def test_unresolved_reservation_on_resume_holds(self):
        self.pause_third_test = True
        self.run_flow()
        row = flow.read_state(self.out)
        row["routes"][-1]["resolved"] = {}
        flow.write_state(self.out, row)
        self.pause_third_test = False
        calls = list(self.calls)
        held = self.run_flow(resume=True)
        self.assertEqual(held["status"], "HOLD")
        self.assertEqual(held["reason"], "ESCALATION_UNCERTAIN_RESERVATION")
        self.assertEqual(self.calls, calls)

    def test_approved_external_requires_exact_receipt(self):
        self.policy["profiles"][1]["name"] = "codex"
        row = self.run_flow()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_MODEL_UNVERIFIED")
        self.assertEqual(self.workers(), ["code", "code", "codex"])
        self.assertEqual(len([x for x in self.approvals if x[0] == "send_workers"]), 1)
        self.assertEqual(row["spent"], 7)

    def test_external_approved_scope_and_exact_receipt_survive_resume(self):
        from ownerchef import codex_sol
        from ownerchef.real_document import canonical, digest
        from uuid import uuid4
        self.policy["profiles"][1]["name"] = "codex"
        original = self.model
        def synthetic(role, payload, selected):
            value = original(role, payload, selected)
            if selected != "codex":
                return value
            return value, {
                "model": codex_sol.MODEL,
                "input_sha256": digest(canonical(payload)),
                "stdout_sha256": "a" * 64,
                "output_sha256": digest(canonical(value)),
                "started_ns": 1,
                "ended_ns": 2,
                "thread_id": str(uuid4()),
                "usage": {"input_tokens": 7, "cached_input_tokens": 0, "output_tokens": 2},
            }
        self.model = synthetic
        self.pause_third_test = True
        self.assertEqual(self.run_flow()["status"], "PAUSED")
        self.pause_third_test = False
        row = self.run_flow(resume=True)
        self.assertEqual(row["status"], "ACCEPTED")
        self.assertEqual(self.workers(), ["code", "code", "codex"])
        sends = [info for stage, info in self.approvals if stage == "send_workers"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(set(sends[0]), {"second.py"})
        self.assertNotIn("first.py", sends[0])
        self.assertTrue(row["receipts"])

    def test_tampered_external_receipt_link_blocks_resume(self):
        from ownerchef import codex_sol
        from ownerchef.real_document import canonical, digest
        from uuid import uuid4
        self.policy["profiles"][1]["name"] = "codex"
        original = self.model
        def synthetic(role, payload, selected):
            value = original(role, payload, selected)
            if selected != "codex":
                return value
            return value, {
                "model": codex_sol.MODEL, "input_sha256": digest(canonical(payload)),
                "stdout_sha256": "a" * 64, "output_sha256": digest(canonical(value)),
                "started_ns": 1, "ended_ns": 2, "thread_id": str(uuid4()),
                "usage": {"input_tokens": 7, "cached_input_tokens": 0, "output_tokens": 2},
            }
        self.model = synthetic
        self.pause_third_test = True
        self.assertEqual(self.run_flow()["status"], "PAUSED")
        row = flow.read_state(self.out)
        row["routes"][-1]["resolved"]["second.py"]["receipt_sha256"] = "0"*64
        flow.write_state(self.out, row)
        self.pause_third_test = False
        calls = list(self.calls)
        with self.assertRaisesRegex(ValueError, "ESCALATION"):
            self.run_flow(resume=True)
        self.assertEqual(self.calls, calls)

    def test_policy_requires_unique_declared_grade_and_valid_flag(self):
        self.policy["profiles"][0]["quality"] = 3
        self.assertEqual(flow_tools.route(self.policy, 3)["name"], "code")
        invalid = self.policy | {"escalation": "true"}
        with self.assertRaisesRegex(ValueError, "routing budget"):
            flow_tools.route(invalid, 1)

class AdapterBoundary(unittest.TestCase):
    def setUp(self):
        from argparse import Namespace
        from unittest.mock import patch
        self.patch = patch
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = Namespace(
            state=root / "missing-state", root=root, backend="local",
            policy={"limit": 20, "escalation": True, "profiles": [
                {"name": "reasoning", "quality": 1, "price": 1},
                {"name": "codex", "quality": 2, "price": 3},
            ]},
        )

    def test_public_cli_missing_profile_fails_before_output(self):
        import sys
        root = self.args.root / "repo"
        root.mkdir()
        out = self.args.root / "output"
        policy = self.args.root / "routing.json"
        policy.write_text(json.dumps(self.args.policy))
        result = subprocess.run(
            [sys.executable, "-B", "blusil", "--state", str(self.args.state),
             "flow", "run", str(out), str(root), "--request", "correct f",
             "--routing", str(policy)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("ESCALATION_EXPLICIT_PROFILES_REQUIRED", result.stderr)
        self.assertFalse(out.exists())

    def test_distinct_local_profile_alias_denied_without_inference(self):
        from ownerchef import flow_cli
        self.args.policy["profiles"][1]["name"] = "code"
        model = self.args.root / "same-model"
        model.mkdir()
        cfg = {"fixture": "profiles"}
        with (
            self.patch.object(flow_cli.setup_wizard, "load_settings", return_value=cfg),
            self.patch.object(flow_cli.setup_wizard, "local_config_for",
                              return_value={"model": str(model), "python": "unused"}),
        ):
            with self.assertRaisesRegex(ValueError, "ESCALATION_PROFILE_ALIAS"):
                flow_cli.routing_binding(self.args)

    def test_codex_auth_is_lazy_and_settings_change_blocks_dispatch(self):
        from ownerchef import flow_cli
        from ownerchef.real_document import canonical, digest
        cfg = {"fixture": "profiles"}
        self.args.profile_binding = digest(canonical(cfg))
        with (
            self.patch.object(flow_cli.setup_wizard, "load_settings", return_value=cfg) as settings,
            self.patch.object(flow_cli.codex_sol, "CodexTransport") as transport,
            self.patch("ownerchef.model_connections.require_codex_profile", return_value="/unused/codex"),
            self.patch.object(flow_cli.sol, "_attempt") as attempt,
            self.patch.object(flow_cli.setup_wizard, "infer_for") as infer,
        ):
            invoke = flow_cli.adapter(self.args)
            transport.assert_not_called()
            infer.return_value.return_value = json.dumps({"calls": [{"tool": "project.replace",
                "arguments": {"path": "x.py", "before": "x", "after": "y"}}]})
            invoke("worker", {"path": "x.py"}, "reasoning")
            transport.assert_not_called()
            attempt.assert_not_called()
            settings.return_value = {"fixture": "changed"}
            with self.assertRaisesRegex(ValueError, "ESCALATION_PROFILE_CHANGED"):
                invoke("worker", {"path": "x.py"}, "codex")
            transport.assert_not_called()
            attempt.assert_not_called()

    def test_failed_authentication_never_reaches_external_attempt(self):
        from ownerchef import flow_cli
        from ownerchef.real_document import canonical, digest
        cfg = {"fixture": "profiles"}
        self.args.profile_binding = digest(canonical(cfg))
        with (
            self.patch.object(flow_cli.setup_wizard, "load_settings", return_value=cfg),
            self.patch.object(flow_cli.codex_sol, "CodexTransport") as transport,
            self.patch("ownerchef.model_connections.require_codex_profile", return_value="/unused/codex"),
            self.patch.object(flow_cli.sol, "_attempt") as attempt,
        ):
            transport.return_value.authenticate.side_effect = ValueError("AUTH_FAILED")
            invoke = flow_cli.adapter(self.args)
            with self.assertRaisesRegex(ValueError, "AUTH_FAILED"):
                invoke("worker", {"path": "x.py"}, "codex")
            attempt.assert_not_called()
