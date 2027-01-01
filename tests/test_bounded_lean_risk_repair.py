import json
import unittest
import test_lean_risk_review
import test_project_sol
from ownerchef import project_work as work
from ownerchef.real_document import digest

IDS=['test_calc.T.test_mul']
class FreshLeanRiskRepairTests(unittest.TestCase):
    setUp=test_lean_risk_review.LeanRiskReviewTests.setUp
    proposal=test_lean_risk_review.LeanRiskReviewTests.proposal
    _tested=test_lean_risk_review.LeanRiskReviewTests._tested
    def failed(self):
        p,_=self.proposal(change='return a-b')
        r=self._tested(p)
        self.assertEqual(r['status'],'TESTS_FAILED')
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        return r
    def repair(self,parent,*,ids=IDS):
        base,_=test_project_sol.ProjectSolTests.transport(self)
        calls=[]
        def send(packet):
            calls.append(packet)
            answer,receipt=base('worker',packet)
            obj=json.loads(answer)
            obj['calls'][0]['arguments'].update(before='return a-b',after='return a*b')
            answer=json.dumps(obj)
            receipt['output_sha256']=digest(answer.encode())
            return answer,receipt
        result=work.repair_plan(self.db,parent['id'],['calc.py'],'Repair multiplication only',
                    bounded=True,diagnostic_index=0,oracle_tests=ids,confirm=lambda _: 'YES',transport=send)
        self.assertEqual(len(calls),1)
        return result
    def test_fresh_child_requires_new_review_and_exact_lineage(self):
        from ownerchef.project_post_test_review import run
        parent=self.failed(); child=self.repair(parent)
        with self.assertRaises(ValueError):run(self.db,child['id'],confirm=lambda _: 'YES')
        passed=self._tested(child)
        self.assertEqual(passed['status'],'TESTS_PASSED')
        self.assertEqual(passed['verification_state'],'REVIEW_REQUIRED')
        self.assertIn('BOUNDED_REPAIR_REVIEW_REQUIRED',passed['review_policy']['reasons'])
        self.assertNotEqual(passed['review_policy']['test_receipt_sha256'],parent['review_policy']['test_receipt_sha256'])
        base,_=test_project_sol.ProjectSolTests.transport(self)
        sent=[]
        def review(role,packet):
            sent.append(json.loads(packet));return base(role,packet)
        final=run(self.db,child['id'],confirm=lambda _: 'YES',transport=review)
        self.assertEqual(final['verification_state'],'VERIFIED_BY_REVIEW')
        self.assertEqual(len(sent),1)
        self.assertEqual(sent[0]['bounded_repair_lineage']['parent_goal'],parent['plan']['request'])
        self.assertEqual(sent[0]['bounded_repair_lineage']['parent_changes'],parent['plan']['changes'])
        self.assertEqual(work.status(self.db,parent['id'])['status'],'TESTS_FAILED')
    def test_cannot_downgrade_oracle_or_legacy(self):
        p=self.failed()
        with self.assertRaises(ValueError):self.repair(p,ids=None)
        with self.assertRaises(ValueError):self.repair(p,ids=['test_calc.T.test_other'])
        with self.assertRaises(ValueError):work.repair_plan(self.db,p['id'],['calc.py'],'repair legacy',infer=lambda _: self.fail('legacy'))

    def test_reviewer_cannot_reuse_either_worker_thread(self):
        from ownerchef.project_post_test_review import run
        from copy import deepcopy
        for use_parent in (True,False):
            with self.subTest(use_parent=use_parent):
                parent=self.failed(); child=self.repair(parent); self._tested(child)
                base,_=test_project_sol.ProjectSolTests.transport(self)
                marker=child['plan']['bounded_repair']
                thread=marker['lineage']['parent_worker_receipts'][0]['thread_id'] if use_parent else marker['transport_receipt']['thread_id']
                def send(role,raw):
                    msg,receipt=base(role,raw)
                    receipt['thread_id']=thread
                    return msg,receipt
                result=run(self.db,child['id'],confirm=lambda _: 'YES',transport=send)
                self.assertEqual(result['verification_state'],'REVIEW_REQUIRED')
                self.assertEqual(result['post_test_review']['reason'],'REVIEW_NOT_INDEPENDENT')
                with self.assertRaises(ValueError):
                    run(self.db,child['id'],confirm=lambda _: 'YES',transport=send)

    def test_reviewer_decline_consumed(self):
        from ownerchef.project_post_test_review import run
        parent=self.failed();child=self.repair(parent);self._tested(child)
        denied=run(self.db,child['id'],confirm=lambda _: 'NO',transport=lambda *_:self.fail('provider called'))
        self.assertEqual(denied['verification_state'],'REVIEW_REQUIRED')
        self.assertEqual(denied['post_test_review']['reason'],'REPAIR_REVIEW_CONSENT_DECLINED')
        with self.assertRaises(ValueError):run(self.db,child['id'],confirm=lambda _: 'YES',transport=lambda *_:self.fail('retried'))

    def test_parent_policy_tamper_revokes_child(self):
        parent=self.failed();child=self.repair(parent);self._tested(child)
        with self.db:self.db.execute('UPDATE project_risk_review_evidence SET decision_sha256=? WHERE job=?',('f'*64,parent['id']))
        self.assertEqual(work.status(self.db,child['id'])['status'],'BLOCKED')

    def test_child_review_tamper_revokes_verification(self):
        from ownerchef.project_post_test_review import run
        parent=self.failed();child=self.repair(parent);self._tested(child)
        base,_=test_project_sol.ProjectSolTests.transport(self)
        result=run(self.db,child['id'],confirm=lambda _: 'YES',transport=base)
        self.assertEqual(result['verification_state'],'VERIFIED_BY_REVIEW')
        with self.db:self.db.execute('UPDATE project_post_test_review_evidence SET record_sha256=? WHERE job=?',('e'*64,child['id']))
        self.assertEqual(work.status(self.db,child['id'])['status'],'BLOCKED')
