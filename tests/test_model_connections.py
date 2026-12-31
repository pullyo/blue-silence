"""Read-only model preflight and explicitly registered local connection profiles."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ownerchef import setup_wizard as setup
from test_cli import ROOT


class ModelConnectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.saku = self.root / "Saku-test"
        self.saku.mkdir()
        for name in ("config.json", "tokenizer_config.json", "weights.safetensors"):
            (self.saku / name).write_text("{}")
        self.config = {
            "schema": setup.SCHEMA, "language": "ko",
            "models": {
                "chat": {"backend": "local", "model": str(self.saku), "python": str(Path(sys.executable).absolute())},
                "code": {"backend": "codex-cli", "executable": None, "status": "pending-adapter"},
                "document": {"backend": "claude-cli", "executable": None, "status": "pending-adapter"},
                "reasoning": {"backend": "api", "provider": "test", "env_key": "BLUSIL_TEST_FAKE_KEY", "status": "pending-adapter"},
            }, "workspace": None, "project_policy": "plan-only",
            "network_enabled": False, "automatic_api_fallback": False,
        }
        setup.save_settings(self.state, self.config)
        self.requests = []

    def cli(self, *args, state=None, env=None, code=0):
        run = subprocess.run(
            [str(ROOT / "blusil"), "--state", str(state or self.state), "models", *args],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
            env=os.environ | (env or {}),
        )
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stderr if code else run.stdout)

    def server(self, body, *, status=200, declared_length=None, linger=0):
        records = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                records.append((self.command, self.path, self.headers.get("Authorization")))
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/redirected")
                self.send_header("Content-Type", "application/json")
                if declared_length is not False:
                    self.send_header("Content-Length", str(len(body) if declared_length is None else declared_length))
                self.end_headers()
                try:
                    self.wfile.write(body)
                    self.wfile.flush()
                    if linger:
                        time.sleep(linger)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(httpd.shutdown)
        return httpd.server_port

    def test_default_status_does_not_create_state_or_probe(self):
        result = self.cli("status", state=self.root / "absent")
        self.assertEqual(result["status"], "NOT_CONFIGURED")
        self.assertFalse((self.root / "absent").exists())
        from ownerchef import model_connections as models
        before = (self.state / setup.FILE).read_bytes()
        with patch("ownerchef.model_connections.discover_local") as local, patch("ownerchef.model_connections._probe_codex") as codex:
            result = models.status(self.state)
        local.assert_not_called()
        codex.assert_not_called()
        self.assertEqual(result["profiles"]["chat"]["adapter"], "BUILTIN")
        self.assertFalse(result["profiles"]["chat"]["generation_verified"])
        self.assertEqual(before, (self.state / setup.FILE).read_bytes())

    def test_deeply_nested_corrupt_settings_fail_closed_without_traceback(self):
        target = self.state / setup.FILE
        bad = b"[" * 1500 + b"0" + b"]" * 1500
        target.write_bytes(bad)
        run = subprocess.run([str(ROOT / "blusil"), "--state", str(self.state),
                              "models", "status"], cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertIsInstance(json.loads(run.stderr), dict)
        self.assertEqual(target.read_bytes(), bad)

    def test_api_presence_is_not_authentication_or_adapter_readiness(self):
        sentinel = "secret-should-not-be-printed"
        result = self.cli("status", env={"BLUSIL_TEST_FAKE_KEY": sentinel})
        api = result["profiles"]["reasoning"]
        self.assertEqual(api["credential_reference_present"], True)
        self.assertEqual(api["authentication"], "UNVERIFIED")
        self.assertEqual(api["adapter"], "PENDING")
        self.assertFalse(api["generation_verified"])
        self.assertNotIn(sentinel, json.dumps(result))
        self.assertEqual(result["profiles"]["code"]["adapter"], "PENDING")

    def test_discover_and_connect_only_explicit_loopback_model(self):
        port = self.server(b'{"data":[{"id":"local-model"},{"id":"other-model"}]}')
        found = self.cli("discover-local", "--port", str(port))
        self.assertEqual(found["status"], "CONNECTED")
        self.assertEqual(found["models"], ["local-model", "other-model"])
        connected = self.cli("connect-local", "code", "--port", str(port), "--model", "local-model")
        self.assertEqual(connected["status"], "CONNECTED")
        self.assertEqual(connected["adapter"], "PENDING")
        cfg = setup.load_settings(self.state)
        self.assertEqual(cfg["models"], self.config["models"])
        self.assertTrue(connected["active_profile_preserved"])
        self.assertEqual(cfg["pending_connections"]["code"]["backend"], "local-endpoint")
        self.assertEqual(cfg["pending_connections"]["code"]["model"], "local-model")
        self.assertFalse(cfg["network_enabled"])
        self.assertFalse(cfg["automatic_api_fallback"])
        static = self.cli("status")
        self.assertEqual(static["pending_profiles"]["code"]["connection"], "UNVERIFIED")
        self.assertEqual(len(self.requests), 2)
        active = self.cli("status", "--probe")
        self.assertEqual(active["pending_profiles"]["code"]["connection"], "LOCAL_CONNECTED")
        self.assertFalse(active["pending_profiles"]["code"]["generation_verified"])
        self.assertEqual(self.requests, [("GET", "/v1/models", None)] * 3)
        with self.assertRaises(ValueError):
            setup.infer_for(self.state, "code")(b"{}")

    def test_missing_model_and_invalid_role_never_change_settings(self):
        port = self.server(b'{"data":[{"id":"available"}]}')
        before = (self.state / setup.FILE).read_bytes()
        self.cli("connect-local", "code", "--port", str(port), "--model", "missing", code=2)
        self.cli("connect-local", "invalid", "--port", str(port), "--model", "available", code=2)
        self.assertEqual((self.state / setup.FILE).read_bytes(), before)
        self.assertEqual(len(self.requests), 1)

    def test_redirect_and_duplicate_ids_fail_closed(self):
        port = self.server(b'{}', status=302)
        report = self.cli("discover-local", "--port", str(port))
        self.assertEqual(report["status"], "UNAVAILABLE")
        self.assertEqual(self.requests, [("GET", "/v1/models", None)])
        port = self.server(b'{"data":[{"id":"dup"},{"id":"dup"}]}')
        report = self.cli("discover-local", "--port", str(port))
        self.assertEqual(report["status"], "UNAVAILABLE")
        self.assertEqual(len(self.requests), 2)

    def test_explicit_codex_status_can_be_authenticated_but_pending(self):
        from ownerchef import model_connections as models
        cfg = self.config
        cfg["models"]["code"]["executable"] = str(Path(sys.executable).absolute())
        setup.save_settings(self.state, cfg)
        with patch("ownerchef.model_connections.shutil.which", return_value=str(Path(sys.executable).absolute())), patch(
            "ownerchef.model_connections._probe_codex", return_value="LOCAL_LOGIN_CONFIRMED"
        ) as auth:
            result = models.status(self.state, probe=True)
        auth.assert_called_once()
        self.assertEqual(result["profiles"]["code"]["authentication"], "LOCAL_LOGIN_CONFIRMED")
        self.assertEqual(result["profiles"]["code"]["adapter"], "PENDING")
        self.assertFalse(result["profiles"]["code"]["generation_verified"])

    def test_probe_uses_only_fixed_status_command_and_hides_cli_output(self):
        from ownerchef import model_connections as models
        with patch("ownerchef.codex_sol.CodexTransport") as transport, patch(
            "ownerchef.codex_sol._process", return_value=(0, b"Logged in using ChatGPT\nprivate-detail", b"")
        ) as run:
            transport.return_value.executable = Path("/official/codex")
            transport.return_value.env = {"HOME": "/example"}
            self.assertEqual(models._probe_codex("/official/codex", sol=False), "LOCAL_LOGIN_CONFIRMED")
        self.assertEqual(run.call_args.args[0], ["/official/codex", "login", "status"])
        self.assertNotIn("private-detail", str(run.call_args))
        self.assertEqual(run.call_args.kwargs["limit"], 8192)

    def test_mismatched_cli_path_is_never_probed(self):
        from ownerchef import model_connections as models
        cfg = self.config
        cfg["models"]["code"]["executable"] = str(Path(sys.executable).absolute())
        setup.save_settings(self.state, cfg)
        with patch("ownerchef.model_connections.shutil.which", return_value="/usr/bin/true"), patch(
            "ownerchef.model_connections._probe_codex"
        ) as auth:
            result = models.status(self.state, probe=True)
        auth.assert_not_called()
        self.assertEqual(result["profiles"]["code"]["availability"], "UNVERIFIED_PATH")

    def test_oversized_and_unsafe_ids_are_not_returned(self):
        port = self.server(b'{"data":[],"extra":"' + b"x" * 65536 + b'"}')
        result = self.cli("discover-local", "--port", str(port))
        self.assertEqual(result["status"], "UNAVAILABLE")
        port = self.server(br'{"data":[{"id":"unsafe \u001b id"}]}')
        result = self.cli("discover-local", "--port", str(port))
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.cli("discover-local", "--port", "0", code=2)
        self.assertEqual(len(self.requests), 2)

    def test_stale_settings_are_not_overwritten_after_connection_probe(self):
        from ownerchef import model_connections as models
        cfg_now = self.config | {"project_policy": "approved-copy"}
        def concurrent_change(_):
            setup.save_settings(self.state, cfg_now)
            return {"status": "CONNECTED", "models": ["available"], "endpoint": "http://127.0.0.1:1234"}
        with patch("ownerchef.model_connections.discover_local", side_effect=concurrent_change):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                models.connect_local(self.state, "code", 1234, "available")
        self.assertEqual(setup.load_settings(self.state), cfg_now)

    def test_short_content_length_cannot_masquerade_as_connected(self):
        body = b'{"data":[{"id":"local-model"}]}'
        port = self.server(body, declared_length=999)
        result = self.cli("discover-local", "--port", str(port))
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertNotIn("models", result)

    def test_deadline_expiry_cannot_accept_close_delimited_json(self):
        body = b'{"data":[{"id":"local-model"}]}'
        port = self.server(body, declared_length=False, linger=2.6)
        result = self.cli("discover-local", "--port", str(port))
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertNotIn("models", result)

    def test_registering_pending_endpoint_preserves_working_specialist(self):
        cfg = self.config | {"models": self.config["models"] | {
            "code": {"backend": "local", "python": str(Path(sys.executable).absolute()), "model": str(self.saku)}
        }}
        setup.save_settings(self.state, cfg)
        port = self.server(b'{"data":[{"id":"candidate"}]}')
        self.cli("connect-local", "code", "--port", str(port), "--model", "candidate")
        result = setup.load_settings(self.state)
        self.assertEqual(result["models"]["code"], cfg["models"]["code"])
        self.assertEqual(result["pending_connections"]["code"]["model"], "candidate")
        with patch("ownerchef.agent_runtime.infer_local", return_value="existing specialist") as inferred:
            self.assertEqual(setup.infer_for(self.state, "code")(b"{}"), "existing specialist")
        inferred.assert_called_once()
