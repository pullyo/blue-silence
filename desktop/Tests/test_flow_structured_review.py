"""Offline tests using actual copy/unit test receipts, not model quality claims."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ownerchef import flow


class StructuredReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.out = self.root.parent / "run"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc.py").write_text("def f(x):\n    return 0\n")
        (self.root / "tests/test_f.py").write_text(
            "import unittest, calc\nclass T(unittest.TestCase):\n"
            "    def test_smoke(self): self.assertEqual(calc.f(3), 3)\n"
        )
        for cmd in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True)
        self.goal = "Implement absolute value for all integers.\nExpected result: calc.py::f(-3) = 3"
        self.edited = "return abs(x)"
        self.review = self.pass_review
        self.packets = []
        self.stages = []

    def evidence(
        self,
        packet,
        *,
        reason="The return expression implements integer absolute value.",
    ):
        part = packet["sources"][0]["ranges"][0]
        return dict(
            path="calc.py",
            first=part["first"],
            last=part["last"],
            quote=part["text"],
            reason=reason,
        )

    def pass_review(self, packet):
        return dict(
            candidate_sha256=packet["candidate_sha256"],
            review_sha256=packet["review_sha256"],
            verdict="PASS",
            findings=[self.evidence(packet)],
        )

    def fail_review(self, packet, actual=-3, expected=3):
        return dict(
            candidate_sha256=packet["candidate_sha256"],
            review_sha256=packet["review_sha256"],
            verdict="FAIL",
            reason_code="LOGIC_ERROR",
            findings=[
                self.evidence(
                    packet,
                    reason="The return expression would leave negative integer input negative.",
                )
            ],
            counterexample=dict(
                function="f", input=-3, expected=expected, actual=actual
            ),
        )

    def model(self, role, body):
        if role == "review":
            self.packets.append(body)
            return self.review(body)
        return dict(path=body["path"], before="return 0", after=self.edited)

    def go(self, **kwargs):
        def approve(stage, _info):
            self.stages.append(stage)
            return True

        return flow.run(
            self.root,
            self.out,
            self.goal,
            ["calc.py"],
            ["test_f.T.test_smoke"],
            model=self.model,
            approve=approve,
            structured_review=True,
            **kwargs,
        )

    def test_pass_has_explicit_bound_evidence_even_for_single_target(self):
        row = self.go()
        self.assertEqual(row["status"], "ACCEPTED")
        self.assertGreaterEqual(len(self.packets), 1)
        packet = self.packets[-1]
        self.assertEqual(packet["candidate_sha256"], row["candidate_sha256"])
        receipt = packet["verification"]["receipts"][-1]
        self.assertEqual(receipt["counts"]["passed"], 1)
        self.assertEqual(receipt["candidate_sha256"], row["candidate_sha256"])
        self.assertEqual(packet["verification"]["test_ids"], ["test_f.T.test_smoke"])
        self.assertEqual(row["reviews"][-1]["verdict"], "PASS")
        self.assertEqual(
            (self.root / "calc.py").read_text(), "def f(x):\n    return 0\n"
        )
        self.assertIn("accept", self.stages)

    def test_false_negative_counterexample_disagrees_with_candidate_so_hold(self):
        self.review = self.fail_review
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reviews"][-1]["verdict"], "HOLD")
        self.assertEqual(row["reviews"][-1]["reason"], "COUNTEREXAMPLE_UNVERIFIED")
        self.assertNotIn("accept", self.stages)

    def test_verified_counterexample_rejects_true_defect_despite_passed_smoke(self):
        self.edited = "return x"
        self.review = self.fail_review
        row = self.go()
        self.assertEqual(row["proofs"][-1]["passed"], 1)
        self.assertEqual(row["status"], "REJECTED")
        self.assertEqual(row["reviews"][-1]["verdict"], "FAIL")
        self.assertNotIn("accept", self.stages)

    def test_untrusted_expected_or_misbound_review_cannot_reject_or_pass(self):
        self.edited = "return x"
        self.review = lambda p: self.fail_review(p, expected=4)
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_malformed_legacy_label_holds_instead_of_autoapproval(self):
        self.review = lambda p: dict(
            candidate_sha256=p["candidate_sha256"], verdict="PASS"
        )
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_misbound_candidate_or_packet_holds(self):
        self.review = lambda p: self.pass_review(p) | dict(review_sha256="0" * 64)
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_missing_context_deliberate_hold(self):
        self.review = lambda p: dict(
            candidate_sha256=p["candidate_sha256"],
            review_sha256=p["review_sha256"],
            verdict="HOLD",
            missing_context="Necessary caller behavior not represented in supplied sources.",
        )
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_false_quote_holds(self):
        def fake(packet):
            row = self.pass_review(packet)
            row["findings"][0]["quote"] = "wrong candidate line"
            return row

        self.review = fake
        self.assertEqual(self.go()["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_cli_offers_opt_in(self):
        result = subprocess.run(
            [sys.executable, "-B", "blusil", "flow", "run", "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("--structured-review", result.stdout)

    def test_citation_of_signature_only_does_not_cover_changed_expression(self):
        def signature_only(packet):
            result = self.pass_review(packet)
            result["findings"][0].update(first=1, last=1, quote="def f(x):\n")
            return result

        self.review = signature_only
        self.assertEqual(self.go()["status"], "HOLD")
        self.assertNotIn("accept", self.stages)

    def test_receipt_for_other_candidate_cannot_prepare_review(self):
        from ownerchef import flow_review

        row = self.go()
        packet = self.packets[-1]
        proof = row["proofs"][-1] | dict(candidate_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "STRUCTURED_REVIEW_TEST_BINDING"):
            flow_review.prepare(
                {k: packet[k] for k in ("candidate_sha256", "changes")},
                self.goal,
                packet["focus"],
                {"calc.py": (self.root / "calc.py").read_bytes()},
                {"calc.py": (Path(row["artifact"]) / "calc.py").read_bytes()},
                [proof],
                ["test_f.T.test_smoke"],
                row["attempt"],
            )

    def test_cli_adapter_rejects_one_letter_and_binds_new_prompt(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        from ownerchef import flow_cli, flow_review

        args = SimpleNamespace(backend="local", state=self.out)
        seen = []

        def infer(_state, key):
            self.assertEqual(key, "reasoning")

            def answer(raw):
                seen.append(json.loads(raw)["specialist_request"])
                return "A"

            return answer

        with patch.object(flow_cli.setup_wizard, "infer_for", infer):
            invoke = flow_cli.adapter(args)
            self.assertEqual(
                invoke("review", dict(review_protocol=flow_review.VERSION)),
                (None, None),
            )
        self.assertIn("review_sha256", seen[0])
        self.assertIn("Never use a one-letter label", seen[0])

    def test_codex_transport_role_and_failure_hold_path_offline(self):
        from types import SimpleNamespace
        from unittest.mock import patch, Mock
        from ownerchef import flow_cli, flow_review, model_connections

        args = SimpleNamespace(backend="codex", state=self.out, root=self.root)
        transport = Mock()
        with (
            patch.object(
                model_connections, "require_codex_profile", return_value="/fake/codex"
            ),
            patch.object(flow_cli.codex_sol, "CodexTransport", return_value=transport),
            patch.object(
                flow_cli.sol,
                "_attempt",
                return_value=(None, None, "CODEX_RECEIPT_MISMATCH", False),
            ) as attempt,
        ):
            invoke = flow_cli.adapter(args)
            self.assertEqual(
                invoke("review", dict(review_protocol=flow_review.VERSION)),
                (None, None),
            )
            self.assertEqual(attempt.call_args.args[1], flow_review.ROLE)

    def test_counterexample_arithmetic_interpreter_has_no_fixture_or_code_execution(
        self,
    ):
        import ast
        from ownerchef.flow_review import _integer_result

        self.assertEqual(
            _integer_result(ast.parse("abs(x) % 10", mode="eval").body, -31), 1
        )
        self.assertEqual(
            _integer_result(ast.parse("(x > 0) - (x < 0)", mode="eval").body, -2), -1
        )
        self.assertEqual(
            _integer_result(ast.parse("x - x % 5", mode="eval").body, -2), -5
        )
        for source in ("x if x>0 else __import__('os')", "x ** 200", "x > 0", "x // 0"):
            with self.assertRaises(ValueError):
                _integer_result(ast.parse(source, mode="eval").body, 3)

    def test_model_pass_cannot_override_owner_contract_counterexample(self):
        self.edited = "return x"
        row = self.go()
        self.assertEqual(row["status"], "REJECTED")
        decision = row["reviews"][-1]
        self.assertEqual(decision["model_verdict"], "PASS")
        self.assertEqual(decision["verdict"], "FAIL")
        self.assertEqual(decision["reason"], "OWNER_CONTRACT_COUNTEREXAMPLE")
        self.assertEqual(
            decision["host_counterexamples"],
            [dict(path="calc.py", function="f", input=-3, expected=3, actual=-3)],
        )
        self.assertNotIn("accept", self.stages)

    def test_conflicting_executable_owner_contract_holds(self):
        self.goal += "\nExpected result: calc.py::f(-3) = 4"
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reviews"][-1]["reason"], "OWNER_CONTRACT_UNCHECKABLE")
        self.assertNotIn("accept", self.stages)

    def test_unrepresentable_explicit_contract_holds_even_on_model_pass(self):
        self.edited = "return int(abs(x))"
        row = self.go()
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reviews"][-1]["reason"], "OWNER_CONTRACT_UNCHECKABLE")
        self.assertNotIn("accept", self.stages)

    def test_codex_transport_uses_exact_structured_prompt_offline(self):
        import json
        from unittest.mock import patch
        from ownerchef import codex_sol, flow_review
        from ownerchef.real_document import canonical

        payloads = []
        events = [
            {
                "type": "thread.started",
                "thread_id": "01a2b663-96f6-76d1-96e0-b123e2fb2d1f",
            },
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {
                    "id": "item_0",
                    "type": "agent_message",
                    "text": "{}",
                    "phase": "final_answer",
                },
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 40,
                    "cached_input_tokens": 0,
                    "output_tokens": 2,
                },
            },
        ]

        def process(_args, **kwargs):
            payloads.append(kwargs["payload"])
            kwargs["timing"].extend([1, 2])
            raw = b"".join(json.dumps(event).encode() + b"\n" for event in events)
            kwargs["on_stdout"](raw)
            return 0, raw, b""

        packet = canonical(
            dict(
                review_protocol=flow_review.VERSION,
                candidate_sha256="0" * 64,
                review_sha256="1" * 64,
            )
        )
        with patch.object(codex_sol, "_process", side_effect=process):
            transport = codex_sol.CodexTransport("/usr/bin/true")
            transport(flow_review.ROLE, packet)
        self.assertEqual(payloads, [flow_review.PROMPT.encode() + b"\n\n" + packet])

    def test_structured_review_and_escalation_together(self):
        self.worker_profiles = []
        def model(role, body, profile):
            if role == "review":
                return self.pass_review(body)
            self.worker_profiles.append(profile)
            old = next(x for x in ("return 0", "return 1", "return 2") if x in body["source"])
            new = "return abs(x)" if profile == "reasoning" else (
                "return 1" if old == "return 0" else "return 2"
            )
            return dict(path=body["path"], before=old, after=new)
        self.model = model
        policy = dict(escalation=True, limit=30, profiles=[
            dict(name="code", quality=1, price=1),
            dict(name="reasoning", quality=2, price=3),
        ])
        row = self.go(policy=policy)
        self.assertEqual(row["status"], "ACCEPTED")
        self.assertEqual(self.worker_profiles, ["code", "code", "reasoning"])
        self.assertEqual(row["reviews"][-1]["verdict"], "PASS")
        review_routes = [r for r in row["routes"] if r["role"] == "review"]
        self.assertTrue(review_routes)
        self.assertTrue(all(r["resolved"]["review"]["outcome"] == "REVIEWED" for r in review_routes))

    def test_structured_review_budget_reserved_before_worker(self):
        calls = []
        def model(*args):
            calls.append(args)
            raise AssertionError("no dispatch")
        self.model = model
        policy = dict(escalation=True, limit=1, profiles=[
            dict(name="code", quality=1, price=1),
            dict(name="reasoning", quality=2, price=3),
        ])
        row = self.go(policy=policy)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "ESCALATION_INSUFFICIENT_PRICE_BUDGET")
        self.assertEqual(calls, [])
