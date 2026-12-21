import unittest

from ownerchef.advisor import build_prompt, parse_reply, baseline


class AdvisorTests(unittest.TestCase):
    def test_prompt_is_small_and_treats_text_as_data(self):
        prompt = build_prompt("다시 이어서 해줘")
        self.assertIn("untrusted", prompt)
        self.assertLessEqual(len(prompt.encode()), 2048)
        with self.assertRaises(ValueError):
            build_prompt("가" * 300)

    def test_closed_output_is_advisory_only(self):
        result = parse_reply('{"intent":"storage_first"}')
        self.assertEqual(result["intent"], "storage_first")
        self.assertFalse(result["execution_authority"])
        self.assertTrue(result["review_required"])

    def test_invalid_and_duplicate_json_fail_closed(self):
        for raw in ('{"intent":"arbitrary"}', '{"intent":"resume","tool":"shell"}',
                    '{"intent":"pause","intent":"resume"}', 'not json', ' ' * 257):
            with self.subTest(raw=raw):
                result = parse_reply(raw)
                self.assertEqual(result["intent"], "review")
                self.assertFalse(result["valid"])
                self.assertFalse(result["execution_authority"])

    def test_existing_phrase_baseline(self):
        self.assertEqual(baseline("계속해줘"), "resume")
        self.assertEqual(baseline("화면 먼저 해줘"), "screen_first")
        self.assertEqual(baseline("다른 목표로 변경해"), "review")
