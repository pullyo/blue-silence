"""No real DNS, credentials, sockets or provider requests in this suite."""
import io
import json
import socket
import threading
import ssl
import unittest
from unittest.mock import MagicMock, Mock, patch

from ownerchef import anthropic_transport as api


class AnthropicAnswerTests(unittest.TestCase):
    def setUp(self):
        self.profile = api.AnthropicProfile("code", "claude-sonnet-4-6")
        self.request = api.AnthropicAnswerRequest(self.profile, "Explain a synthetic bug.", "en")
        self.key = "sk-ant-api03-SYNTHETIC-FIXTURE-ONLY"
        self.resolve = Mock(return_value=self.key)
        self.confirm = Mock(return_value="YES")
        self.response = {
            "id": "msg_fixture", "type": "message", "role": "assistant",
            "model": self.profile.model, "stop_reason": "end_turn", "stop_sequence": None,
            "content": [{"type": "text", "text": "An answer only."}],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

    def complete(self, response=None, *, confirm=None, resolver=None):
        raw = json.dumps(self.response if response is None else response).encode()
        with patch.object(api, "_post", return_value=raw) as post:
            result = api.complete(self.request, confirm or self.confirm, resolver or self.resolve)
        return result, post

    def test_consent_payload_credential_after_preview_one_post(self):
        actual = []
        def confirm(profile, body):
            actual.append((profile, body))
            self.resolve.assert_not_called()
            return "YES"
        result, post = self.complete(confirm=confirm)
        self.assertEqual(result.text, "An answer only.")
        body = actual[0][1]
        self.assertEqual(json.loads(body)["model"], self.profile.model)
        self.assertEqual(set(json.loads(body)), {"model","messages","system","stream","max_tokens"})
        self.assertEqual(json.loads(body)["messages"], [{"role":"user","content":self.request.request}])
        self.assertFalse(json.loads(body)["stream"])
        self.assertEqual(actual[0][0].endpoint, "https://api.anthropic.com:443/v1/messages")
        self.resolve.assert_called_once_with("ANTHROPIC_API_KEY")
        post.assert_called_once_with(body, self.key)
        self.assertNotIn(self.key, repr(result))
        self.assertEqual(result.receipt.usage, {"input_tokens": 10, "output_tokens": 5})
        self.assertEqual(result.receipt.request_sha256, api._sha(body))

    def test_decline_does_not_resolve_or_post(self):
        for decision in ("NO", "yes", "", None):
            with self.subTest(decision=decision), patch.object(api, "_post") as post:
                with self.assertRaisesRegex(api.TransportFailure, "CANCELLED"):
                    api.complete(self.request, lambda *_: decision, self.resolve)
                self.resolve.assert_not_called()
                post.assert_not_called()

    def test_invalid_credential_no_post_and_no_secret_error(self):
        for key in (None, "", "sk-ant-secret\r\nInjected: yes", "too-short", "sk-other-provider-fixture"):
            with self.subTest(key=key), patch.object(api, "_post") as post:
                with self.assertRaisesRegex(api.TransportFailure, "^AUTH_REQUIRED$"):
                    api.complete(self.request, self.confirm, lambda _: key)
                post.assert_not_called()

    def test_fixed_provider_and_credential_name(self):
        for model in ("http://evil.test", "claude-sonnet-4-5", "claude-latest", "other", "claude-sonnet-4-6\n"):
            with self.subTest(model=model), self.assertRaises(ValueError):
                api.AnthropicProfile("code", model)
        with self.assertRaises(ValueError):
            api.AnthropicProfile("code", "claude-sonnet-4-6", "AWS_SECRET_ACCESS_KEY")
        self.assertEqual(api.AnthropicProfile("document","claude-haiku-4-5-20251001").model,
                         "claude-haiku-4-5-20251001")
        self.assertEqual(api.AnthropicProfile("reasoning","claude-sonnet-5").model, "claude-sonnet-5")

    def test_reject_non_text_incomplete_model_mismatch_tools_or_key_echo(self):
        changes = [
            {"model": "claude-opus-5"}, {"stop_reason":"max_tokens"}, {"stop_reason":"refusal"},
            {"stop_reason":"tool_use"}, {"stop_reason":"pause_turn"}, {"role":"user"},
            {"content":[{"type":"tool_use","id":"x","name":"run","input":{}}]},
            {"content":[{"type":"thinking","thinking":"private"},{"type":"text","text":"answer"}]},
            {"content":[{"type":"text","text":self.key}]},
            {"content":[{"type":"text","text":"invalid\x1b"}]},
            {"content":[{"type":"text","text":"answer","citations":[{}]}]},
            {"container":{"id":"unexpected"}}, {"usage":{"input_tokens":10,"output_tokens":769}},
            {"usage":{"input_tokens":10,"output_tokens":5,"server_tool_use":{"web_search_requests":1}}},
            {"content":[{"type":"text","text":"answer","tool_calls":[{}]}]},
        ]
        for change in changes:
            with self.subTest(change=change), patch.object(api, "_post", return_value=json.dumps(self.response|change).encode()):
                with self.assertRaisesRegex(api.TransportFailure, "^GENERATION_UNVERIFIED$"):
                    api.complete(self.request, self.confirm, self.resolve)

    def test_ipv6_non_public_transition_and_scoped_addresses_rejected(self):
        cases = [
            ("fec0::1", 0), ("::ffff:127.0.0.1", 0), ("2002:7f00:1::", 0),
            ("2001:0000:4136:e378:8000:63bf:3fff:fdd2", 0),
            ("64:ff9b::7f00:1", 0), ("64:ff9b:1::7f00:1", 0),
            ("fe80::1", 0), ("2606:4700::1111", 4), ("2606:4700::1111%en0", 0),
        ]
        for address, scope in cases:
            with self.subTest(address=address, scope=scope), patch.object(api.socket,"getaddrinfo",
                return_value=[(socket.AF_INET6,socket.SOCK_STREAM,6,"",(address,443,0,scope))]):
                with self.assertRaisesRegex(api.TransportFailure, "GENERATION_UNAVAILABLE"):
                    api._resolve_target(api.time.monotonic()+1)

    def test_normal_public_ipv6_accepted_and_numeric(self):
        address = "2606:4700:0000:0000::1111"
        with patch.object(api.socket,"getaddrinfo", return_value=[
                (socket.AF_INET6,socket.SOCK_STREAM,6,"",("fec0::1",443,0,0)),
                (socket.AF_INET6,socket.SOCK_STREAM,6,"",(address,443,0,0))]):
            self.assertEqual(api._resolve_target(api.time.monotonic()+1),
                             (socket.AF_INET6,socket.SOCK_STREAM,6,("2606:4700::1111",443,0,0)))

    def test_selected_response_metadata_schema_rejects_unrecognized_actions(self):
        for change in (
            {"tool_calls": None}, {"mcp_servers": [{"name":"unexpected"}]},
            {"stop_details": {"type":"action"}}, {"diagnostics":{"actions":[{}]}},
            {"usage":{"input_tokens":10,"output_tokens":5,"external_actions":1}},
            {"usage":{"input_tokens":10,"output_tokens":5,"server_tool_use":{"unexpected":0}}},
            {"usage":{"input_tokens":10,"output_tokens":5,"server_tool_use":{"web_fetch_requests":False}}},
            {"usage":{"input_tokens":10,"output_tokens":5,"cache_creation":{"action":0}}},
            {"usage":{"input_tokens":10,"output_tokens":5,"output_tokens_details":{"action":0}}},
            {"usage":{"input_tokens":10,"output_tokens":5,"service_tier":{"action":1}}},
        ):
            with self.subTest(change=change), patch.object(api,"_post",return_value=json.dumps(self.response|change).encode()):
                with self.assertRaisesRegex(api.TransportFailure, "^GENERATION_UNVERIFIED$"):
                    api.complete(self.request,self.confirm,self.resolve)

    def test_documented_passive_response_metadata_accepted(self):
        usage = self.response["usage"] | {
            "server_tool_use":{"web_fetch_requests":0,"web_search_requests":0},
            "cache_creation":{"ephemeral_1h_input_tokens":0,"ephemeral_5m_input_tokens":0},
            "output_tokens_details":{"thinking_tokens":0}, "service_tier":"standard",
            "inference_geo":"global", "speed":"standard",
            "cache_creation_input_tokens":0,"cache_read_input_tokens":0,
        }
        result, _ = self.complete(self.response|{"usage":usage,"container":None,"diagnostics":None})
        self.assertEqual(result.text,"An answer only.")
        self.assertEqual(result.receipt.usage,{"input_tokens":10,"output_tokens":5,
                                             "cache_creation_input_tokens":0,"cache_read_input_tokens":0})

    def test_dns_private_rejected_and_no_fallback(self):
        for address in ("127.0.0.1","10.0.0.1","169.254.169.254","192.168.0.1"):
            with self.subTest(address=address), patch.object(api.socket,"getaddrinfo",
                return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",(address,443))]):
                with self.assertRaisesRegex(api.TransportFailure, "GENERATION_UNAVAILABLE"):
                    api._resolve_target(api.time.monotonic()+1)

    def test_tls_default_context_and_fixed_auth_headers(self):
        context = api._tls_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertIsNone(context.keylog_filename)
        conn = MagicMock()
        conn.getresponse.return_value.__enter__.return_value.status = 200
        with patch.object(api, "_PinnedHTTPSConnection", return_value=conn), patch.object(api, "read_json_body",return_value=b"{}"):
            self.assertEqual(api._post(self.request.body(),self.key),b"{}")
        conn.request.assert_called_once()
        args, kw = conn.request.call_args
        self.assertEqual(args, ("POST","/v1/messages"))
        self.assertEqual(kw["body"], self.request.body())
        self.assertEqual(kw["headers"]["x-api-key"], self.key)
        self.assertEqual(kw["headers"]["anthropic-version"], "2026-10-21")
        self.assertNotIn("Authorization",kw["headers"])
        conn.finish.assert_called_once()

    def test_dns_timeout_returns_without_connecting(self):
        release = threading.Event()
        def slow(*args, **kwargs):
            release.wait(1)
            return []
        with patch.object(api.socket, "getaddrinfo", side_effect=slow):
            try:
                with self.assertRaisesRegex(api.TransportFailure, "GENERATION_UNAVAILABLE"):
                    api._resolve_target(api.time.monotonic() + 0.02)
            finally:
                release.set()

    def test_pinned_connect_uses_single_numeric_address_and_correct_sni(self):
        addr = ("1.1.1.1", 443)
        raw, tls, context = MagicMock(), MagicMock(), MagicMock()
        context.wrap_socket.return_value = tls
        with patch.object(api, "_tls_context", return_value=context), patch.object(
            api, "_resolve_target", return_value=(socket.AF_INET, socket.SOCK_STREAM, 6, addr)
        ), patch.object(api.socket, "socket", return_value=raw):
            conn = api._PinnedHTTPSConnection(api.time.monotonic() + 1)
            try:
                conn.connect()
                raw.connect.assert_called_once_with(addr)
                context.wrap_socket.assert_called_once_with(raw, server_hostname=api.HOST,
                                                              do_handshake_on_connect=False)
                tls.do_handshake.assert_called_once()
                # HTTPConnection may close before a close-delimited body is read.
                timer = conn.timer
                conn.close()
                self.assertIs(conn.timer, timer)
                self.assertTrue(timer.is_alive())
            finally:
                conn.finish()

    def test_malformed_http_framing_fails_without_retry(self):
        class FakeSocket:
            def __init__(self, raw): self.raw = raw
            def makefile(self, *args, **kwargs): return io.BytesIO(self.raw)
        invalid = [
            b"Content-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n",
            b"Content-Type: application/json\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n",
            b"Content-Type: application/json\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\n",
            b"Content-Type: text/html\r\nContent-Length: 2\r\n",
            b"Content-Type: application/json\r\nContent-Length: 99999999\r\n",
            b"Content-Type: application/json\r\nContent-Length: 10\r\n",
        ]
        for header in invalid:
            raw = b"HTTP/1.1 200 OK\r\n" + header + b"\r\n{}"
            response = api.http.client.HTTPResponse(FakeSocket(raw))
            response.begin()
            conn = MagicMock()
            conn.getresponse.return_value = response
            with self.subTest(header=header), patch.object(api, "_PinnedHTTPSConnection", return_value=conn):
                with self.assertRaises(api.TransportFailure):
                    api._post(self.request.body(), self.key)
                conn.request.assert_called_once()
                conn.finish.assert_called_once()

    def test_redirect_rejected_no_second_request(self):
        conn = MagicMock()
        conn.getresponse.return_value.__enter__.return_value.status = 302
        with patch.object(api, "_PinnedHTTPSConnection", return_value=conn):
            with self.assertRaisesRegex(api.TransportFailure,"GENERATION_UNAVAILABLE"):
                api._post(self.request.body(), self.key)
        conn.request.assert_called_once()
        conn.finish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
