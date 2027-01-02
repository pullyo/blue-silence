"""Local partial synthetic handoff; no import, replay or execution authority."""
import json
from pathlib import Path

from . import verifier, workspace
from .contracts import BASE, canonical, digest, validate
from .controller import Controller
from .handoff import read_database


def _boundary(ctl, job_id):
    row = ctl.job(job_id)
    if row["status"] not in {"RUNNING", "PAUSED"}:
        raise ValueError("checkpoint requires a partial running job")
    spec = json.loads(row["spec"])
    if validate(spec) != spec or digest(spec) != row["spec_hash"] or spec["id"] != job_id:
        raise ValueError("checkpoint contract does not match the job")
    done = json.loads(row["done"])
    cards = {card["id"]: card for card in spec["cards"]}
    if (not isinstance(done, list) or not all(isinstance(x, str) and x in cards for x in done)
            or sorted(set(done)) != done or not 0 < len(done) < len(cards)):
        raise ValueError("checkpoint requires a nonempty partial card set")
    completed = {card_id: cards[card_id] for card_id in done}
    if any(set(card["requires"]) - completed.keys() for card in completed.values()):
        raise ValueError("checkpoint has missing card dependencies")
    tree = json.loads(row["tree"])
    if not isinstance(tree, dict) or tree.keys() != BASE.keys():
        raise ValueError("checkpoint tree does not match the fixture")
    attempts = ctl.attempt_rows(job_id)
    if any(a["receipt"] is None for a in attempts):
        raise ValueError("checkpoint has unfinished execution intent")
    verifier.validate_attempt_seals(ctl.db, row, attempts)
    latest = {a["card"]: a for a in attempts}
    keys = {}
    for card_id, card in completed.items():
        a = latest.get(card_id)
        if a is None:
            raise ValueError("checkpoint has missing attempt evidence")
        intent = json.loads(a["intent"])
        raw = json.loads(a["receipt"])
        patch = raw.get("patch") if isinstance(raw, dict) and raw.get("outcome") == "PROPOSED" else None
        key = digest([row["spec_hash"], card_id, a["n"], intent.get("input_hash")])
        if (a["key"] != key or not isinstance(patch, dict) or set(patch) != set(card["allow_files"])
                or any(tree[path] != value for path, value in patch.items())):
            raise ValueError("checkpoint attempt evidence does not match its card and snapshot")
        keys[card_id] = key
    return row["spec_hash"], tree, completed, sorted(cards.keys() - completed.keys()), keys


def _report(job_id, contract_hash, snapshot_hash, receipts, remaining):
    return {"format": "blusil-checkpoint/v1", "scope": "synthetic_only",
            "status": "PARTIAL_VERIFIED", "job_id": job_id,
            "contract_sha256": contract_hash, "snapshot_sha256": snapshot_hash,
            "verified_cards": sorted(receipts), "remaining_cards": remaining,
            "execution_authority": False, "os_sandbox_verified": False}


def _artifact(ctl, job_id, snapshot_hash):
    return ctl.root / f"checkpoint-{job_id}-{snapshot_hash}"


def publish(ctl, job_id):
    contract_hash, tree, cards, remaining, keys = _boundary(ctl, job_id)
    snapshot_hash = digest(tree)
    artifact = _artifact(ctl, job_id, snapshot_hash)
    if not artifact.exists():
        workspace.materialize(artifact, tree)
    if workspace.scan(artifact) != tree:
        raise ValueError("checkpoint snapshot does not match artifact")
    receipts = {}
    for card_id, card in cards.items():
        check = verifier.run(tree, snapshot_hash, [card], cwd=artifact)
        verifier.validate_receipt(check, tree, snapshot_hash)
        expected = verifier.verify(tree, snapshot_hash, [card])
        if check["exit_code"] != 0 or any(check.get(k) != v for k, v in expected.items()):
            raise ValueError("completed card failed its independent checkpoint check")
        receipts[card_id] = {"attempt_key": keys[card_id], "check": check}
    if workspace.scan(artifact) != tree:
        raise ValueError("checkpoint snapshot changed during verification")
    with ctl.db:
        ctl.db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?)",
                       (snapshot_hash, canonical(tree)))
        ctl.db.execute("INSERT INTO intermediate_checkpoints VALUES(?,?,?,?) "
                       "ON CONFLICT(job) DO UPDATE SET contract_hash=excluded.contract_hash, "
                       "snapshot_hash=excluded.snapshot_hash, receipts=excluded.receipts",
                       (job_id, contract_hash, snapshot_hash, canonical(receipts)))
    return _report(job_id, contract_hash, snapshot_hash, receipts, remaining)


def inspect(path, job_id):
    with read_database(path) as (db, root):
        ctl = Controller(db, root)
        contract_hash, tree, cards, remaining, keys = _boundary(ctl, job_id)
        snapshot_hash = digest(tree)
        has_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='intermediate_checkpoints'"
        ).fetchone()
        saved = db.execute("SELECT * FROM intermediate_checkpoints WHERE job=?", (job_id,)).fetchone() if has_table else None
        if saved is None:
            raise ValueError("no published checkpoint")
        if saved["contract_hash"] != contract_hash or saved["snapshot_hash"] != snapshot_hash:
            raise ValueError("checkpoint contract or snapshot is stale")
        blob = db.execute("SELECT tree FROM snapshots WHERE hash=?", (snapshot_hash,)).fetchone()
        if blob is None or blob["tree"] != canonical(tree) or workspace.scan(
                _artifact(ctl, job_id, snapshot_hash)) != tree:
            raise ValueError("checkpoint snapshot does not match artifact")
        receipts = json.loads(saved["receipts"])
        if not isinstance(receipts, dict) or receipts.keys() != cards.keys():
            raise ValueError("checkpoint evidence does not match the completed cards")
        for card_id, card in cards.items():
            expected = verifier.verify(tree, snapshot_hash, [card])
            expected["runner"] = "fixed-python-fixture/v1"
            expected["diff_summary"] = verifier.diff_summary(tree)
            expected_receipt = {"attempt_key": keys[card_id], "check": expected}
            if expected["exit_code"] != 0 or canonical(receipts[card_id]) != canonical(expected_receipt):
                raise ValueError("checkpoint evidence does not match the recorded attempt and check")
        return _report(job_id, contract_hash, snapshot_hash, receipts, remaining)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate handoff JSON key")
        result[key] = value
    return result


def receive(path, job_id, report_path):
    """Compare a bounded data report, never authorize or execute its contents."""
    report_path = Path(report_path)
    if not report_path.is_file():
        raise ValueError("handoff report must be a regular file")
    with report_path.open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("handoff report size exceeds 16384 bytes")
    try:
        received = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        received_json = canonical(received)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid handoff report") from exc
    # Use the operator-selected job and trusted local checkpoint as the
    # entire source of truth. No paths or actions come from the report.
    local = inspect(path, job_id)
    if received_json != canonical(local):
        raise ValueError("handoff report mismatch with local checkpoint")
    return {"format": "blusil-handoff-check/v1", "scope": "synthetic_only",
            "status": "MATCHED_LOCAL_CHECKPOINT", "job_id": local["job_id"],
            "contract_sha256": local["contract_sha256"],
            "snapshot_sha256": local["snapshot_sha256"],
            "reusable_cards": local["verified_cards"],
            "pending_cards": local["remaining_cards"],
            "worker_runs": 0, "execution_authority": False,
            "os_sandbox_verified": False}
