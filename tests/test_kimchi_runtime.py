"""Persistent memory through the public synthetic controller and CLI."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from test_cli import ROOT, card


class KimchiRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / 'state'

    def cli(self, *args, expected=0):
        p = subprocess.run([sys.executable, '-B', '-m', 'ownerchef', '--state', str(self.state), *map(str, args)],
                           cwd=ROOT, text=True, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def start(self, job, **kwargs):
        spec = self.base / (job + '.json')
        spec.write_text(json.dumps({'id': job, 'cards': [card('storage', **kwargs)]}), encoding='utf-8')
        return self.cli('start', spec)

    def entries(self):
        return self.cli('memory', 'list')['items']

    def review(self, action, item, *, expected=0, scope=None):
        return self.cli('memory', action, item['memory_id'], '--version', item['version'],
                        '--scope', scope or item['scope_digest'], expected=expected)

    def first(self, **kwargs):
        self.start('source', **kwargs)
        self.assertEqual(self.entries(), [])
        result = self.cli('verify', 'source', '--repair-loop')
        self.assertEqual(result['status'], 'VERIFIED')
        item, = self.entries()
        self.assertEqual(item['decision'], 'KEEP')
        self.assertFalse(item['approved'])
        self.assertFalse(item['execution_authority'])
        return item, result

    def test_candidate_unapproved_then_persistent_approved_recall(self):
        item, _ = self.first()
        without = self.start('without')
        self.assertNotIn('memory_recall_sha256', without['attempt_log'][0])
        self.review('approve', item, expected=2, scope='0' * 64)
        self.review('approve', item)
        with_memory = self.start('with-memory')
        self.assertEqual(with_memory['status'], 'READY_TO_VERIFY')
        self.assertIn('memory_recall_sha256', with_memory['attempt_log'][0])
        self.assertGreater(with_memory['total_tokens'], without['total_tokens'])
        self.assertEqual(self.cli('verify', 'with-memory')['status'], 'VERIFIED')
        self.cli('verify', 'with-memory')
        self.assertEqual(self.entries()[0]['independent_verified_reuses'], 1)
        self.review('mature', item, expected=2)
        self.start('again')
        self.cli('verify', 'again')
        self.assertEqual(self.entries()[0]['independent_verified_reuses'], 2)
        self.review('mature', item)
        self.assertEqual(self.entries()[0]['status'], 'MATURE_ADVISORY')
        self.review('revoke', item)
        self.assertNotIn('memory_recall_sha256', self.start('revoked')['attempt_log'][0])

    def test_scope_and_changed_source_fail_closed(self):
        item, result = self.first()
        self.review('approve', item)
        different = self.start('different', goal='different scope')
        self.assertNotIn('memory_recall_sha256', different['attempt_log'][0])
        (Path(result['result']) / 'storage.txt').write_text('tampered\n', encoding='utf-8')
        self.assertNotIn('memory_recall_sha256', self.start('tampered')['attempt_log'][0])
        self.assertFalse(self.entries()[0]['approved'])

    def test_failed_reuse_revokes_and_cannot_count_repaired_job(self):
        item, _ = self.first(fixture='repair')
        self.review('approve', item)
        started = self.start('later', fixture='repair')
        self.assertIn('memory_recall_sha256', started['attempt_log'][0])
        self.assertEqual(self.cli('verify', 'later', '--repair-loop')['status'], 'VERIFIED')
        item = self.entries()[0]
        self.assertFalse(item['approved'])
        self.assertEqual(item['status'], 'NEEDS_RECHECK')
        self.assertEqual(item['independent_verified_reuses'], 0)

    def test_list_is_read_only_and_expired_recall_is_omitted(self):
        item, _ = self.first()
        self.review('approve', item)
        dbpath = self.state / 'chef.sqlite3'
        with sqlite3.connect(dbpath) as db:
            db.execute('UPDATE kimchi_memories SET expires_at=0')
        db.close()
        before = {p.name: p.stat().st_mtime_ns for p in self.state.iterdir()}
        self.assertFalse(self.entries()[0]['approved'])
        self.assertEqual(before, {p.name: p.stat().st_mtime_ns for p in self.state.iterdir()})
        result = self.start('expired')
        self.assertNotIn('memory_recall_sha256', result['attempt_log'][0])

    def test_no_success_candidate_for_failed_job(self):
        self.start('failure', fixture='claim-only')
        self.assertEqual(self.cli('verify', 'failure', '--repair-loop')['status'], 'FAILED')
        self.assertEqual(self.entries(), [])

    def test_recheck_requires_new_receipt_and_new_approval(self):
        item, _ = self.first()
        self.review('approve', item)
        self.review('revoke', item)
        self.start('fresh')
        self.cli('verify', 'fresh')
        args = ('memory', 'recheck', item['memory_id'], '--version', item['version'], '--scope', item['scope_digest'])
        self.cli(*args, '--source-job', 'source', expected=2)
        self.cli(*args, '--source-job', 'fresh')
        new, = self.entries()
        self.assertEqual(new['version'], 2)
        self.assertFalse(new['approved'])
        self.assertIn('REVOKED', [row['reason'] for row in new['history']])
        self.review('approve', item, expected=2)
        self.assertNotIn('memory_recall_sha256', self.start('unapproved-new')['attempt_log'][0])
        self.review('approve', new)
        self.assertIn('memory_recall_sha256', self.start('approved-new')['attempt_log'][0])
