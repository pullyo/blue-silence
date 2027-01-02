"""Trusted verifier reads immutable fixture data; never executes worker files."""
import json

from .contracts import BASE, EDITABLE, canonical, digest

def verify(tree, expected_hash, cards):
    actual = digest(tree)
    if actual != expected_hash:
        raise ValueError("snapshot hash mismatch")
    if any(tree.get(k) != v for k,v in BASE.items() if k not in EDITABLE):
        raise ValueError("protected test or contract changed")
    expected = {path for c in cards for path in c["allow_files"]}
    failed = sorted(path for path in expected if tree.get(path) != "ready\n")
    return {"snapshot_hash":actual, "verifier":"fixture-ready/v1",
            "exit_code":int(bool(failed)), "failed_paths":failed,
            "log":"ready checks passed" if not failed else "not ready: " + ", ".join(failed)}


def diff_summary(tree):
    return sorted(k for k in BASE.keys() | tree.keys() if BASE.get(k) != tree.get(k))


def run(tree, expected_hash, cards, *, cwd):
    from .process import fixture_call
    code, report = fixture_call("verify", dict(tree=tree, expected_hash=expected_hash, cards=cards),
                                cwd=cwd, timeout=10)
    if type(report.get("exit_code")) is not int or code != report["exit_code"]:
        raise ValueError("verifier exit code does not match runner")
    return report | {"runner":"fixed-python-fixture/v1", "diff_summary":diff_summary(tree)}


def validate_receipt(report, tree, expected_hash):
    from . import native_evidence
    use_native = native_evidence.enabled()
    expected_files = set(tree)
    if (not isinstance(report, dict) or report.get("snapshot_hash") != expected_hash
            or report.get("runner") != "fixed-python-fixture/v1"
            or report.get("verifier") != "fixture-ready/v1"
            or report.get("diff_summary") != diff_summary(tree)
            or type(report.get("exit_code")) is not int or report["exit_code"] not in {0,1}
            or not isinstance(report.get("log"), str) or not 1 <= len(report["log"]) <= 512
            or not isinstance(report.get("failed_paths"), list) or
            not all(isinstance(p, str) and p in expected_files for p in report["failed_paths"])
            or report["failed_paths"] != sorted(set(report["failed_paths"]))
            or bool(report["exit_code"]) != bool(report["failed_paths"])):
        raise ValueError("verification receipt is incomplete or does not match snapshot")
    # The native subprocess is an optional second deterministic check, not
    # authority over the original host binding. Any disagreement aborts.
    if use_native:
        native_evidence.validate_receipt(report, tree, expected_hash, diff_summary(tree))

def repair_scope(cards, failed_paths):
    """Select only uniquely attributable fixture writers and their dependents."""
    from . import native_evidence
    use_native = native_evidence.enabled()
    owners = {}
    for card in cards:
        for path in card["allow_files"]:
            owners.setdefault(path, set()).add(card["id"])
    if not failed_paths or any(len(owners.get(path, ())) != 1 for path in failed_paths):
        raise ValueError("AMBIGUOUS_REPAIR_SCOPE")
    invalid = set().union(*(owners[path] for path in failed_paths))
    while (new := {c["id"] for c in cards if invalid.intersection(c["requires"])} - invalid):
        invalid.update(new)
    # A replay can write its entire allowlist, not just a failed path. Do not
    # silently overwrite the result of another card, even a downstream card.
    if any(len(owners[path]) != 1 for card in cards if card["id"] in invalid
           for path in card["allow_files"]):
        raise ValueError("AMBIGUOUS_REPAIR_SCOPE")
    if use_native and native_evidence.repair_scope(cards, failed_paths) != invalid:
        raise native_evidence.EvidenceError("native repair scope disagrees with host")
    return invalid


def validate_action_bindings(db, job_id, spec):
    """A gated card cannot be verified without the recorded, consumed exact call."""
    gated = {card["id"]: card for card in spec["cards"] if card.get("requires_approval")}
    if not gated:
        return
    accepted = set()
    for a in db.execute("SELECT * FROM attempts WHERE job=?", (job_id,)):
        if a["card"] not in gated:
            continue
        intent = json.loads(a["intent"])
        receipt = json.loads(a["receipt"] or "null")
        grant = db.execute("SELECT * FROM exact_approvals WHERE id=? AND job=? AND card=?",
                           (intent.get("approval_id"), job_id, a["card"])).fetchone()
        if (receipt is None or grant is None or grant["approved_at"] is None
                or grant["consumed_at"] is None or grant["consumed_at"] < grant["approved_at"]
                or grant["attempt_seq"] != a["seq"] or any(grant[k] != intent.get(k)
                    for k in ("args_sha256", "observation_id", "base_state_hash"))):
            raise ValueError("gated attempt lacks its consumed exact approval")
        args = json.loads(grant["arguments"])
        if (grant["arguments"] != canonical(args) or digest(args) != grant["args_sha256"]
                or args.get("card") != gated[a["card"]] or args.get("task_id") != job_id
                or args.get("contract_sha256") != digest(spec) or args.get("attempt") != a["n"]
                or args.get("provider") != intent.get("provider")
                or args.get("input_tree_sha256") != intent.get("input_hash")
                or args.get("feedback_sha256") != digest(intent.get("feedback"))
                or args.get("token_allowance") != intent.get("allowance")
                or args.get("call_limit") != intent.get("call_limit")):
            raise ValueError("gated attempt arguments do not match its approval")
        if receipt.get("outcome") == "PROPOSED":
            accepted.add(a["card"])
    if accepted != gated.keys():
        raise ValueError("gated card lacks an approved proposal")

def attempt_receipt_seal(row, spec_hash):
    """Bind exact persisted bytes to one attempt; SHA-256 is not a signature."""
    return digest(["synthetic-attempt-receipt/v1", row["job"], spec_hash,
                   row["seq"], row["card"], row["n"], row["key"],
                   row["intent"], row["receipt"]])


def validate_attempt_seals(db, job, attempts):
    # Historical databases may be read without migrations; never backfill a
    # seal over previously unsealed evidence and claim it was recorded at run time.
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('attempt_receipt_seals','attempt_receipt_seal_jobs')")}
    if not tables:
        return
    if tables != {"attempt_receipt_seals", "attempt_receipt_seal_jobs"}:
        raise ValueError("attempt receipt seal schema incomplete")
    required = db.execute("SELECT version FROM attempt_receipt_seal_jobs WHERE job=?",
                          (job["id"],)).fetchone()
    seals = dict(db.execute("SELECT seq,envelope_sha256 FROM attempt_receipt_seals WHERE job=?",
                            (job["id"],)))
    actual = {a["seq"]: a for a in attempts}
    if seals.keys() - actual.keys() or (required and (required[0] != 1 or seals.keys() != actual.keys())):
        raise ValueError("attempt receipt seal missing or orphaned")
    for seq, expected in seals.items():
        if expected != attempt_receipt_seal(actual[seq], job["spec_hash"]):
            raise ValueError("attempt receipt seal mismatch")
