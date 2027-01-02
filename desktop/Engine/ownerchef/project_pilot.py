"""Propose a single Python function edit. Keep copy, test and adoption separate."""

from pathlib import Path

from . import project_cake as cake, project_scope, project_work as work
from .agent_runtime import parse_selection
from .project_guide import Index, is_test
from .project_risk_review import fingerprint
from .real_document import canonical, digest
from .store import connect, locked, state_root


def propose(db, root, output, request, path, function, plan_id, infer, attempts=1):
    if type(attempts) is not int or not 1 <= attempts <= 3:
        raise ValueError("PILOT_ATTEMPTS")
    preview = Index().inspect(root, request, [path])
    plan = preview["plan"]
    if plan_id != plan["id"]:
        raise ValueError("STALE_GUIDE")
    if (
        not path.endswith(".py")
        or is_test(path)
        or not function
        or plan["strategy"] not in ("direct", "partial")
        or plan["risk"] == "high"
    ):
        raise ValueError("PILOT_USE_REVIEWED_WORKFLOW")
    snapshot = preview["snapshot_sha256"]

    def current():
        p = cake.load_project(root)
        if p.snapshot_sha256 != snapshot:
            raise ValueError("STALE_PROJECT_SNAPSHOT")
        return p

    original = current().files[path]
    scope = project_scope.select(path, original, request, function, required=True)
    log = []
    seen = set()

    def select(packet):
        feedback = None
        for _ in range(attempts):
            current()
            payload = (
                packet
                if feedback is None
                else work._local_packet(
                    {path: original}, [path], request, None, feedback, {path: scope}
                )
            )
            if len(payload) > 8000:
                raise ValueError("PILOT_INPUT_LIMIT")
            raw = infer(payload)
            current()
            parsed = parse_selection(raw)
            response = digest(canonical(parsed))
            if response in seen:
                raise ValueError("PILOT_REPEATED_PROPOSAL")
            seen.add(response)
            log.append(
                dict(
                    input_sha256=digest(payload),
                    output_sha256=response,
                    bytes=len(payload),
                )
            )
            if "clarify" in parsed:
                return raw
            if len(parsed["calls"]) != 1:
                raise ValueError("PILOT_SINGLE_EDIT")
            call = parsed["calls"][0]
            edit = call["arguments"]
            if call["tool"] != "project.replace" or edit.get("path") != path:
                raise ValueError("PROJECT_SCOPE_DENIED")
            try:
                work._change({path: original}, edit, scope)
            except ValueError as err:
                if str(err) not in ("FILE_SYNTAX_INVALID", "FUNCTION_MATCH_NOT_UNIQUE"):
                    raise
                feedback = {
                    "diagnostic": str(err),
                    "previous_proposal": edit["after"][:300],
                    "trust": "untrusted proposal, no execution",
                }
                log[-1]["diagnostic"] = str(err)
                continue
            return raw
        raise ValueError("PILOT_ATTEMPTS_EXHAUSTED")

    job = work.create(
        db,
        root,
        output,
        [path],
        request,
        infer=select,
        snapshot=snapshot,
        function=function,
        skill_binding=None,
    )
    return job | dict(pilot=dict(plan_id=plan_id, attempts=log), adopted=False)


def audit(db, job, tests):
    """Compare actual test identifiers, not just the total, against independent expectations."""
    if (
        not tests
        or len(tests) > 4096
        or any(not isinstance(t, str) or not t.strip() for t in tests)
        or len(set(tests)) != len(tests)
    ):
        raise ValueError("supply unique required test IDs")
    result = work.status(db, job)
    proof = result.get("test_receipt") or {}
    required = fingerprint(tests)
    complete = (
        proof.get("passed") == len(tests) == proof.get("reported_tests")
        and proof.get("suite_sha256") == required
        and proof.get("omitted_sha256") == fingerprint([])
    )
    decision = "HOLD"
    if result["status"] == "TESTS_FAILED":
        decision = "REJECT"
    if result["status"] == "TESTS_PASSED" and complete:
        decision = "AWAITING_REVIEW"
    return dict(
        job=job,
        status=result["status"],
        decision=decision,
        required_sha256=required,
        observed_sha256=proof.get("suite_sha256"),
        execution_authority=False,
        adopted=False,
        passed=proof.get("passed"),
        omitted=proof.get("skipped"),
    )

def audit_repair(db, job, tests, before_job, *, trusted_contract=False):
    """Check approved repair receipts without running a project.

    Existing work.status integrity checks may mark tampered jobs BLOCKED.

    Operator attests the exact required IDs were independently defined.
    This proves only the recorded outcome change on that suite. It is not
    test independence authentication, OS isolation or authority to publish.
    """
    if trusted_contract is not True:
        raise ValueError("REPAIR_AUDIT_EXPLICIT_INDEPENDENT_CONTRACT_REQUIRED")
    # Retain the same ID validation used by audit; the outcome below adds
    # parent binding, comparability and explicit preservation counts.
    result = audit(db, job, tests)
    required = result["required_sha256"]
    answer = dict(
        job=job, before_job=before_job, decision="HOLD",
        reason="REPAIR_EVIDENCE_MISSING", required_sha256=required,
        execution_authority=False, adopted=False, os_sandbox_verified=False,
        claim_scope="RECORDED_OPERATOR_ATTESTED_TRUSTED_SUITE_ONLY",
    )
    try:
        after = work.status(db, job)
        binding = after["plan"].get("repair")
        if not isinstance(binding, dict) or before_job == job or binding.get("parent_job") != before_job:
            return answer | {"reason": "REPAIR_PARENT_MISMATCH"}
        parent, before_files, pre, observed = work._repair_basis(
            db, before_job,
            allow_policy="bounded_repair" in after["plan"] and "risk_review" in after["plan"],
        )
        if observed != binding:
            return answer | {"reason": "REPAIR_PARENT_MISMATCH"}
        relation = db.execute(
            "SELECT child_job FROM project_repairs WHERE parent_job=?",
            (before_job,),
        ).fetchone()
        if not relation or relation[0] != job:
            return answer | {"reason": "REPAIR_PARENT_MISMATCH"}
        post = after.get("test_receipt")
        if after["status"] not in ("TESTS_FAILED", "TESTS_PASSED") or not post:
            return answer
        after_files = work._expected(after["plan"], db)
        # Test evidence only compares a code change; any changes outside the
        # explicit repaired source scope or inside the test inventory hold.
        changes = {p for p in before_files.keys() | after_files.keys()
                   if before_files.get(p) != after_files.get(p)}
        if (not changes or not changes <= set(after["plan"]["write_scope"])
                or any(is_test(p) for p in changes)
                or parent["test_command"] != after["plan"]["test_command"]
                or pre["command"] != post["command"]
                or pre.get("test_timeout_seconds") != post.get("test_timeout_seconds")):
            return answer | {"reason": "REPAIR_AUDIT_NOT_COMPARABLE"}
        def complete(proof):
            return (
                proof.get("suite_sha256") == required
                and proof.get("omitted_sha256") == fingerprint([])
                and proof.get("reported_tests") == len(tests)
                and proof["passed"] + proof["failures"] == len(tests)
                and not any(proof[k] for k in (
                    "errors", "skipped", "expected_failures", "unexpected_successes"
                ))
            )
        if not complete(pre) or not complete(post) or pre["failures"] <= 0:
            return answer | {"reason": "REPAIR_AUDIT_NOT_COMPARABLE"}
        return answer | {
            "decision": "AWAITING_REVIEW" if result["decision"] == "AWAITING_REVIEW" else "REJECT",
            "reason": "SAME_TRUSTED_SUITE_REPAIRED" if result["decision"] == "AWAITING_REVIEW" else "REPAIR_TESTS_FAILED",
            "before_passed": pre["passed"], "after_passed": post["passed"],
            "before_failures": pre["failures"], "after_failures": post["failures"],
            "preserved_pass_count": pre["passed"] if after["status"] == "TESTS_PASSED" else None,
            "before_test_receipt_sha256": binding["test_receipt_sha256"],
            "after_test_receipt_sha256": digest(work._row(db, job)["test_receipt"].encode("utf-8")),
            "changed_paths": sorted(changes),
        }
    except (ValueError, OSError, KeyError, TypeError):
        return answer


def configure(sub):
    p = sub.add_parser(
        "pilot", help="local function proposal only, using a reviewed guide ID"
    )
    p.add_argument("root")
    p.add_argument("output_dir")
    for field in ("file", "function", "plan", "request"):
        p.add_argument("--" + field, required=True)
    p.add_argument("--attempts", type=int, choices=(1, 2, 3), default=1)
    p.add_argument(
        "--local",
        required=True,
        action="store_true",
        help="use configured local code model",
    )
    a = sub.add_parser(
        "audit",
        help="verify a project job against the complete expected test inventory",
    )
    a.add_argument("job")
    a.add_argument("--test", action="append", required=True)
    a.add_argument("--before-job", help="compare sealed receipts of an actual failed repair parent")
    a.add_argument("--trust-test-contract", action="store_true",
                   help="attest independently defined exact test IDs; trusted project tests only")


def cli(args):
    from .setup_wizard import infer_for

    if args.command == "pilot":
        root = Path(args.root).resolve(strict=True)
        if Path(args.state).expanduser().resolve().is_relative_to(root):
            raise ValueError("choose --state outside the target repository")
    state = state_root(args.state, create=args.command == "pilot")
    with locked(state), connect(state) as db:
        if args.command == "audit":
            if args.before_job:
                return audit_repair(db, args.job, args.test, args.before_job,
                                    trusted_contract=args.trust_test_contract)
            if args.trust_test_contract:
                raise ValueError("--trust-test-contract requires --before-job")
            return audit(db, args.job, args.test)
        return propose(
            db,
            root,
            args.output_dir,
            args.request,
            args.file,
            args.function,
            args.plan,
            infer_for(state, "code"),
            args.attempts,
        )
