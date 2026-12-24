import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from ownerchef import real_document as doc
from ownerchef.store import state_root, locked, connect
from ownerchef.document_execution import DocumentController

class DocumentExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.source = self.folder / 'original.hwpx'
        with ZipFile(self.source, 'w') as z:
            z.writestr('mimetype', 'application/hwp+zip')
            z.writestr('Contents/section0.xml', '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:p><hp:run><hp:t>Old title</hp:t><hp:t>Old date</hp:t><hp:t>Old place</hp:t></hp:run></hp:p></hs:sec>')
            z.writestr('Contents/header.xml', '<header/>')
        self.original = self.source.read_bytes()
        self.root = state_root(self.folder / 'state')
        self.lock = locked(self.root)
        self.lock.__enter__()
        self.addCleanup(self.lock.__exit__, None, None, None)
        self.connection = connect(self.root)
        self.db = self.connection.__enter__()
        self.addCleanup(self.connection.__exit__, None, None, None)
        self.ctl = DocumentController(self.db, self.root)

    def create(self):
        plan = doc.preview(self.source, [('Old title','New title'),('Old date','New date'),('Old place','New place')], self.folder)
        return self.ctl.create(plan)

    def test_real_parallel_cards_pause_resume_and_one_use_approval(self):
        job = self.create()
        self.assertEqual(job['status'], 'WAITING_APPROVAL')
        self.assertEqual(len(job['cards']), 3)
        with self.assertRaises(ValueError):
            self.ctl.run(job['id'], 'wrong')
        self.assertFalse(list(self.folder.glob('blusil-document-*')))
        paused = self.ctl.run(job['id'], job['approval'], one_batch=True)
        self.assertEqual(paused['status'], 'PAUSED')
        self.assertEqual([c['status'] for c in paused['cards']], ['VERIFIED','VERIFIED','QUEUED'])
        self.assertTrue(paused['consumed'])
        with self.assertRaises(ValueError):
            self.ctl.run(job['id'], job['approval'])
        done = self.ctl.resume(job['id'])
        self.assertEqual(done['status'], 'VERIFIED_STRUCTURE')
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(len([c for c in done['cards'] if c['receipt']]), 3)
        self.assertEqual(done['verification']['verified_matches'], 3)
        with ZipFile(done['verification']['document']) as z:
            self.assertIn(b'New place', z.read('Contents/section0.xml'))
        self.assertEqual(self.ctl.status(job['id'])['status'], 'VERIFIED_STRUCTURE')
        Path(done['verification']['document']).write_bytes(b'corrupt')
        self.assertEqual(self.ctl.status(job['id'])['status'], 'BLOCKED')

    def test_stale_source_rejected_before_execution(self):
        job = self.create()
        self.source.write_bytes(self.original + b'changed')
        result = self.ctl.run(job['id'], job['approval'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['reason'], 'STALE_OBSERVATION')
        self.assertFalse(list(self.folder.glob('blusil-document-*')))

    def test_unknown_inflight_job_cannot_resume(self):
        job = self.create()
        with self.db:
            self.db.execute("UPDATE document_jobs SET status='RUNNING' WHERE id=?", (job['id'],))
        result = self.ctl.resume(job['id'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse(list(self.folder.glob('blusil-document-*')))

    def test_cli_stateful_real_job(self):
        import subprocess
        import sys
        base = [sys.executable, '-B', str(Path(__file__).resolve().parents[1]/'blusil'), '--state', str(self.folder/'cli-state'), 'document-job']
        def call(*args):
            p = subprocess.run(base+list(args), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        job = call('plan', str(self.source), '--replace', 'Old title','New title','--replace','Old date','New date','--replace','Old place','New place','--output-dir',str(self.folder))
        paused = call('run', job['id'], '--approval', job['approval'], '--one-batch')
        self.assertEqual(paused['status'], 'PAUSED')
        self.assertEqual(call('status',job['id'])['status'], 'PAUSED')
        self.assertEqual(call('resume',job['id'])['status'], 'VERIFIED_STRUCTURE')

    def test_worker_output_without_expected_edit_blocks_all_publication(self):
        from unittest.mock import patch
        job = self.create()
        with patch('ownerchef.document_execution._worker', return_value=self.original):
            result = self.ctl.run(job['id'], job['approval'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertTrue(result['consumed'])
        self.assertFalse(result['verification'])
        self.assertFalse(list(self.folder.glob('blusil-document-*')))

    def test_cancelled_plan_never_executes(self):
        job = self.create()
        self.assertEqual(self.ctl.cancel(job['id'])['status'], 'CANCELLED')
        with self.assertRaises(ValueError):
            self.ctl.run(job['id'], job['approval'])
        self.assertFalse(list(self.folder.glob('blusil-document-*')))

    def test_paused_job_refuses_changed_source(self):
        job = self.create()
        self.ctl.run(job['id'], job['approval'], one_batch=True)
        self.source.write_bytes(self.original + b'changed')
        status = self.ctl.resume(job['id'])
        self.assertEqual(status['reason'], 'STALE_OBSERVATION')
        self.assertFalse(list(self.folder.glob('blusil-document-*')))
