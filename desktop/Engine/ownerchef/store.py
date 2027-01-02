"""Trusted local state. SQLite WAL with synchronous durable writes."""
from contextlib import contextmanager, suppress
import fcntl
import json
import os
from pathlib import Path
import sqlite3

from .orchestration import SCHEMA as ORCHESTRATION_SCHEMA
from .document_execution import SCHEMA as DOCUMENT_SCHEMA
from .mcp_bridge import SCHEMA as MCP_SCHEMA
from .agent_runtime import SCHEMA as AGENT_SCHEMA
from .project_work import SCHEMA as PROJECT_SCHEMA
from .kimchi_runtime import SCHEMA as KIMCHI_SCHEMA
from .skill_registry import SCHEMA as SKILL_SCHEMA
from .kimchi_skill import SCHEMA as SKILL_MEMORY_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, spec TEXT NOT NULL, spec_hash TEXT NOT NULL UNIQUE,
 status TEXT NOT NULL, reason TEXT, tree TEXT NOT NULL, done TEXT NOT NULL,
 snapshot_hash TEXT, verification TEXT, last_check TEXT, repairs INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS attempts (
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), card TEXT NOT NULL,
 n INTEGER NOT NULL, key TEXT NOT NULL UNIQUE, intent TEXT NOT NULL,
 receipt TEXT, UNIQUE(job,card,n)
);
-- Versioned receipt seals for jobs created by this implementation. Existing
-- jobs remain readable: a migration must never manufacture execution evidence.
CREATE TABLE IF NOT EXISTS attempt_receipt_seal_jobs (
 job TEXT PRIMARY KEY REFERENCES jobs(id), version INTEGER NOT NULL CHECK(version=1)
);
CREATE TABLE IF NOT EXISTS attempt_receipt_seals (
 seq INTEGER PRIMARY KEY REFERENCES attempts(seq), job TEXT NOT NULL REFERENCES jobs(id),
 envelope_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exact_approvals (
 id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), card TEXT NOT NULL,
 arguments TEXT NOT NULL, args_sha256 TEXT NOT NULL, observation_id TEXT NOT NULL,
 base_state_hash TEXT NOT NULL, approved_at REAL, consumed_at REAL,
 attempt_seq INTEGER UNIQUE REFERENCES attempts(seq)
);
CREATE TABLE IF NOT EXISTS notification_leases (
 id TEXT PRIMARY KEY REFERENCES exact_approvals(id), job TEXT NOT NULL REFERENCES jobs(id),
 status TEXT NOT NULL CHECK(status IN ('PENDING','DELIVERED','CANCELLED')),
 expires_at REAL NOT NULL
);
DROP TRIGGER IF EXISTS notification_leases_cancel_terminal;
CREATE TRIGGER IF NOT EXISTS notification_leases_cancel_closed
AFTER UPDATE OF status ON jobs
WHEN NEW.status IN ('BLOCKED','REJECTED','FAILED','VERIFIED','CANCELLED','READY_TO_VERIFY')
BEGIN
 UPDATE notification_leases SET status='CANCELLED' WHERE job=NEW.id AND status='PENDING';
END;
CREATE TABLE IF NOT EXISTS snapshots (hash TEXT PRIMARY KEY, tree TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intermediate_checkpoints (
 job TEXT PRIMARY KEY REFERENCES jobs(id), contract_hash TEXT NOT NULL,
 snapshot_hash TEXT NOT NULL REFERENCES snapshots(hash), receipts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_entries (
 id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT NOT NULL REFERENCES jobs(id),
 card TEXT NOT NULL, source TEXT NOT NULL, raw_text TEXT NOT NULL, raw_bytes INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS context_entries_job ON context_entries(job,id);
CREATE TABLE IF NOT EXISTS context_refs (
 entry_id INTEGER NOT NULL REFERENCES context_entries(id), owner TEXT NOT NULL,
 PRIMARY KEY(entry_id, owner)
);
CREATE TABLE IF NOT EXISTS context_compaction_events (
 attempt_seq INTEGER PRIMARY KEY REFERENCES attempts(seq),
 event TEXT NOT NULL CHECK(event='COMPACTION_COMPLETED')
);
CREATE TABLE IF NOT EXISTS checks (
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
 snapshot_hash TEXT NOT NULL REFERENCES snapshots(hash), receipt TEXT NOT NULL
);
"""

def state_root(path, *, create=True):
    path = Path(path).expanduser().absolute()
    if create:
        try:
            path.mkdir(mode=0o700)
            with (path / ".owner-chef-state").open("x", encoding="utf-8") as out:
                out.write("synthetic-owner-chef-v1\n")
        except FileExistsError:
            pass
    marker = path / ".owner-chef-state"
    if path.is_symlink() or marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 100:
        raise ValueError("state must be a new directory or an Owner-Chef state directory")
    if marker.read_text() != "synthetic-owner-chef-v1\n":
        raise ValueError("incompatible state")
    return path.resolve()

@contextmanager
def locked(root, *, read_only=False):
    flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
    fd = os.open(root / ".controller.lock", flags | os.O_NOFOLLOW, 0o600)
    try:
        try:
            lock = fcntl.LOCK_SH if read_only else fcntl.LOCK_EX
            fcntl.flock(fd, lock | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("an active controller owns this state") from exc
        yield
    finally:
        os.close(fd)

@contextmanager
def connect(root, *, read_only=False):
    path = root / "chef.sqlite3"
    if path.is_symlink():
        raise ValueError("state database cannot be a symbolic link")
    if read_only:
        # Do not create a missing database, initialize schemas, or migrate a query.
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()
        return
    db = sqlite3.connect(path, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA + ORCHESTRATION_SCHEMA + DOCUMENT_SCHEMA + MCP_SCHEMA + AGENT_SCHEMA + PROJECT_SCHEMA + KIMCHI_SCHEMA + SKILL_SCHEMA + SKILL_MEMORY_SCHEMA)
        _init_context_fts(db)
        yield db
    finally:
        db.close()

def _missing_fts(exc):
    return "no such module: fts5" in str(exc).lower()


def _init_context_fts(db):
    needs_rebuild = not _table(db, "context_entries_fts")
    try:
        with db:
            db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS context_entries_fts
                          USING fts5(raw_text, content='context_entries', content_rowid='id')""")
            if needs_rebuild:
                db.execute("INSERT INTO context_entries_fts(context_entries_fts) VALUES('rebuild')")
    except sqlite3.OperationalError as exc:
        if not _missing_fts(exc):
            raise


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def _index(db, sql, params):
    if _table(db, "context_entries_fts"):
        try:
            db.execute(sql, params)
        except sqlite3.OperationalError as exc:
            if not _missing_fts(exc):
                raise


def store_context(db, job_id, card_id, source, raw_text):
    """Record untrusted synthetic output in the caller's write transaction."""
    from .contracts import identifier
    for value in (job_id, card_id, source):
        identifier(value)
    if not isinstance(raw_text, str):
        raise ValueError("context output must be text")
    seq = db.execute(
        "INSERT INTO context_entries(job,card,source,raw_text,raw_bytes) VALUES (?,?,?,?,?)",
        (job_id, card_id, source, raw_text, len(raw_text.encode("utf-8"))),
    ).lastrowid
    _index(db, "INSERT INTO context_entries_fts(rowid,raw_text) VALUES(?,?)", (seq, raw_text))
    return seq


def recent_context_refs(db, job_id, limit=16):
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("invalid context limit")
    if not _table(db, "context_entries"):
        return []
    return [row[0] for row in db.execute(
        "SELECT id FROM context_entries WHERE job=? ORDER BY id DESC LIMIT ?", (job_id, limit))]


def search_context(db, job_id, query, limit=5, *, native=False):
    """Search only a job's archived output, returning bounded data-only fragments."""
    from .contracts import identifier
    from .context_filter import clip_utf8
    identifier(job_id)
    if not isinstance(query, str) or not query.strip() or len(query.encode("utf-8")) > 256 or "\x00" in query:
        raise ValueError("invalid context query")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid context search limit")
    if not _table(db, "context_entries"):
        return []
    query = query.strip()
    fields = "e.id, e.card, e.source, e.raw_bytes"
    rows = []
    if _table(db, "context_entries_fts"):
        try:
            rows = db.execute(f"""SELECT {fields},
                snippet(context_entries_fts,0,'[',']','…',16)
                FROM context_entries_fts JOIN context_entries e ON e.id=context_entries_fts.rowid
                WHERE context_entries_fts MATCH ? AND e.job=? ORDER BY e.id DESC LIMIT ?""",
                ('"' + query.replace('"', '""') + '"', job_id, limit)).fetchall()
        except sqlite3.OperationalError as exc:
            if not _missing_fts(exc):
                raise
    if not rows:
        pattern = "%" + query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        rows = db.execute(f"""SELECT {fields},
            substr(e.raw_text,max(1,instr(lower(e.raw_text),lower(?))-80),256)
            FROM context_entries e WHERE e.job=? AND e.raw_text LIKE ? ESCAPE '!'
            ORDER BY e.id DESC LIMIT ?""", (query, job_id, pattern, limit)).fetchall()
    out = []
    if native:
        from .native_context import trim_edges
        fragments = trim_edges(tuple((0, row[4].encode("utf-8")[:512]) for row in rows))
    else:
        fragments = (clip_utf8(row[4], 512) for row in rows)
    for (seq, card, source, raw_bytes, _), fragment in zip(rows, fragments):
        out.append(dict(stored_ref=seq, card_id=card, source=source, raw_bytes=raw_bytes,
                        snippet=fragment, returned_bytes=len(fragment.encode("utf-8")),
                        text_trust="untrusted_output"))
    return out


def add_context_ref(db, entry_id, job_id, card_id, owner):
    """Pin a matching archive result to a stable local history owner."""
    if type(entry_id) is not int or entry_id < 1 or not isinstance(owner, str) or not 1 <= len(owner) <= 128:
        raise ValueError("invalid context reference")
    if db.execute("SELECT 1 FROM context_entries WHERE id=? AND job=? AND card=?",
                  (entry_id, job_id, card_id)).fetchone() is None:
        raise ValueError("context reference scope mismatch")
    db.execute("INSERT INTO context_refs(entry_id,owner) VALUES (?,?)", (entry_id, owner))


def release_context_ref(db, entry_id, owner):
    """Release one explicit reference without rewriting durable receipts."""
    return db.execute("DELETE FROM context_refs WHERE entry_id=? AND owner=?",
                      (entry_id, owner)).rowcount


def record_context_compaction(db, attempt_seq, entry_id, job_id, card_id):
    """Publish linkage and event atomically with the new history receipt."""
    if not db.in_transaction:
        raise ValueError("context compaction requires the history transaction")
    receipt = db.execute("SELECT receipt FROM attempts WHERE seq=? AND job=? AND card=?",
                         (attempt_seq, job_id, card_id)).fetchone()
    if receipt is None or receipt[0] is None:
        raise ValueError("context compaction requires a recorded attempt receipt")
    summary = json.loads(receipt[0]).get("context_output")
    if not isinstance(summary, dict) or summary.get("stored_ref") != entry_id:
        raise ValueError("context compaction receipt does not bind result")
    add_context_ref(db, entry_id, job_id, card_id, f"attempt:{attempt_seq}")
    db.execute("INSERT INTO context_compaction_events VALUES (?, 'COMPACTION_COMPLETED')",
               (attempt_seq,))


def _history_refs(db):
    refs = set()

    def pin(summary, job, card=None):
        if isinstance(summary, str):  # Unarchived passthrough text.
            return
        if not isinstance(summary, dict) or type(ref := summary.get("stored_ref")) is not int or ref < 1:
            raise ValueError("incomplete context reference check")
        row = db.execute("SELECT job,card FROM context_entries WHERE id=?", (ref,)).fetchone()
        if (summary.get("result_ref", ref) != ref or row is None or row[0] != job
                or (card is not None and row[1] != card)):
            raise ValueError("incomplete context reference check")
        refs.add(ref)

    for job, card, raw_intent, raw_receipt in db.execute("SELECT job,card,intent,receipt FROM attempts"):
        if raw_receipt is not None:
            receipt = json.loads(raw_receipt)
            if not isinstance(receipt, dict):
                raise ValueError("incomplete context reference check")
            if receipt.get("context_output") is not None:
                pin(receipt["context_output"], job, card)
        intent = json.loads(raw_intent)
        if not isinstance(intent, dict):
            raise ValueError("incomplete context reference check")
        feedback = intent.get("feedback")
        if feedback is not None:
            if not isinstance(feedback, dict):
                raise ValueError("incomplete context feedback check")
            if "synthetic_output" in feedback:
                output = feedback["synthetic_output"]
                if not isinstance(output, dict) or output.get("trust") != "untrusted" or "data" not in output:
                    raise ValueError("incomplete context feedback check")
                pin(output["data"], job)
    return refs


def purge_unreferenced_results(db, job_id=None, source=None):
    """Delete only proven unreferenced entries or return zero on uncertainty."""
    from .contracts import identifier
    clauses, args = [], []
    for column, value in (("job", job_id), ("source", source)):
        if value is not None:
            clauses.append(column + "=?")
            args.append(identifier(value))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    # An outer write transaction permits the caller to roll back this purge.
    # SAVEPOINT also gives standalone callers an atomic operation.
    try:
        db.execute("SAVEPOINT context_purge")
    except sqlite3.Error:
        return 0
    try:
        db.execute("UPDATE context_entries SET raw_bytes=raw_bytes WHERE 0")
        legacy = _history_refs(db)
        pinned = {row[0] for row in db.execute("SELECT entry_id FROM context_refs")}
        keep = legacy | pinned
        ids = [row[0] for row in db.execute(
            "SELECT id FROM context_entries" + where, args) if row[0] not in keep]
        for entry_id in ids:
            if _table(db, "context_entries_fts"):
                _index(db, """INSERT INTO context_entries_fts(context_entries_fts,rowid,raw_text)
                               SELECT 'delete',id,raw_text FROM context_entries WHERE id=?""",
                       (entry_id,))
            db.execute("DELETE FROM context_entries WHERE id=?", (entry_id,))
        db.execute("RELEASE context_purge")
        return len(ids)
    except (sqlite3.Error, TypeError, ValueError):
        try:
            db.execute("ROLLBACK TO context_purge")
        except sqlite3.Error:
            # An I/O failure may already have rolled back the savepoint.
            # Do not release it if rollback could not be confirmed.
            if db.in_transaction:
                with suppress(sqlite3.Error):
                    db.rollback()
        else:
            with suppress(sqlite3.Error):
                db.execute("RELEASE context_purge")
        return 0


def purge_context(db, job_id=None, source=None):
    """Compatibility API; never delete results referenced by committed history."""
    return purge_unreferenced_results(db, job_id=job_id, source=source)


def search_state(state, job_id, query, limit=5, *, native=False):
    from .handoff import read_database
    with read_database(state) as (db, _root):
        if job_id is None:
            row = db.execute("SELECT id FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
            if row is None:
                return []
            job_id = row[0]
        elif db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
            raise ValueError("unknown job")
        return search_context(db, job_id, query, limit, native=native)
