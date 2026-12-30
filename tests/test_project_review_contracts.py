import json
import unittest
from ownerchef import project_work as work
from ownerchef.real_document import canonical,digest
import test_project_work
import test_project_sol


class ReviewContractsTests(unittest.TestCase):
    setUp=test_project_work.ProjectWorkTests.setUp

    def prepare_fixture(self):
        (self.repo/'calc.py').write_text('def total(a,b):\n    """Return the product of two integers."""\n    return a+b\n')
        (self.repo/'label.py').write_text('def label():\n    """Return a string label."""\n    return "old"\n')
        (self.repo/'unrelated.py').write_text('UNRELATED = "DO NOT SEND THIS FILE"\n')

    def plan(self,send,confirm=lambda _: 'YES'):
        return work.parallel_plan(self.db,self.repo,self.out,['calc.py','label.py'],
            'multiply in calc.py and update label.py',confirm=confirm,transport=send,
            independent=True,file_functions=['calc.py=total','label.py=label'],review_contracts=True)

    def test_exact_contracts_and_no_other_source_in_review(self):
        self.prepare_fixture()
        transport,counts=test_project_sol.ProjectSolTests.transport(self)
        packets={}
        def send(role,packet):
            raw=json.loads(packet)
            packets[raw.get('path','review')]=raw
            return transport(role,packet)
        approved=[]
        result=self.plan(send,confirm=lambda packets:approved.extend(packets) or 'YES')
        self.assertEqual(result['status'],'WAITING_APPROVAL')
        self.assertCountEqual(counts,['calc.py','label.py','review'])
        contracts=packets['review']['contracts']
        self.assertEqual([c['path'] for c in contracts],['calc.py','label.py'])
        for c in contracts:
            original=packets[c['path']]
            self.assertTrue(original['source'].startswith(c['contract']))
            self.assertNotIn('return a+b',c['contract'])
            self.assertNotIn('return "old"',c['contract'])
            self.assertEqual(c['worker_input_sha256'],digest(canonical(original)))
            self.assertEqual(c['contract_sha256'],digest(c['contract'].encode()))
        self.assertNotIn('DO NOT SEND THIS FILE',json.dumps(packets))
        self.assertEqual(result['plan']['review_contracts'],contracts)
        self.assertEqual(work.run(self.db,result['id'],result['approval'])['status'],'VERIFIED_COPY')

    def test_missing_docstring_denies_before_model_or_consent(self):
        (self.repo/'label.py').write_text('def label():\n    return "old"\n')
        transport,counts=test_project_sol.ProjectSolTests.transport(self)
        with self.assertRaisesRegex(ValueError,'REVIEW_CONTRACT'):
            self.plan(transport,confirm=lambda _:self.fail('unexpected consent'))
        self.assertEqual(counts,[])

    def test_resealed_contract_changes_cannot_authorize_copy(self):
        self.prepare_fixture()
        transport,_=test_project_sol.ProjectSolTests.transport(self)
        result=self.plan(transport)
        plan=result['plan'];plan['review_contracts'][0]['contract']+=' altered'
        plan['review_contracts'][0]['contract_sha256']=digest(plan['review_contracts'][0]['contract'].encode())
        raw=canonical(plan)
        with self.db:self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',(raw.decode(),digest(raw),result['id']))
        with self.assertRaises(ValueError):work.run(self.db,result['id'],result['approval'])
        self.assertFalse(list(self.out.iterdir()))

    def test_forged_context_receipt_still_checks_original_source(self):
        from ownerchef import project_sol as sol
        self.prepare_fixture()
        transport,_=test_project_sol.ProjectSolTests.transport(self)
        result=self.plan(transport)
        plan=result['plan']
        plan['review_contracts'][0]['contract']='def total(a,b):\n    """fabricated contract"""'
        plan['review_contracts'][0]['contract_sha256']=digest(plan['review_contracts'][0]['contract'].encode())
        packet,_=sol._review_packet(plan,plan['changes'])
        plan['codex_sol']['review']['receipt']['input_sha256']=digest(packet)
        raw=canonical(plan)
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',(raw.decode(),digest(raw),result['id']))
            self.db.execute('UPDATE project_review_contract_evidence SET plan_sha256=?,proof_sha256=? WHERE job=?',
                (digest(raw),digest(canonical(plan['codex_sol'])),result['id']))
        self.assertEqual(work.run(self.db,result['id'],result['approval'])['status'],'BLOCKED')
        self.assertFalse(list(self.out.iterdir()))

    def test_large_or_partial_function_contract_fails_closed(self):
        from ownerchef import project_sol as sol,project_scope as scope,project_review_contracts as rc
        src=('def total(a,b):\n    """'+'x'*2100+'"""\n    return a+b').encode()
        sc=scope.select('calc.py',src,'','total',required=True)
        with self.assertRaisesRegex(ValueError,'REVIEW_CONTRACT_SIZE'):
            rc.extract({'calc.py':sol.worker_packet('calc.py',src,'multiply',sc)})
        src=('def total(a,b):\n    """short"""\n'+''.join('    x = '+repr('z'*100)+'\n' for _ in range(60))+'    return a+b').encode()
        sc=scope.select('calc.py',src,'','total@40',required=True)
        with self.assertRaisesRegex(ValueError,'REVIEW_CONTRACT_SCOPE'):
            rc.extract({'calc.py':sol.worker_packet('calc.py',src,'multiply',sc)})

    def test_contract_ledger_downgrade_denied(self):
        self.prepare_fixture()
        transport,_=test_project_sol.ProjectSolTests.transport(self)
        result=self.plan(transport)
        plan=result['plan'];del plan['review_contracts'];del plan['codex_sol']
        raw=canonical(plan)
        with self.db:self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',(raw.decode(),digest(raw),result['id']))
        with self.assertRaises(ValueError):work.run(self.db,result['id'],result['approval'])
        self.assertFalse(list(self.out.iterdir()))
