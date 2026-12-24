import unittest
from test_logo import start_pty
import test_document_execution


class RouteVisualTests(unittest.TestCase):
    def test_wide_console_draws_actual_fork_and_join(self):
        out = start_pty(columns=144, rows=36, banner="", commands=b"/demo\n/exit\n").decode()
        self.assertIn("TASK ROUTE", out)
        self.assertIn("┬", out)
        self.assertIn("통합 요약", out)
        self.assertIn("독립 검수", out)
        self.assertIn("VERIFIED", out)
        self.assertIn("\x1b[r", out)
        self.assertNotIn("28%", out)

    def test_document_rows_are_bounded_and_never_claim_pending_evidence(self):
        from ownerchef.visual.route import document_rows, width_of
        state = {"id":"doc-test", "status":"WAITING_APPROVAL", "consumed":False,
                 "source_name":"가정통신문.hwpx", "source_sha256":"a"*64,
                 "skill":{"name":"hwpx-edit"}, "approval":"NEVER_PRINT",
                 "cards":[{"id":"edit-1","status":"QUEUED","tool":"document.replace",
                           "change":{"after":"교사 인터뷰 계획\x1b[2J"}}],
                 "verification":None}
        for cols in (34, 88, 144):
            lines = document_rows(state, cols)
            display = "\n".join(lines)
            self.assertTrue(all(width_of(line) < cols for line in lines))
            self.assertNotIn("NEVER_PRINT", display)
            self.assertNotIn("\x1b", display)
            self.assertNotIn("✓", display)
            self.assertIn("WAITING_APPROVAL", display)
            self.assertIn("pending", display)

    def test_document_completion_uses_real_receipt_only(self):
        from ownerchef.visual.route import document_rows
        state = {"id":"doc-test", "status":"VERIFIED_STRUCTURE", "consumed":True,
                 "cards":[{"id":"edit-1","status":"VERIFIED", "tool":"document.replace", "change":{}}],
                 "verification":None}
        self.assertNotIn("✓ VERIFIED_STRUCTURE", "\n".join(document_rows(state, 144)))
        state["verification"] = {"status":"VERIFIED_STRUCTURE","original_preserved":True,
                                 "visual_verification":False,"output_sha256":"c"*64,"verified_matches":1}
        output = "\n".join(document_rows(state, 144))
        self.assertIn("✓ VERIFIED_STRUCTURE", output)
        self.assertIn("visual: not verified", output)


class DocumentRouteEvents(unittest.TestCase):
    # Exercise the genuine document controller: a durable event reflects only
    # the corresponding committed state, including pause/resume and verification.
    def test_route_events_reflect_actual_durable_state(self):
        fixture = test_document_execution.DocumentExecutionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        events = []
        fixture.ctl.progress = lambda kind, payload: events.append((kind, payload))
        job = fixture.create()
        done = fixture.ctl.run(job["id"], job["approval"], one_batch=True)
        self.assertEqual(done["status"], "PAUSED")
        fixture.ctl.resume(job["id"])
        states = [(phase, data) for kind, (phase, data) in
                  [(kind, payload) for kind, payload in events if kind == "document_state"]]
        self.assertTrue(states)
        self.assertTrue(any(s["consumed"] and sum(c["status"]=="RUNNING" for c in s["cards"])==2 for _,s in states))
        self.assertTrue(any(phase=="INTEGRATING" for phase,_ in states))
        self.assertTrue(any(phase=="VERIFYING" for phase,_ in states))
        self.assertTrue(all("approval" not in s for _,s in states))
