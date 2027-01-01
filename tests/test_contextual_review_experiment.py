"""Synthetic-only tests of contextual packet binding; no reviewer call."""
import json
import unittest
from unittest.mock import patch
from ownerchef import project_reviewer_context as ctx
from ownerchef.real_document import canonical,digest
from ownerchef import project_sol,project_dependencies
class ContextWireTests(unittest.TestCase):
    def value(self):
        plan={'snapshot_sha256':'a'*64,'changes':[{'path':'calc.py','scope':{'first':1,'last':2,'definition_first':1,'definition_last':2,'stop':20,'end':20}}], 'risk_review':{},'verification_first':'v1','dependency_context_version':'v2','write_scope':['calc.py']}
        return {'id':'job','plan':plan,'status':'TESTS_PASSED','verification_state':'REVIEW_REQUIRED'}
    def test_scope_and_no_adoption(self):
        v=self.value()
        self.assertIs(ctx._eligible(v),v)
        for key,bad in [('status','TESTS_FAILED'),('verification_state','VERIFIED_BY_POLICY'),('post_test_review',{'verdict':'PASS'})]:
            with self.assertRaisesRegex(ValueError,'CONTEXT_REVIEW_SCOPE'):
                ctx._eligible(v|{key:bad})
    def test_complete_scope_only(self):
        v=self.value()['plan']['changes'][0]['scope']
        self.assertTrue(ctx._scope_complete(v))
        self.assertFalse(ctx._scope_complete(v|{'last':1}))
    def test_context_hash_changes_tag_and_no_old_packet_mutation(self):
        v=self.value();evidence={'test_receipt_sha256':'c'*64}
        base=canonical({'goal':'goal','changes':[],'candidate_sha256':'d'*64,'trusted_test_evidence':evidence})
        context={'version':ctx.VERSION,'original_scope':'def f(): return 1','candidate_scope':'def f(): return 2','dependency_context':{}}
        with patch('ownerchef.project_reviewer_context._value',return_value=v),patch('ownerchef.project_reviewer_context._context',return_value=context),patch('ownerchef.project_post_test_review.packet',return_value=(base,'d'*64)):
            raw,tag=ctx.packet(None,'job')
            obj=json.loads(raw)
            self.assertEqual(obj['trusted_test_evidence']['review_context_sha256'],digest(canonical(context)))
            self.assertEqual(tag,digest(canonical(obj['trusted_test_evidence'])))
            self.assertEqual(ctx.verify_packet(None,'job',raw),tag)
            with self.assertRaisesRegex(ValueError,'CONTEXT_REVIEW_PACKET_MISMATCH'):ctx.verify_packet(None,'job',base)
            self.assertNotIn('review_context',json.loads(base))
    def test_packet_size_fail_closed(self):
        base=canonical({'goal':'goal','changes':[],'candidate_sha256':'d'*64,'trusted_test_evidence':{}})
        with patch('ownerchef.project_reviewer_context._value',return_value=self.value()),patch('ownerchef.project_reviewer_context._context',return_value={'original_scope':'a'*13000}),patch('ownerchef.project_post_test_review.packet',return_value=(base,'d'*64)):
            with self.assertRaisesRegex(ValueError,'CODEX_INPUT_LIMIT'):ctx.packet(None,'job')

    def test_compact_and_full_have_distinct_bound_tags(self):
        base=canonical({'goal':'goal','changes':[],'candidate_sha256':'d'*64,'trusted_test_evidence':{}})
        def context(db,v,compact=False):
            return {'version':ctx.COMPACT_VERSION if compact else ctx.VERSION,'original_scope':'def f(): return 1',
                    'candidate_scope_sha256':digest(b'def f(): return 2'),**({} if compact else {'candidate_scope':'def f(): return 2'})}
        with patch('ownerchef.project_reviewer_context._value',return_value=self.value()),patch('ownerchef.project_reviewer_context._context',side_effect=context),patch('ownerchef.project_post_test_review.packet',return_value=(base,'d'*64)):
            raw,tag=ctx.packet(None,'job',compact=True); full,full_tag=ctx.packet(None,'job')
            self.assertNotEqual(tag,full_tag)
            self.assertEqual(ctx.verify_packet(None,'job',raw,compact=True),tag)
            with self.assertRaisesRegex(ValueError,'CONTEXT_REVIEW_PACKET_MISMATCH'):ctx.verify_packet(None,'job',raw)
            self.assertNotIn('candidate_scope',json.loads(raw)['review_context'])
    def test_experimental_batch_same_context_and_binding(self):
        values=[{'id':'a'},{'id':'b'}]
        def p(db,j,compact=False):
            self.assertTrue(compact)
            return canonical({'candidate_sha256':j,'review_context':{'version':ctx.COMPACT_VERSION}}),j
        with patch('ownerchef.project_reviewer_context._value',side_effect=lambda db,j:next(x for x in values if x['id']==j)),patch('ownerchef.project_batch_review.prepare'),patch('ownerchef.project_reviewer_context.packet',side_effect=p):
            raw=ctx.batch_packet(None,['a','b'],compact=True)
            self.assertEqual(ctx.verify_batch_packet(None,['a','b'],raw,compact=True),digest(raw))
            self.assertEqual(len(json.loads(raw)['items']),2)
            with self.assertRaisesRegex(ValueError,'CONTEXT_REVIEW_BATCH_MISMATCH'):
                ctx.verify_batch_packet(None,['b','a'],raw,compact=True)
