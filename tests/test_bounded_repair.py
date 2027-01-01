import json
import unittest
from pathlib import Path
from ownerchef import project_work as work
import test_project_work

class BoundedRepairTests(unittest.TestCase):
    setUp=test_project_work.ProjectWorkTests.setUp

    def failed(self):
        (self.repo/'tests/test_calc.py').write_text('import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_total(self): self.assertEqual(total(2,3),6)\n')
        p=work.create(self.db,self.repo,self.out,['calc.py'],'fix calculation',
            function='total',replacement=('return a+b','return a-b'))
        c=work.run(self.db,p['id'],p['approval'])
        r=work.test_run(self.db,p['id'],c['test_approval'],trusted=True)
        self.assertEqual(r['status'],'TESTS_FAILED')
        return r

    def propose(self,r,send,confirm=lambda _: 'YES'):
        from ownerchef import codex_sol
        from ownerchef.real_document import digest
        from uuid import uuid4
        def receipt(packet):
            answer=send(packet)
            return answer,dict(thread_id=str(uuid4()),model=codex_sol.MODEL,
                started_ns=1,ended_ns=2,input_sha256=digest(packet),
                output_sha256=digest(answer.encode()),stdout_sha256=digest(answer.encode()),
                usage=dict(input_tokens=7,cached_input_tokens=0,output_tokens=3))
        from ownerchef.project_bounded_repair import propose
        return propose(self.db,r['id'],'calc.py',0,'Repair calculation only',confirm=confirm,send=receipt)

    def test_repair_preserves_failed_copy_and_needs_fresh_approval(self):
        r=self.failed()
        packets=[]
        def send(packet):
            packets.append(json.loads(packet))
            return json.dumps({'calls':[{'tool':'project.replace','arguments':{
                'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
        child=self.propose(r,send)
        self.assertEqual(len(packets),1)
        self.assertNotIn('output_tail',packets[0]); self.assertNotIn('label.py',json.dumps(packets[0]))
        self.assertEqual(packets[0]['diagnostic']['trust'],'untrusted_test_output')
        self.assertEqual(child['status'],'WAITING_APPROVAL')
        with self.assertRaises(ValueError):work.run(self.db,child['id'],r.get('approval'))
        c=work.run(self.db,child['id'],child['approval'])
        with self.assertRaises(ValueError):work.test_run(self.db,c['id'],c['test_approval'])
        done=work.test_run(self.db,c['id'],c['test_approval'],trusted=True)
        self.assertEqual(done['status'],'TESTS_PASSED')
        self.assertIn('return a-b',(Path(r['receipt']['artifact'])/'calc.py').read_text())
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())
        self.assertEqual(work.status(self.db,r['id'])['test_receipt'],r['test_receipt'])
        with self.assertRaises(ValueError):self.propose(r,send)
        self.assertEqual(len(packets),1)

    def test_decline_consumed_no_call(self):
        r=self.failed()
        result=self.propose(r,lambda _:self.fail('called despite decline'),confirm=lambda _: 'NO')
        self.assertEqual(result['status'],'CANCELLED')
        with self.assertRaises(ValueError):self.propose(r,lambda _:self.fail('replayed decline'))
        with self.assertRaises(ValueError):work.repair_plan(self.db,r['id'],['calc.py'],'legacy retry',infer=lambda _:self.fail('legacy bypass'))

    def test_transport_failure_consumed(self):
        r=self.failed()
        def broken(_): raise OSError('transport')
        result=self.propose(r,broken)
        self.assertEqual(result['status'],'BLOCKED')
        with self.assertRaises(ValueError):self.propose(r,lambda _:self.fail('retried'))

    def test_malformed_and_out_of_scope_never_retried(self):
        r=self.failed()
        result=self.propose(r,lambda _:json.dumps({'calls':[{'tool':'project.replace','arguments':{
            'path':'label.py','before':'old','after':'new'}}]}))
        self.assertEqual(result['status'],'BLOCKED')
        with self.assertRaises(ValueError):self.propose(r,lambda _:self.fail('retried'))

    def test_stale_parent_before_send_blocks(self):
        r=self.failed()
        artifact=Path(r['receipt']['artifact'])/'calc.py'
        def consent(_):
            artifact.write_text('def total(a,b): return 123\n')
            return 'YES'
        with self.assertRaises(ValueError):
            self.propose(r,lambda _: self.fail('sent stale data'),confirm=consent)
        self.assertEqual(self.db.execute('SELECT state FROM project_bounded_repairs WHERE parent_job=?',(r['id'],)).fetchone()[0],'RESERVED')

    def test_tampered_attempt_binding_denies_copy(self):
        r=self.failed()
        answer=json.dumps({'calls':[{'tool':'project.replace','arguments':{
            'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
        child=self.propose(r,lambda _:answer)
        with self.db:
            self.db.execute('UPDATE project_bounded_repairs SET packet_sha256=? WHERE parent_job=?',('f'*64,r['id']))
        checked=work.run(self.db,child['id'],child['approval'])
        self.assertEqual(checked['status'],'BLOCKED')

    def test_invalid_scope_has_no_provider_call(self):
        from ownerchef.project_bounded_repair import propose
        r=self.failed()
        with self.assertRaises(ValueError):
            propose(self.db,r['id'],'label.py',0,'Repair label',confirm=lambda _:self.fail('consent'),send=lambda _:self.fail('sent'))

    def test_one_shot_even_after_invalid_provider_output(self):
        r=self.failed()
        self.assertEqual(self.propose(r,lambda _:'not a proposal')['status'],'BLOCKED')
        with self.assertRaises(ValueError):
            self.propose(r,lambda _:self.fail('retried invalid output'))

    def test_invalid_provider_receipt_consumed(self):
        from ownerchef.project_bounded_repair import propose
        r=self.failed()
        result=propose(self.db,r['id'],'calc.py',0,'repair calculation',
            confirm=lambda _:'YES',send=lambda _:('malformed',{}))
        self.assertEqual(result['status'],'BLOCKED')
        with self.assertRaises(ValueError):
            self.propose(r,lambda _:self.fail('retried receipt mismatch'))

    def test_work_repair_plan_routes_exact_packet(self):
        from ownerchef import codex_sol
        from ownerchef.real_document import digest
        from uuid import uuid4
        r=self.failed()
        calls=[]
        consented=[]
        def confirm(packet):
            consented.append(packet); return 'YES'
        def transport(packet):
            calls.append(packet)
            answer=json.dumps({'calls':[{'tool':'project.replace','arguments':{
                'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
            return answer,dict(thread_id=str(uuid4()),model=codex_sol.MODEL,
                started_ns=1,ended_ns=2,input_sha256=digest(packet),
                output_sha256=digest(answer.encode()),stdout_sha256=digest(answer.encode()),
                usage=dict(input_tokens=7,cached_input_tokens=0,output_tokens=3))
        result=work.repair_plan(self.db,r['id'],['calc.py'],'repair calc',bounded=True,
                                diagnostic_index=0,confirm=confirm,transport=transport)
        self.assertEqual(result['status'],'WAITING_APPROVAL')
        self.assertEqual(calls,consented)
        self.assertEqual(len(calls),1)

    def test_cli_parser_requires_opt_in_and_exact_diagnostic(self):
        import argparse
        parser=argparse.ArgumentParser()
        work.configure(parser.add_subparsers(dest='project_action',required=True))
        args=parser.parse_args(['repair-plan','parent','--file','calc.py','--request','repair',
              '--codex-sol','--bounded-repair','--diagnostic','0'])
        self.assertTrue(args.bounded_repair)
        self.assertTrue(args.codex_sol)
        self.assertEqual(args.diagnostic,0)

    def test_no_stage3_policy_downgrade(self):
        from unittest.mock import patch
        r=self.failed()
        original=work._plan
        def simulate(row):
            return dict(original(row),risk_review={'version':'simulated-stage3'})
        with patch.object(work,'_plan',side_effect=simulate):
            with self.assertRaisesRegex(ValueError,'FRESH_REVIEW_POLICY_REQUIRED'):
                self.propose(r,lambda _:self.fail('policy downgraded'))
            with self.assertRaisesRegex(ValueError,'FRESH_REVIEW_POLICY_REQUIRED'):
                work.repair_plan(self.db,r['id'],['calc.py'],'repair',infer=lambda _:self.fail('legacy bypass'))

    def test_consent_preview_does_not_promise_retry(self):
        from unittest.mock import patch
        from contextlib import redirect_stderr
        from io import StringIO
        from ownerchef.real_document import canonical,digest
        packet=canonical({'source':'abc‮','goal':'repair'})
        preview=StringIO()
        with patch.object(work.sys,'stdin',StringIO('YES\n')),redirect_stderr(preview):
            self.assertEqual(work._bounded_cli_confirm(packet),'YES')
        text=preview.getvalue()
        self.assertIn(digest(packet),text)
        self.assertIn('No automatic retry',text)
        self.assertNotIn('can receive the same packet once more',text)
        self.assertIn('\\u202e',text)

    def test_changed_test_inventory_cannot_pass_repair(self):
        from unittest.mock import patch
        r=self.failed()
        answer=json.dumps({'calls':[{'tool':'project.replace','arguments':{
            'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
        child=self.propose(r,lambda _:answer)
        c=work.run(self.db,child['id'],child['approval'])
        original=work._tests
        def changed(*args,**kwargs):
            proof=original(*args,**kwargs)
            proof['suite_sha256']='f'*64
            return proof
        with patch.object(work,'_tests',side_effect=changed):
            checked=work.test_run(self.db,c['id'],c['test_approval'],trusted=True)
        self.assertEqual(checked['status'],'BLOCKED')
        self.assertEqual(checked['reason'],'BOUNDED_REPAIR_TEST_SUITE_CHANGED')
