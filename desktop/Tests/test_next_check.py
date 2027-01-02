import tempfile
import unittest
from pathlib import Path
from ownerchef import next_check as nc


class NextCheckTests(unittest.TestCase):
    def test_overlay_confined_to_reviewed_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            candidate = root / "candidate"
            stage = root / "stage"
            (candidate / "src").mkdir(parents=True)
            (candidate / "src/View.tsx").write_text("export default () => <p/>")
            (candidate / "src/view.css").write_text("p {color: black}")
            self.assertEqual(len(nc.overlay(candidate, stage)), 2)
            self.assertTrue((stage / "src/View.tsx").is_file())
            for bad in ("src/example.test.ts", "src/other.py", "package.json", "src/__tests__/foo.ts", "src/.env.ts"):
                path = candidate / bad
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("invalid")
                with self.assertRaises(ValueError):
                    nc.overlay(candidate, stage)
                path.unlink()
            (candidate / "src/linked.ts").symlink_to(candidate / "src/View.tsx")
            with self.assertRaises(ValueError):
                nc.overlay(candidate, stage)

    def test_missing_empty_skipped_and_duplicate_results(self):
        import json
        root = Path("/tmp").resolve()
        path = str(root / "tests/x.test.ts")
        valid = dict(file=path, ok=True, counts=dict(tests=1,passed=1,failed=0,cancelled=0,skipped=0,todo=0))
        ids = ["tests/x.test.ts"]
        line = json.dumps(valid)
        self.assertTrue(nc.summary(root, ids, line)["complete"])
        for data in ("", line+"\n"+line, json.dumps(dict(valid,counts=dict(valid["counts"],skipped=1))),
                     json.dumps(dict(valid,counts=dict(valid["counts"],tests=0,passed=0)))):
            self.assertFalse(nc.summary(root, ids, data)["complete"])
