"""Offline integration. Only test code authored in these fixtures executes."""
import json, os, subprocess, tempfile, time, unittest, sys, threading
from pathlib import Path
from unittest.mock import patch
import desktop as d
from ownerchef import codex_sol, project_cake


class Studio3(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name).resolve()
        self.root=self.base/"repo"
        self.out=self.base/"flow"
        self.root.mkdir()
        subprocess.run(["git","init","-q"],cwd=self.root,check=True)
        self.cfg=dict(worker="local", review="local",jobs=4,budget=16,root=str(self.root),request="fix function value",files=[])
        self.events=[]
        self.gates=[]
        self.calls=[]
        self.deny=""
        self.bad=False

    def put(self,name,text):
        p=self.root/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(text)
        subprocess.run(["git","add",name],cwd=self.root,check=True)

    def js(self,ext):
        self.cfg["files"]=["sum."+ext]
        self.put("sum."+ext,"export function value()"+(": number" if ext=="ts" else "")+" { return 0 }\n")
        self.put("sum.test."+ext, f"""import {{test}} from 'node:test'
import assert from 'node:assert/strict'
import {{value}} from './sum.{ext}'
test('value',()=>assert.equal(value(),1))
""")

    def py(self):
        for name in ["left","right"]:
            self.put(name+".py","def value():\n    return 0\n")
            self.put("tests/test_"+name+".py",f"import unittest,{name}\nclass Test(unittest.TestCase):\n    def test_value(self): self.assertEqual({name}.value(),1)\n")
        self.cfg["files"]=["left.py","right.py"]

    def approve(self,stage,info):
        self.gates.append((stage,info))
        return stage!=self.deny

    def model(self,role,body):
        self.calls.append((role,body))
        if role=="planner":
            return dict(tasks=[dict(path="left.py",goal="Return one",depends_on=[]),dict(path="right.py",goal="Match left",depends_on=["left.py"])])
        if role=="review":
            findings=[]
            for entry in body["sources"]:
                p=entry["ranges"][0]
                findings.append(dict(path=entry["path"],first=p["first"],last=p["last"],quote=p["text"],reason="Returns the expected integer for all inputs."))
            return dict(verdict="PASS",findings=findings,candidate_sha256=body["candidate_sha256"],review_sha256=body["review_sha256"])
        return dict(path=body["path"],before="return 2" if "return 2" in body["source"] else "return 0",after="return 2" if self.bad and role=="worker" and body["path"]=="left.py" else "return 1")

    def execute(self,resume=False):
        return d.run(self.cfg,self.out,self.model,self.approve,self.events.append,resume)

    def test_javascript(self):
        self.js("js")
        row=self.execute()
        self.assertEqual(row["status"],"ACCEPTED",row.get("reason"))
        self.assertTrue(d.apply(self.out,self.root,row["candidate_sha256"],self.approve))
        self.assertIn("return 1",(self.root/"sum.js").read_text())

    def test_typescript(self):
        self.js("ts")
        self.assertEqual(self.execute()["status"],"ACCEPTED")

    def test_empty_node_suite(self):
        self.js("js")
        self.put("sum.test.js","// empty\n")
        self.assertNotEqual(self.execute()["status"],"ACCEPTED")

    def test_node_skip(self):
        self.js("js")
        self.put("sum.test.js","import {test} from 'node:test';test.skip('skip',()=>{});\n")
        self.assertNotEqual(self.execute()["status"],"ACCEPTED")

    def test_semantic_plan_and_resume(self):
        self.py()
        self.cfg.update(planner="local",files=[])
        self.deny="send_workers"
        self.assertEqual(self.execute()["status"],"PAUSED")
        self.deny=""
        row=self.execute(True)
        self.assertEqual(row["status"],"ACCEPTED")
        self.assertEqual([k for k,b in self.calls].count("planner"),1)
        self.assertEqual(self.gates[0][0],"send_planner")
        self.assertEqual(row["contract"]["plan"]["waves"],[["left.py"],["right.py"]])
        self.assertEqual([b["subtask"] for k,b in self.calls if k=="worker"],["Return one","Match left"])
        self.assertEqual(row["calls"],len(self.calls))

    def test_plan_reject(self):
        self.py()
        self.cfg["planner"]="local"
        self.deny="send_planner"
        self.assertEqual(self.execute()["status"],"PAUSED")
        self.assertFalse(self.calls)

    def test_plan_out_of_scope(self):
        self.py()
        self.cfg.update(planner="local",files=["left.py"])
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(len(self.calls),1)

    def test_step_up_denied(self):
        self.py()
        self.cfg["stepUp"]=True
        self.bad=True
        self.deny="send_upgrade"
        self.assertEqual(self.execute()["status"],"PAUSED")
        self.assertEqual(self.gates[-1][0],"send_upgrade")
        self.assertNotIn("right.py",self.gates[-1][1]["details"])
        self.assertFalse(any(k=="upgrade" for k,b in self.calls))

    def test_stop_subprocess(self):
        mark=self.base/"halt"
        with patch.dict(os.environ,{"BLUSIL_STOP_FILE":str(mark)}):
            timer=threading.Timer(.2,mark.touch)
            timer.start()
            start=time.monotonic()
            with self.assertRaisesRegex(codex_sol.Failure,"CANCELLED"):
                codex_sol._process([sys.executable,"-c","import time;time.sleep(3)"],cwd=self.base,env={})
            self.assertLess(time.monotonic()-start,1.6)

    def test_upgrade_only_failed_path(self):
        from uuid import uuid4
        self.py()
        self.cfg["stepUp"]=True
        self.bad=True
        original=self.model
        def model(role,body):
            result=original(role,body)
            if role!="upgrade":
                return result
            return result, dict(model=codex_sol.MODEL,input_sha256=d.digest(d.canonical(body)),
                started_ns=1,ended_ns=2,thread_id=str(uuid4()),stdout_sha256="0"*64,output_sha256="1"*64,
                usage=dict(input_tokens=5,output_tokens=1,cached_input_tokens=0))
        self.model=model
        row=self.execute()
        self.assertEqual(row["status"],"ACCEPTED",row.get("reason"))
        self.assertEqual([p["path"] for role,p in self.calls if role=="upgrade"],["left.py"])
        self.assertEqual(row["calls"],4)
        self.assertEqual(row["usage"]["input_tokens"],5)

    def test_planner_cycle(self):
        self.py()
        self.cfg["planner"]="local"
        self.model=lambda *a:dict(tasks=[dict(path=x,goal="Fix",depends_on=[y]) for x,y in
            [("left.py","right.py"),("right.py","left.py")]])
        with self.assertRaisesRegex(ValueError,"CYCLE"):
            self.execute()
        self.assertFalse(self.out.exists())

    def test_step_up_budget(self):
        self.py()
        self.cfg.update(stepUp=True,budget=2)
        self.bad=True
        self.assertEqual(self.execute()["status"],"BUDGET")
        self.assertFalse(any(k=="upgrade" for k,b in self.calls))

    def test_runtime_error_never_transferred(self):
        self.py()
        self.put("tests/test_left.py","import unittest,left\nclass T(unittest.TestCase):\n    def test_f(self): raise RuntimeError('fixture setup failed')\n")
        self.cfg["stepUp"]=True
        self.deny="send_upgrade"
        self.assertEqual(self.execute()["status"],"HOLD")
        self.assertNotIn("send_upgrade",[stage for stage,_ in self.gates])

    def test_node_runtime_error_not_upgraded(self):
        self.js("js")
        self.put("sum.test.js","import {test} from 'node:test'; import {value} from './sum.js'; test('fixture',()=>{throw Error('setup')})\n")
        self.cfg["stepUp"]=True
        self.deny="send_upgrade"
        self.assertEqual(self.execute()["status"],"HOLD")
        self.assertNotIn("send_upgrade",[stage for stage,_ in self.gates])

    def test_node_assertion_routes_to_upgrade(self):
        self.js("ts")
        self.cfg["stepUp"]=True
        self.deny="send_upgrade"
        self.model=lambda role,body:dict(path=body["path"],before="return 0",after="return 2")
        self.assertEqual(self.execute()["status"],"PAUSED")
        self.assertEqual(self.gates[-1][0],"send_upgrade")

    def test_stop_group(self):
        mark=self.base/"halt"
        pidfile=self.base/"child"
        def interrupt():
            for _ in range(80):
                if pidfile.exists(): break
                time.sleep(.01)
            mark.touch()
        with patch.dict(os.environ,{"BLUSIL_STOP_FILE":str(mark)}):
            thread=threading.Thread(target=interrupt)
            thread.start()
            code=("import sys,time,subprocess; p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(5)']);"
                  "open('child','w').write(str(p.pid)); time.sleep(5)")
            try:
                with self.assertRaisesRegex(codex_sol.Failure,"CANCELLED"):
                    codex_sol._process([sys.executable,"-c",code],cwd=self.base,env={})
            finally:
                thread.join()
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pidfile.read_text()),0)

    def test_node_skipped_target_rejected(self):
        self.js("js")
        self.cfg["files"]=["sum.test.js"]
        with self.assertRaises(ValueError):
            self.execute()
        self.assertFalse(self.calls)

    def test_long_node_source_uses_bounded_context(self):
        self.js("js")
        self.put("sum.js","// header\n"*600+"export function value() { return 0 }\n")
        row=self.execute()
        self.assertEqual(row["status"],"ACCEPTED")
        packet=next(b for role,b in self.calls if role=="worker")
        self.assertLessEqual(len(packet["source"].encode()),4096)
        self.assertIn("return 0",packet["source"])

    def test_stop_job_during_worker(self):
        self.py()
        mark=self.base/"halt"
        def slow(role,body):
            threading.Timer(.15,mark.touch).start()
            codex_sol._process([sys.executable,"-c","import time;time.sleep(4)"],cwd=self.base,env={})
            raise AssertionError("did not stop")
        self.model=slow
        with patch.dict(os.environ,{"BLUSIL_STOP_FILE":str(mark)}):
            self.assertEqual(self.execute()["status"],"CANCELLED")
        self.assertFalse(any(k=="copy" for k,b in self.gates))
        self.assertFalse(list(self.out.glob("trial-*")))
