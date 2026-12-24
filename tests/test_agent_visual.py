"""Agent presentation must reflect receipts, never fabricate progress."""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from ownerchef.visual.loading import LoadingMotion
from ownerchef.visual.replay import ReviewTimeline


def snapshot(status="RUNNING", first="VERIFIED", second="RUNNING"):
    return {"id":"agent-test", "status":status, "request":"텍스트 검사",
            "consumed":True, "approval":"PRIVATE_TOKEN", "steps":[
                {"id":"call-1","tool":"mcp.builtin.text.stats","status":first,
                 "arguments":{"text":"PRIVATE_ARGUMENT"},
                 "receipt":{"agent_independent_verification":True,
                            "result":{"structuredContent":{"characters":6,"utf8_bytes":16,"words":2}}}},
                {"id":"call-2","tool":"mcp.builtin.text.sha256","status":second,
                 "receipt":None}], "verification":None}


class AgentVisualTests(unittest.TestCase):
    def test_readable_rows_and_independent_verification(self):
        from ownerchef.visual.route import agent_rows
        rows="\n".join(agent_rows(snapshot(),80,tick=2))
        self.assertIn("글자 수 계산",rows)
        self.assertIn("6자",rows)
        self.assertIn("SHA-256 계산",rows)
        self.assertIn("1/2",rows)
        self.assertNotIn("✓ 독립 검수",rows)
        self.assertNotIn("PRIVATE",rows)

    def test_blocked_and_unverified_are_not_success(self):
        from ownerchef.visual.route import agent_rows
        for state in ("BLOCKED","COMPLETED_UNVERIFIED","COMPLETED_READ_ONLY"):
            d=snapshot(state,"VERIFIED","COMPLETED_UNVERIFIED")
            rows="\n".join(agent_rows(d,80))
            self.assertIn(state,rows)
            self.assertNotIn("✓ 독립 검수",rows)

    def test_replay_tracks_real_agent_events_and_excludes_raw_data(self):
        r=ReviewTimeline("agent")
        r.event("agent_state",("TOOL_RUNNING",snapshot()))
        r.event("agent_state",("TOOL_RECEIPT",snapshot(second="VERIFIED")))
        r.finish(snapshot("VERIFIED",second="VERIFIED"))
        self.assertEqual([f["phase"] for f in r.auto_frames()],
                         ["TOOL_RUNNING","TOOL_RECEIPT","RESULT"])
        self.assertNotIn("PRIVATE",str(r.frames))
        rows="\n".join(r.render(r.frames[0],80,False))
        self.assertIn("SHA-256 계산",rows)
        self.assertNotIn("✓ 독립 검수",rows)

    def test_motion_records_agent_when_redirected(self):
        m=LoadingMotion()
        with redirect_stdout(io.StringIO()),m.running("agent"):
            m.event("agent_state",("TOOL_RUNNING",snapshot()))
            m.finish(snapshot("BLOCKED",second="BLOCKED"))
        self.assertIsNotNone(m.review)
        self.assertIn("BLOCKED","\n".join(m.review.render(m.review.frames[-1],80,False)))

    def test_narrow_and_control_characters(self):
        from ownerchef.visual.route import agent_rows,width_of
        d=snapshot()
        d["steps"][1]["tool"]="external\x1b[2J\n"+"가"*100
        rows=agent_rows(d,34)
        self.assertTrue(all(width_of(row)<=33 for row in rows))
        self.assertTrue(all("\x1b" not in row and "\n" not in row for row in rows))

    def test_document_child_counts_are_not_parent_verification(self):
        from ownerchef.visual.route import agent_rows
        d=snapshot()
        d["steps"][1]["tool"]="document.replace"
        child={"status":"VERIFYING","cards":[{"status":"VERIFIED"},{"status":"RUNNING"}]}
        rows="\n".join(agent_rows(d,80,document=child))
        self.assertIn("문서 카드",rows)
        self.assertNotIn("✓ 독립 검수",rows)
