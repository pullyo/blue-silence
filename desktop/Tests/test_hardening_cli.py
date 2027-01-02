import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch,Mock
from ownerchef import codex_sol,mission_cli_security as security
from ownerchef.real_document import digest

class DraftLedgerTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup)
        self.root=Path(self.t.name).resolve()/'project';self.root.mkdir()
        self.out=self.root.parent/'state';self.identity={'source_sha256':'a'*64}
        self.packet=b'{"goal":"synthetic"}';self.answer='{}'
        self.receipt=dict(model=codex_sol.MODEL,thread_id=str(uuid.uuid4()),started_ns=1,ended_ns=2,
                          input_sha256=digest(self.packet),output_sha256=digest(self.answer.encode()),
                          stdout_sha256='0'*64,usage=dict(input_tokens=1,cached_input_tokens=0,output_tokens=1))
        self.broker=Mock();self.broker.approve.return_value=True;self.broker.model.return_value=(self.answer,self.receipt)
        self.fingerprint=patch.object(security.next_check,'project_fingerprint',return_value='a'*64);self.fingerprint.start();self.addCleanup(self.fingerprint.stop)
    def ledger(self):return security.DraftLedger(self.out,self.root,self.identity,self.broker)
    def test_cached_receipt_exact_role_without_redispatch(self):
        with self.ledger() as l:
            self.assertTrue(l.approve('mission_planner',self.packet))
            self.assertEqual(l.model('mission_planner',self.packet),(self.answer,self.receipt))
        with self.ledger() as l:
            self.assertTrue(l.approve('mission_planner',self.packet))
            self.assertEqual(l.model('mission_planner',self.packet),(self.answer,self.receipt))
            with self.assertRaisesRegex(ValueError,'RECEIPT'):l.model('mission_objective',self.packet)
        self.broker.model.assert_called_once()
    def test_unknown_dispatch_never_replayed(self):
        self.broker.model.side_effect=RuntimeError('synthetic transport')
        with self.ledger() as l:
            with self.assertRaises(RuntimeError):l.model('mission_planner',self.packet)
        with self.assertRaisesRegex(ValueError,'UNCERTAIN_NO_AUTO_REPLAY'):
            with self.ledger():pass
        self.broker.model.assert_called_once()
    def test_unrelated_existing_output_refused(self):
        self.out.mkdir();(self.out/'unrelated').write_text('keep')
        with self.assertRaisesRegex(ValueError,'NOT_EMPTY'):
            with self.ledger():pass
        self.assertEqual((self.out/'unrelated').read_text(),'keep')
    def test_malformed_receipt_cannot_become_success(self):
        self.broker.model.return_value=(self.answer,{})
        with self.ledger() as l:
            with self.assertRaisesRegex(ValueError,'RECEIPT'):l.model('mission_planner',self.packet)
        with self.assertRaisesRegex(ValueError,'UNCERTAIN_NO_AUTO_REPLAY'):
            with self.ledger():pass
    def test_broker_approval_is_exact_and_single_use(self):
        b=security.Broker(self.root,approve=lambda *a:True)
        b.transport=Mock();b.transport.executable_sha256='0'*64;b.transport.return_value=(self.answer,self.receipt)
        with self.assertRaisesRegex(ValueError,'PACKET_NOT_APPROVED'):b.model('mission_planner',self.packet)
        self.assertTrue(b.approve('mission_planner',self.packet))
        for role,packet in [('mission_objective',self.packet),('mission_planner',b'{}')]:
            with self.assertRaisesRegex(ValueError,'PACKET_NOT_APPROVED'):b.model(role,packet)
        b.model('mission_planner',self.packet)
        with self.assertRaisesRegex(ValueError,'PACKET_NOT_APPROVED'):b.model('mission_planner',self.packet)
        b.transport.assert_called_once()
