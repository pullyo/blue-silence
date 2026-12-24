import unittest
from ownerchef.document_advisor import parse_proposal

class DocumentAdvisorTests(unittest.TestCase):
    def test_only_known_text_id_and_value(self):
        entries = [{"id":1,"text":"기존 문구"},{"id":2,"text":"다른 문구"}]
        self.assertEqual(parse_proposal('{"changes":[{"id":1,"value":"새 문구"}]}',entries),
                         [("기존 문구","새 문구")])
        for raw in ('{"changes":[{"id":9,"value":"새 문구"}]}',
                    '{"changes":[{"id":1,"value":"새 문구","path":"/tmp/a"}]}',
                    '{"changes":[{"id":true,"value":"새 문구"}]}',
                    '{"changes":[{"id":1,"value":"a"},{"id":1,"value":"b"}]}',
                    '{"changes":[{"id":1,"value":"새 문구","value":"다른 문구"}]}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_proposal(raw,entries)

    def test_clarification_never_returns_edits(self):
        with self.assertRaisesRegex(ValueError,"추가 확인 필요"):
            parse_proposal('{"clarify":"어떤 날짜인가요?"}',[])

    def test_single_exact_json_fence_allowed_but_extra_prose_rejected(self):
        entries=[{'id':1,'text':'기존 문구'}]
        fenced='```json\n{"changes":[{"id":1,"value":"새 문구"}]}\n```'
        self.assertEqual(parse_proposal(fenced,entries),[('기존 문구','새 문구')])
        for raw in ('설명\n'+fenced, fenced+'\n다른 명령',fenced+'\n'+fenced):
            with self.assertRaises(ValueError): parse_proposal(raw,entries)
