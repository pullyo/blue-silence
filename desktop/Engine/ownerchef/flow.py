"""Bounded, resumable, copy-only execution of a reviewed guide."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import ast
import difflib
import fcntl
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import time
from uuid import uuid4

from . import studio_tasks as studio
from . import project_cake as cake, project_guide as guide, project_work as work
from . import project_sol as sol, project_scope, file_tools, project_preflight
from . import flow_tools as tools, flow_review, flow_escalation as escalation_tools
from .project_risk_review import fingerprint
from .real_document import canonical, digest


class Stop(Exception):
    pass


def write_state(out, row):
    with tempfile.NamedTemporaryFile(dir=out, delete=False) as f:
        f.write(canonical(row))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, out / "flow.json")


def read_state(out):
    path = Path(out) / "flow.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing checkpoint")
    return json.loads(path.read_bytes())


def checked(files, targets, edit, scope, excerpt=None):
    if (
        type(edit) != dict
        or not isinstance(edit.get("path"), str)
        or edit.get("path") not in targets
    ):
        raise ValueError("FLOW_SCOPE")
    path = edit["path"]
    if excerpt is not None and (not isinstance(edit.get("before"),str) or edit["before"] not in excerpt):
        raise ValueError("NODE_EDIT_OUTSIDE_EXCERPT")
    info = work._change(files, edit, scope)
    sol._scan(edit["after"])
    if scope:
        result, _ = project_scope.expected(path, files[path], edit, scope)
    else:
        result, _ = file_tools.expected(files[path], edit, Path(path).suffix)
    if path.endswith(".py"):
        compile(result, path, "exec")
    if digest(result) != info["output_sha256"]:
        raise ValueError("EDIT_MISMATCH")
    return result


def verify(folder, files):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("COPY_CHANGED")
    seen = set()
    for p in folder.rglob("*"):
        if p.is_symlink():
            raise ValueError("COPY_CHANGED")
        if p.is_dir():
            continue
        name = p.relative_to(folder).as_posix()
        if (
            name not in files
            or not p.is_file()
            or p.stat().st_size != len(files[name])
            or p.read_bytes() != files[name]
        ):
            raise ValueError("COPY_CHANGED")
        seen.add(name)
    if seen != set(files):
        raise ValueError("COPY_CHANGED")


def accepted_status(out, row):
    if row["status"] != "ACCEPTED":
        return row
    try:
        folder = Path(row["artifact"])
        if (
            folder.parent != Path(out).resolve()
            or folder.is_symlink()
            or not folder.is_dir()
        ):
            raise ValueError("COPY_CHANGED")
        observed = {}
        for p in folder.rglob("*"):
            if p.is_symlink():
                raise ValueError("COPY_CHANGED")
            if p.is_dir():
                continue
            name = p.relative_to(folder).as_posix()
            if not p.is_file() or p.stat().st_size != row["sizes"].get(name):
                raise ValueError("COPY_CHANGED")
            observed[name] = digest(p.read_bytes())
        if digest(canonical([row["contract"], observed])) != row["candidate_sha256"]:
            raise ValueError("COPY_CHANGED")
    except (ValueError, OSError, KeyError):
        return row | dict(status="COPY_CHANGED")
    return row


def materialize(out, files, executable):
    folder = Path(tempfile.mkdtemp(prefix="trial-", dir=out))
    for name, data in files.items():
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("xb") as f:
            f.write(data)
        if name in executable:
            p.chmod(0o700)
    verify(folder, files)
    return folder


def affected(proof, links, targets):
    if (
        len(proof["diagnostics"]) != proof["failures"] + proof["errors"]
        or proof["unexpected_successes"]
    ):
        return []
    roots = set()
    for d in proof["diagnostics"]:
        frames = [p for p, _, _ in d["frames"] if p in links]
        direct = targets.intersection(frames)
        imports = {dep for path in frames for dep in links[path] if dep in targets}
        causes = direct or imports or targets.intersection(guide.trace(links, frames))
        if len(causes) != 1:
            return []
        roots.update(causes)
    return sorted(roots)


def recheck_graph(project, files, targets):
    """Recompute static edges only when a target changes its imports."""

    def imports(data):
        return {
            ast.dump(node)
            for node in ast.walk(ast.parse(data))
            if isinstance(node, (ast.ImportFrom, ast.Import))
        }

    changed = sorted(
        p for p in targets if imports(files[p]) != imports(project.files[p])
    )
    links = cake._graph(files)[1] if changed else project.links
    cycles = []
    for p in changed:
        if p in guide.trace(links, links[p]) and p not in guide.trace(
            project.links, project.links[p]
        ):
            cycles.append(p)
    pending = set(targets)
    deps = {
        p: set(guide.trace(links, [p])).intersection(targets) - {p} for p in pending
    }
    order = []
    while pending:
        ready = sorted(p for p in pending if not deps[p].intersection(pending))
        if not ready:
            break
        order.append(ready)
        pending.difference_update(ready)
    return links, dict(
        changed_imports=changed,
        cycles=sorted(set(cycles) | pending),
        waves=order,
        dependencies={p: sorted(d) for p, d in deps.items()},
    )


def test_inventory(files):
    """Suggest simple unittest IDs without importing untrusted modules."""
    ids = []
    for path, source in files.items():
        name = Path(path)
        if not path.startswith("tests/") or not name.match("test*.py"):
            continue
        module = ".".join(name.relative_to("tests").with_suffix("").parts)
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise ValueError("INVALID_TEST_MODULE") from exc
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef) or not cls.bases:
                continue
            for method in cls.body:
                if isinstance(
                    method, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and method.name.startswith("test"):
                    ids.append(f"{module}.{cls.name}.{method.name}")
    return sorted(ids)


def run(
    root,
    output,
    request,
    paths,
    ids,
    *,
    model,
    approve,
    budget=24,
    rounds=3,
    resume=False,
    backend="adapter",
    observer=None,
    plan_id=None,
    history=None,
    jobs=8,
    large=False,
    modules=(),
    copy_only=(),
    memory=None,
    policy=None,
    structured_review=False,
    deterministic_review=False,
    profile_binding=None,
    role_backends=None,
    decomposition=None,
    step_up=False,
):
    if type(structured_review) is not bool or type(deterministic_review) is not bool:
        raise ValueError("invalid review mode")
    structured_review=structured_review or deterministic_review
    if policy is not None:
        tools.route(policy, 1)  # validate before creating a checkpoint
    escalation = policy is not None and policy.get("escalation") is True
    index = guide.Index()
    report = index.inspect(root, request, paths, large=large, copy_only=copy_only)
    project = index.project
    del index
    plan = report["plan"]
    targets = set(plan["targets"])
    if plan_id is not None and plan_id != plan["id"]:
        raise ValueError("STALE_GUIDE")
    tasks = decomposition["tasks"] if decomposition else {}
    node = any(p.endswith(studio.NODE) for p in targets)
    if (node or decomposition or step_up) and not role_backends:
        raise ValueError("STUDIO_ONLY")
    if step_up and role_backends["worker"] != "local":
        raise ValueError("STUDIO_LOCAL_WORKER_REQUIRED")
    if decomposition and (decomposition["snapshot"] != project.snapshot_sha256 or set(tasks)!=targets):
        raise ValueError("STALE_PLANNER")
    if node:
        if not all(p.endswith(studio.NODE) and studio.possible(p) for p in targets) or ids or modules:
            raise ValueError("SELECT_ONE_TEST_RUNTIME")
        ids=studio.inventory(project.files)
    if node or tasks:
        deps, waves = studio.arrange(targets,studio.node_links(project.files) if node else project.links,tasks)
        report["dependencies"]=deps
        if plan["workers"]:
            plan["waves"]=waves
            plan["workers"]=min(8,max(map(len,waves)))
        if tasks:
            plan["tasks"]=tasks
        plan["id"]=digest(canonical(plan))
    if not plan["workers"] or (not node and any(
        guide.is_test(p) or not p.endswith(".py") for p in targets
    )):
        raise ValueError("FLOW_NEEDS_REVIEWED_PYTHON_TARGETS")
    if project.snapshot_sha256 != plan["snapshot_sha256"]:
        raise ValueError("STALE_GUIDE")
    selected = {}
    if len(modules) > 128 or len(modules) != len(set(modules)):
        raise ValueError("INVALID_TEST_MODULES")
    for mod in modules:
        name = mod.replace(".", "/") + ".py"
        if (
            not all(s.isidentifier() for s in mod.split("."))
            or name not in project.files
            or not guide.is_test(name)
        ):
            raise ValueError("MISSING_TEST_MODULE")
        selected[name] = project.files[name]
    if ids is None:
        ids = (
            test_inventory(project.files)
            if not modules
            else test_inventory({"tests/" + p: v for p, v in selected.items()})
        )
    if (
        not ids
        or len(ids) > 4096
        or len(ids) != len(set(ids))
        or not all(type(x) == str and x.strip() for x in ids)
    ):
        raise ValueError("supply unique required test IDs")
    if not 1 <= jobs <= 8 or not 1 <= budget <= 100 or not 1 <= rounds <= 3:
        raise ValueError("invalid limits")
    out = Path(output).expanduser().resolve()
    if out.is_relative_to(project.root) or project.root.is_relative_to(out):
        raise ValueError("choose separate output")
    prior = None
    memory_path = tools.memory_file(memory, project, plan, ids) if memory else None
    if memory_path and not history:
        prior = tools.recall(memory_path, ids, targets)
    if history:
        prior_run = read_state(history)
        previous = prior_run["contract"]
        if (
            previous["root"] != str(project.root)
            or previous["plan"]["snapshot_sha256"] != plan["snapshot_sha256"]
            or previous["tests"] != sorted(ids)
            or not targets.intersection(previous["plan"]["targets"])
        ):
            raise ValueError("STALE_HISTORY")
        failed = {
            d["test"] for proof in prior_run["proofs"] for d in proof["diagnostics"]
        }
        prior = dict(
            failed_tests=sorted(set(ids) & failed)[:8],
            previously_accepted=prior_run["status"] == "ACCEPTED",
            shared_targets=sorted(targets.intersection(previous["plan"]["targets"])),
            trust="advisory; recheck every edit and test",
        )
    width = min(plan["workers"], jobs)
    contract = dict(
        copy_only=sorted(copy_only),
        large=large,
        modules=list(modules),
        prior_run=prior,
        concurrency=width,
        plan=plan,
        root=str(project.root),
        tests=sorted(ids),
        budget=budget,
        rounds=rounds,
        backend=backend,
        policy=policy,
        memory=str(memory_path) if memory_path else None,
        observer=bool(observer),
    )
    if decomposition:
        contract["planner"]=decomposition
    if step_up:
        contract["step_up"]="local-to-codex"
    if node:
        contract["runner"]="node:test (files)"
    if role_backends is not None:
        if backend != "studio" or policy or set(role_backends) != {"worker","review"} or not set(role_backends.values()) <= {"codex","local"}:
            raise ValueError("INVALID_STUDIO_ROLES")
        contract["role_backends"] = role_backends.copy()
    if structured_review:
        contract["review_protocol"] = flow_review.VERSION
    if deterministic_review:
        from . import project_review_guard as guard
        contract["deterministic_review_guard"]=guard.VERSION
    if escalation and profile_binding is not None:
        # The CLI binds actual configured role identities (hashed, no paths).
        contract["profile_binding"] = profile_binding
    if not resume:
        out.mkdir(mode=0o700)
    with (out / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if resume:
            row = read_state(out)
            if row["contract"] != contract:
                raise ValueError("STALE_FLOW")
            if row["status"] in (
                "ACCEPTED",
                "CANCELLED",
                "REJECTED",
                "BUDGET",
                "SUITE_MISMATCH",
                "HOLD",
                "EXHAUSTED",
            ):
                raise ValueError("terminal run")
        else:
            row = dict(
                id=uuid4().hex,
                coverage=report["coverage"],
                contract=contract,
                attempt=1,
                edits=[],
                proofs=[],
                batches=[],
                calls=int(bool(decomposition)),
                spent=0,
                routes=[],
                events=[],
                pending=sorted(targets),
                failure=None,
                reviews=[],
                receipts=[],
            )
            if escalation:
                row.update(escalation_version=escalation_tools.VERSION, escalations=[])

        if resume and not escalation:
            # Older checkpoints do not establish whether a reserved call
            # actually returned. Never infer permission to replay it.
            uncertain = any(
                "legacy_outcomes" not in route
                or any(v == "RESERVED" for v in route["legacy_outcomes"].values())
                for route in row["routes"]
            )
            # A completed but rejected proposal cannot be reconstructed from
            # the checkpoint. A completed review cannot be silently repeated.
            invalid = any(
                route["attempt"] == row["attempt"] and
                any(path in row["pending"] and outcome == "INVALID_PROPOSAL"
                    for path, outcome in route.get("legacy_outcomes", {}).items())
                for route in row["routes"]
            )
            if uncertain or invalid or row["reviews"]:
                row["status"] = "HOLD"
                row["reason"] = ("LEGACY_UNCERTAIN_RESERVATION" if uncertain else
                                 "LEGACY_PENDING_INVALID_PROPOSAL" if invalid else
                                 "LEGACY_REVIEW_RESUME_REQUIRES_RECONCILIATION")
                row["events"].append(dict(attempt=row["attempt"],status="HOLD",time=time.time_ns()))
                write_state(out,row)
                return row

        row["generation"] = row.get("generation", 0) + 1

        if decomposition and not resume and decomposition.get("receipt"):
            receipt=decomposition["receipt"]
            row["receipts"]=[receipt]
            row["usage"]=receipt["usage"]

        def save(status):
            row["status"] = status
            row["events"].append(
                dict(attempt=row["attempt"], status=status, time=time.time_ns())
            )
            write_state(out, row)

        def current():
            if (out / "cancel").exists() or studio.stopped():
                raise Stop("CANCELLED")
            if (
                cake.load_project(
                    project.root, large=large, previous=project, copy_only=copy_only
                ).snapshot_sha256
                != plan["snapshot_sha256"]
            ):
                raise ValueError("STALE_PROJECT_SNAPSHOT")

        def allow(stage, info):
            current()
            if approve(stage, info) is not True:
                raise Stop("CANCELLED" if studio.stopped() else "PAUSED")
            current()

        def hold(reason):
            row["reason"] = reason
            raise Stop("HOLD")

        def review_floor():
            high = plan["risk"] != "standard" or row.get("last_strict", False)
            return 2 if high else int(
                plan["independent_review"]
                or bool(row.get("impact_update", {}).get("changed_imports"))
                or structured_review
            )

        def default_worker():
            minimum = 2 if plan["risk"] != "standard" or (
                prior and not prior["previously_accepted"]
            ) else 1
            route = tools.route(policy, minimum)
            if route is None:
                hold("ESCALATION_NO_ELIGIBLE_PROFILE")
            return route

        def worker_route(path):
            return escalation_tools.worker_profile(row, policy, path, default_worker())

        def capacity(workers, reviews):
            # workers contains one exact reserved profile for each future call,
            # with already-reserved in-flight requests excluded.
            reviewer = tools.route(policy, 2) if reviews else None
            if reviews and reviewer is None:
                hold("ESCALATION_NO_REVIEW_PROFILE")
            if row["calls"] + len(workers) + reviews > budget:
                hold("ESCALATION_INSUFFICIENT_CALL_BUDGET")
            price = sum(p["price"] for p in workers) + (
                reviews * reviewer["price"] if reviewer else 0
            )
            if row["spent"] + price > policy["limit"]:
                hold("ESCALATION_INSUFFICIENT_PRICE_BUDGET")

        def reserve(n, role, payload, *, precise=False):
            chosen = role_backends[role] if role_backends else backend
            upgrade = bool(step_up and role=="worker" and row["attempt"]>1)
            if upgrade:
                if not row["proofs"] or row["proofs"][-1]["outcome"]!="TESTS_FAILED":
                    hold("STEP_UP_NO_PROOF")
                prior_proof = row["proofs"][-1]
                scoped=escalation_tools.failure_scope(prior_proof,repair_links,targets,ids,affected)
                allowed = set(scoped or {})
                if not allowed or not set(payload)<=allowed:
                    hold("STEP_UP_SCOPE")
                chosen="codex"
            price = 0
            selected_route = None
            worker_paths = sorted(payload) if role == "worker" and escalation else []
            if policy is not None:
                high = plan["risk"] != "standard"
                quality = (
                    2
                    if (
                        precise
                        or high
                        or role == "review"
                        or row["attempt"] > 1
                        or (prior and not prior["previously_accepted"])
                    )
                    else 1
                )
                if escalation and role == "worker":
                    routes = [worker_route(p) for p in worker_paths]
                    if len(routes) != n or len({p["name"] for p in routes}) != 1:
                        hold("ESCALATION_AMBIGUOUS_TIER")
                    selected_route = routes[0]
                    reserved = {
                        p for r in row["routes"]
                        if r["role"] == "worker" and r["attempt"] == row["attempt"]
                        for p in r["paths"]
                    }
                    remaining = sorted(set(row["pending"]) - set(worker_paths) - reserved)
                    capacity(routes + [worker_route(p) for p in remaining], review_floor())
                else:
                    selected_route = tools.route(policy, quality)
                    if not selected_route:
                        if escalation:
                            hold("ESCALATION_NO_REVIEW_PROFILE")
                        raise Stop("BUDGET")
                    if escalation:
                        capacity([selected_route] * n, 0)
                    else:
                        minimum = 0
                        if role == "worker":
                            reviews = 2 if high else int(plan["independent_review"] or structured_review)
                            reviewer = tools.route(policy, 2)
                            if reviews and not reviewer:
                                raise Stop("BUDGET")
                            minimum = (reviews * reviewer["price"] if reviews else 0) + max(
                                0, len(row["pending"]) - n
                            ) * tools.route(policy, quality)["price"]
                        if row["spent"] + selected_route["price"] * n + minimum > policy["limit"]:
                            raise Stop("BUDGET")
                chosen, price = selected_route["name"], selected_route["price"]
            if row["calls"] + n > budget:
                if escalation:
                    hold("ESCALATION_INSUFFICIENT_CALL_BUDGET")
                raise Stop("BUDGET")
            if chosen == "codex" or role_backends:
                try:
                    allow("send_upgrade" if upgrade else "send_workers" if role == "worker" else "send_review", payload)
                except Stop as exc:
                    if escalation and str(exc) == "PAUSED" and row["attempt"] == 3:
                        hold("ESCALATION_EXTERNAL_NOT_APPROVED")
                    raise
            route = dict(
                profile=chosen, role=role, count=n, price=price,
                attempt=row["attempt"],
            )
            if escalation:
                route["quality"] = selected_route["quality"]
                route = escalation_tools.reservation(route, worker_paths, payload)
            if not escalation:
                route["legacy_outcomes"] = {
                    p: "RESERVED" for p in (sorted(payload) if role == "worker" else ["review"])
                }
            row["routes"].append(route)
            row["spent"] += n * price
            row["calls"] += n
            save("RUNNING")
            return chosen

        def finish(index, path, outcome, value, receipt):
            if escalation:
                escalation_tools.finish(row["routes"][index], path, outcome, value, receipt)
            else:
                row["routes"][index]["legacy_outcomes"][path or "review"] = outcome

        def repair_target(proof):
            scope = proof.get("failure_scope")
            if not scope:
                hold("ESCALATION_UNPROVEN_FAILURE")
            repair = sorted(scope)
            attempt = row["attempt"]
            if attempt >= 3:
                hold("ESCALATION_EXHAUSTED")
            if attempt >= rounds:
                hold("ESCALATION_ROUND_LIMIT")
            if attempt == 1:
                return repair, []
            earlier = next((
                p for p in reversed(row["proofs"])
                if p.get("attempt") == 1 and p.get("failure_scope")
            ), None)
            if earlier is None or not all(
                escalation_tools.same_failure(earlier, proof, p) for p in repair
            ):
                hold("ESCALATION_DIFFERENT_FAILURE")
            decisions, routes = [], []
            for path in repair:
                source = worker_route(path)
                target = escalation_tools.higher(policy, source["name"])
                if target is None:
                    hold("ESCALATION_NO_STRONGER_PROFILE")
                decisions.append(escalation_tools.decision(
                    path, source, target, earlier, proof, attempt + 1,
                ))
                routes.append(target)
            # Do not record a step-up decision which cannot be funded.
            capacity(routes, review_floor())
            return repair, decisions

        def notify(kind):
            if observer:
                row.setdefault("runtime", []).append(
                    observer(
                        row["id"] + "-g" + str(row["generation"]), row["attempt"], kind
                    )
                )

        def dispatch(role, body, profile):
            upgraded=step_up and role=="worker" and profile=="codex"
            result = model("upgrade" if upgraded else role, body) if policy is None else model(role, body, profile)
            value, receipt = result if isinstance(result, tuple) else (result, None)
            if (escalation or upgraded) and profile == "codex" and not sol._receipt_ok(
                receipt, digest(canonical(body)), complete=True
            ):
                raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISSING")
            return value, receipt

        def record(receipt):
            if receipt:
                if any(r["thread_id"] == receipt["thread_id"] for r in row["receipts"]):
                    raise ValueError("CODEX_THREAD_REUSED")
                row["receipts"].append(receipt)
                row["usage"] = {
                    k: sum(r["usage"][k] for r in row["receipts"])
                    for k in ("input_tokens", "cached_input_tokens", "output_tokens")
                }

        files = dict(project.files)
        snapshots = {}
        for step in row["edits"]:
            edit = step["edit"]
            path = edit["path"]
            if path not in targets or step["before"] != digest(files[path]):
                raise ValueError("STALE_EDIT")
            excerpt = json.loads(studio.node_packet(path,files[path],request,tasks.get(path,{}).get("goal","")))["source"] if node else None
            files[path] = checked(files, targets, edit, step["scope"],excerpt)
            if step["after"] != digest(files[path]):
                raise ValueError("STALE_EDIT")
            if escalation:
                snapshots[step["attempt"]] = dict(files)
        repair_links = studio.node_links(files) if node else cake._graph(files)[1]
        if escalation and resume:
            try:
                escalation_tools.validate(
                    row, policy, targets, rounds, budget, snapshots, contract,
                    project.support_files,
                    lambda snapshot: recheck_graph(project, snapshot, targets),
                    affected, sol._receipt_ok,
                    tools.route(policy, 2 if plan["risk"] != "standard" or (
                        prior and not prior["previously_accepted"]
                    ) else 1),
                )
            except ValueError as exc:
                if str(exc) != "ESCALATION_UNCERTAIN_RESERVATION":
                    raise
                row["reason"] = str(exc)
                save("HOLD")
                return row
            except (KeyError, TypeError, AttributeError, IndexError) as exc:
                raise ValueError("ESCALATION_CHECKPOINT_MISMATCH") from exc
        if not set(row["pending"]) <= targets:
            raise ValueError("FLOW_SCOPE")
        active = False
        try:
            save("PLANNED")
            allow(
                "plan",
                dict(
                    contract=contract,
                    request=request,
                    coverage=report["coverage"],
                    resume=resume,
                    output=str(out),
                ),
            )
            notify("open")
            while True:
                notify("start_text")
                active = True
                active_graph = row.get(
                    "impact_update",
                    dict(waves=plan["waves"], dependencies=report["dependencies"]),
                )
                for wave in active_graph["waves"]:
                    todo = [p for p in wave if p in row["pending"]]
                    for offset in range(0, len(todo), width):
                        group = todo[offset : offset + width]
                        packets = {}
                        for i in range(0, len(group), 2):
                            pair = group[i : i + 2]
                            if node:
                                part={p:studio.node_packet(p,files[p],request,tasks.get(p,{}).get("goal","")) for p in pair}
                            else:
                                part, _ = sol.prepare(
                                    project,
                                    project.files if not row["edits"] else files,
                                    pair,
                                    request,
                                    len(pair) == 2,
                                )
                            row["batches"].append(pair)
                            for path, raw in part.items():
                                body = json.loads(raw)
                                if tasks:
                                    body["subtask"]=tasks[path]["goal"]
                                if prior:
                                    body["prior_run"] = prior
                                if row["failure"]:
                                    if escalation or step_up:
                                        # Each worker sees only the failed assertions
                                        # attributed to its already-approved target.
                                        scope = row["proofs"][-1].get("failure_scope") or {}
                                        ids_for_path = {x["test"] for x in scope.get(path, [])}
                                        if not ids_for_path:
                                            hold("ESCALATION_UNPROVEN_FAILURE")
                                        body["failure"] = [
                                            d for d in row["failure"] if d["test"] in ids_for_path
                                        ]
                                    else:
                                        body["failure"] = row["failure"]
                                deps = active_graph["dependencies"][path]
                                if deps:
                                    body["upstream"] = {
                                        p: (
                                            files[p].decode()
                                            if len(files[p]) <= 2048
                                            else dict(
                                                sha256=digest(files[p]),
                                                excerpt=True,
                                                changes=[
                                                    step["edit"]["after"]
                                                    for step in row["edits"]
                                                    if step["edit"]["path"] == p
                                                ],
                                            )
                                        )
                                        for p in deps
                                    }
                                sol._check_packet(canonical(body))
                                packets[path] = body
                        current()
                        profile = reserve(len(group), "worker", packets)
                        reservation = len(row["routes"]) - 1
                        with ThreadPoolExecutor(max_workers=len(group)) as pool:
                            futures = {
                                pool.submit(dispatch, "worker", packets[p], profile): p
                                for p in group
                            }
                            errors = []
                            deferred_retries = []
                            for future in as_completed(futures):
                                path = futures[future]
                                try:
                                    edit, receipt = future.result()
                                    record(receipt)
                                except Exception as exc:
                                    if escalation:
                                        hold("ESCALATION_MODEL_UNVERIFIED")
                                    errors.append(exc)
                                    continue
                                current()
                                edit_reservation = reservation
                                scope = packets[path].get("scope")
                                try:
                                    result = checked(files, {path}, edit, scope, packets[path]["source"] if node else None)
                                except ValueError as exc:
                                    if rounds < 2 or (escalation and row["attempt"] == 3) or str(exc) not in (
                                        "FILE_SYNTAX_INVALID",
                                        "FUNCTION_MATCH_NOT_UNIQUE",
                                        "ambiguous replacement",
                                    ):
                                        if escalation:
                                            hold("ESCALATION_INVALID_PROPOSAL")
                                        finish(edit_reservation, path, "INVALID_PROPOSAL", edit, receipt)
                                        save("PROPOSAL_RETRY")
                                        errors.append(exc)
                                        continue
                                    finish(edit_reservation, path, "INVALID_PROPOSAL", edit, receipt)
                                    save("PROPOSAL_RETRY")
                                    retry = packets[path] | dict(
                                        diagnostic=str(exc),
                                        previous_proposal=edit["after"][:300],
                                    )
                                    sol._check_packet(canonical(retry))
                                    if not escalation:
                                        # First drain the original batch: a slow
                                        # repair must not destroy completed siblings.
                                        deferred_retries.append((path, retry, scope))
                                        continue
                                    retry_profile = reserve(
                                        1, "worker", {path: retry}, precise=True
                                    )
                                    edit_reservation = len(row["routes"]) - 1
                                    try:
                                        edit, receipt = dispatch("worker", retry, retry_profile)
                                        record(receipt)
                                    except Exception:
                                        if escalation:
                                            hold("ESCALATION_MODEL_UNVERIFIED")
                                        raise
                                    current()
                                    try:
                                        result = checked(files, {path}, edit, scope, packets[path]["source"] if node else None)
                                    except ValueError:
                                        if escalation:
                                            hold("ESCALATION_INVALID_PROPOSAL")
                                        raise
                                step = dict(
                                    edit=edit,
                                    scope=scope,
                                    before=digest(files[path]),
                                    after=digest(result),
                                    attempt=row["attempt"],
                                )
                                if escalation:
                                    step["reservation"] = edit_reservation
                                finish(edit_reservation, path, "PROPOSED", edit, receipt)
                                row["edits"].append(step)
                                files[path] = result
                                row["pending"].remove(path)
                                save("PROPOSED")
                            if errors:
                                raise errors[0]
                        for path, retry, scope in deferred_retries:
                            retry_profile = reserve(1, "worker", {path: retry}, precise=True)
                            retry_index = len(row["routes"]) - 1
                            edit, receipt = dispatch("worker", retry, retry_profile)
                            record(receipt)
                            current()
                            result = checked(files, {path}, edit, scope, packets[path]["source"] if node else None)
                            finish(retry_index, path, "PROPOSED", edit, receipt)
                            row["edits"].append(dict(edit=edit,scope=scope,before=digest(files[path]),
                                                     after=digest(result),attempt=row["attempt"]))
                            files[path] = result
                            row["pending"].remove(path)
                            save("PROPOSED")
                if row["pending"]:
                    raise ValueError("UNSCHEDULED_TARGET")
                changes = []
                for p in sorted(targets):
                    old, new = project.files[p].decode(), files[p].decode()
                    if old == new:
                        raise Stop("HOLD")
                    diff = "".join(
                        difflib.unified_diff(
                            old.splitlines(True),
                            new.splitlines(True),
                            fromfile="a/" + p,
                            tofile="b/" + p,
                        )
                    )
                    changes.append(dict(path=p, diff=diff))
                if node:
                    links=studio.node_links(files)
                    update=dict(changed_imports=links!=studio.node_links(project.files),cycles=[])
                else:
                    links, update = recheck_graph(project, files, targets)
                if node or tasks:
                    deps,waves=studio.arrange(targets,links,tasks)
                    update.update(dependencies=deps,waves=waves)
                repair_links=links
                row["impact_update"] = update
                if update["cycles"]:
                    raise Stop("HOLD")
                checks = {
                    p: dict(uncertain=True,new_risk_signals=[],new_unbound=[]) if node else project_preflight.analyze(project.files[p], files[p])
                    for p in sorted(targets)
                }
                row["preflight"] = checks
                if deterministic_review:
                    assessments=[entry for p in sorted(targets)
                                 for entry in guard.changed(p,project.files[p],files[p],files)]
                    # This is local evidence only. No reviewer attempt or token
                    # is reserved, candidate execution is not authorized.
                    if any(entry["hold"] for entry in assessments):
                        candidate_tag=digest(canonical([contract,{p:digest(v) for p,v in (files|project.support_files).items()}]))
                        decision=guard.flow_hold(candidate_tag,"PRE_COPY",assessments)
                        row["reviews"].append(decision)
                        row["reason"]=decision["reason"]
                        raise Stop("HOLD")
                if any(c["new_unbound"] for c in checks.values()):
                    raise Stop("HOLD")
                strict = plan["risk"] != "standard" or any(
                    c["uncertain"] or c["new_risk_signals"] for c in checks.values()
                )
                if escalation:
                    row["last_strict"] = strict
                inventory = files | project.support_files
                tag = digest(
                    canonical([contract, {p: digest(v) for p, v in inventory.items()}])
                )
                evidence = dict(candidate_sha256=tag, changes=changes)
                allow("copy", evidence | dict(preflight=checks, strict=strict))
                folder = materialize(out, inventory, project.executable_paths)
                row["trial"] = str(folder)
                row["candidate_sha256"] = tag
                save("WAITING_TEST")
                for repeat in range(2 if strict else 1):
                    if repeat:
                        folder = materialize(out, inventory, project.executable_paths)
                        row["trial"] = str(folder)
                    allow(
                        "test",
                        dict(
                            **evidence,
                            folder=str(folder),
                            tests=sorted(ids),
                            trusted_code_required=True,
                        ),
                    )
                    verify(folder, inventory)
                    command = [sys.executable, *work.TEST_COMMAND]
                    if modules:
                        spec = dict(
                            modules=list(modules), paths=sorted(targets | set(selected))
                        )
                        command = [
                            sys.executable,
                            *work.TEST_COMMAND[:3],
                            "--modules",
                            json.dumps(spec),
                        ]
                    try:
                        proof = studio.node_tests(folder,ids,targets,links) if node else work._tests(folder, command)
                    except (ValueError, OSError, subprocess.SubprocessError) as exc:
                        if escalation:
                            hold("ESCALATION_TEST_UNVERIFIED")
                        if not isinstance(exc, ValueError) or str(exc) not in (
                            "NODE_SUITE_INCOMPLETE","NODE_SYNTAX_INVALID","NODE_REQUIRED",
                            "TEST_TIMEOUT",
                            "TEST_OUTPUT_LIMIT",
                            "TEST_RESULT_MISSING",
                        ):
                            raise
                        row["reason"] = str(exc)
                        raise Stop("HOLD") from exc
                    verify(folder, inventory)
                    current()
                    try:
                        outcome = work._test_outcome(proof)
                    except ValueError:
                        if escalation:
                            hold("ESCALATION_TEST_UNVERIFIED")
                        raise
                    proof.pop("output_tail", None)
                    proof.update(
                        candidate_sha256=tag, attempt=row["attempt"], outcome=outcome
                    )
                    if escalation or step_up:
                        proof["failure_scope"] = escalation_tools.failure_scope(
                            proof, links, targets, ids, affected
                        )
                    row["proofs"].append(proof)
                    save("TESTED")
                    if (
                        proof["suite_sha256"] != fingerprint(ids)
                        or proof["omitted_sha256"] != fingerprint([])
                        or proof["reported_tests"] != len(ids)
                        or proof["skipped"]
                        or proof["expected_failures"]
                    ):
                        if escalation:
                            hold("ESCALATION_SUITE_MISMATCH")
                        raise Stop("SUITE_MISMATCH")
                    if (
                        modules
                        and (escalation or outcome == "TESTS_PASSED")
                        and set(proof["loaded_targets"]) != targets | set(selected)
                    ):
                        if escalation:
                            hold("ESCALATION_UNPROVEN_FAILURE")
                        raise Stop("HOLD")
                    if outcome != "TESTS_PASSED" or proof["passed"] != len(ids):
                        break
                if outcome == "TESTS_PASSED" and proof["passed"] == len(ids):
                    break
                if step_up and not proof.get("failure_scope"):
                    hold("STEP_UP_UNPROVEN_FAILURE")
                if escalation:
                    repair, decisions = repair_target(proof)
                    row["escalations"].extend(decisions)
                else:
                    if row["attempt"] >= rounds:
                        raise Stop("EXHAUSTED")
                    repair = affected(proof, links, targets)
                    if not repair:
                        raise Stop("HOLD")
                notify("fail")
                active = False
                row.update(
                    attempt=row["attempt"] + 1,
                    pending=repair,
                    failure=proof["diagnostics"],
                )
                save("ESCALATION_PENDING" if escalation and decisions else "REPAIR")
            review_count = (
                2
                if strict
                else int(
                    plan["independent_review"]
                    or bool(update["changed_imports"])
                    or structured_review
                )
            )
            for n in range(review_count):
                packet = dict(
                    **evidence,
                    goal=request,
                    verification={
                        key: proof[key]
                        for key in (
                            "passed",
                            "reported_tests",
                            "suite_sha256",
                            "failures",
                            "errors",
                            "skipped",
                        )
                    },
                    focus="regressions and safety" if n else "goal and integration",
                )
                if structured_review:
                    try:
                        packet = flow_review.prepare(
                            evidence,
                            request,
                            packet["focus"],
                            project.files,
                            files,
                            row["proofs"][-(2 if strict else 1) :],
                            ids,
                            row["attempt"],
                        )
                        frozen = canonical(packet)
                        sol._check_packet(frozen)
                    except (ValueError, UnicodeError) as exc:
                        row["reason"] = str(exc)
                        raise Stop("HOLD") from exc
                    current()
                    if deterministic_review:
                        decision=guard.owner_contract_hold(packet,files)
                        if decision is not None:
                            row["reviews"].append(decision)
                            row["reason"]=decision["reason"]
                            raise Stop("HOLD")
                    reviewer = reserve(1, "review", packet)
                    if canonical(packet) != frozen:
                        raise Stop("HOLD")
                    review_reservation = len(row["routes"]) - 1
                    try:
                        result, receipt = dispatch("review", packet, reviewer)
                    except Exception:
                        if escalation:
                            hold("ESCALATION_MODEL_UNVERIFIED")
                        raise
                    current()
                    sealed = json.loads(frozen)
                    transport_required = reviewer == "codex"
                    independent = receipt is None and not transport_required
                    if receipt is not None:
                        independent = sol._receipt_ok(
                            receipt, digest(frozen), complete=True
                        ) and all(
                            r["thread_id"] != receipt["thread_id"]
                            and r["ended_ns"] <= receipt["started_ns"]
                            for r in row["receipts"]
                        )
                    if independent:
                        record(receipt)
                        finish(review_reservation, None, "REVIEWED", result, receipt)
                        decision = flow_review.evaluate(result, sealed, files)
                    else:
                        decision = dict(
                            candidate_sha256=tag,
                            review_sha256=sealed["review_sha256"],
                            verdict="HOLD",
                            accepted=False,
                            reason="REVIEW_TRANSPORT_UNVERIFIED",
                        )
                    row["reviews"].append(decision)
                    save("REVIEWED")
                    if decision["verdict"] != "PASS":
                        raise Stop(
                            "REJECTED" if decision["verdict"] == "FAIL" else "HOLD"
                        )
                else:
                    sol._check_packet(canonical(packet))
                    current()
                    reviewer = reserve(1, "review", packet)
                    review_reservation = len(row["routes"]) - 1
                    try:
                        result, receipt = dispatch("review", packet, reviewer)
                        record(receipt)
                    except Exception:
                        if escalation:
                            hold("ESCALATION_MODEL_UNVERIFIED")
                        raise
                    current()
                    finish(review_reservation, None, "REVIEWED", result, receipt)
                    accepted = result == dict(candidate_sha256=tag, verdict="PASS")
                    row["reviews"].append(dict(candidate_sha256=tag, accepted=accepted))
                    save("REVIEWED")
                    if not accepted:
                        raise Stop("REJECTED")
            verify(folder, inventory)
            allow(
                "accept",
                dict(
                    **evidence,
                    folder=str(folder),
                    passed=proof["passed"],
                    reviews=row["reviews"],
                ),
            )
            verify(folder, inventory)
            notify("complete")
            active = False
            row["sizes"] = {p: len(data) for p, data in inventory.items()}
            row["artifact"] = str(folder)
            save("ACCEPTED")
        except (Stop, KeyboardInterrupt) as exc:
            status = str(exc) if isinstance(exc, Stop) else "CANCELLED"
            save(status)
            if active:
                notify("cancel" if status in ("PAUSED", "CANCELLED") else "fail")
                write_state(out, row)
        except BaseException as exc:
            if ((out/"cancel").exists() or studio.stopped()) and "UNVERIFIED" not in str(exc):
                save("CANCELLED")
                return row
            save("INTERRUPTED")
            if active:
                notify("fail")
                write_state(out, row)
            raise
        if memory_path and row["status"] in (
            "ACCEPTED",
            "REJECTED",
            "HOLD",
            "EXHAUSTED",
            "SUITE_MISMATCH",
        ):
            tools.remember(memory_path, row)
        return row
