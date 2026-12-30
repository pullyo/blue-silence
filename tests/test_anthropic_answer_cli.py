"""Offline CLI integration: mocks isolate all provider requests and credentials."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ownerchef import anthropic_transport as api, model_connections as models, setup_wizard as setup
from ownerchef.__main__ import main


class AnthropicCLITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.state = root / "state"
        self.source = root / "source"
        self.output = root / "output"
        self.source.mkdir()
        self.output.mkdir()
        (self.source / "private.txt").write_text("PRIVATE_WORKSPACE_SENTINEL")
        self.config = {
            "schema": setup.SCHEMA, "language": "en",
            "models": {role: {"backend":"disabled"} for role in setup.ROLES},
            "workspace": {"root": str(self.source), "output": str(self.output)},
            "project_policy":"plan-only", "network_enabled":False,"automatic_api_fallback":False,
        }
        self.config["models"]["code"] = {"backend":"codex-cli", "executable":None, "status":"pending-adapter"}
        setup.save_settings(self.state, self.config)
        self.model = "claude-sonnet-4-6"
        self.request = "Explain the synthetic function, answer only."
        self.key = "sk-ant-api03-SYNTHETIC-FIXTURE-ONLY"
        self.response = json.dumps({
            "id":"msg_fixture", "type":"message", "role":"assistant","model":self.model,
            "stop_reason":"end_turn","stop_sequence":None,
            "content":[{"type":"text","text":"Untrusted synthetic answer."}],
            "usage":{"input_tokens":10,"output_tokens":5},
        }).encode()

    def command(self, *args, consent="NO\n", interactive=True):
        class TerminalStream(io.StringIO):
            def isatty(self): return interactive
        out, err = io.StringIO(), TerminalStream()
        argv = ["blusil","--state",str(self.state),"models",*args]
        with patch("sys.argv",argv), patch("sys.stdin",TerminalStream(consent)), redirect_stdout(out), redirect_stderr(err):
            code = main()
        return code, out.getvalue(), err.getvalue()

    def connect(self):
        code, out, err = self.command("connect-anthropic","code","--model",self.model)
        self.assertEqual(code,0,err)
        return json.loads(out)

    def snapshot(self):
        return {str(p.relative_to(self.state)):hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.state.rglob("*") if p.is_file()}

    def assert_no_output(self):
        self.assertFalse(list(self.output.iterdir()))
        self.assertEqual((self.source/"private.txt").read_text(),"PRIVATE_WORKSPACE_SENTINEL")

    def test_registration_offline_preserves_active_profile_and_status(self):
        with patch.object(models, "_resolve_anthropic_credential") as resolver, patch.object(api,"_post") as post:
            result=self.connect()
            code,out,err=self.command("status")
        self.assertEqual(code,0,err)
        self.assertEqual(result["status"],"CONFIGURED")
        cfg=setup.load_settings(self.state)
        self.assertEqual(cfg["models"],self.config["models"])
        self.assertEqual(cfg["pending_connections"]["code"],{"backend":"anthropic-api","model":self.model,
                         "env_key":"ANTHROPIC_API_KEY","status":"pending-adapter"})
        profile=json.loads(out)["pending_profiles"]["code"]
        self.assertEqual(profile["authentication"],"UNVERIFIED")
        self.assertEqual(profile["connection"],"UNVERIFIED")
        self.assertFalse(profile["generation_verified"])
        self.assertFalse(result["execution_authority"])
        resolver.assert_not_called(); post.assert_not_called()

    def test_decline_never_resolves_or_sends(self):
        self.connect(); before=self.snapshot()
        with patch.object(models,"_resolve_anthropic_credential") as resolver,patch.object(api,"_post") as post:
            for consent in ("NO\n","yes\n",""):
                code,out,err=self.command("answer-anthropic","code","--request",self.request,consent=consent)
                self.assertEqual(code,0,err)
                self.assertEqual(json.loads(out)["status"],"CANCELLED")
                self.assertIn(self.request,err)
                self.assertIn("api.anthropic.com:443/v1/messages",err)
                self.assertIn("ANTHROPIC_API_KEY",err)
                self.assertNotIn(self.key,err)
            resolver.assert_not_called(); post.assert_not_called()
        self.assertEqual(before,self.snapshot()); self.assert_no_output()

    def test_noninteractive_piped_yes_does_not_resolve_or_post(self):
        self.connect();before=self.snapshot()
        with patch.object(models,"_resolve_anthropic_credential") as resolver,patch.object(api,"_post") as post:
            code,out,err=self.command("answer-anthropic","code","--request",self.request,
                                      consent="YES\n",interactive=False)
        self.assertEqual(code,0,err)
        self.assertEqual(json.loads(out)["status"],"CANCELLED")
        self.assertIn("interactive terminal",err)
        resolver.assert_not_called();post.assert_not_called()
        self.assertEqual(before,self.snapshot())

    @unittest.skipUnless(os.name=="posix" and hasattr(os,"openpty"),"PTY unavailable")
    def test_real_interactive_pty_refusal_does_not_resolve_or_send(self):
        self.connect();before=self.snapshot()
        # The subprocess receives no inherited environment/credentials; both
        # network and key-resolution calls are explicit failing mocks.
        helper = (
            "from unittest.mock import patch\n"
            "from ownerchef import model_connections as m, anthropic_transport as api\n"
            "from ownerchef.__main__ import main\n"
            "with patch.object(m,'_resolve_anthropic_credential',side_effect=AssertionError('unexpected key')), "
            "patch.object(api,'_post',side_effect=AssertionError('unexpected POST')):\n"
            "    raise SystemExit(main())\n"
        )
        master,slave=os.openpty()
        proc=None
        try:
            proc=subprocess.Popen([sys.executable,"-B","-c",helper,"--state",str(self.state),
                                  "models","answer-anthropic","code","--request",self.request],
                                  stdin=slave,stderr=slave,stdout=subprocess.PIPE,env={},
                                  cwd=Path(__file__).resolve().parents[1])
            os.close(slave);slave=None
            transcript=b""
            deadline=time.monotonic()+5
            while b"Type YES:" not in transcript and time.monotonic()<deadline:
                readable,_,_=select.select([master],[],[],max(0,deadline-time.monotonic()))
                if not readable:break
                transcript+=os.read(master,4096)
            self.assertIn(b"Type YES:",transcript)
            self.assertIn(self.request.encode(),transcript)
            os.write(master,b"NO\n")
            out,_=proc.communicate(timeout=5)
            self.assertEqual(proc.returncode,0)
            self.assertEqual(json.loads(out)["status"],"CANCELLED")
            self.assertNotIn(self.key.encode(),transcript+out)
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill();proc.communicate(timeout=5)
            if slave is not None:os.close(slave)
            os.close(master)
        self.assertEqual(before,self.snapshot());self.assert_no_output()

    def test_yes_exact_payload_one_post_output_untrusted(self):
        self.connect(); before=self.snapshot()
        with patch.object(models,"_resolve_anthropic_credential",return_value=self.key) as resolver,patch.object(api,"_post",return_value=self.response) as post:
            code,out,err=self.command("answer-anthropic","code","--request",self.request,consent="YES\n")
        self.assertEqual(code,0,err)
        result=json.loads(out)
        self.assertEqual(result["status"],"COMPLETED_ANSWER")
        self.assertEqual(result["output_trust"],"untrusted_model_text")
        self.assertFalse(result["execution_authority"])
        self.assertFalse(result["generation_verified"])
        self.assertTrue(result["response_validated"])
        resolver.assert_called_once_with("ANTHROPIC_API_KEY")
        prepared=api.AnthropicAnswerRequest(api.AnthropicProfile("code",self.model),self.request,"en")
        post.assert_called_once_with(prepared.body(),self.key)
        self.assertIn(self.request,err)
        self.assertNotIn("PRIVATE_WORKSPACE_SENTINEL",err+out)
        self.assertNotIn(self.key,err+out)
        self.assertEqual(result["receipt"]["request_sha256"],hashlib.sha256(prepared.body()).hexdigest())
        self.assertEqual(before,self.snapshot());self.assert_no_output()

    def test_missing_key_safe_status(self):
        self.connect(); before=self.snapshot()
        with patch.object(models,"_resolve_anthropic_credential",return_value=None) as resolver,patch.object(api,"_post") as post:
            code,out,err=self.command("answer-anthropic","code","--request",self.request,consent="YES\n")
        self.assertEqual(code,2,err)
        self.assertEqual(json.loads(out)["status"],"AUTH_REQUIRED")
        resolver.assert_called_once_with("ANTHROPIC_API_KEY")
        post.assert_not_called();self.assertEqual(before,self.snapshot());self.assert_no_output()

    def test_invalid_model_role_and_wrong_backend_no_transmission(self):
        with patch.object(models,"_resolve_anthropic_credential") as resolver,patch.object(api,"_post") as post:
            for role, model in (("code","claude-sonnet-4-5"),("chat",self.model),("code","http://evil.test")):
                code,out,err=self.command("connect-anthropic",role,"--model",model)
                self.assertEqual(code,2)
            self.connect()
            code,out,err=self.command("test-local","code")
            self.assertEqual(code,2)
            code,out,err=self.command("answer-local","code","--request",self.request)
            self.assertEqual(code,2)
            resolver.assert_not_called();post.assert_not_called()

    def test_legacy_loopback_discriminator_stays_valid_but_cannot_send_anthropic(self):
        old={"backend":"local-endpoint","port":12345,"model":"fixture-model","status":"pending-adapter"}
        cfg=setup.load_settings(self.state)
        setup.save_settings(self.state,cfg|{"pending_connections":{"code":old}},expected=cfg)
        self.assertEqual(setup.load_settings(self.state)["pending_connections"]["code"],old)
        before=self.snapshot()
        with patch.object(models,"_resolve_anthropic_credential") as resolver,patch.object(api,"_post") as post:
            code,out,err=self.command("answer-anthropic","code","--request",self.request,consent="YES\n")
            self.assertEqual(code,2)
            resolver.assert_not_called();post.assert_not_called()
        self.assertEqual(before,self.snapshot())
        for malformed in (old|{"env_key":"ANTHROPIC_API_KEY"},old|{"backend":"anthropic-api"},
                          {"backend":"anthropic-api","model":self.model,"env_key":"OTHER_KEY","status":"pending-adapter"}):
            with self.subTest(malformed=malformed),self.assertRaises(ValueError):
                setup._validate(cfg|{"pending_connections":{"code":malformed}})

    def test_runtime_env_resolver_fixed_name_without_real_environment(self):
        # Even this narrow resolver test replaces the environment with a fake mapping.
        with patch.object(models.os,"environ",{"ANTHROPIC_API_KEY":self.key,"OTHER_KEY":"NOT_ALLOWED"}):
            self.assertEqual(models._resolve_anthropic_credential("ANTHROPIC_API_KEY"),self.key)
            with self.assertRaises(ValueError):
                models._resolve_anthropic_credential("OTHER_KEY")
        with patch.object(models.os,"environ",{}):
            self.assertIsNone(models._resolve_anthropic_credential("ANTHROPIC_API_KEY"))

    def test_changed_profile_during_post_discards_response(self):
        self.connect()
        def post(body,key):
            cfg=setup.load_settings(self.state)
            row=cfg["pending_connections"]["code"]|{"model":"claude-opus-5"}
            setup.save_settings(self.state,cfg|{"pending_connections":{"code":row}},expected=cfg)
            return self.response
        with patch.object(models,"_resolve_anthropic_credential",return_value=self.key),patch.object(api,"_post",side_effect=post) as send:
            result=models.answer_anthropic(self.state,"code",self.request,confirm=lambda *_:"YES")
        self.assertEqual(result["status"],"STALE_PROFILE")
        self.assertNotIn("text",result);self.assertNotIn("receipt",result)
        send.assert_called_once()

    def test_changed_profile_after_preview_stops_before_key(self):
        self.connect()
        def confirm(profile, body):
            cfg=setup.load_settings(self.state)
            row=cfg["pending_connections"]["code"]|{"model":"claude-opus-5"}
            setup.save_settings(self.state,cfg|{"pending_connections":{"code":row}},expected=cfg)
            return "YES"
        with patch.object(models,"_resolve_anthropic_credential") as resolver,patch.object(api,"_post") as post:
            result=models.answer_anthropic(self.state,"code",self.request,confirm=confirm)
        self.assertEqual(result["status"],"STALE_PROFILE")
        resolver.assert_not_called();post.assert_not_called()

    def test_changed_profile_during_credential_resolution_stops_before_post(self):
        self.connect()
        def resolve(name):
            cfg=setup.load_settings(self.state)
            row=cfg["pending_connections"]["code"]|{"model":"claude-opus-5"}
            setup.save_settings(self.state,cfg|{"pending_connections":{"code":row}},expected=cfg)
            return self.key
        with patch.object(models,"_resolve_anthropic_credential",side_effect=resolve),patch.object(api,"_post") as post:
            result=models.answer_anthropic(self.state,"code",self.request,confirm=lambda *_:"YES")
        self.assertEqual(result["status"],"STALE_PROFILE")
        post.assert_not_called()


if __name__=="__main__":
    unittest.main()
