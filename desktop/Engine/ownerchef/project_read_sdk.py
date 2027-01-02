"""Versioned, local read-only project SDK; trusted host use only.

No authentication server, remote endpoint, execution, approval minting, or
network dispatch. Scope is supplied by the authorized host, never inferred
from model text. The project/DB owner is trusted as in existing project_work.
"""
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sqlite3

from . import project_cake as cake, project_guide as guide, project_work as work
from .handoff import read_database
from .real_document import canonical, digest

SCOPE_VERSION="project-read-scope/v1"
PREVIEW_SCHEMA="project-read-preview/v1"
STATUS_SCHEMA="project-read-status/v1"
MAX_RESULT_BYTES=4096
_MAX_PLAN_BYTES=256*1024
_MAX_RECEIPT_BYTES=64*1024
_HEX=re.compile(r"[0-9a-f]{64}\Z")
_JOB=re.compile(r"project-[0-9a-f]{24}\Z")
_STATES={"WAITING_APPROVAL","BLOCKED","RUNNING","VERIFIED_COPY","TEST_RUNNING",
         "TESTS_PASSED","TESTS_FAILED","TESTS_UNVERIFIED","PAUSED_BEFORE_EDIT",
         "PAUSED_BEFORE_TEST","CANCELLED","FAILED"}
_STRATEGIES={"direct","partial","full","batch","blocked","inspect","clarify"}
_RISKS={"high","uncertain","standard"}


class ReadSDKError(ValueError):
    """Finite sanitized error code (no paths, tokens or internal messages)."""


@dataclass(frozen=True)
class ProjectReadScope:
    """Host-selected exact scope; configuration, NOT an authentication token."""
    root: Path
    snapshot_sha256: str
    paths: tuple[str,...]
    state: Path|None=None
    job_id: str|None=None
    plan_sha256: str|None=None
    scope_version: str=SCOPE_VERSION


@dataclass(frozen=True)
class ProjectPreview:
    schema: str
    scope_sha256: str
    snapshot_sha256: str
    request_sha256: str
    selected_path_sha256: tuple[str,...]
    plan_sha256: str
    strategy: str
    risk: str
    selected_count: int
    dependency_edge_count: int
    estimated_waves: int
    estimated_workers: int
    execution_authority: bool=False
    external_transfer_authority: bool=False


@dataclass(frozen=True)
class EvidenceSummary:
    manifest_sha256: str
    copy_receipt_sha256: str
    test_receipt_sha256: str|None=None
    returncode: int|None=None
    reported_tests: int|None=None
    passed: int|None=None
    skipped: int|None=None
    failures: int|None=None
    errors: int|None=None
    expected_failures: int|None=None
    unexpected_successes: int|None=None
    original_preserved_in_receipt: bool=True
    os_sandbox_verified: bool=False


@dataclass(frozen=True)
class ProjectStatus:
    schema: str
    scope_sha256: str
    snapshot_sha256: str
    job_id: str
    plan_sha256: str
    recorded_status: str
    status: str
    evidence: EvidenceSummary|None
    warning: str|None
    # Source snapshot was checked, not correctness or adoption of candidate.
    current_source_verified: bool=False
    execution_authority: bool=False
    external_transfer_authority: bool=False


def _hash(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _canonical_dir(value):
    # The supplied identity must already be canonical. A parent symlink can
    # otherwise redirect one scope hash to a different state database.
    path=Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir() or path.resolve(strict=True)!=path:
        raise ReadSDKError("PROJECT_READ_NONCANONICAL_SCOPE")
    return path


def _checked(scope,*,task):
    if (type(scope) is not ProjectReadScope or scope.scope_version!=SCOPE_VERSION
            or not _hash(scope.snapshot_sha256) or type(scope.paths) is not tuple
            or not 1<=len(scope.paths)<=8
            or any(type(path) is not str or not cake._safe_path(path) for path in scope.paths)
            or len(set(scope.paths))!=len(scope.paths)):
        raise ReadSDKError("PROJECT_READ_SCOPE_INVALID")
    if task:
        if (scope.state is None or type(scope.job_id) is not str or not _JOB.fullmatch(scope.job_id)
                or not _hash(scope.plan_sha256)):
            raise ReadSDKError("PROJECT_READ_TASK_SCOPE_REQUIRED")
    elif any(x is not None for x in (scope.state,scope.job_id,scope.plan_sha256)):
        raise ReadSDKError("PROJECT_READ_PREVIEW_SCOPE_ONLY")
    root=_canonical_dir(scope.root)
    state=_canonical_dir(scope.state) if task else None
    project=cake.load_project(root)
    if (project.snapshot_sha256!=scope.snapshot_sha256 or
            any(path not in project.files for path in scope.paths)):
        raise ReadSDKError("PROJECT_READ_STALE_OR_UNSCOPED")
    paths=tuple(sorted(scope.paths))
    identity={"schema":SCOPE_VERSION,"root":str(root),"snapshot_sha256":scope.snapshot_sha256,
              "selected":paths,"state":str(state) if task else None,
              "job_id":scope.job_id,"plan_sha256":scope.plan_sha256}
    return project,paths,digest(canonical(identity)),state


def _fresh(project,scope,state=None):
    if (_canonical_dir(scope.root)!=project.root
            or state is not None and _canonical_dir(scope.state)!=state
            or cake.load_project(project.root).snapshot_sha256!=scope.snapshot_sha256):
        raise ReadSDKError("PROJECT_READ_STALE_OR_UNSCOPED")


def _bounded(value):
    if len(canonical(asdict(value)))>MAX_RESULT_BYTES:
        raise ReadSDKError("PROJECT_READ_RESULT_LIMIT")
    return value


def preview(scope: ProjectReadScope, request: str) -> ProjectPreview:
    """Deterministic planning summary, not a plan usable to execute."""
    try:
        project,paths,scope_sha,_=_checked(scope,task=False)
        report=guide.Index().inspect(project.root,request,paths,scope.snapshot_sha256,limit=8)
        plan=report["plan"]
        if (report["snapshot_sha256"]!=scope.snapshot_sha256 or report["explicit"] is not True
                or set(report["targets"])!=set(paths) or plan["execution_authority"] is not False
                or plan["strategy"] not in _STRATEGIES or plan["risk"] not in _RISKS
                or not _hash(plan["id"]) or plan["request_sha256"]!=digest(request.encode("utf-8"))):
            raise ReadSDKError("PROJECT_READ_PREVIEW_INVALID")
        _fresh(project,scope)
        return _bounded(ProjectPreview(PREVIEW_SCHEMA,scope_sha,scope.snapshot_sha256,
                        digest(request.encode("utf-8")),tuple(digest(p.encode("utf-8")) for p in paths),
                        plan["id"],plan["strategy"],plan["risk"],len(paths),
                        sum(len(report["dependencies"][p]) for p in paths),
                        len(plan["waves"]),plan["workers"]))
    except ReadSDKError:
        raise
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,UnicodeError,RecursionError):
        raise ReadSDKError("PROJECT_READ_PREVIEW_UNAVAILABLE") from None


def _evidence(db,job,value):
    receipt=value.get("receipt")
    if (type(receipt) is not dict or not _hash(receipt.get("manifest_sha256"))
            or receipt.get("original_preserved") is not True or receipt.get("executed") is not False):
        raise ReadSDKError("PROJECT_READ_RECEIPT_INVALID")
    manifest=receipt["manifest_sha256"]
    copy_sha=digest(canonical(receipt))
    if value["status"]=="VERIFIED_COPY":
        return EvidenceSummary(manifest,copy_sha)
    proof=value.get("test_receipt")
    stored=db.execute("SELECT receipt_sha256 FROM project_test_evidence WHERE job=?",(job,)).fetchone()
    if (type(proof) is not dict or not stored or not _hash(stored[0])
            or digest(canonical(proof))!=stored[0]
            or proof.get("manifest_sha256")!=manifest or proof.get("plan_sha256")!=value["plan_sha256"]
            or proof.get("job")!=job or proof.get("os_sandbox_verified") is not False
            or work._test_outcome(proof)!=value["status"]):
        raise ReadSDKError("PROJECT_READ_RECEIPT_INVALID")
    return EvidenceSummary(manifest,copy_sha,stored[0],proof["returncode"],
                           **{k:proof[k] for k in work.COUNT_KEYS})


def status(scope: ProjectReadScope) -> ProjectStatus:
    """Exact task record plus current effective evidence; no persisted changes."""
    try:
        project,paths,scope_sha,state=_checked(scope,task=True)
        # Existing immutable read holds shared lock and refuses pending WAL.
        with read_database(state) as (db,actual_state):
            if actual_state!=state or _canonical_dir(scope.state)!=state:
                raise ReadSDKError("PROJECT_READ_NONCANONICAL_SCOPE")
            # Read only the authorized row, not all jobs or approvals. Check
            # plan scope before work.status can inspect candidate artifacts.
            row=db.execute("""SELECT status,seal,
                    CASE WHEN length(CAST(plan AS BLOB))<=? THEN plan ELSE NULL END plan,
                    coalesce(length(CAST(receipt AS BLOB)),0) receipt_size,
                    coalesce(length(CAST(test_receipt AS BLOB)),0) test_size
                    FROM project_jobs WHERE id=?""",(_MAX_PLAN_BYTES,scope.job_id)).fetchone()
            if (not row or row["seal"]!=scope.plan_sha256 or row["status"] not in _STATES
                    or type(row["plan"]) is not str or row["receipt_size"]>_MAX_RECEIPT_BYTES
                    or row["test_size"]>_MAX_RECEIPT_BYTES):
                raise ReadSDKError("PROJECT_READ_TASK_MISMATCH")
            plan=json.loads(row["plan"])
            if (type(plan) is not dict or digest(canonical(plan))!=scope.plan_sha256
                    or plan.get("root")!=str(project.root)
                    or plan.get("snapshot_sha256")!=scope.snapshot_sha256
                    or plan.get("write_scope")!=list(paths)):
                raise ReadSDKError("PROJECT_READ_TASK_MISMATCH")
            changes=plan.get("changes")
            if (type(changes) is not list or len(changes)>len(paths)
                    or any(type(change) is not dict or change.get("path") not in paths for change in changes)
                    or len({change["path"] for change in changes})!=len(changes)):
                raise ReadSDKError("PROJECT_READ_TASK_MISMATCH")
            value=work.status(db,scope.job_id,_persist_invalid=False)
            effective=value.get("status")
            if (effective not in _STATES or value.get("id")!=scope.job_id
                    or value.get("plan_sha256")!=scope.plan_sha256 or value.get("plan")!=plan
                    or value.get("execution_authority") is not False
                    or value.get("os_sandbox_verified") is not False):
                raise ReadSDKError("PROJECT_READ_STATUS_INVALID")
            evidence=None
            if effective in work.TEST_STATES|{"VERIFIED_COPY"}:
                evidence=_evidence(db,scope.job_id,value)
            warning=("EVIDENCE_OR_EXECUTION_NOT_CONFIRMED" if effective=="BLOCKED" else
                     "APPROVAL_REQUIRED_IN_ORIGINAL_WORKFLOW" if effective in {"WAITING_APPROVAL","VERIFIED_COPY"} else None)
            _fresh(project,scope,state)
            return _bounded(ProjectStatus(STATUS_SCHEMA,scope_sha,scope.snapshot_sha256,scope.job_id,
                            scope.plan_sha256,row["status"],effective,evidence,warning))
    except ReadSDKError:
        raise
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,UnicodeError,RecursionError,sqlite3.Error):
        raise ReadSDKError("PROJECT_READ_STATUS_UNAVAILABLE") from None
