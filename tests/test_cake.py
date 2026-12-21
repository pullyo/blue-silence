import hashlib
from dataclasses import replace
import time
import unittest

from ownerchef.cake import build_map, Exploration
from ownerchef.contracts import BASE, Budget, Rejected, canonical
from ownerchef.worker import ContextPacker


class CakeTests(unittest.TestCase):
    def scope(self, tree=None, paths=("storage.txt","summary.txt"), **limits):
        tree = dict(BASE) if tree is None else tree
        index = build_map(tree, paths)
        session = Exploration(index, job_id="settings", card_id="storage",
                              attempt_id="attempt1", observation_id="obs1", **limits)
        return tree, index, session

    def test_incremental_and_snapshot_binding(self):
        _, old, _ = self.scope()
        same = build_map(dict(BASE), old.permitted_paths, previous_index=old)
        self.assertEqual(same.snapshot_sha256, old.snapshot_sha256)
        self.assertEqual(same.reused, 2)
        self.assertEqual(same.reindexed, 0)
        tree = dict(BASE, **{"storage.txt":"ready\n"})
        new = build_map(tree, old.permitted_paths, previous_index=old)
        self.assertEqual((new.reused,new.reindexed),(1,1))
        self.assertNotEqual(new.snapshot_sha256,old.snapshot_sha256)
        self.assertEqual(len(new.entries),2)
        self.assertNotEqual(new.source_ref("summary.txt"),old.source_ref("summary.txt"))

    def test_map_and_group_only_permitted_paths(self):
        tree, index, session = self.scope()
        overview = session.overview(tree)
        self.assertEqual(overview["level"],1)
        group = session.group(tree, "summary")
        self.assertEqual(group["level"],2)
        self.assertEqual([x["path"] for x in group["entries"]],["summary.txt"])
        self.assertNotIn("screen.txt",str(group))
        self.assertNotIn("tests/contract.txt",str(overview))
        self.assertNotIn(BASE["tests/contract.txt"],str(group))
        self.assertLessEqual(len(canonical(overview).encode()),2048)
        self.assertLessEqual(len(canonical(group).encode()),1024)
        with self.assertRaises(Rejected):
            session.group(tree,"screen")
        with self.assertRaises(Rejected):
            index.source_ref("screen.txt")

    def test_scope_fail_closed(self):
        for paths in (["/etc/passwd"],["../storage.txt"],["tests/contract.txt"],["storage.txt","storage.txt"]):
            with self.subTest(paths=paths), self.assertRaises(Rejected):
                build_map(dict(BASE),paths)
        missing=dict(BASE)
        del missing["summary.txt"]
        with self.assertRaises(Rejected):
            build_map(missing,["storage.txt"])

    def test_source_receipt_preserves_bytes_and_uses_existing_packer(self):
        content="한글\nsecond\n"
        tree,index,session=self.scope(dict(BASE, **{"storage.txt":content}))
        ref=index.source_ref("storage.txt")
        result=session.excerpt(tree,ref,1,2)
        self.assertEqual(result["level"],3)
        self.assertEqual(result["text"],content)
        self.assertEqual(result["receipt"]["returned_bytes"],len(content.encode()))
        self.assertEqual(result["receipt"]["file_content_sha256"],hashlib.sha256(content.encode()).hexdigest())
        self.assertFalse(result["receipt"]["execution_authority"])
        packer=ContextPacker({"allow_files":["storage.txt"]},8000,time.time()+10,None,12)
        pack=packer.pack(tree,tuple(result["context_request"]))
        self.assertEqual(pack[-1]["text"],"한글\nsecond")
        self.assertEqual(session.records[-1]["returned_bytes"],len(canonical(result).encode()))

    def test_stale_and_wrong_ref_denied(self):
        tree,index,session=self.scope()
        with self.assertRaises(Rejected):
            session.excerpt(dict(tree,**{"storage.txt":"different"}), index.source_ref("storage.txt"),1,1)
        with self.assertRaises(Rejected):
            session.excerpt(tree,"not-a-ref",1,1)
        with self.assertRaises(Rejected):
            session.excerpt(tree,index.source_ref("storage.txt"),1,33)
        self.assertEqual(session.queries,3)

    def test_repeated_search_budget_and_warning(self):
        tree,index,session=self.scope()
        for i in range(6):
            result=session.overview(tree)
        self.assertEqual(session.queries,6)
        self.assertGreaterEqual(session.no_new_count,3)
        self.assertTrue(result["warning"])
        with self.assertRaises(Budget):
            session.overview(tree)
        self.assertEqual(session.queries,6)

    def test_source_limits_and_exact_serialized_budget(self):
        tree,index,session=self.scope(budget_bytes=1)
        with self.assertRaises(Budget):
            session.overview(tree)
        self.assertEqual(session.used_bytes,0)
        self.assertEqual(session.queries,1)
        tree,index,session=self.scope()
        ref=index.source_ref("storage.txt")
        for _ in range(3):
            session.excerpt(tree,ref,1,1)
        with self.assertRaises(Budget):
            session.excerpt(tree,ref,1,1)
        self.assertEqual(session.excerpts,3)

    def test_finish_is_not_completion(self):
        tree,index,session=self.scope()
        session.overview(tree)
        report=session.finish("SUFFICIENT_CONTEXT")
        self.assertEqual(report["status"],"SUFFICIENT_CONTEXT")
        self.assertFalse(report["execution_authority"])
        self.assertFalse(report["os_sandbox_verified"])
        with self.assertRaises(Rejected):
            session.overview(tree)


    def test_fabricated_map_is_rejected(self):
        tree,index,_=self.scope()
        forged=replace(index,entries=(replace(index.entries[0],role="fabricated role"),index.entries[1]))
        session=Exploration(forged,job_id="settings",card_id="storage",
                            attempt_id="attempt1",observation_id="obs1")
        with self.assertRaises(Rejected):
            session.overview(tree)

    def test_reference_from_old_snapshot_is_not_reused(self):
        tree,index,_=self.scope()
        changed=dict(tree, **{"storage.txt":"changed\n"})
        new=build_map(changed,index.permitted_paths,previous_index=index)
        session=Exploration(new,job_id="settings",card_id="storage",
                            attempt_id="attempt2",observation_id="obs2")
        with self.assertRaises(Rejected):
            session.excerpt(changed,index.source_ref("summary.txt"),1,1)

    def test_exact_budget_and_timeout(self):
        tree,index,session=self.scope()
        first=session.overview(tree)
        size=len(canonical(first).encode())
        tree,index,session=self.scope(budget_bytes=size)
        session.overview(tree)
        self.assertEqual(session.used_bytes,size)
        with self.assertRaises(Budget):
            session.overview(tree)
        tree,index,session=self.scope()
        session.deadline=time.monotonic()-1
        with self.assertRaises(Budget):
            session.overview(tree)
        self.assertEqual(session.queries,0)

    def test_no_scope_expansion_via_previous_map(self):
        tree,index,_=self.scope()
        narrower=build_map(tree,["storage.txt"],previous_index=index)
        self.assertEqual(narrower.reused,0)
        self.assertEqual(narrower.reindexed,1)
        with self.assertRaises(Rejected):
            narrower.source_ref("summary.txt")


if __name__=="__main__":
    unittest.main()
