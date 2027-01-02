"""Bounded, opt-in local repair of one Python function on verified copies."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import project_cake as cake, project_scope as scope, project_work as work
from . import project_discovery as discovery
from .intent_router import validate_request
from .mcp_bridge import _decode
from .real_document import canonical, digest

LIMIT = 3
SUITE = ("suite_sha256", "omitted_sha256", "reported_tests")
ENV_ERRORS = {"ModuleNotFoundError", "ImportError", "PermissionError", "FileNotFoundError"}


def verify_suite(plan, proof):
    expected = plan["improvement"].get("suite")
    return expected is None or expected == {key: proof[key] for key in SUITE}


def _parent(db, job):
    row = work._row(db, job)
    plan = work._plan(row)
    if row["status"] != "TESTS_FAILED" or "repair" in plan or "proposal_backend" in plan:
        raise ValueError("requires a failed project with verified tests")
    receipt = json.loads(row["receipt"])
    files = work._expected(plan, db)
    work._check_artifact(plan, receipt, files)
    proof = work._checked_proof(db, row, plan, receipt)
    if not all(k in proof for k in SUITE):
        raise ValueError("rerun on a fresh copy to record the test identities")
    binding = {"parent_job": job, "plan": row["seal"], "receipt": digest(row["receipt"].encode()),
               "test": digest(row["test_receipt"].encode())}
    return plan, files, proof, binding


def basis(db, plan, files):
    """Reconstruct the exact failed copy and enforce one contiguous, bounded lineage."""
    meta = plan["improvement"]
    depth = meta["depth"]
    if depth == 0:
        if plan["changes"] or "parent" in meta:
            raise ValueError("INVALID_BASELINE")
        return files
    path, = plan["write_scope"]
    if not 1 <= depth <= LIMIT:
        raise ValueError("IMPROVEMENT_LIMIT")
    job = meta["parent"]["parent_job"]
    parent, files, proof, binding = _parent(db, job)
    if plan.get("discovery") != parent.get("discovery") or (
            "discovery" in parent and meta["rejected_probes"] != discovery.rejected(parent, proof)):
        raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
    if "discovery" in parent and not parent["write_scope"]:
        origin = discovery.resolve(files, proof)
        if origin != meta["located"]:
            raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
        target, selector, previous = origin["path"], origin["function"], 0
        if all(d["test"].startswith("probe.") for d in proof["diagnostics"]):
            call = discovery.predicate_call(files[target], selector.partition("@")[0])
            if call != meta.get("required_call"):
                raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
    else:
        target, selector, previous = _target(parent)
        if meta.get("required_call") != parent.get("improvement", {}).get("required_call"):
            raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
    if meta.get("required_call"):
        discovery.verify_predicate(files, plan["changes"][0], meta["required_call"])
    change, = plan["changes"]
    if (binding != meta["parent"] or depth != previous + 1 or target != path
            or selector != meta["function"] or change["path"] != path
            or change["scope"] != scope.select(path, files[path], "", selector)
            or any(plan[k] != parent[k] for k in ("root", "output", "snapshot_sha256", "test_command"))
            or meta["suite"] != {k: proof[k] for k in SUITE}):
        raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
    return files


def _target(plan):
    if "improvement" in plan:
        meta = plan["improvement"]
        return plan["write_scope"][0], meta["function"], meta["depth"]
    if len(plan["changes"]) != 1 or not plan["changes"][0].get("scope"):
        raise ValueError("select a failed single-function edit")
    change = plan["changes"][0]
    return change["path"], scope.selector(change["scope"]), 0


def _check_path(path):
    p = Path(path)
    if p.suffix != ".py" or {"test", "tests"}.intersection(p.parts) or p.name.startswith("test"):
        raise ValueError("select a Python implementation file outside tests")


def _baseline(db, root, output, path, function, request, discover, probes, local_python):
    if not root or not output or (not discover and not (path and function)):
        raise ValueError("supply root, --output-dir, --file and --function")
    if not discover:
        _check_path(path)
    project = cake.load_project(root, discovery=discover, local_python=local_python)
    dest = Path(output).expanduser().resolve(strict=True)
    if not dest.is_dir() or dest == project.root or project.root in dest.parents:
        raise ValueError("output must be an existing directory outside the project")
    if not discover and path not in project.files:
        raise ValueError("target not in tracked project")
    selected = None if discover else scope.select(path, project.files[path], "", function)
    plan = {"schema": "project-copy/v1", "root": str(project.root), "output": str(dest),
            "snapshot_sha256": project.snapshot_sha256, "coverage": project.coverage,
            "copy_executable_paths": list(project.executable_paths),
            "write_scope": [] if discover else [path], "request": request, "changes": [], "skill": None,
            "test_command": [sys.executable, *work.TEST_COMMAND],
            "test_scope": "indexed source and bounded copy-only support; omitted files are unavailable", "model_input_bytes": 0,
            "improvement": {"depth": 0, "function": scope.selector(selected) if selected else None}}
    if discover:
        inventory = discovery.scan(project, probes, local_python)
        plan.update(discovery=inventory, test_command=discovery.command(inventory))
    return _execute(db, work._save(db, plan))


def _execute(db, proposal):
    copy = work.run(db, proposal["id"], proposal["approval"])
    if copy["status"] != "VERIFIED_COPY":
        return copy
    return work.test_run(db, copy["id"], copy["test_approval"], trusted=True)


def _summary(job):
    proof = job.get("test_receipt") or {}
    return {"id": job["id"], "status": job["status"], "reason": job.get("reason"),
            "artifact": (job.get("receipt") or {}).get("artifact"),
            "diagnosis": job["plan"].get("improvement", {}).get("diagnosis"),
            **{k: proof[k] for k in (*work.COUNT_KEYS, "diagnostics") if k in proof}}


def _evidence(failure, files):
    # A bare "True is not false" hides the failing inputs. Include just the
    # matching assertion, never an arbitrary log line or the whole test file.
    if failure["type"] != "AssertionError":
        return failure
    for path, line, _ in reversed(failure["frames"]):
        if not path.startswith("tests/") or path not in files:
            continue
        source = files[path].decode()
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        expressions = [node for node in ast.walk(tree)
                       if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                       and node.func.attr.startswith("assert") and node.lineno <= line <= node.end_lineno]
        if len(expressions) == 1:
            text = ast.get_source_segment(source, expressions[0])
            if text and len(text.encode()) <= 400:
                return failure | {"assertion": text}
    return failure


def _packet(request, path, selected, files, failures, rejection, initial):
    payload = {"improve_request": request, "path": path, "function": selected["name"],
               "source": scope.window(files[path], selected).decode(),
               "first_line": selected["first"], "failures": [_evidence(f, files) for f in failures],
               "previous_rejection": rejection}
    if initial:
        # Preserve the original contract when a partial fix changes the symptom.
        for key, value in initial.items():
            if len(canonical(payload | {key: value})) <= cake.MAX_INPUT:
                payload[key] = value
    while len(canonical(payload)) > cake.MAX_INPUT and len(payload["failures"]) > 1:
        payload["failures"].pop()
    raw = canonical(payload)
    if len(raw) > cake.MAX_INPUT:
        raise ValueError("improvement input exceeds local model budget")
    return raw


def _proposal(raw, path, files, selected):
    if not isinstance(raw, str) or len(raw.encode()) > 8192:
        raise ValueError("INVALID_PROPOSAL")
    obj = _decode(raw)
    if not isinstance(obj, dict) or set(obj) != {"diagnosis", "before", "after"}:
        raise ValueError("INVALID_PROPOSAL")
    diagnosis = obj.pop("diagnosis")
    validate_request(diagnosis, strict=True)
    return work._change(files, dict(obj, path=path), selected), diagnosis


def improve(db, *, infer, request=None, root=None, output=None, path=None, function=None,
            from_job=None, attempts=2, trusted=False, approve=False, auto=False, review=None,
            discover=False, probes=False, local_python=False):
    if discover and any((path, function, from_job)):
        raise ValueError("--discover determines its own target from a fresh baseline")
    if not discover and (probes or local_python):
        raise ValueError("string probes and local Python files require --discover")
    default_request = discover and request is None
    if default_request:
        request = "Repair the failing function. Preserve its intended behavior and existing checks."
    validate_request(request)
    if trusted is not True or approve is not True or (auto is not True and review is None):
        raise ValueError("explicit copy approval, test trust and a review mode are required")
    if type(attempts) is not int or not 1 <= attempts <= LIMIT:
        raise ValueError("choose 1 to 3 attempts")
    if from_job:
        if any((root, output, path, function)):
            raise ValueError("--from-job inherits the original scope and output")
        parent, _, _, _ = _parent(db, from_job)
        if "improvement" in parent:
            raise ValueError("cannot restart a bounded loop")
        path, function, _ = _target(parent)
        _check_path(path)
        job = work.status(db, from_job)
    else:
        job = _baseline(db, root, output, path, function, request, discover, probes, local_python)
    location = {}
    required_call = None
    inventory = job["plan"].get("discovery", {})
    history = [_summary(job)]
    initial = {}
    seen = set()
    rejection = None

    def finish(reason=None):
        result = _summary(job) | {"reason": reason or job["reason"], "history": history}
        if discover:
            result["discovery"] = inventory | location | {"coverage": job["plan"]["coverage"]}
        return result

    for attempt in range(1, attempts + 1):
        if job["status"] != "TESTS_FAILED":
            return finish()
        parent, files, proof, binding = _parent(db, job["id"])
        if db.execute("SELECT 1 FROM project_repairs WHERE parent_job=?", (job["id"],)).fetchone():
            raise ValueError("REPAIR_LIMIT_REACHED")
        failures = proof.get("diagnostics")
        if not failures or not proof["reported_tests"]:
            return finish("NO_ACTIONABLE_FAILURE")
        if any(f["type"] in ENV_ERRORS for f in failures):
            return finish("ENVIRONMENT_FAILURE")
        if discover and not location:
            try:
                location = discovery.resolve(files, proof)
            except ValueError as exc:
                return finish(str(exc))
            path, function, depth = location["path"], location["function"], 0
            if probes and all(f["test"].startswith("probe.") for f in failures):
                required_call = discovery.predicate_call(files[path], function.partition("@")[0])
                if default_request:
                    request = discovery.probe_request(required_call, failures)
        elif discover and not parent["write_scope"]:
            path, function, depth = location["path"], location["function"], 0
        else:
            path, function, depth = _target(parent)
        selected = scope.select(path, files[path], "", function)
        seen.add(digest(files[path]))
        raw = _packet(request, path, selected, files, failures, rejection, initial if depth else {})
        if not initial:
            initial = {"initial_failure": failures[0], "original_source": scope.window(files[path], selected).decode()}
        reply = infer(raw)
        try:
            change, diagnosis = _proposal(reply, path, files, selected)
            discovery.verify_predicate(files, change, required_call)
        except (ValueError, RecursionError) as exc:
            rejection = str(exc)[:120]
            history.append({"attempt": attempt, "status": "REJECTED", "reason": rejection})
            continue
        if change["output_sha256"] in seen:
            return finish("REPEATED_CANDIDATE")
        if auto is not True and review({"attempt": attempt, "diagnosis": diagnosis,
                                        "change": change}) is not True:
            return finish("REVIEW_DECLINED")
        if _parent(db, job["id"])[3] != binding:
            raise ValueError("IMPROVEMENT_EVIDENCE_CHANGED")
        meta = {"parent": binding, "function": function, "depth": depth + 1, "attempt": attempt,
                "suite": {k: proof[k] for k in SUITE}, "diagnosis": diagnosis}
        plan = {k: parent[k] for k in ("schema", "root", "output", "snapshot_sha256", "coverage",
                                       "test_command", "test_scope", "copy_executable_paths")}
        if discover:
            plan["discovery"] = inventory
            meta["located"] = location
            meta["required_call"] = required_call
            meta["rejected_probes"] = discovery.rejected(parent, proof)
        plan.update(request=request, write_scope=[path], skill=None, changes=[change],
                    model_input_bytes=len(raw), improvement=meta)
        job = _execute(db, work._save(db, plan, _repair=binding))
        history.append(_summary(job) | {"attempt": attempt})
        rejection = None
    return finish("ATTEMPT_LIMIT" if job["status"] == "TESTS_FAILED" else None)


def _qwen(model, raw):
    """Optional local Qwen3 Instruct GGUF inference using llama.cpp on CPU."""
    import tempfile
    from .agent_advisor_mlx import IMPROVE_SYSTEM
    binary = shutil.which("llama-completion")
    model = Path(model).expanduser().resolve(strict=True)
    if not binary or not model.is_file() or model.suffix.lower() != ".gguf":
        raise ValueError("local Qwen Instruct GGUF and llama-completion required")
    fields = ("diagnosis", "before", "after")
    schema = {"type": "object", "required": fields, "additionalProperties": False,
              "properties": {key: {"type": "string"} for key in fields}}
    prompt = ("<|im_start|>system\n" + IMPROVE_SYSTEM + "<|im_end|>\n<|im_start|>user\n"
              + raw.decode().replace("<|", "\\u003c|") + "<|im_end|>\n<|im_start|>assistant\n")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8") as source:
        source.write(prompt)
        source.flush()
        command = [binary, "-m", str(model), "--device", "none", "-ngl", "0", "--no-repack",
                   "-c", "4096", "-t", "4", "--temp", "0", "--no-warmup", "--no-display-prompt",
                   "--no-conversation", "--no-perf", "-n", "512", "-f", source.name,
                   "-j", json.dumps(schema)]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=120, env={k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR")
                                                      if k in os.environ})
        except subprocess.TimeoutExpired as exc:
            raise ValueError("local Qwen inference timed out") from exc
    if result.returncode or len(result.stdout) > 8300:
        raise ValueError("local Qwen inference failed")
    return result.stdout.decode().strip().removesuffix("[end of text]").strip()


def configure(sub):
    p = sub.add_parser("improve", help="diagnose failing tests and retry one Python function on copies")
    p.add_argument("root", nargs="?")
    p.add_argument("--output-dir")
    p.add_argument("--file")
    p.add_argument("--function", metavar="NAME[@LINE]")
    p.add_argument("--from-job", help="reuse a failed single-function edit and its recorded tests")
    p.add_argument("--request", help="optional in discovery mode")
    p.add_argument("--discover", action="store_true", help="find a unique failing function across the project")
    p.add_argument("--probe-strings", action="store_true", help="exercise simple string predicates with Unicode")
    p.add_argument("--include-local-python", action="store_true", help="include non-ignored untracked Python files")
    p.add_argument("--attempts", type=int, choices=range(1, LIMIT + 1), default=2)
    p.add_argument("--approve-copies", action="store_true", required=True,
                   help="approve a baseline and bounded modification of copies only")
    p.add_argument("--trust-project-code", action="store_true", required=True,
                   help="allow unittest execution without OS isolation")
    p.add_argument("--auto-retest", action="store_true",
                   help="allow generated code to run without individual review, no OS isolation")
    p.add_argument("--qwen-gguf", help="optional trusted local Qwen3 Instruct GGUF for llama-completion")


def _review(details):
    print(json.dumps(details, indent=2, ensure_ascii=True), file=sys.stderr)
    print("Create this copy and run its tests without OS isolation? Type YES", file=sys.stderr, flush=True)
    return sys.stdin.readline(16).rstrip("\n") == "YES"


def cli(args):
    from .setup_wizard import infer_for, load_settings, require_project_execution
    from .store import connect, locked, state_root
    require_project_execution(args.state)
    state = state_root(args.state, create=not args.from_job)

    def infer(raw):
        settings = load_settings(state)
        if settings and settings["models"]["code"]["backend"] != "local":
            raise ValueError("improvement requires an enabled local code model")
        if args.qwen_gguf:
            return _qwen(args.qwen_gguf, raw)
        return infer_for(state, "code")(raw)

    with locked(state), connect(state) as db:
        return improve(db, infer=infer, root=args.root, output=args.output_dir, path=args.file,
                       discover=args.discover, probes=args.probe_strings, local_python=args.include_local_python,
                       function=args.function, request=args.request, from_job=args.from_job,
                       attempts=args.attempts, trusted=args.trust_project_code,
                       approve=args.approve_copies, auto=args.auto_retest, review=_review)
