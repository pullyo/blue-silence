"""Offline transport hardening regressions; no provider calls."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ownerchef import codex_sol as sol, project_sol
from ownerchef.real_document import canonical, digest


class TransportHardeningTests(unittest.TestCase):
    def test_nested_decoded_secret_is_blocked(self):
        payload = canonical({'goal': 'synthetic', 'context': [{'source': 'const password = "synthetic_example_not_a_secret";'}]})
        with self.assertRaisesRegex(ValueError, 'CODEX_POTENTIAL_SECRET'):
            project_sol._check_packet(payload)

    def test_decoded_key_value_secret_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'CODEX_POTENTIAL_SECRET'):
            project_sol._check_packet(canonical({'goal':'safe', 'nested': {'api_key':'synthetic_dummy'}}))

    def test_replaced_executable_fails_before_authentication(self):
        with tempfile.TemporaryDirectory() as d:
            executable = Path(d) / 'codex'
            executable.write_text('#!/bin/sh\nexit 0\n')
            executable.chmod(0o700)
            transport = sol.CodexTransport(str(executable))
            executable.write_text('#!/bin/sh\nexit 1\n')
            with patch.object(sol, '_process') as proc:
                with self.assertRaisesRegex(sol.Failure, 'CODEX_EXECUTABLE_CHANGED'):
                    transport.authenticate()
                proc.assert_not_called()

    def test_structured_quota_event_is_failure(self):
        stream = sol.EventStream()
        with self.assertRaises(sol.Failure) as caught:
            stream._event({'type':'turn.failed', 'error':{'code':'insufficient_quota','message':'Request denied'}})
        self.assertEqual(getattr(caught.exception, 'failure_kind', None), 'PROVIDER_QUOTA')

    def test_failed_item_is_classified_but_never_accepted(self):
        stream=sol.EventStream()
        stream.thread='00000000-0000-0000-0000-000000000001'
        stream.started=True
        with self.assertRaises(sol.Failure) as caught:
            stream._event({'type':'item.completed','item':{'type':'error','id':'x','code':'rate_limit_exceeded','message':'denied'}})
        self.assertEqual(getattr(caught.exception, 'failure_kind', None), 'PROVIDER_RATE_LIMIT')

    def test_receipt_integrity(self):
        raw=b'packet'; answer='answer'
        row=dict(model=sol.MODEL, thread_id='00000000-0000-0000-0000-000000000001', started_ns=1, ended_ns=2,
                 input_sha256=digest(raw), output_sha256=digest(answer.encode()), stdout_sha256='0'*64,
                 usage={'input_tokens':1,'cached_input_tokens':0,'output_tokens':1})
        self.assertTrue(sol.receipt_ok(row,digest(raw),message=answer))
        self.assertFalse(sol.receipt_ok(row|{'thread_id':'fake'},digest(raw),message=answer))
        self.assertFalse(sol.receipt_ok(row,digest(raw),message='changed'))
        self.assertFalse(sol.receipt_ok(row|{'usage':{'input_tokens':1}},digest(raw),message=answer))
