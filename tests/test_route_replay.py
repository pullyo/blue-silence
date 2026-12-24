import unittest


class RouteReplayTests(unittest.TestCase):
    def test_fast_run_retains_real_states_without_sleeping(self):
        from ownerchef.visual.replay import ReviewTimeline
        r = ReviewTimeline("start")
        cards = [{"id":"storage","goal":"fixture","requires":[]},
                 {"id":"screen","goal":"fixture","requires":[]}]
        r.event("plan",(cards,[]))
        r.event("batch",["storage","screen"])
        r.event("card",("storage","PROPOSED"))
        r.event("card",("screen","PROPOSED"))
        r.event("verify",None)
        r.finish({"status":"VERIFIED","verification":{"verifier":"test"}})
        frames = r.frames
        self.assertTrue(r.fast)
        self.assertEqual([x["phase"] for x in r.auto_frames()],["PLAN","BATCH","VERIFY","RESULT"])
        self.assertEqual(frames[1]["states"],{"storage":"작업 중","screen":"작업 중"})
        self.assertIn("pending", "\n".join(r.render(frames[1],144,False)))
        self.assertIn("VERIFIED", "\n".join(r.render(frames[-1],144,False)))

    def test_document_replay_contains_no_approval_token_and_no_false_success(self):
        from ownerchef.visual.replay import ReviewTimeline
        r=ReviewTimeline("document")
        s={"id":"doc-fixture","mode":"REAL_HWPX","status":"RUNNING","approval":"SECRET",
           "consumed":True,"cards":[{"id":"edit-1","status":"RUNNING","intent":{"approval_id":"SECRET"}}]}
        r.event("document_state",("RUNNING",s))
        r.finish(s | {"status":"BLOCKED","reason":"STALE_OBSERVATION","verification":None})
        self.assertNotIn("SECRET",str(r.frames))
        rows="\n".join(r.render(r.frames[-1],144,False))
        self.assertIn("BLOCKED",rows)
        self.assertNotIn("✓ VERIFIED_STRUCTURE",rows)

    def test_explicit_review_is_available_in_console(self):
        from ownerchef.console import COMMANDS
        self.assertIn("/replay", COMMANDS)
        self.assertIn("/timeline", COMMANDS)

    def test_status_does_not_replace_last_completed_record(self):
        from ownerchef.visual.loading import LoadingMotion
        m=LoadingMotion()
        with m.running("start"):
            m.event("plan",([{"id":"storage","goal":"demo"}],[]))
            m.finish({"status":"VERIFIED","verification":{"verifier":"test"}})
        saved=m.review
        with m.running("status"):
            m.finish({"status":"BLOCKED"})
        self.assertIs(m.review,saved)
        self.assertEqual(m.review.frames[-1]["final"],"검수 통과")
