import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_cli import card
from ownerchef import chef, verifier, worker
from ownerchef.controller import Controller
from ownerchef.orchestration import Traces
from ownerchef.process import fixture_call, minimal_env
from ownerchef.store import connect, state_root


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spec = Path(tmp.name) / "spec.json"
        self.root = state_root(Path(tmp.name) / "state")
        cm = connect(self.root)
        self.db = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.controller = Controller(self.db, self.root)

    def start(self, data):
        self.spec.write_text(json.dumps(data))
        return self.controller.start(self.spec)

    def test_wake_only_after_changed_inputs(self):
        with patch.object(chef, "ready_cards", wraps=chef.ready_cards) as planner:
            self.start(card())
            count = planner.call_count
            self.assertGreater(count, 0)
            self.controller.status("a")
            self.controller.resume("a")
            self.controller.start(self.spec)
            self.assertEqual(planner.call_count, count)

    def test_facts_deduplicated_and_edges_anchored_across_jobs(self):
        for id in ("a", "b"):
            self.start(card(id))
            self.assertEqual(self.controller.verify(id)["status"], "VERIFIED")
        facts = self.db.execute("SELECT * FROM asset_facts").fetchall()
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["content_sha256"], hashlib.sha256(b"ready\n").hexdigest())
        edges = self.db.execute("SELECT job,card_id,asset_id FROM progress_graph "
                                "WHERE relation='derived_from' AND asset_id IS NOT NULL").fetchall()
        self.assertEqual({tuple(row) for row in edges}, {
            ("a", "a", facts[0]["asset_id"]), ("b", "b", facts[0]["asset_id"])})

    def test_fact_summaries_describe_fixture_without_exposing_file_contents(self):
        raw = "private fixture text"
        from ownerchef.orchestration import fact
        self.start(card(fixture="repair"))
        with self.db:
            fact(self.db, "a", "a", 1, "storage.txt", raw)
        summaries = {r["content_sha256"]: (r["symbol"], r["summary"])
                     for r in self.db.execute("SELECT * FROM asset_facts")}
        self.assertEqual(summaries[hashlib.sha256(b"wrong\n").hexdigest()],
                         (None, "Fixture text does not meet the ready contract"))
        self.assertEqual(summaries[hashlib.sha256(raw.encode()).hexdigest()],
                         (None, "Fixture text does not meet the ready contract"))
        self.assertNotIn(raw, str(summaries))
        self.controller.verify("a")
        self.assertEqual(self.controller.verify("a")["status"], "VERIFIED")
        hashes = [r[0] for r in self.db.execute(
            "SELECT a.content_sha256 FROM asset_facts a JOIN progress_graph g "
            "ON a.asset_id=g.asset_id WHERE g.job='a' AND g.relation='proves'"
        )]
        self.assertEqual(hashes, [hashlib.sha256(b"ready\n").hexdigest()])

    def test_rotations_and_mock_failover(self):
        chain = ["A", "B"]
        chain_cards = [card("a"), card("b", requires=["a"]), card("c", requires=["b"]),
                       card("d", requires=["c"])]
        result = self.start(dict(id="rotate", cards=chain_cards, provider_chain=chain, rotate=True))
        self.assertEqual([a["provider"] for a in result["attempt_log"]], ["A","B","A","B"])
        received = []
        def routed(*a, provider, **kw):
            received.append((provider, a[7]))
            if provider == "A":
                return dict(outcome="PROVIDER_UNAVAILABLE", failure_kind="429",
                            reason="mock rate limit", calls=0, tokens=0)
            return worker.run(*a, provider=provider, **kw)
        self.controller = Controller(self.db, self.root, run_worker=routed)
        result = self.start(dict(id="fallback", cards=chain_cards[:2], provider_chain=chain))
        self.assertEqual(result["status"], "READY_TO_VERIFY")
        self.assertEqual([a["provider"] for a in result["attempt_log"]], ["A","B","B"])
        self.assertIn("mock rate limit", received[1][1]["traces"][0]["text"])
        self.assertEqual(received[1][1]["traces"][0]["trust"], "untrusted")
        traces = Traces(self.db, "fallback")
        matches = traces.search_traces("rate limit", 2)
        self.assertEqual(len(matches), 1)
        excerpt = traces.get_trace_excerpt(matches[0]["trace_id"], (1, 2))
        self.assertEqual(excerpt["trust"], "untrusted")
        self.assertIn("mock rate limit", excerpt["text"])
        self.assertEqual(Traces(self.db, "rotate").search_traces("rate limit", 2), [])
        self.assertIsNone(Traces(self.db, "rotate").get_trace_excerpt(matches[0]["trace_id"], (1,2)))

    def test_success_requires_complete_runner_result(self):
        ready = self.start(card())
        with patch.object(verifier, "run", return_value={"snapshot_hash":ready["snapshot_hash"],
                                                        "exit_code":0}):
            result = self.controller.verify("a")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIsNone(result["verification"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM checks").fetchone()[0], 0)

    def test_worker_and_verifier_environment_is_allowlisted(self):
        dirty = {"BLUE_API_KEY":"redacted", "BLUE_TOKEN":"redacted",
                 "X_SECRET":"redacted", "X_PASSWORD":"redacted", "AWS_ACCESS_KEY_ID":"redacted"}
        with patch.dict(os.environ, dirty):
            self.assertTrue(set(dirty).isdisjoint(minimal_env()))
            # Scope the assertion through a real worker subprocess without printing values.
            receipt = fixture_call("environment", {"names":list(dirty)}, cwd=self.root, timeout=5)
        self.assertEqual(receipt[0], 0)
        self.assertEqual(receipt[1]["present"], [])

    def test_all_excluded_no_polling_then_resume(self):
        def unavailable(*a, provider, **kw):
            return dict(outcome="PROVIDER_UNAVAILABLE", failure_kind="provider_budget",
                        calls=0, tokens=0)
        self.controller = Controller(self.db, self.root, run_worker=unavailable)
        initial = self.start(dict(id="cool", cards=[card(max_attempts=4)],
                                  provider_chain=["A","B"], rotate=True))
        self.assertEqual(initial["status"], "RUNNING")
        self.assertEqual(initial["attempts"], 2)
        for _ in range(2):
            again = self.controller.resume("cool")
            self.assertEqual(again["planner_wakes"], initial["planner_wakes"])
            self.assertEqual(again["attempts"], initial["attempts"])
        with self.db:
            self.db.execute("UPDATE provider_exclusions SET until=0 WHERE job='cool'")
        self.controller = Controller(self.db, self.root)
        ready = self.controller.resume("cool")
        self.assertEqual(ready["status"], "READY_TO_VERIFY")
        self.assertEqual(ready["attempts"], 3)
        result = self.controller.verify("cool")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["verification"]["diff_summary"], ["storage.txt"])
        self.assertEqual(result["verification"]["runner"], "fixed-python-fixture/v1")

    def test_real_fixture_rejection_trace_is_bounded(self):
        result = self.start(card(fixture="bad-edit",target=".git"))
        self.assertEqual(result["status"], "REJECTED")
        traces = Traces(self.db, "a")
        hit = traces.search_traces("metadata is protected", 1)[0]
        with self.assertRaises(ValueError):
            traces.get_trace_excerpt(hit["trace_id"], (1,100))
        cut = traces.get_trace_excerpt(hit["trace_id"], (2,2))
        self.assertEqual(cut["text"], "worktree metadata is protected")
