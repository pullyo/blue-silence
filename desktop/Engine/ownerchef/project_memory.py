"""Opt-in, read-only historical project evidence preview.

This is not durable learned memory, a source certification, or a model prompt.
Use only exact same-root/snapshot candidate receipts still valid under the
existing copy/test/provenance checks. The test runner trusts reviewed project
code; no OS sandbox is claimed. A writer of the state DB can forge evidence.
"""
import json
from pathlib import Path
import re
import sqlite3

from . import project_work as work
from .real_document import canonical,digest

VERSION="project-memory-preview/v1"
_SCAN_LIMIT=64
_CHECK_LIMIT=12
_MAX_PLAN_BYTES=256*1024
_MAX_RESULT_BYTES=2048
_MAX_ITEMS=3
_HEX=re.compile(r"[0-9a-f]{64}\Z")


def _hash(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _scope(project):
    return digest(canonical({"schema":VERSION,"root":str(project.root),
                             "snapshot_sha256":project.snapshot_sha256}))


def _empty(project):
    return {"schema":VERSION,"scope_sha256":_scope(project),"snapshot_sha256":project.snapshot_sha256,
            "trust":"untrusted_historical_advisory","items":[],"scan_truncated":False,
            "current_source_verified":False,"execution_authority":False,"os_sandbox_verified":False}


def _candidate_value(db,row,saved,targets):
    # work.status is effective, read-only: rechecks copy artifact, source,
    # sealed test receipt, dynamic/recovery lineage, and deterministic policy.
    value=work.status(db,row["id"])
    if (value["status"]!="TESTS_PASSED" or value["plan_sha256"]!=row["seal"]
            or value["plan"]!=saved or value.get("verification_state") not in (None,"VERIFIED_BY_POLICY")
            or value.get("post_test_review") is not None):
        return None
    proof=value["test_receipt"]
    receipt=value["receipt"]
    if (type(proof) is not dict or type(receipt) is not dict or proof.get("os_sandbox_verified") is not False
            or proof.get("returncode")!=0 or type(proof.get("passed")) is not int or proof["passed"]<=0
            or proof.get("reported_tests")!=proof["passed"]
            or any(proof.get(key)!=0 for key in work.COUNT_KEYS-{"reported_tests","passed"})):
        return None
    stored=db.execute("SELECT receipt_sha256 FROM project_test_evidence WHERE job=?",(row["id"],)).fetchone()
    if (not stored or not _hash(stored[0]) or not _hash(receipt.get("manifest_sha256"))
            or receipt["manifest_sha256"]!=proof.get("manifest_sha256")
            or digest(canonical(proof))!=stored[0]):
        return None
    matches=sorted({c["path"] for c in saved["changes"]}&targets)
    if not matches:
        return None
    return {"kind":"HISTORICAL_CANDIDATE_TEST_EVIDENCE","job_id":row["id"],
            "plan_sha256":row["seal"],"manifest_sha256":receipt["manifest_sha256"],
            "test_receipt_sha256":stored[0],"matching_paths":matches,
            "passed":proof["passed"],"reported_tests":proof["reported_tests"],
            "test_evidence":"trusted_project_unittest","independent_source_adoption":False}


def preview(db,project,targets,*,limit=_MAX_ITEMS):
    """Return bounded metadata only; no state mutation or model use."""
    if type(limit) is not int or not 1<=limit<=_MAX_ITEMS:
        raise ValueError("PROJECT_MEMORY_LIMIT")
    if (not isinstance(targets,(tuple,list)) or len(targets)>64
            or any(type(path) is not str or path not in project.files for path in targets)
            or not _hash(project.snapshot_sha256)):
        raise ValueError("PROJECT_MEMORY_SCOPE")
    targets=set(targets)
    value=_empty(project)
    if db is None or not targets:
        return value
    # Older state DBs may predate real project jobs; never initialize here.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_jobs'").fetchone():
        return value
    # Bounded scan across local state. Do not expose counts or other-project
    # metadata; a truncated scan does not imply that no older evidence exists.
    rows=db.execute("SELECT id,seal,CASE WHEN length(CAST(plan AS BLOB))<=? THEN plan ELSE NULL END AS plan "
                    "FROM project_jobs WHERE status='TESTS_PASSED' ORDER BY rowid DESC LIMIT ?",
                    (_MAX_PLAN_BYTES,_SCAN_LIMIT+1)).fetchall()
    value["scan_truncated"]=len(rows)>_SCAN_LIMIT
    checked=0
    for row in rows[:_SCAN_LIMIT]:
        if len(value["items"])>=limit or checked>=_CHECK_LIMIT:
            value["scan_truncated"]=True
            break
        if not row["plan"]:
            continue
        try:
            saved=json.loads(row["plan"])
            if (type(saved) is not dict or saved.get("root")!=str(project.root)
                    or saved.get("snapshot_sha256")!=project.snapshot_sha256
                    or not _hash(row["seal"]) or digest(canonical(saved))!=row["seal"]
                    or not isinstance(saved.get("changes"),list)
                    or not any(type(change) is dict and change.get("path") in targets for change in saved["changes"])):
                continue
            checked+=1
            evidence=_candidate_value(db,row,saved,targets)
        except (ValueError,OSError,KeyError,TypeError,AttributeError,IndexError,UnicodeError,RecursionError,sqlite3.Error):
            # Corrupt/unsupported evidence is never recalled as a fact.
            continue
        if evidence is not None:
            value["items"].append(evidence)
            if len(canonical(value))>_MAX_RESULT_BYTES:
                value["items"].pop()
                value["scan_truncated"]=True
                break
    return value


def from_state(path,project,targets,*,limit=_MAX_ITEMS):
    """Open existing state only with shared lock + SQLite mode=ro."""
    from .store import state_root,locked,connect
    path=Path(path).expanduser().absolute()
    if not path.exists() and not path.is_symlink():
        return preview(None,project,targets,limit=limit)
    root=state_root(path,create=False)
    dbpath=root/"chef.sqlite3"
    if not dbpath.exists() and not dbpath.is_symlink():
        return preview(None,project,targets,limit=limit)
    with locked(root,read_only=True),connect(root,read_only=True) as db:
        return preview(db,project,targets,limit=limit)
