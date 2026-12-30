"""Regression against the actual Codex 0.179.0 Sol wire format."""
import json
import unittest
from ownerchef.codex_sol import EventStream, Failure


class RealSolEventTests(unittest.TestCase):
    events = [
        {'type': 'thread.started', 'thread_id': '01a2b663-96f6-76d1-96e0-b123e2fb2d1f'},
        {'type': 'turn.started'},
        {'type': 'item.completed', 'item': {'id': 'item_0', 'type': 'agent_message',
                                            'text': '{}', 'phase': 'final_answer'}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 19857, 'cached_input_tokens': 10496,
                                             'cache_write_input_tokens': 0,
                                             'output_tokens': 39, 'reasoning_output_tokens': 0}},
    ]

    def test_live_schema_with_phase_and_extra_usage(self):
        stream = EventStream()
        for event in self.events:
            stream.feed(json.dumps(event).encode() + b'\n')
        self.assertEqual(stream.finish(), '{}')
        self.assertEqual(stream.usage['reasoning_output_tokens'], 0)

    def test_commentary_is_not_a_final_answer(self):
        stream = EventStream()
        bad = [*self.events[:2], {'type': 'item.completed', 'item':
                   {'id': 'item_0', 'type': 'agent_message', 'text': '{}', 'phase': 'commentary'}}]
        with self.assertRaises(Failure):
            for event in bad:
                stream.feed(json.dumps(event).encode() + b'\n')

    def test_unknown_usage_is_rejected(self):
        stream = EventStream()
        bad = [*self.events[:3], {'type': 'turn.completed',
               'usage': self.events[-1]['usage'] | {'unrecognized': 1}}]
        with self.assertRaises(Failure):
            for event in bad:
                stream.feed(json.dumps(event).encode() + b'\n')


class ConsentDisplayTests(unittest.TestCase):
    def test_visible_korean_and_hidden_control_characters(self):
        from ownerchef.project_sol import consent_lines
        from ownerchef.real_document import canonical
        rendered = '\n'.join(consent_lines([canonical(
            {'goal': '가격을 수정해줘', 'source': '한국어\u202e\x1b[2J', 'path': 'price.py'})]))
        self.assertIn('가격을 수정해줘', rendered)
        self.assertIn('한국어', rendered)
        self.assertNotIn('\u202e', rendered)
        self.assertNotIn('\x1b', rendered)
        self.assertIn(r'\u202e', rendered)

class ContractReviewPromptTests(unittest.TestCase):
    def test_legacy_and_opt_in_contract_prompt_are_distinct(self):
        from unittest.mock import patch
        from ownerchef import codex_sol as c
        from ownerchef.real_document import canonical
        payloads=[]
        def process(args,**kwargs):
            payloads.append(kwargs['payload'])
            kwargs['timing'].extend([1,2])
            raw=b''.join(json.dumps(e).encode()+b'\n' for e in RealSolEventTests.events)
            kwargs['on_stdout'](raw)
            return 0,raw,b''
        legacy=canonical({'goal':'fix','changes':[],'candidate_sha256':'0'*64})
        contract=canonical({'goal':'fix','changes':[],'candidate_sha256':'0'*64,'contracts':[]})
        with patch.object(c,'_process',side_effect=process):
            transport=c.CodexTransport('/usr/bin/true')
            transport('review',legacy)
            transport('review',contract)
        self.assertTrue(payloads[0].endswith(c.INSTRUCTIONS['review'].encode()+b'\n\n'+legacy))
        self.assertTrue(payloads[1].endswith(c.INSTRUCTIONS['review_contracts'].encode()+b'\n\n'+contract))
        self.assertNotEqual(c.INSTRUCTIONS['review'],c.INSTRUCTIONS['review_contracts'])
