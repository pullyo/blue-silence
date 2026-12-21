"""Read-only, data-only handoff for a single synthetic job."""
from contextlib import closing, contextmanager
import json
import re
import sqlite3

from . import verifier
from .contracts import digest
from .controller import Controller
from .store import locked, state_root


@contextmanager
def read_database(path):
    root = state_root(path, create=False)
    with locked(root, read_only=True):
        db_path = root / "chef.sqlite3"
        wal = root / "chef.sqlite3-wal"
        if db_path.is_symlink() or not db_path.is_file():
            raise ValueError("handoff needs an existing regular state database")
        # The shared controller lock keeps cooperating writers out. Never use
        # immutable mode over a pending WAL: it could silently show stale state.
        if wal.is_symlink() or (wal.exists() and
                                (not wal.is_file() or wal.stat().st_size)):
            raise ValueError("handoff needs checkpointed state; inspect locally with status first")
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db, root


def export(path, job_id):
    with read_database(path) as (db, root):
        ctl = Controller(db, root)
        row = ctl.job(job_id)
        spec = json.loads(row["spec"])
        if digest(spec) != row["spec_hash"] or spec["id"] != job_id:
            raise ValueError("handoff contract does not match its stored identity")
        done = set(json.loads(row["done"]))
        allowed = ("id", "goal", "requires", "ensures", "allow_files", "forbid_files",
                   "max_tokens", "max_attempts", "max_seconds")
        cards = [{key: card[key] for key in allowed} |
                 {"changes_prepared": card["id"] in done} for card in spec["cards"]]
        snapshot = evidence = None
        h = row["snapshot_hash"]
        status = row["status"]
        unresolved_intent = db.execute(
            "SELECT 1 FROM attempts WHERE job=? AND receipt IS NULL LIMIT 1", (job_id,)
        ).fetchone() is not None
        next_step = "review_job_state"
        if h is not None or status in {"VERIFIED", "READY_TO_VERIFY"}:
            try:
                if not isinstance(h, str) or re.fullmatch("[0-9a-f]{64}", h) is None:
                    raise ValueError("invalid snapshot ID")
                tree = ctl.frozen(row)
            except (ValueError, OSError):
                status, next_step = "BLOCKED", "review_snapshot_mismatch"
            else:
                snapshot = {"sha256": h, "changed_files": verifier.diff_summary(tree)}
                if status == "READY_TO_VERIFY":
                    next_step = "verify_snapshot"
                elif status == "VERIFIED":
                    try:
                        receipt = json.loads(row["verification"] or "null")
                        verifier.validate_receipt(receipt, tree, h)
                        recorded = db.execute(
                            "SELECT 1 FROM checks WHERE job=? AND snapshot_hash=? AND receipt=? LIMIT 1",
                            (job_id, h, row["verification"]),
                        ).fetchone()
                        if receipt["exit_code"] != 0 or recorded is None or unresolved_intent:
                            raise ValueError("no matching successful verifier receipt")
                    except ValueError:
                        status, next_step = "BLOCKED", "review_missing_verification"
                    else:
                        evidence = {key: receipt[key] for key in
                                    ("snapshot_hash", "runner", "verifier", "exit_code")}
                        next_step = "compare_snapshot_before_reusing_evidence"
        elif unresolved_intent:
            status, next_step = "BLOCKED", "review_unfinished_attempt"
        elif status in {"QUEUED", "RUNNING", "PAUSED"}:
            next_step = "review_pending_cards"
        return {"format": "blusil-handoff/v1", "scope": "synthetic_only",
                "job_id": job_id, "contract_sha256": row["spec_hash"],
                "status": status, "cards": cards, "snapshot": snapshot,
                "verification": evidence, "next_step": next_step,
                "execution_authority": False, "os_sandbox_verified": False,
                "text_trust": "goals_are_untrusted_data"}
