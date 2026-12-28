import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from ownerchef.contracts import canonical, digest
from ownerchef.store import connect, locked, state_root
from ownerchef.workbench import main, overview, render


class TestWorkbench(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = state_root(Path(self.temp.name) / "state")
        with locked(self.root), connect(self.root):
            pass

    def _add(self):
        spec = {"id": "demo", "cards": [{"id": "first"}, {"id": "second"}]}
        with locked(self.root), connect(self.root) as db, db:
            db.execute("INSERT INTO jobs(id,spec,spec_hash,status,reason,tree,done) VALUES(?,?,?,?,?,?,?)",
                       ("demo", canonical(spec), digest(spec), "WAITING_APPROVAL",
                        "exact-call approval required", "{}", '["first"]'))
            db.execute("INSERT INTO exact_approvals(id,job,card,arguments,args_sha256,observation_id,base_state_hash) "
                       "VALUES(?,?,?,?,?,?,?)", ("private-token", "demo", "second", "private-arguments", "a", "b", "c"))
            db.execute("INSERT INTO notification_leases VALUES(?,?,?,?)",
                       ("private-token", "demo", "PENDING", time.time() + 600))
            db.execute("INSERT INTO document_jobs(id,plan,status,reason,approval,expires_at) VALUES(?,?,?,?,?,?)",
                       ("doc-1", "private-plan", "WAITING_APPROVAL", "/private/secret", "private-doc", time.time() - 1))
            db.execute("INSERT INTO document_cards(job,ordinal,status) VALUES(?,?,?)", ("doc-1", 0, "QUEUED"))
            db.execute("INSERT INTO agent_jobs(id,plan,plan_sha256,approval,expires_at,status) VALUES(?,?,?,?,?,?)",
                       ("agent-1", "private-plan", "seal", "private-agent", time.time() + 600, "RUNNING"))
            db.execute("INSERT INTO agent_steps(job,ordinal,status) VALUES(?,?,?)", ("agent-1", 0, "RUNNING"))
            db.execute("INSERT INTO project_jobs(id,plan,seal,approval,expires,status,test_approval,test_expires) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       ("project-1", "private-plan", "seal", "private-project", 0, "VERIFIED_COPY",
                        "private-test", time.time() + 600))
            db.execute("INSERT INTO mcp_calls(id,plan,approval,expires_at,status,reason) VALUES(?,?,?,?,?,?)",
                       ("mcp-1", "private-plan", "private-mcp", 0, "BLOCKED", "MCP_CALL_FAILED"))

    def _snapshot(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}

    def test_all_types_render_without_credentials_or_mutation(self):
        self._add()
        before = self._snapshot()
        data = overview(self.root)
        self.assertEqual(len(data["jobs"]), 5)
        screen = render(data)
        self.assertIn("BLUSIL / WORKBENCH", screen)
        self.assertIn("first: PREPARED", screen)
        self.assertIn("second: NOT_PREPARED", screen)
        self.assertIn("approval: pending (recorded)", screen)
        self.assertIn("approval: expired (recorded)", screen)
        self.assertIn("approval: test pending (recorded)", screen)
        self.assertIn("current activity unknown", screen)
        self.assertIn("MCP_CALL_FAILED", screen)
        self.assertIn("potentially sensitive", screen)
        self.assertNotIn("private-", screen)
        self.assertNotIn("/private/", screen)
        self.assertNotIn("private-", json.dumps(data))
        self.assertEqual(before, self._snapshot())

    def test_empty_and_filter(self):
        self.assertIn("No stored jobs", render(overview(self.root)))
        self._add()
        self.assertEqual([j["id"] for j in overview(self.root, "agent-1")["jobs"]], ["agent-1"])
        with self.assertRaises(ValueError):
            overview(self.root, "not-found")

    def test_busy_or_uncheckpointed_fails_closed(self):
        with locked(self.root):
            with self.assertRaises(ValueError):
                overview(self.root)
        wal = self.root / "chef.sqlite3-wal"
        wal.write_bytes(b"unfinished")
        with self.assertRaises(ValueError):
            overview(self.root)
        self.assertEqual(wal.read_bytes(), b"unfinished")

    def test_invalid_contract_generic_error_and_no_mutation(self):
        self._add()
        with locked(self.root), connect(self.root) as db, db:
            db.execute("UPDATE jobs SET spec=? WHERE id='demo'", ('{"secret":"do not print"}',))
        before = self._snapshot()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--state", str(self.root)])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Workbench unavailable", err.getvalue())
        self.assertNotIn("secret", err.getvalue())
        self.assertEqual(before, self._snapshot())

    def test_missing_state_does_not_create(self):
        missing = Path(self.temp.name) / "nonexistent"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--state", str(missing)]), 2)
        self.assertFalse(missing.exists())

    def test_unreceipted_attempt_not_replayed(self):
        self._add()
        with locked(self.root), connect(self.root) as db, db:
            db.execute("INSERT INTO attempts(job,card,n,key,intent) VALUES(?,?,?,?,?)",
                       ("demo", "second", 1, "key", "{}"))
        before = self._snapshot()
        data = overview(self.root, "demo")["jobs"][0]
        self.assertIn("unreceipted attempt", data["warning"])
        self.assertEqual(data["tickets"][1]["attempts"], 1)
        self.assertEqual(before, self._snapshot())

    def test_launcher_workbench_read_only(self):
        self._add()
        before = self._snapshot()
        launcher = Path(__file__).resolve().parents[1] / "blusil"
        result = subprocess.run([str(launcher), "--state", str(self.root), "workbench", "demo"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("BLUSIL / WORKBENCH", result.stdout)
        self.assertIn("WAITING_APPROVAL", result.stdout)
        self.assertNotIn("private-token", result.stdout)
        self.assertEqual(before, self._snapshot())
