"""Explicit, read-only planning-memory context. No dispatch or write authority.

Existing project_memory evidence remains untrusted historical candidate metadata.
The exact host-selected request, root/snapshot, HEAD, state and paths must be
approved and revalidated. A preview hash is not an execution or transfer grant.
"""
from pathlib import Path
import re

from . import project_cake as cake, project_memory as memory
from .intent_router import validate_request
from .real_document import canonical, digest

SCHEMA="project-planning-memory/v1"
MAX_CONTEXT_BYTES=4096
MAX_TARGETS=8
_HEX=re.compile(r"[0-9a-f]{64}\Z")
_REV=re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_JOB=re.compile(r"project-[0-9a-f]{24}\Z")


def _hash(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _head(root):
    # Local, read-only Git command using Cake's bounded fixed transport.
    try:
        value=cake._git(root,"rev-parse","--verify","HEAD^{commit}").decode("ascii").strip()
    except (ValueError,UnicodeError,OSError) as exc:
        raise ValueError("PROJECT_MEMORY_REVISION_UNKNOWN") from exc
    if not _REV.fullmatch(value):
        raise ValueError("PROJECT_MEMORY_REVISION_UNKNOWN")
    return value


def _targets(project,targets):
    if (type(targets) not in (list,tuple) or not 1<=len(targets)<=MAX_TARGETS
            or any(type(path) is not str or path not in project.files
                   or not cake._safe_path(path) for path in targets)
            or len(set(targets))!=len(targets)):
        raise ValueError("PROJECT_MEMORY_EXPLICIT_SCOPE")
    return sorted(targets)


def _evidence(value,project,targets):
    """Enforce metadata-only contract even if upstream shape evolves."""
    if (type(value) is not dict or value.get("schema")!=memory.VERSION
            or value.get("trust")!="untrusted_historical_advisory"
            or value.get("execution_authority") is not False
            or value.get("current_source_verified") is not False
            or value.get("os_sandbox_verified") is not False
            or value.get("scope_sha256")!=memory._scope(project)
            or value.get("snapshot_sha256")!=project.snapshot_sha256
            or value.get("scan_truncated") is not False):
        return None
    items=value.get("items")
    if type(items) is not list or not 1<=len(items)<=3:
        return None
    result=[];seen=set()
    required={"kind","job_id","plan_sha256","manifest_sha256","test_receipt_sha256",
              "matching_paths","passed","reported_tests","test_evidence","independent_source_adoption"}
    for item in items:
        if (type(item) is not dict or set(item)!=required
                or item["kind"]!="HISTORICAL_CANDIDATE_TEST_EVIDENCE"
                or type(item["job_id"]) is not str or not _JOB.fullmatch(item["job_id"])
                or item["job_id"] in seen
                or item["test_evidence"]!="trusted_project_unittest"
                or item["independent_source_adoption"] is not False
                or not all(_hash(item[k]) for k in ("plan_sha256","manifest_sha256","test_receipt_sha256"))
                or type(item["passed"]) is not int or item["passed"]<=0
                or type(item["reported_tests"]) is not int or item["reported_tests"]!=item["passed"]):
            return None
        paths=item["matching_paths"]
        if (type(paths) is not list or not paths or any(type(p) is not str or p not in targets for p in paths)
                or paths!=sorted(set(paths))):
            return None
        seen.add(item["job_id"])
        # No job identifiers, raw instructions, source, outputs, state or root
        # paths leave the host via this planning metadata packet.
        result.append({"kind":item["kind"],"source_evidence_sha256":digest(canonical(item)),
                       "plan_sha256":item["plan_sha256"],"manifest_sha256":item["manifest_sha256"],
                       "test_receipt_sha256":item["test_receipt_sha256"],"matching_paths":paths,
                       "passed":item["passed"],"reported_tests":item["reported_tests"],
                       "test_evidence":item["test_evidence"],"independent_source_adoption":False})
    return result


def prepare(state,root,targets,request):
    """Rebuild a host-only preview from live tracked project + read-only DB."""
    validate_request(request)
    project=cake.load_project(root); selected=_targets(project,targets)
    revision=_head(project.root)
    state=Path(state).expanduser().absolute()
    value=memory.from_state(state,project,selected)
    # Fail rather than accepting data from a changed worktree/HEAD during recall.
    current=cake.load_project(project.root)
    if (current.snapshot_sha256!=project.snapshot_sha256 or _head(project.root)!=revision):
        raise ValueError("PROJECT_MEMORY_SCOPE_STALE")
    evidence=_evidence(value,project,selected)
    packet={"schema":SCHEMA,"scope_sha256":memory._scope(project),
            "snapshot_sha256":project.snapshot_sha256,"git_head":revision,
            "request_sha256":digest(request.encode("utf-8")),"selected_paths":selected,
            "trust":"untrusted_historical_advisory","evidence":evidence or [],
            "current_source_verified":False,"execution_authority":False,
            "os_sandbox_verified":False,"external_transfer_authority":False}
    # Snapshot and current HEAD bind the new approval; old evidence is only
    # known to match the tracked bytes, not the historical Git commit.
    context_hash=digest(canonical(packet))
    status="READY" if evidence and len(canonical(packet))<=MAX_CONTEXT_BYTES else "HELD"
    if status=="HELD":
        packet=None;context_hash=None
    body={"schema":SCHEMA,"status":status,
          "reason":None if status=="READY" else "PROJECT_MEMORY_EVIDENCE_UNAVAILABLE_OR_INCOMPLETE",
          "state_scope_sha256":digest(canonical(str(state))),
          "scope_sha256":memory._scope(project),"snapshot_sha256":project.snapshot_sha256,
          "git_head":revision,"request_sha256":digest(request.encode("utf-8")),
          "selected_paths":selected,"context_sha256":context_hash,"planning_context":packet,
          "execution_authority":False,"external_transfer_authority":False}
    return body|{"preview_sha256":digest(canonical(body))}


def approve(state,root,targets,request,*,approved_sha256):
    """Exact approval consumes no external calls and emits only advisory data."""
    if not _hash(approved_sha256):
        raise ValueError("PROJECT_MEMORY_APPROVAL_INVALID")
    preview=prepare(state,root,targets,request)
    if preview["status"]!="READY" or preview["preview_sha256"]!=approved_sha256:
        raise ValueError("PROJECT_MEMORY_APPROVAL_STALE_OR_UNVERIFIED")
    return {"schema":SCHEMA,"status":"APPROVED_PLANNING_CONTEXT",
            "approved_preview_sha256":approved_sha256,"context_sha256":preview["context_sha256"],
            "planning_context":preview["planning_context"],"execution_authority":False,
            "external_transfer_authority":False}
