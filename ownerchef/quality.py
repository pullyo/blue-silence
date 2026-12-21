"""Advisory, evidence-derived quality score for synthetic jobs only."""
import json

from . import verifier
from .contracts import digest

_REJECTED = frozenset({
    "change outside card scope or protected fixture",
    "fixture deletes are prohibited", "worktree metadata is protected",
    "worktree metadata changed", "invalid proposal diff",
    "invalid execution budget receipt", "invalid worker outcome",
    "invalid mock provider failure receipt",
})


def report(db, job):
    """Read historical receipts; never authorize, dispatch or change contracts."""
    events = []
    for attempt in db.execute("SELECT seq, card, receipt FROM attempts WHERE job=? ORDER BY seq", (job["id"],)):
        if not attempt["receipt"]:
            continue
        receipt = json.loads(attempt["receipt"])
        if receipt.get("outcome") == "REJECTED" and receipt.get("reason") in _REJECTED:
            events.append({"evidence": "attempt:" + str(attempt["seq"]), "card": attempt["card"],
                           "reason": "REJECTED_PROPOSAL", "points": 3})
    cards = json.loads(job["spec"])["cards"]
    seen_paths = set()
    for check in db.execute("SELECT c.seq,c.receipt,c.snapshot_hash,s.tree FROM checks c "
                            "JOIN snapshots s ON s.hash=c.snapshot_hash WHERE c.job=? ORDER BY c.seq",
                            (job["id"],)):
        try:
            tree = json.loads(check["tree"])
            value = json.loads(check["receipt"])
            h = check["snapshot_hash"]
            if digest(tree) != h:
                continue
            verifier.validate_receipt(value, tree, h)
            expected = verifier.verify(tree, h, cards)
            if any(value.get(key) != v for key, v in expected.items()):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        if value["exit_code"] == 0:
            continue
        paths = set(value["failed_paths"])
        repeated = bool(paths & seen_paths)
        events.append({"evidence": "check:" + str(check["seq"]),
                       "reason": "REPEATED_VERIFICATION_FAILURE" if repeated else "VERIFICATION_FAILED",
                       "points": 4 if repeated else 2, "failed_paths": sorted(paths)})
        seen_paths.update(paths)
    return {"scope": "synthetic_advisory", "penalty_points": sum(e["points"] for e in events),
            "events": events, "execution_authority": False}
