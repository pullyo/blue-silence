"""Opt-in model escalation receipts for failed, attributable trusted tests.

Quality grades and prices are operator declarations, not measured model scores.
A changed test outcome is evidence of the recorded assertion only, never proof
of root cause or authority to adopt the resulting copy.
"""

from .project_risk_review import fingerprint
from .real_document import canonical, digest

VERSION = 1


def sha(value):
    return digest(canonical(value))


def profile(policy, name):
    choices = [p for p in policy["profiles"] if p["name"] == name]
    if len(choices) != 1:
        raise ValueError("ESCALATION_PROFILE_MISMATCH")
    return choices[0]


def higher(policy, previous):
    """Choose the nearest strictly stronger declared tier, then lower price."""
    quality = profile(policy, previous)["quality"]
    return min(
        (p for p in policy["profiles"] if p["quality"] > quality),
        key=lambda p: (p["quality"], p["price"], p["name"] == "codex", p["name"]),
        default=None,
    )


def failure_scope(proof, links, targets, ids, affected):
    """Return exact, attributable assertion failures; unknown/error => None."""
    if (
        proof.get("outcome") != "TESTS_FAILED"
        or proof.get("suite_sha256") != fingerprint(ids)
        or proof.get("omitted_sha256") != fingerprint([])
        or proof.get("reported_tests") != len(ids)
        or proof.get("errors") != 0
        or proof.get("expected_failures") != 0
        or proof.get("unexpected_successes") != 0
        or proof.get("skipped") != 0
        or type(proof.get("failures")) is not int
        or proof["failures"] <= 0
        or proof.get("passed", -1) + proof["failures"] != len(ids)
        or not isinstance(proof.get("diagnostics"), list)
        or len(proof["diagnostics"]) != proof["failures"]
    ):
        return None
    seen = set()
    scope = {}
    for d in proof["diagnostics"]:
        if (
            not isinstance(d, dict)
            or d.get("test") not in ids
            or d["test"] in seen
            or d.get("type") != "AssertionError"
            or not isinstance(d.get("frames"), list)
            or not d["frames"]
            or any(
                type(f) is not list or len(f) != 3 or
                type(f[0]) is not str or type(f[1]) is not int or
                type(f[2]) is not str
                for f in d["frames"]
            )
        ):
            return None
        seen.add(d["test"])
        paths = affected(
            {"diagnostics": [d], "failures": 1, "errors": 0, "unexpected_successes": 0},
            links, targets,
        )
        if len(paths) != 1:
            return None
        stable = [f for f in d["frames"] if f[0].startswith(("test/", "tests/"))]
        # Prefer the unchanged assertion location. If absent, require the
        # exact observed local frame list, and fail closed if it differs.
        identity = [d["test"], d["type"], stable or d["frames"]]
        scope.setdefault(paths[0], []).append(
            {"test": d["test"], "signature": sha(identity)}
        )
    return {p: sorted(items, key=lambda x: x["test"]) for p, items in sorted(scope.items())}


def worker_profile(row, policy, path, default):
    for step in row["escalations"]:
        if step["path"] == path:
            return profile(policy, step["to"])
    for route in reversed(row["routes"]):
        if route["role"] == "worker" and path in route["paths"]:
            return profile(policy, route["profile"])
    return default


def same_failure(before, after, path):
    """Every still-failing assertion must have occurred at the same location."""
    old = before.get("failure_scope")
    new = after.get("failure_scope")
    return (
        isinstance(old, dict) and isinstance(new, dict)
        and path in old and path in new
        and bool(new[path])
        and all(item in old[path] for item in new[path])
        and before["candidate_sha256"] != after["candidate_sha256"]
    )


def decision(path, source, target, before, after, attempt):
    item = {
        "path": path, "from": source["name"], "to": target["name"],
        "from_quality": source["quality"], "to_quality": target["quality"],
        "attempt": attempt,
        "prior_proof_sha256": sha(before), "failed_proof_sha256": sha(after),
        "prior_candidate_sha256": before["candidate_sha256"],
        "failed_candidate_sha256": after["candidate_sha256"],
        "assertions": after["failure_scope"][path],
    }
    return item | {"receipt_sha256": sha(item)}


def reservation(route, paths, payload):
    hashes = {p: sha(payload[p]) for p in paths} if paths else {"review": sha(payload)}
    body = route | {"paths": paths, "packet_sha256": hashes}
    return body | {"reservation_sha256": sha(body), "resolved": {}}


def finish(route, path, outcome, value, receipt):
    key = path or "review"
    if key not in route["packet_sha256"] or key in route["resolved"]:
        raise ValueError("ESCALATION_RESERVATION_MISMATCH")
    route["resolved"][key] = {
        "outcome": outcome, "output_sha256": sha(value),
        "receipt_sha256": sha(receipt) if receipt else None,
    }


def _hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def validate(row, policy, targets, rounds, budget, snapshots, contract, support, graph, affected, receipt_ok, base_profile):
    """Replay receipt linkage and reject incomplete calls before resumed dispatch."""
    if row.get("escalation_version") != VERSION:
        raise ValueError("ESCALATION_CHECKPOINT_VERSION")
    routes, decisions = row.get("routes"), row.get("escalations")
    if not isinstance(routes, list) or not isinstance(decisions, list):
        raise ValueError("ESCALATION_CHECKPOINT")
    if type(row.get("attempt")) is not int or not 1 <= row["attempt"] <= rounds:
        raise ValueError("ESCALATION_ATTEMPT_MISMATCH")
    seen = {}
    total = spent = 0
    workers = {}
    receipts = row.get("receipts")
    if not isinstance(receipts, list):
        raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
    known_receipts = {sha(r): r for r in receipts}
    if len(known_receipts) != len(receipts):
        raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
    used_receipts = set()
    for i, route in enumerate(routes):
        if set(route) != {
            "profile", "role", "count", "price", "attempt", "quality", "paths",
            "packet_sha256", "reservation_sha256", "resolved",
        }:
            raise ValueError("ESCALATION_RESERVATION_MISMATCH")
        expected = profile(policy, route["profile"])
        if (
            type(route["count"]) is not int or route["count"] < 1
            or type(route["attempt"]) is not int or not 1 <= route["attempt"] <= row["attempt"]
            or route["price"] != expected["price"] or route["quality"] != expected["quality"]
            or route["role"] not in ("worker", "review")
            or route["reservation_sha256"] != sha({k: v for k, v in route.items() if k not in ("reservation_sha256", "resolved")})
        ):
            raise ValueError("ESCALATION_RESERVATION_MISMATCH")
        paths = route["paths"]
        wanted = set(paths) if route["role"] == "worker" else {"review"}
        if (
            type(paths) is not list or not wanted or len(wanted) != route["count"]
            or (route["role"] == "worker" and (len(paths) != len(wanted) or not wanted <= targets))
            or (route["role"] == "review" and paths)
            or type(route["packet_sha256"]) is not dict or set(route["packet_sha256"]) != wanted
            or not all(_hash(h) for h in route["packet_sha256"].values())
            or type(route["resolved"]) is not dict
            or not set(route["resolved"]) <= wanted
        ):
            raise ValueError("ESCALATION_RESERVATION_MISMATCH")
        if set(route["resolved"]) != wanted:
            raise ValueError("ESCALATION_UNCERTAIN_RESERVATION")
        for p, result in route["resolved"].items():
            if (
                type(result) is not dict
                or set(result) != {"outcome", "output_sha256", "receipt_sha256"}
                or result["outcome"] not in ("PROPOSED", "INVALID_PROPOSAL", "REVIEWED")
                or not _hash(result["output_sha256"])
                or (result["receipt_sha256"] is not None and not _hash(result["receipt_sha256"]))
                or (route["role"] == "worker" and result["outcome"] == "REVIEWED")
                or (route["role"] == "review" and result["outcome"] != "REVIEWED")
            ):
                raise ValueError("ESCALATION_RESERVATION_MISMATCH")
            receipt_hash = result["receipt_sha256"]
            if receipt_hash is not None:
                actual_receipt = known_receipts.get(receipt_hash)
                if actual_receipt is None or receipt_hash in used_receipts:
                    raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
                if route["profile"] == "codex" and not receipt_ok(
                    actual_receipt, route["packet_sha256"][p], complete=True
                ):
                    raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
                used_receipts.add(receipt_hash)
            elif route["profile"] == "codex":
                raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
            if route["role"] == "worker":
                old = seen.get(p)
                if old and (route["attempt"] < old[0] or route["quality"] < old[1]):
                    raise ValueError("ESCALATION_TIER_DOWNGRADE")
                seen[p] = (route["attempt"], route["quality"])
                if result["outcome"] == "PROPOSED":
                    workers[(i, p)] = result["output_sha256"]
        total += route["count"]
        spent += route["count"] * route["price"]
    if used_receipts != set(known_receipts):
        raise ValueError("ESCALATION_EXTERNAL_RECEIPT_MISMATCH")
    if (
        row.get("calls") != total or row.get("spent") != spent
        or total > budget or spent > policy["limit"]
    ):
        raise ValueError("ESCALATION_BUDGET_MISMATCH")
    for step in row["edits"]:
        idx = step.get("reservation")
        p = step["edit"]["path"]
        if type(idx) is not int or workers.pop((idx, p), None) != sha(step["edit"]):
            raise ValueError("ESCALATION_EDIT_RECEIPT_MISMATCH")
        if routes[idx]["attempt"] != step["attempt"]:
            raise ValueError("ESCALATION_EDIT_RECEIPT_MISMATCH")
    if workers:
        raise ValueError("ESCALATION_EDIT_RECEIPT_MISMATCH")
    known = {}
    for proof in row["proofs"]:
        attempt = proof.get("attempt")
        snapshot = snapshots.get(attempt)
        if snapshot is None:
            raise ValueError("ESCALATION_PROOF_MISMATCH")
        tag = sha([contract, {p: digest(v) for p, v in (snapshot | support).items()}])
        if proof.get("candidate_sha256") != tag:
            raise ValueError("ESCALATION_PROOF_MISMATCH")
        links, _ = graph(snapshot)
        if proof.get("failure_scope") != failure_scope(proof, links, targets, contract["tests"], affected):
            raise ValueError("ESCALATION_PROOF_MISMATCH")
        known[sha(proof)] = proof
    escalated = {}
    for item in decisions:
        try:
            path = item["path"]
            before = known[item["prior_proof_sha256"]]
            after = known[item["failed_proof_sha256"]]
            old = profile(policy, item["from"])
            new = higher(policy, item["from"])
            if (
                path not in targets or path in escalated or not new
                or item["attempt"] != 3 or row["attempt"] != 3
                or before["attempt"] != 1 or after["attempt"] != 2
                or not same_failure(before, after, path)
                or item != decision(path, old, new, before, after, 3)
            ):
                raise ValueError("ESCALATION_DECISION_MISMATCH")
            escalated[path] = item
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("ESCALATION_DECISION_MISMATCH") from exc
    initial = {}
    for route in routes:
        if route["role"] != "worker":
            continue
        for p in route["paths"]:
            if route["attempt"] == 1:
                if base_profile is None or base_profile["name"] != route["profile"]:
                    raise ValueError("ESCALATION_TIER_MISMATCH")
                if p in initial and initial[p] != route["profile"]:
                    raise ValueError("ESCALATION_TIER_MISMATCH")
                initial[p] = route["profile"]
            elif route["attempt"] == 2:
                if initial.get(p) != route["profile"]:
                    raise ValueError("ESCALATION_TIER_MISMATCH")
            elif p not in escalated or escalated[p]["from"] != initial.get(p) or escalated[p]["to"] != route["profile"]:
                raise ValueError("ESCALATION_TIER_MISMATCH")
    attempt = row["attempt"]
    if attempt == 1:
        eligible = set(targets)
        if row.get("failure") is not None:
            raise ValueError("ESCALATION_FAILURE_MISMATCH")
    else:
        prior = next((p for p in reversed(row["proofs"])
                      if p.get("attempt") == attempt - 1 and p.get("failure_scope")), None)
        if prior is None or row.get("failure") != prior["diagnostics"]:
            raise ValueError("ESCALATION_FAILURE_MISMATCH")
        eligible = set(prior["failure_scope"])
        if attempt == 3 and (
            eligible != set(escalated)
            or any(item["failed_proof_sha256"] != sha(prior) for item in decisions)
        ):
            raise ValueError("ESCALATION_DECISION_MISMATCH")
    done = {step["edit"]["path"] for step in row["edits"] if step["attempt"] == attempt}
    pending = row.get("pending")
    if not isinstance(pending, list) or len(set(pending)) != len(pending) or set(pending) != eligible - done or not done <= eligible:
        raise ValueError("ESCALATION_PENDING_SCOPE_MISMATCH")
    # The dependency view used to construct future outbound packets must be
    # the same static graph as the last completed candidate, never editable
    # arbitrary checkpoint context.
    graph_attempt = attempt if not pending else attempt - 1
    graph_basis = snapshots.get(graph_attempt)
    expected_graph = graph(graph_basis)[1] if graph_basis is not None else None
    if row.get("impact_update") != expected_graph:
        raise ValueError("ESCALATION_GRAPH_MISMATCH")
