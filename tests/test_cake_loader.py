import hashlib
import unittest

from ownerchef.cake_loader import VERSION, load_preview
from ownerchef.contracts import Budget, Rejected, digest


def source(alias, text):
    return {"alias": alias, "text": text,
            "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def snapshot(aliases, entries):
    return digest([VERSION, sorted(aliases), sorted(
        [r["alias"], r["content_sha256"]] +
        ([digest(r["ast_counts"])] if "ast_counts" in r else [])
        for r in entries)])


class CakeLoaderTests(unittest.TestCase):
    def test_preview_returns_metadata_not_source_or_execution(self):
        rows = [source("fixture/example.txt", "hello\nworld\n"),
                source("fixture/note.txt", "안녕\n")]
        aliases = [r["alias"] for r in rows]
        result = load_preview(rows, approved_aliases=aliases,
                              expected_snapshot_sha256=snapshot(aliases, rows))
        self.assertEqual(result["mode"], "PREVIEW_ONLY")
        self.assertFalse(result["execution_authority"])
        self.assertFalse(result["os_sandbox_verified"])
        self.assertEqual(result["dependency_status"], "UNKNOWN")
        self.assertEqual(result["snapshot_sha256"], snapshot(aliases, rows))
        self.assertEqual(result["entries"][0]["line_count"], 2)
        self.assertEqual([r["alias"] for r in result["entries"]], aliases)
        self.assertTrue(all("text" not in r for r in result["entries"]))

    def test_rejects_out_of_scope_missing_duplicate_and_bad_alias(self):
        row = source("fixture/note.txt", "hello")
        cases = [
            ([row], ["fixture/other.txt"]),
            ([], [row["alias"]]),
            ([row, row], [row["alias"]]),
            ([source("../note.txt", "hello")], ["../note.txt"]),
            ([source("/note.txt", "hello")], ["/note.txt"]),
        ]
        for rows, aliases in cases:
            with self.subTest(rows=rows, aliases=aliases), self.assertRaises(Rejected):
                load_preview(rows, approved_aliases=aliases,
                             expected_snapshot_sha256=snapshot(aliases, rows))

    def test_rejects_stale_content_or_snapshot(self):
        row = source("fixture/source.txt", "before")
        aliases = [row["alias"]]
        expected = snapshot(aliases, [row])
        for entry in (row | {"text": "changed"}, source(row["alias"], "changed")):
            with self.subTest(entry=entry), self.assertRaises(Rejected):
                load_preview([entry], approved_aliases=aliases,
                             expected_snapshot_sha256=expected)

    def test_combined_serialized_input_budget(self):
        row = source("fixture/note.txt", "안녕 world")
        rows, aliases = [row], [row["alias"]]
        expected = snapshot(aliases, rows)
        r = load_preview(rows, approved_aliases=aliases, expected_snapshot_sha256=expected)
        amount = r["serialized_input_bytes"]
        self.assertGreater(amount, len(row["text"].encode("utf-8")))
        self.assertEqual(load_preview(rows, approved_aliases=aliases,
                                      expected_snapshot_sha256=expected, max_bytes=amount), r)
        with self.assertRaises(Budget):
            load_preview(rows, approved_aliases=aliases, expected_snapshot_sha256=expected,
                         max_bytes=amount - 1)

    def test_rejects_oversize_and_extra_metadata(self):
        row = source("fixture/note.txt", "x" * 4097)
        for bad in (row, source("fixture/note.txt", "x") | {"command": "not allowed"}):
            aliases = [bad["alias"]]
            with self.subTest(alias=bad["alias"]), self.assertRaises((Budget, Rejected)):
                load_preview([bad], approved_aliases=aliases,
                             expected_snapshot_sha256=snapshot(aliases, [bad]))

    def test_optional_structural_counts_bound_and_marked_unverified(self):
        row = source("fixture/example.txt", "sample source") | {
            "ast_counts": {"function_defs": 2, "class_defs": 1}}
        aliases = [row["alias"]]
        expected = snapshot(aliases, [row])
        result = load_preview([row], approved_aliases=aliases,
                              expected_snapshot_sha256=expected)
        entry = result["entries"][0]
        self.assertEqual(entry["metadata_status"], "UNVERIFIED_CALLER")
        self.assertEqual(entry["ast_counts"], row["ast_counts"])
        self.assertEqual(entry["metadata_sha256"], digest(row["ast_counts"]))
        self.assertEqual(result["dependency_status"], "UNKNOWN")
        for modified in (row | {"ast_counts": {"function_defs": 3}},
                         {k: v for k, v in row.items() if k != "ast_counts"}):
            with self.assertRaises(Rejected):
                load_preview([modified], approved_aliases=aliases,
                             expected_snapshot_sha256=expected)

    def test_structural_counts_strict_schema(self):
        base = source("fixture/example.txt", "sample")
        aliases = [base["alias"]]
        for counts in ({"paths": 1}, {"function_defs": True}, {"class_defs": -1},
                       {"imports": 4097}, {"function_defs": "fake"}, {}, []):
            row = base | {"ast_counts": counts}
            with self.subTest(counts=counts), self.assertRaises(Rejected):
                load_preview([row], approved_aliases=aliases,
                             expected_snapshot_sha256=snapshot(aliases, [row]))
