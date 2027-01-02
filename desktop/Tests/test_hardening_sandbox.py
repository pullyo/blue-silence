"""Local synthetic tests of optional macOS sandbox: no external connections."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ownerchef import next_verify_sandbox as sandbox


@unittest.skipUnless(sandbox.available() and shutil.which("node"), "macOS sandbox and Node required")
class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.outer = Path(tmp.name).resolve()
        self.private = self.outer / "private"
        self.private.mkdir(mode=0o700)
        self.stage = self.private / "stage"
        self.stage.mkdir()
        self.secret = self.outer / "sample-secret"
        self.secret.write_text("synthetic-secret")
        self.node = Path(shutil.which("node")).resolve()

    def run_node(self, *args):
        cmd = sandbox.command([str(self.node), *args], self.stage, self.private, self.node)
        proc = subprocess.run(cmd, cwd=self.stage, env={"PATH": os.defpath, "HOME": str(self.private),
            "TMPDIR": str(self.private), "LANG": "en_US.UTF-8"},
            capture_output=True, text=True, timeout=20)
        if "sandbox_apply: Operation not permitted" in proc.stderr:
            self.skipTest("outer test sandbox cannot apply nested Seatbelt profile")
        return proc

    def test_no_profile_widening_or_fallback(self):
        with patch.object(sandbox, "available", return_value=False):
            with self.assertRaisesRegex(ValueError, "SANDBOX_UNAVAILABLE"):
                sandbox.command([str(self.node), "--version"], self.stage, self.private, self.node)
        with self.assertRaisesRegex(ValueError, "SANDBOX_NODE_INVALID"):
            sandbox.command(["/bin/sh", "-c", "true"], self.stage, self.private, self.node)
        self.private.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "SANDBOX_PRIVATE_TEMP_REQUIRED"):
            sandbox.command([str(self.node), "--version"], self.stage, self.private, self.node)

    def test_inside_write_outside_read_write_and_symlink_denied(self):
        (self.stage / "outside-link").symlink_to(self.secret)
        script = """
const fs=require('node:fs'); const [secret, stage, tmp]=process.argv.slice(1);
const failed=(f)=>{try{f();return false}catch(e){return ['EPERM','EACCES'].includes(e.code)}};
fs.writeFileSync(stage+'/ok','ok');fs.writeFileSync(tmp+'/tmp-ok','ok');
console.log(JSON.stringify({read:failed(()=>fs.readFileSync(secret)),write:failed(()=>fs.writeFileSync(secret,'bad')),
link:failed(()=>fs.readFileSync(stage+'/outside-link')),linkWrite:failed(()=>fs.writeFileSync(stage+'/outside-link','bad'))}));
"""
        result = self.run_node("-e", script, str(self.secret), str(self.stage), str(self.private))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(read=True, write=True, link=True, linkWrite=True))
        self.assertEqual(self.secret.read_text(), "synthetic-secret")
        self.assertEqual((self.stage / "ok").read_text(), "ok")
        self.assertEqual((self.private / "tmp-ok").read_text(), "ok")

    def test_network_bind_and_unapproved_executable_denied(self):
        script = """
const cp=require('node:child_process'); const net=require('node:net');
const sh=cp.spawnSync('/bin/sh',['-c','exit 0']);
const server=net.createServer();
server.once('error',e=>console.log(JSON.stringify({execDenied:!!sh.error, bindDenied:['EPERM','EACCES'].includes(e.code)})));
server.listen(0,'127.0.0.1',()=>{console.log(JSON.stringify({execDenied:!!sh.error,bindDenied:false}));server.close()});
"""
        result = self.run_node("-e", script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(execDenied=True, bindDenied=True))

    def test_node_test_runner_child_and_explicit_reporter(self):
        path = self.stage / "sample.test.js"
        path.write_text("const {test}=require('node:test');const assert=require('node:assert/strict');test('local',()=>assert.equal(1,1));")
        reporter = Path(sandbox.__file__).with_name("studio_reporter.mjs").resolve()
        result = self.run_node("--test", "--test-reporter="+str(reporter), str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"passed":1', result.stdout)
