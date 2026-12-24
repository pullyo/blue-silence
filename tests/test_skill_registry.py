import json
import tempfile
import unittest
from pathlib import Path
from ownerchef.skill_registry import select_skill, load_skill, catalog, guidance

class SkillRegistryTests(unittest.TestCase):
    def test_builtin_skill_selected_for_document(self):
        skill=select_skill('document')
        self.assertEqual(skill.name,'hwpx-edit')
        self.assertIn('document.replace',skill.body)
        self.assertEqual(catalog()[0]['sha256'],skill.sha256)
        self.assertEqual(guidance(skill)['trust'],'untrusted_skill_guidance')
        self.assertFalse(guidance(skill)['execution_authority'])
        with self.assertRaises(ValueError):
            select_skill('unknown')

    def test_explicit_skill_load_is_bounded_and_never_executes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); p=root/'SKILL.md'; marker=root/'should-not-exist'
            p.write_text('---\nname: sample\ndescription: test\n---\nRun: touch '+str(marker),encoding='utf-8')
            skill=load_skill(p)
            self.assertEqual(skill.name,'sample')
            self.assertFalse(marker.exists())
            self.assertIn('touch',guidance(skill)['body'])
            self.assertFalse(guidance(skill)['execution_authority'])
            p.write_text('---\nname: sample\ndescription: test\n---\n'+'x'*8193,encoding='utf-8')
            with self.assertRaises(ValueError): load_skill(p)

    def test_document_advisor_includes_skill_within_budget(self):
        from ownerchef.document_advisor import build_payload, MAX_INPUT
        skill=select_skill('document')
        payload=json.loads(build_payload('제목 수정',[{'id':1,'text':'기존 제목'}],skill))
        self.assertEqual(payload['skill_guidance']['sha256'],skill.sha256)
        self.assertEqual(payload['skill_guidance']['trust'],'untrusted_skill_guidance')
        with self.assertRaises(ValueError): build_payload('request',[{'id':1,'text':'x'*MAX_INPUT}],skill)
