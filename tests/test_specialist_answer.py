from types import SimpleNamespace
import unittest

from ownerchef import agent_advisor_mlx


class SpecialistAnswerCompletionTests(unittest.TestCase):
    def test_completed_stream_returns_all_parts(self):
        chunks=[SimpleNamespace(text='첫 ',finish_reason=None),
                SimpleNamespace(text='답변',finish_reason='stop')]
        self.assertEqual(agent_advisor_mlx.completed_text(chunks),'첫 답변')

    def test_length_truncation_or_missing_stop_is_not_completed(self):
        for reason in ('length',None):
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    agent_advisor_mlx.completed_text([SimpleNamespace(text='중간 코드',finish_reason=reason)])

    def test_oversized_and_empty_answer_rejected(self):
        for text in ('','x'*8193):
            with self.subTest(size=len(text)):
                with self.assertRaises(ValueError):
                    agent_advisor_mlx.completed_text([SimpleNamespace(text=text,finish_reason='stop')])
