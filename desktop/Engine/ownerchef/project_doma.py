"""Real-project Doma proposal: read-only, bounded and never execution authority."""
import json
from pathlib import PurePosixPath
import re

from . import project_cake as cake, skill_registry as skills
from .agent_runtime import _valid_request, infer_local
from .mcp_bridge import _decode
from .project_work import MAX_EDITS
from .real_document import canonical, digest

MAX_GOAL_BYTES = 600


def _test_path(path):
    p = PurePosixPath(path)
    return any(part.lower() in {"test", "tests"} for part in p.parts[:-1]) or (
        p.suffix == ".py" and p.name.lower().startswith("test"))


def _seal(result):
    if len(canonical(result)) + 100 > cake.MAX_RESULT:
        raise ValueError("project plan preview budget exceeded")
    return result | {"preview_sha256": digest(canonical(result))}


def propose_sol(root, request):
    """Find local candidates before any external transfer or scheduling decision."""
    return propose(root, request, heuristic=True, sol=True)


def propose(root, request, *, infer=None, heuristic=False, registered_skills=(), sol=False):
    """Propose up to four tracked write candidates, not an approved edit plan.

    A model is optional; lexical mode explicitly suggests candidate files rather
    than claiming semantic task decomposition. Static edges are advisory only.
    """
    _valid_request(request)
    p = cake.load_project(root)
    matches = cake.search(p, request, limit=12)["matches"]
    # A named tracked path is a scope ceiling, not a suggestion the model can
    # replace with a similarly named file. Do not treat nested path suffixes as
    # independent explicit mentions.
    explicit = {path for path in p.files if re.search(
        r"(?<![A-Za-z0-9_./-])" + re.escape(path) + r"(?![A-Za-z0-9_./-])", request)}
    if explicit:
        if len(explicit) > MAX_EDITS:
            raise ValueError("explicit project scope exceeds card limit")
        rows = {row["path"]: row for row in matches}
        matches = [rows[path] if path in rows else cake._entry(p, path) | {"hit_lines": []}
                   for path in sorted(explicit)]
    skill = skills.choose("project", request, registered_skills)
    packet = {
        "skill_guidance": skills.guidance(skill) if skill else None,
        "request": request, "project_plan_candidates": [],
        "snapshot_sha256": p.snapshot_sha256, "source_trust": "untrusted_project",
    }
    from . import project_scope
    scopes = {}
    problems = []
    requested_symbols = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", request))
    for row in matches:
        path = row["path"]
        if _test_path(path) or not row["lines"]:
            continue
        # Exact requested function/class declarations outrank incidental prose or
        # SQL column mentions; this also anchors the evidence to real source.
        named = [symbol for symbol in p.symbols[path] if symbol["name"] in requested_symbols]
        start = named[0]["line"] if named else max(1, (row["hit_lines"] or [1])[0] - 3)
        last = row["lines"]
        try:
            scope = project_scope.select(path, p.files[path], request, required=sol)
        except ValueError as exc:
            problems.append(f"{path} · {exc}")
            continue
        if scope:
            scopes[path] = scope
            start = max(scope["first"], (scope["anchor"] or scope["first"]) - 4)
            last = scope["last"]
        excerpt = cake._excerpt(p, path, start, min(last, start + 11))
        candidate = {
            "candidate_id": f"c{len(packet['project_plan_candidates']) + 1}",
            "path": path, "imports": row["imports"][:4],
            "imported_by": row["imported_by"][:4], "source": excerpt,
        }
        trial = packet | {"project_plan_candidates": packet["project_plan_candidates"] + [candidate]}
        if len(canonical(trial)) > cake.MAX_INPUT or len(packet["project_plan_candidates"]) >= MAX_EDITS:
            break
        packet = trial
    offered = {c["path"]: c for c in packet["project_plan_candidates"]}
    result = cake._base(p) | {
        "schema": "project-doma-preview/v1", "mode": "PREVIEW_ONLY",
        "goal": request, "planner": "lexical" if heuristic else "local_model",
        "skill": skill.metadata() if skill else None,
        "status": "PROPOSED", "cards": [], "proposed_write_scope": [],
        "model_input_bytes": 0, "unknowns": ["UNKNOWN_RUNTIME_DEPENDENCIES",
                                             "UNKNOWN_UNINDEXED_FILES_OR_ASSETS"],
        "next_action": "Review scope; edit-plan needs explicit files and snapshot; edits and tests need separate approval.",
    }
    if problems and (explicit or not offered):
        return _seal(result | {"status": "CLARIFY", "question":
            "파일과 함수 이름을 지정해 주세요. 예시: calc.py Bill.total 또는 Bill.total@230 · "
            + problems[0][:450]})
    if not offered:
        return _seal(result | {"status": "NO_MATCH"})
    by_id = {item["candidate_id"]: item["path"] for item in offered.values()}
    if heuristic:
        selected = {key: "Review relevant source for requested change" for key in by_id}
    else:
        raw = canonical(packet)
        result["model_input_bytes"] = len(raw)
        answer = (infer or infer_local)(raw)
        if not isinstance(answer, str) or len(answer.encode("utf-8")) > cake.MAX_RESULT:
            raise ValueError("invalid project card proposal")
        fence = re.fullmatch(r"```json[ \t]*\r?\n(.*?)\r?\n```", answer.strip(), re.DOTALL)
        try:
            selected = _decode(fence.group(1) if fence else answer)
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise ValueError("model returned invalid project plan JSON") from exc
        if type(selected) is not dict:
            raise ValueError("invalid project card proposal")
    if cake.load_project(p.root).snapshot_sha256 != p.snapshot_sha256:
        raise ValueError("STALE_PROJECT_SNAPSHOT")
    if set(selected) == {"clarify"}:
        question = selected["clarify"]
        _valid_request(question, strict=True)
        if len(question.encode("utf-8")) > MAX_GOAL_BYTES:
            raise ValueError("clarification exceeds byte budget")
        return _seal(result | {"status": "CLARIFY", "question": question})
    if not 1 <= len(selected) <= MAX_EDITS:
        raise ValueError("project card limit exceeded")
    goals = {}
    for key, goal in selected.items():
        if key not in by_id:
            raise ValueError("PROJECT_SCOPE_DENIED")
        _valid_request(goal, strict=True)
        if len(goal.encode("utf-8")) > MAX_GOAL_BYTES:
            raise ValueError("project card goal exceeds byte budget")
        goals[by_id[key]] = goal
    ids = {path: f"card-{i}" for i, path in enumerate(sorted(goals), 1)}
    result["proposed_write_scope"] = sorted(goals)
    for path in sorted(goals):
        source = offered[path]["source"]
        result["cards"].append({
            "card_id": ids[path], "goal": goals[path],
            "write_scope": [path], "read_scope": [path],
            "depends_on": [ids[x] for x in p.links[path] if x in ids],
            "related_tests": [x for x, edges in p.links.items()
                              if _test_path(x) and (path in edges or
                                  PurePosixPath(x).stem == "test_" + PurePosixPath(path).stem)][:8],
            "related_test_basis": "static imports or exact test filename hint; not verified coverage",
            "source_ref": {k: source[k] for k in ("path", "first", "last", "content_sha256")},
            "verification_conditions": ["EXACT_SOURCE_SNAPSHOT", "COPY_SCOPE_AND_MANIFEST",
                                        "SEPARATELY_APPROVED_TRUSTED_UNITTEST"],
            "status": "UNCONFIRMED",
        })
        if path in scopes:
            result["cards"][-1]["scope"] = scopes[path]
    reached = set()
    while new := ({c["card_id"] for c in result["cards"] if set(c["depends_on"]) <= reached} - reached):
        reached |= new
    if len(reached) != len(ids):
        result["status"] = "DEFERRED"
        result["unknowns"].append("STATIC_DEPENDENCY_CYCLE")
    # Distinct write scopes alone never assert independence or authorize parallel execution.
    return _seal(result)
