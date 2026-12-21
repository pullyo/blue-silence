"""Context storage tests use only an isolated synthetic database."""
import json
from pathlib import Path
import tempfile
import unittest

from ownerchef.context_filter import filter_output
from ownerchef.store import (
    add_context_ref, connect, locked, purge_context, purge_unreferenced_results,
    recent_context_refs, record_context_compaction, release_context_ref, search_context, search_state,
    state_root, store_context,
)


class ContextFilterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = state_root(Path(temp.name) / "state")

    @staticmethod
    def jobs(db):
        db.executemany(
            "INSERT INTO jobs(id,spec,spec_hash,status,tree,done) VALUES(?,?,?,?,?,?)",
            [(job, "{}", job, "QUEUED", "{}", "[]") for job in ("a", "b")],
        )

    def test_threshold_and_exact_serialized_bytes(self):
        raw = "한" * 5461 + "!"
        self.assertEqual(len(raw.encode()), 16_384)
        with locked(self.root), connect(self.root) as db, db:
            self.jobs(db)
            self.assertEqual(filter_output(db, "a", "card", "mock", raw), raw)
            self.assertEqual(recent_context_refs(db, "a"), [])
            report = filter_output(db, "a", "card", "mock", raw + "e")
            self.assertEqual(report["raw_bytes"], 16_385)
            self.assertEqual(report["returned_bytes"], len(json.dumps(
                report, ensure_ascii=True, separators=(",", ":")).encode()))
            self.assertGreater(float(report["saved_pct"]), 80)
            self.assertEqual(recent_context_refs(db, "a"), [report["stored_ref"]])

    def test_bounded_job_search_and_purge_with_fts_or_like(self):
        for force_like in (False, True):
            with self.subTest(force_like=force_like), locked(self.root), connect(self.root) as db, db:
                if not force_like:
                    self.jobs(db)
                else:
                    db.execute("DROP TABLE IF EXISTS context_entries_fts")
                raw = "ordinary line\n" * 2300 + "ERROR rare_condition found\n" + "tail\n" * 400
                ref = store_context(db, "a", "card", "mock", raw)
                other = store_context(db, "b", "card", "mock", raw)
                result = search_context(db, "a", "rare_condition")
                self.assertEqual([item["stored_ref"] for item in result], [ref])
                self.assertIn("rare_condition", result[0]["snippet"])
                self.assertLessEqual(result[0]["returned_bytes"], 512)
                self.assertEqual(search_context(db, "a", 'xxx%" OR *'), [])
                self.assertEqual(purge_context(db, job_id="a", source="mock"), 1)
                self.assertEqual(search_context(db, "a", "rare_condition"), [])
                self.assertEqual(recent_context_refs(db, "b"), [other])
                purge_context(db)

    def test_read_only_search_does_not_create_or_change_state(self):
        with locked(self.root), connect(self.root) as db, db:
            self.jobs(db)
            store_context(db, "b", "card", "mock", "unique marker")
        db_path = self.root / "chef.sqlite3"
        before = db_path.read_bytes()
        self.assertEqual(len(search_state(self.root, None, "unique marker")), 1)
        self.assertEqual(db_path.read_bytes(), before)
        self.assertFalse((self.root / "chef.sqlite3-wal").exists())

    def test_purge_preserves_refs_and_releases_only_explicit_owner(self):
        with locked(self.root), connect(self.root) as db, db:
            self.jobs(db)
            kept = store_context(db, "a", "card", "mock", "kept")
            dropped = store_context(db, "a", "card", "mock", "dropped")
            add_context_ref(db, kept, "a", "card", "bookmark:1")
            self.assertEqual(purge_context(db, "a"), 1)
            self.assertEqual(recent_context_refs(db, "a"), [kept])
            self.assertNotEqual(kept, dropped)
            self.assertEqual(release_context_ref(db, kept, "bookmark:1"), 1)
            self.assertEqual(purge_unreferenced_results(db, "a"), 1)

    def test_legacy_reference_and_uncertain_checks_fail_closed(self):
        with locked(self.root), connect(self.root) as db, db:
            self.jobs(db)
            kept = store_context(db, "a", "card", "mock", "kept")
            db.execute("INSERT INTO attempts(job,card,n,key,intent,receipt) VALUES(?,?,?,?,?,?)",
                       ("a", "card", 1, "key", "{}", json.dumps({"context_output": {"stored_ref": kept}})))
            self.assertEqual(purge_unreferenced_results(db), 0)
            uncertain = store_context(db, "a", "card", "mock", "uncertain")
            db.execute("UPDATE attempts SET receipt='not JSON'")
            self.assertEqual(purge_unreferenced_results(db), 0)
            self.assertEqual(recent_context_refs(db, "a"), [uncertain, kept])
            db.execute("UPDATE attempts SET receipt='{}'")
            db.execute("DROP TABLE context_refs")
            self.assertEqual(purge_unreferenced_results(db), 0)
            self.assertEqual(recent_context_refs(db, "a"), [uncertain, kept])

    def test_compaction_receipt_reference_and_event_commit_together(self):
        with locked(self.root), connect(self.root) as db:
            with db:
                self.jobs(db)
            with self.assertRaisesRegex(RuntimeError, "crash"):
                with db:
                    ref = store_context(db, "a", "card", "mock", "rolled back")
                    attempt = db.execute(
                        "INSERT INTO attempts(job,card,n,key,intent,receipt) VALUES(?,?,?,?,?,?)",
                        ("a", "card", 1, "key", "{}", json.dumps({"context_output": {"stored_ref": ref}})),
                    ).lastrowid
                    record_context_compaction(db, attempt, ref, "a", "card")
                    raise RuntimeError("crash")
            for table in ("attempts", "context_entries", "context_refs", "context_compaction_events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            with db:
                ref = store_context(db, "a", "card", "mock", "committed")
                attempt = db.execute(
                    "INSERT INTO attempts(job,card,n,key,intent,receipt) VALUES(?,?,?,?,?,?)",
                    ("a", "card", 1, "key", "{}", json.dumps({"context_output": {"stored_ref": ref}})),
                ).lastrowid
                record_context_compaction(db, attempt, ref, "a", "card")
            self.assertEqual(db.execute("SELECT event FROM context_compaction_events").fetchone()[0],
                             "COMPACTION_COMPLETED")
            self.assertEqual(purge_unreferenced_results(db), 0)

    def test_later_intent_keeps_archived_result_without_original_receipt(self):
        with locked(self.root), connect(self.root) as db, db:
            self.jobs(db)
            ref = store_context(db, "a", "dependency", "mock", "kept")
            intent = {"feedback": {"synthetic_output": {"trust": "untrusted",
                       "data": {"stored_ref": ref, "result_ref": ref}}}}
            db.execute("INSERT INTO attempts(job,card,n,key,intent) VALUES(?,?,?,?,?)",
                       ("a", "later-card", 1, "key", json.dumps(intent)))
            self.assertEqual(purge_unreferenced_results(db), 0)
            self.assertEqual(recent_context_refs(db, "a"), [ref])
            db.execute("UPDATE attempts SET intent='{}'")
            self.assertEqual(purge_unreferenced_results(db), 1)
