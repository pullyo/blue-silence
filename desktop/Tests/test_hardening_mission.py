import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ownerchef import next_mission as m

class MissionHardeningTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
    def test_stale_temporary_does_not_prevent_checkpoint(self):
        (self.root/'.mission.tmp').write_text('interrupted')
        m.write_json(self.root,{'value':1})
        self.assertEqual(m.read_json(self.root),{'value':1})
        (self.root/'.mission.json.tmp-abandoned').write_text('old partial')
        m.write_json(self.root,{'value':2})
        self.assertEqual(m.read_json(self.root),{'value':2})
    def test_candidate_materialization_interrupted_before_publish(self):
        candidate=self.root/'candidate'
        with patch.object(m.os,'rename',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                m.materialize_candidate(candidate,{'src/a.ts':'a','src/b.ts':'b'})
        self.assertFalse(candidate.exists())
        stale=self.root/'.candidate.tmp-stale';stale.mkdir()
        (stale/'partial').write_bytes(b'partial')
        m.materialize_candidate(candidate,{'src/a.ts':'a','src/b.ts':'b'})
        self.assertEqual(m.candidate_hashes(candidate),{'src/a.ts':m.hash_text('a'),'src/b.ts':m.hash_text('b')})
        m.materialize_candidate(candidate,{'src/a.ts':'overwrite'})
        self.assertEqual((candidate/'src/a.ts').read_text(),'a')
    def test_alias_case_and_unicode_and_parent(self):
        for paths in (['src/path.ts','src/PATH.ts'],['src/Folder/a.ts','src/folder/b.ts'],['src/café.ts','src/cafe\u0301.ts']):
            with self.assertRaisesRegex(ValueError,'MISSION_PATH_ALIAS'):m.unique_paths(paths)
        m.unique_paths(['src/a.ts','src/b.ts'])
    def test_preflight_failure_before_dispatch(self):
        root=self.root/'project';root.mkdir()
        plan=dict(goal='goal',requirements=[dict(id='r',acceptance='fix',tests=['tests/a.test.ts'])],
                  tasks=[dict(id='t',requirement='r',path='src/a.ts',goal='fix',anchor=None,depends_on=[],context=[])])
        def forbidden(*a,**k):self.fail('unexpected dispatch')
        def preflight(*a,**k):raise ValueError('NO_TOOLCHAIN')
        out=self.root/'out'
        with self.assertRaisesRegex(ValueError,'NO_TOOLCHAIN'):
            m.run(root,out,plan,forbidden,forbidden,forbidden,preflight=preflight)
        self.assertFalse(out.exists())

    def test_interrupted_initial_publish_never_leaves_half_journal(self):
        root=self.root/'project';root.mkdir()
        out=self.root/'out'
        plan=dict(goal='goal',requirements=[dict(id='r',acceptance='fix',tests=['tests/a.test.ts'])],
                  tasks=[dict(id='t',requirement='r',path='src/a.ts',goal='fix',anchor=None,depends_on=[],context=[])])
        def forbidden(*a,**k):self.fail('unexpected dispatch')
        def preflight(*a,**k):return dict(status='READY')
        with patch.object(m.os,'rename',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                m.run(root,out,plan,forbidden,forbidden,forbidden,preflight=preflight)
        self.assertFalse(out.exists())
    def test_current_success_is_downgraded_if_candidate_changes(self):
        root=self.root/'project';root.mkdir()
        out=self.root/'out';out.mkdir()
        candidate=out/'candidate'
        m.materialize_candidate(candidate,{'src/a.ts':'ok'})
        m.write_json(out,dict(schema=2,status='PASSED',task_status={'t':'REVIEWED'},task_errors={},calls=[],budget=2,window=1,
            requirements={'r':'REVIEWED_AND_SUITE_PASSED'},events=[],artifact=str(candidate),root=str(root),
            project_base=m.next_check.project_fingerprint(root),verification={'changes':{'src/a.ts':m.hash_text('ok')}}))
        self.assertEqual(m.inspect_status(out)['status'],'PASSED')
        (candidate/'src/a.ts').write_text('different')
        view=m.inspect_status(out)
        self.assertEqual(view['status'],'BLOCKED')
        self.assertEqual(view['reason'],'MISSION_SUCCESS_EVIDENCE_STALE')

    def test_source_change_during_packet_approval_never_dispatches(self):
        root=self.root/'project';(root/'src').mkdir(parents=True)
        source=root/'src/a.ts';source.write_text('export const a=1;\n')
        plan=dict(goal='goal',requirements=[dict(id='r',acceptance='fix',tests=['tests/a.test.ts'])],
                  tasks=[dict(id='t',requirement='r',path='src/a.ts',goal='fix',anchor=None,depends_on=[],context=[])])
        def forbidden(*a,**k):self.fail('unexpected dispatch')
        def approval(*a):source.write_text('export const a=2;\n');return True
        row=m.run(root,self.root/'out',plan,forbidden,approval,forbidden,preflight=lambda *a,**k:dict(status='READY'))
        self.assertEqual(row['reason'],'MISSION_STALE_SOURCE_AFTER_APPROVAL')
        self.assertEqual(row['calls'],[])
