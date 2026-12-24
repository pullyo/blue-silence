import unittest
from ownerchef.document_plan import preview, validate_preview

class DocumentPlanTests(unittest.TestCase):
    def test_exact_preview(self):
        plan = preview("notice", "2027년 3월 19일", "a"*64)
        self.assertEqual(plan["field"], "행사 일시")
        self.assertFalse(plan["execution_authority"])
        self.assertEqual(validate_preview(plan), plan)
    def test_tamper(self):
        plan = preview("notice", "2027년 3월 19일", "a"*64)
        plan["value"] = "다른 값"
        with self.assertRaises(ValueError):
            validate_preview(plan)
    def test_reject_unsupported(self):
        for kind, value, source in [
            ("../other", "테스트", "a"*64),
            ("notice", "", "a"*64),
            ("notice", "a\ntext", "a"*64),
            ("notice", "a"*200, "a"*64),
            ("notice", "검증", "bad"),
        ]:
            with self.subTest(kind=kind,value=value):
                with self.assertRaises(ValueError):
                    preview(kind,value,source)

    def test_advisory_is_data_only(self):
        from ownerchef.document_plan import parse_advice
        plan = parse_advice('{"value":"2027년 3월 19일"}', "notice", "a"*64)
        self.assertFalse(plan["execution_authority"])
        for invalid in ('{"value":"a","value":"b"}', '{"value":"a","command":"anything"}', '{"value":"a","template":"report"}', 'not JSON', '{"value":null}'):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    parse_advice(invalid, "notice", "a"*64)
