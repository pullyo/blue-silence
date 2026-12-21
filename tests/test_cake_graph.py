import unittest
from ownerchef.cake import build_map, Exploration
from ownerchef.contracts import BASE, Budget, Rejected, canonical


class CakeGraphTests(unittest.TestCase):
    def make(self,paths=("storage.txt","screen.txt","summary.txt")):
        tree=dict(BASE)
        i=build_map(tree,paths)
        return tree,i,Exploration(i,job_id="settings",card_id="summary",
                                  attempt_id="a1",observation_id="o1")

    def test_graph_map_directions_and_provenance(self):
        tree,index,e=self.make()
        view=e.graph_map(tree)
        nodes={n["path"]:n for n in view["nodes"]}
        self.assertEqual(view["level"],1)
        self.assertEqual(view["edge_count"],2)
        self.assertEqual(nodes["summary.txt"]["out_degree"],2)
        self.assertEqual(nodes["storage.txt"]["in_degree"],1)
        detail=e.neighbors(tree,index.source_ref("summary.txt"),direction="out")
        self.assertEqual(detail["level"],2)
        self.assertEqual({x["path"] for x in detail["neighbors"]},{"storage.txt","screen.txt"})
        self.assertTrue(all(x["kind"]=="declared_dependency" for x in detail["neighbors"]))
        back=e.neighbors(tree,index.source_ref("storage.txt"),direction="in")
        self.assertEqual([x["path"] for x in back["neighbors"]],["summary.txt"])
        self.assertLessEqual(len(canonical(detail).encode()),1024)

    def test_graph_to_source_in_same_scope(self):
        tree,index,e=self.make()
        e.graph_map(tree)
        detail=e.neighbors(tree,index.source_ref("summary.txt"),limit=1)
        self.assertEqual(len(detail["neighbors"]),1)
        self.assertTrue(detail["has_more"])
        ref=detail["neighbors"][0]["source_ref"]
        source=e.excerpt(tree,ref,1,1)
        self.assertEqual(source["level"],3)
        self.assertFalse(source["receipt"]["execution_authority"])
        self.assertEqual(e.queries,3)
        self.assertEqual(e.excerpts,1)

    def test_narrow_scope_does_not_expose_hidden_edges_or_references(self):
        tree,index,e=self.make(("summary.txt","storage.txt"))
        overview=e.graph_map(tree)
        self.assertEqual(overview["edge_count"],1)
        self.assertNotIn("screen.txt",str(overview))
        detail=e.neighbors(tree,index.source_ref("summary.txt"))
        self.assertEqual([x["path"] for x in detail["neighbors"]],["storage.txt"])
        full=build_map(tree,("summary.txt","storage.txt","screen.txt"))
        with self.assertRaises(Rejected):
            e.neighbors(tree,full.source_ref("screen.txt"))

    def test_graph_and_legacy_share_caps(self):
        tree,index,e=self.make()
        for _ in range(3):
            e.graph_map(tree)
            e.overview(tree)
        self.assertEqual(e.queries,6)
        with self.assertRaises(Budget):
            e.neighbors(tree,index.source_ref("summary.txt"))

    def test_stale_invalid_direction_and_limit_denied(self):
        tree,index,e=self.make()
        ref=index.source_ref("summary.txt")
        with self.assertRaises(Rejected):
            e.neighbors(tree,ref,direction="recursive")
        with self.assertRaises(Rejected):
            e.neighbors(tree,ref,limit=99)
        changed=dict(tree, **{"storage.txt":"new"})
        with self.assertRaises(Rejected):
            e.neighbors(changed,ref)
        self.assertEqual(e.queries,3)
        self.assertEqual(e.used_bytes,0)


if __name__=="__main__":
    unittest.main()
