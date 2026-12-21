"""Durable dependency wakes, progress links and bounded synthetic run traces."""
import hashlib
import json
import time
import unicodedata

from .contracts import canonical, digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS planner_wakes (
 job TEXT PRIMARY KEY REFERENCES jobs(id), input_hash TEXT NOT NULL,
 calls INTEGER NOT NULL, ready TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS asset_facts (
 asset_id TEXT PRIMARY KEY, path TEXT NOT NULL, content_sha256 TEXT NOT NULL,
 symbol TEXT, summary TEXT NOT NULL, UNIQUE(path,content_sha256)
);
CREATE TABLE IF NOT EXISTS progress_graph (
 job TEXT NOT NULL REFERENCES jobs(id), source TEXT NOT NULL, target TEXT NOT NULL,
 relation TEXT NOT NULL CHECK(relation IN ('spawns','derived_from','proves')),
 card_id TEXT, asset_id TEXT REFERENCES asset_facts(asset_id),
 PRIMARY KEY(job,source,target,relation)
);
CREATE TABLE IF NOT EXISTS execution_traces (
 trace_id INTEGER PRIMARY KEY REFERENCES attempts(seq), job TEXT NOT NULL REFERENCES jobs(id),
 card_id TEXT NOT NULL, outcome TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS traces_by_job ON execution_traces(job,trace_id);
CREATE TABLE IF NOT EXISTS provider_cursor (
 job TEXT PRIMARY KEY REFERENCES jobs(id), cursor INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_exclusions (
 job TEXT NOT NULL REFERENCES jobs(id), provider TEXT NOT NULL, until REAL NOT NULL,
 PRIMARY KEY(job,provider)
);
"""

def edge(db, job, source, target, relation, card_id=None, asset_id=None):
    db.execute("INSERT OR IGNORE INTO progress_graph VALUES(?,?,?,?,?,?)",
               (job, source, target, relation, card_id, asset_id))


def fact(db, job, card, seq, path, value):
    content_hash = hashlib.sha256(value.encode("utf-8")).hexdigest()
    id = digest([path, content_hash])
    # A code-generated summary, not a claim by the worker and not raw file text.
    summary = ("Fixture text matches the ready marker" if value == "ready\n"
               else "Fixture text does not meet the ready contract")
    db.execute("INSERT INTO asset_facts VALUES(?,?,?,?,?) ON CONFLICT(asset_id) "
               "DO UPDATE SET summary=excluded.summary WHERE asset_facts.summary<>excluded.summary",
               (id, path, content_hash, None, summary))
    edge(db, job, f"intent:{seq}", f"fact:{id}", "derived_from", card, id)


def wake(db, row, cards, planner):
    job = row["id"]
    # Only called at explicit entry or after a committed batch. Coalesce equivalent inputs.
    facts = [tuple(r) for r in db.execute(
        "SELECT DISTINCT card_id,asset_id FROM progress_graph WHERE job=? AND asset_id IS NOT NULL "
        "ORDER BY card_id,asset_id", (job,))]
    receipts = db.execute("SELECT count(receipt) FROM attempts WHERE job=?", (job,)).fetchone()[0]
    done = set(json.loads(row["done"]))
    fingerprint = digest([row["spec_hash"], row["status"], sorted(done), facts, receipts, row["repairs"]])
    cached = db.execute("SELECT * FROM planner_wakes WHERE job=?", (job,)).fetchone()
    if cached is not None and fingerprint == cached["input_hash"]:
        ready = set(json.loads(cached["ready"]))
        return [c for c in cards if c["id"] in ready], False
    ready = planner(cards, done)
    with db:
        db.execute("INSERT INTO planner_wakes VALUES(?,?,1,?) ON CONFLICT(job) DO UPDATE SET "
                   "input_hash=excluded.input_hash, calls=calls+1, ready=excluded.ready",
                   (job, fingerprint, canonical([c["id"] for c in ready])))
    return ready, True


class Providers:
    def __init__(self, db, job, chain, rotate):
        self.db, self.job, self.chain, self.rotate = db, job, chain, rotate

    def next(self, *, advance=True):
        p = self.db.execute("SELECT cursor FROM provider_cursor WHERE job=?", (self.job,)).fetchone()
        start = p[0] % len(self.chain) if self.rotate and p else 0
        unavailable = {r[0] for r in self.db.execute(
            "SELECT provider FROM provider_exclusions WHERE job=? AND until>?", (self.job, time.time()))}
        for n in range(len(self.chain)):
            i = (start + n) % len(self.chain)
            provider = self.chain[i]
            if provider not in unavailable:
                if self.rotate and advance:
                    self.db.execute("INSERT INTO provider_cursor VALUES(?,?) ON CONFLICT(job) "
                                    "DO UPDATE SET cursor=excluded.cursor", (self.job,(i+1)%len(self.chain)))
                return provider
        return None

    def exclude(self, provider, kind):
        # Only provider-specific failures trigger this; task budget and policy failures do not.
        if kind not in {"failed", "429", "provider_budget"}:
            raise ValueError("invalid provider failure")
        self.db.execute("INSERT INTO provider_exclusions VALUES(?,?,?) ON CONFLICT(job,provider) "
                        "DO UPDATE SET until=excluded.until", (self.job, provider, time.time()+30))


def trace_reason(result):
    known = {
        "mock rate limit", "mock provider failed", "mock provider budget exhausted",
        "context budget exceeded", "time budget exceeded", "fixture subprocess time budget exceeded",
        "synthetic Git command failed", "worktree metadata is protected",
        "change outside card scope or protected fixture", "worktree metadata changed",
        "missing worktree metadata", "fixture deletes are prohibited", "fixture tree too large",
        "synthetic baseline changed", "worktree differs from supplied snapshot",
        "snapshot directory is missing or not regular", "Git timeout", "Git executable is required",
        "context request outside card scope", "invalid execution budget receipt",
        "STALE_OBSERVATION", "invalid proposal diff", "invalid mock provider failure receipt", "invalid worker outcome",
        "trusted fixture subprocess did not return a valid result",
        "invalid fixture subprocess output", "invalid fixture subprocess payload",
    }
    reason = result.get("reason")
    if isinstance(reason,str) and reason in known:
        return reason
    if result["outcome"] == "PROPOSED":
        return "Synthetic proposal recorded"
    return "Fixture action rejected or blocked"


def safe_trace(value, size):
    return "".join(c if c == "\n" or not unicodedata.category(c).startswith("C")
                   else f"\\u{ord(c):04x}" for c in str(value)[:size])[:size]


class Traces:
    def __init__(self, db, job):
        self.db, self.job = db, job

    def add(self, seq, card, outcome, reason):
        # Do not persist raw stderr, inherited environment or worker-provided freeform output.
        body = safe_trace(f"{outcome}\n{reason or 'Synthetic proposal recorded'}", 1024)
        self.db.execute("INSERT INTO execution_traces VALUES(?,?,?,?,?)",
                        (seq, self.job, card, outcome, body))

    def search_traces(self, query, limit=4, *, card_id=None):
        if not isinstance(query, str) or not 1 <= len(query) <= 160 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid trace query or limit")
        rows = self.db.execute("SELECT trace_id,card_id,outcome FROM execution_traces "
                               "WHERE job=? AND instr(lower(body),lower(?))>0 "
                               "AND (? IS NULL OR card_id=?) ORDER BY trace_id DESC LIMIT ?",
                               (self.job, query, card_id, card_id, limit))
        return [dict(row) for row in rows]

    def get_trace_excerpt(self, trace_id, range):
        first, last = range
        if (type(trace_id) is not int or type(first) is not int or type(last) is not int
                or not 1 <= first <= last <= first + 7):
            raise ValueError("invalid trace line span")
        row = self.db.execute("SELECT body FROM execution_traces WHERE job=? AND trace_id=?",
                              (self.job, trace_id)).fetchone()
        if row is None:
            return None
        return {"trust":"untrusted","source":"execution_trace","trace_id":trace_id,
                "text":"\n".join(row[0].splitlines()[first-1:last])[:320]}
