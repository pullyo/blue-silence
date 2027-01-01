import json
import unittest
from ownerchef import project_batch_review as b
from ownerchef.real_document import canonical,digest
from ownerchef import project_post_test_review as post

class BatchWire(unittest.TestCase):
    def fixtures(self):
        def value(i):
            sha=lambda x:digest(str(x).encode())
            plan={'root':f'/tmp/blusil-synthetic-{i}','request':f'goal {i}','snapshot_sha256':sha(i),'changes':[{'path':'calc.py','before':'a+b','after':f'a*{i}'}],'write_scope':['calc.py'],'risk_review':{},'verification_first':'v1','codex_sol':{'cards':[{'attempts':[{'receipt':{'thread_id':f'worker{i}','ended_ns':100}}]}]}}
            proof={k:sha(k+str(i)) for k in ('manifest_sha256','suite_sha256','omitted_sha256')}
            proof.update({k:0 for k in ('reported_tests','passed','skipped','failures','errors','expected_failures','unexpected_successes')})
            return {'id':f'job{i}','plan':plan,'status':'TESTS_PASSED','verification_state':'REVIEW_REQUIRED','plan_sha256':sha('plan'+str(i)),'test_receipt':proof,'review_policy':{'test_receipt_sha256':sha('receipt'+str(i)),'reasons':['MODULE_SHAPE']}}
        return [value(1),value(2)]
    def response(self,raw):
        obj=json.loads(raw)
        return {'batch_sha256':obj['batch_sha256'],'results':[{'item_sha256':v['item_sha256'],'candidate_sha256':v['review']['candidate_sha256'],'verdict':'PASS'} for v in obj['items']]}
    def receipt(self,raw,message):
        from ownerchef.codex_sol import MODEL
        return {'model':MODEL,'thread_id':'01a2caf4-221e-7351-a3c8-bd62b9b4d718','input_sha256':digest(raw),'output_sha256':digest(message.encode()),'stdout_sha256':digest(b'out'),'started_ns':101,'ended_ns':102,'usage':{'input_tokens':123,'cached_input_tokens':0,'output_tokens':20}}
    def test_all_bindings_result(self):
        values=self.fixtures(); raw=b.prepare(values); obj=json.loads(raw)
        self.assertEqual(len(obj['items']),2)
        for item,value in zip(obj['items'],values):
            single,_=post.packet(value)
            self.assertEqual(item['item_sha256'],digest(single))
            self.assertEqual(item['review'],json.loads(single))
        answer=canonical(self.response(raw)).decode()
        self.assertEqual(b.validate(values,raw,answer,self.receipt(raw,answer)),['PASS','PASS'])
    def test_malformed_partial_extra_duplicate_cross_binding(self):
        values=self.fixtures(); raw=b.prepare(values)
        for case in ('partial','extra','duplicate','cross','reason','unexpected_field','bad_batch'):
            r=self.response(raw)
            if case=='partial':r['results'].pop()
            if case=='extra':r['results'].append(dict(r['results'][0]))
            if case=='duplicate':r['results'][1]=dict(r['results'][0])
            if case=='cross':r['results'][0]['candidate_sha256']=r['results'][1]['candidate_sha256']
            if case=='reason':r['results'][0].update(verdict='FAIL',reason_code='wrong')
            if case=='unexpected_field':r['results'][0]['text']='x'
            if case=='bad_batch':r['batch_sha256']='0'*64
            answer=canonical(r).decode()
            with self.subTest(case=case),self.assertRaises(ValueError): b.validate(values,raw,answer,self.receipt(raw,answer))
    def test_fail_reason_and_independent_thread(self):
        values=self.fixtures();raw=b.prepare(values);r=self.response(raw)
        r['results'][1].update(verdict='FAIL',reason_code='LOGIC_ERROR',affected_path='calc.py')
        answer=canonical(r).decode()
        self.assertEqual(b.validate(values,raw,answer,self.receipt(raw,answer)),['PASS','FAIL'])
        values[0]['plan']['codex_sol']['cards'][0]['attempts'][0]['receipt']['thread_id']=self.receipt(raw,answer)['thread_id']
        with self.assertRaisesRegex(ValueError,'BATCH_REVIEW_NOT_INDEPENDENT'): b.validate(values,raw,answer,self.receipt(raw,answer))
    def test_scope_limits(self):
        values=self.fixtures()
        for invalid in ([values[0]],values*3,[values[0],values[0]]):
            with self.assertRaises(ValueError): b.prepare(invalid)
        values[1]['plan']['root']=values[0]['plan']['root']
        with self.assertRaises(ValueError): b.prepare(values)

    def test_single_call_separate_consent_and_no_adoption(self):
        import sqlite3
        from unittest.mock import patch
        values=self.fixtures(); by_id={v['id']:v for v in values}; calls=[]; confirmations=[]
        db=sqlite3.connect(':memory:')
        def send(role,raw):
            calls.append((role,raw))
            msg=canonical(self.response(raw)).decode()
            return msg,self.receipt(raw,msg)
        def confirm_item(job,raw):
            confirmations.append((job,raw));return 'YES'
        def confirm_batch(raw):
            confirmations.append(('aggregate',raw));return 'YES'
        with patch('ownerchef.project_work.status',side_effect=lambda _,job:by_id[job]):
            rec=b.run(db,list(by_id),confirm_item=confirm_item,confirm_batch=confirm_batch,transport=send)
            self.assertEqual(rec['verdicts'],['PASS','PASS'])
            self.assertFalse(rec['adopted'])
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0][0],'review_batch')
            self.assertEqual(confirmations[-1],('aggregate',calls[0][1]))
            self.assertEqual(confirmations[:2],[(v['id'],post.packet(v)[0]) for v in values])
            self.assertTrue(all(v['verification_state']=='REVIEW_REQUIRED' for v in values))
            with self.assertRaises(sqlite3.IntegrityError):
                b.run(db,list(by_id),confirm_item=confirm_item,confirm_batch=confirm_batch,transport=send)
            self.assertEqual(len(calls),1)
            self.assertEqual(b.read(db,list(by_id)),rec)
            db.execute('UPDATE experiment_batch_review SET record_sha256=?',('0'*64,))
            with self.assertRaisesRegex(ValueError,'BATCH_REVIEW_RECORD_BINDING'):
                b.read(db,list(by_id))
        self.assertEqual(db.execute('SELECT count(*) FROM experiment_batch_review').fetchone()[0],1)
        self.assertEqual(db.execute('SELECT count(*) FROM experiment_batch_review_jobs').fetchone()[0],2)
        db.close()

    def test_decline_or_changed_evidence_no_call(self):
        import sqlite3
        from unittest.mock import patch
        values=self.fixtures();by_id={v['id']:v for v in values}
        db=sqlite3.connect(':memory:')
        with patch('ownerchef.project_work.status',side_effect=lambda _,job:dict(by_id[job])):
            for item,batch in (('NO','YES'),('YES','NO')):
                self.assertIsNone(b.run(db,list(by_id),confirm_item=lambda *args:item,confirm_batch=lambda _:batch,transport=lambda *args:self.fail('no call')))
            def change(_):
                by_id[values[0]['id']]={**values[0],'status':'BLOCKED'}
                return 'YES'
            with self.assertRaisesRegex(ValueError,'BATCH_REVIEW_EVIDENCE_CHANGED'):
                b.run(db,list(by_id),confirm_item=lambda *args:'YES',confirm_batch=change,transport=lambda *args:self.fail('no call'))
        db.close()

    def test_mixed_result_equal_path_distinct_roots_matches_individual(self):
        values=self.fixtures()
        self.assertEqual(values[0]['plan']['write_scope'],values[1]['plan']['write_scope'])
        self.assertNotEqual(values[0]['plan']['root'],values[1]['plan']['root'])
        values[0]['review_policy']['reasons']=['ORACLE_INCOMPLETE_PASS']
        raw=b.prepare(values);r=self.response(raw)
        r['results'][1].update(verdict='FAIL',reason_code='LOGIC_ERROR',affected_path='calc.py')
        answer=canonical(r).decode()
        batch=b.validate(values,raw,answer,self.receipt(raw,answer))
        singles=[]
        for value,result in zip(values,r['results']):
            single,tag=post.packet(value)
            single_answer=canonical({k:v for k,v in result.items() if k!='item_sha256'}).decode()
            singles.append(post._result(value,single,tag,single_answer,self.receipt(single,single_answer)))
        self.assertEqual(batch,singles)
        self.assertEqual(b.preview_states(values,batch),['REVIEW_PASSED_ORACLE_INCOMPLETE','REVIEW_REJECTED_EXPERIMENT_ONLY'])
        self.assertTrue(all(v['verification_state']=='REVIEW_REQUIRED' for v in values))

    def test_bounded_repair_lineage_not_batch_eligible(self):
        # Repair-specific consent/lineage/thread checks remain in individual lane.
        values=self.fixtures()
        values[1]['plan']['bounded_repair']={}
        with self.assertRaisesRegex(ValueError,'BATCH_REVIEW_SCOPE'):
            b.prepare(values)
