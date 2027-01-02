import unittest
import tempfile
import subprocess
from pathlib import Path
import desktop as d


class StudioTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.base = Path(space.name).resolve()
        self.root = self.base / "repo"
        self.out = self.base / "flow"
        (self.root / "tests").mkdir(parents=True)
        paths = [f"m{n}.py" for n in range(8)]
        for n, path in enumerate(paths):
            (self.root / path).write_text("def f():\n    return 0\n")
            (self.root / f"tests/test_m{n}.py").write_text(
                f"import unittest, m{n}\nclass Test(unittest.TestCase):\n    def test_f(self): self.assertEqual(m{n}.f(), 1)\n")
        for args in (["init","-q"], ["add","."]):
            subprocess.run(["git",*args],cwd=self.root,check=True)
        self.data = dict(root=str(self.root),request="fix all returns",files=paths,worker="local",review="local",jobs=8,budget=32)
        self.stages=[]
        self.events=[]

    def fake(self,role,body):
        if role=="review":
            findings=[]
            for entry in body["sources"]:
                p=entry["ranges"][0]
                findings.append(dict(path=entry["path"],first=p["first"],last=p["last"],quote=p["text"],reason="The tested function correctly returns one."))
            return dict(verdict="PASS",findings=findings,candidate_sha256=body["candidate_sha256"],review_sha256=body["review_sha256"])
        return dict(path=body["path"],before="return 0",after="return 1")

    def execute(self,resume=False,deny=None):
        def approve(stage,info):
            self.stages.append(stage)
            return stage!=deny
        return d.run(self.data,self.out,self.fake,approve,self.events.append,resume)

    def test_pause_resume_recheck_and_apply(self):
        self.assertEqual(self.execute(deny="send_workers")["status"],"PAUSED")
        self.assertFalse(self.events)
        row=self.execute(True)
        self.assertEqual(row["status"],"ACCEPTED",row.get("reason"))
        self.assertEqual(row["contract"]["concurrency"],8)
        self.assertEqual(row["proofs"][-1]["passed"],8)
        self.assertTrue(row["reviews"][-1]["accepted"])
        self.assertTrue({"copy","test","send_review","accept"}.issubset(self.stages))
        self.assertEqual(len([e for e in self.events if e["event"]=="started" and e["role"]=="worker"]),8)
        tag=row["candidate_sha256"]
        self.assertFalse(d.apply(self.out,self.root,tag,lambda *a:False))
        self.assertIn("return 0",(self.root/"m2.py").read_text())
        with self.assertRaises(ValueError):
            d.apply(self.out,self.root,"other",lambda *a:True)
        self.assertTrue(d.apply(self.out,self.root,tag,lambda *a:True))
        self.assertIn("return 1",(self.root/"m2.py").read_text())
        with self.assertRaises(ValueError):
            d.apply(self.out,self.root,tag,lambda *a:True)

    def test_changed_original(self):
        row=self.execute()
        self.assertEqual(row["status"],"ACCEPTED")
        def change(*_):
            (self.root/"m0.py").write_text("# concurrent edit\n")
            return True
        with self.assertRaises(ValueError):
            d.apply(self.out,self.root,row["candidate_sha256"],change)
        self.assertEqual((self.root/"m0.py").read_text(),"# concurrent edit\n")

    def test_memory_is_project_scoped(self):
        self.data["memory"]=True
        self.out=self.base/"jobs/first/flow"
        self.out.parent.mkdir(parents=True)
        row=self.execute()
        self.assertTrue(row["contract"]["memory"])
        self.out=self.base/"jobs/second/flow"
        self.out.parent.mkdir()
        next_run=self.execute(deny="plan")
        self.assertTrue(next_run["contract"]["prior_run"]["previously_accepted"])

    def test_no_codex_approval_from_fake_result(self):
        self.data["review"]="codex"
        self.assertEqual(self.execute()["status"],"HOLD")

    def test_recover_unfinished_only_when_idle(self):
        import fcntl
        row=self.execute(deny="plan")
        row["status"]="RUNNING"
        d.flow.write_state(self.out,row)
        with (self.out/"lock").open("a") as handle:
            fcntl.flock(handle,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                d.recover(self.out)
        self.assertEqual(d.recover(self.out)["status"],"INTERRUPTED")
        self.assertEqual(d.flow.read_state(self.out)["status"],"RUNNING")

    def test_original_survives_sabotaged_copy(self):
        row=self.execute()
        def drift(*_):
            (Path(row["artifact"])/"m1.py").write_text("# modified\n")
            return True
        with self.assertRaises(ValueError):
            d.apply(self.out,self.root,row["candidate_sha256"],drift)
        self.assertIn("return 0",(self.root/"m1.py").read_text())
