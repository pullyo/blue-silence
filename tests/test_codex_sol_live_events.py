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
