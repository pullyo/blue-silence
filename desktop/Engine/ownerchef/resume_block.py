"""Bounded, informational bookmarks for the local synthetic runner."""
import json

MAX_RESUME_BYTES = 2048

_HINTS = {
    "QUEUED": "resume", "RUNNING": "resume", "PAUSED": "resume", "BLOCKED": "inspect",
    "REJECTED": "inspect", "FAILED": "inspect", "WAITING_APPROVAL": "approval-request",
    "PROVIDER_UNAVAILABLE": "resume", "READY_TO_VERIFY": "verify", "VERIFIED": "status",
}


def block_bytes(block):
    return len(json.dumps(block, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))


def build_resume_block(job_id, status, cards, done, latest, refs, *, omitted_refs=0):
    """Describe existing state only. A hint is not execution authorization."""
    block = {"job_id": job_id, "status": status, "cards": [], "stored_refs": [],
             "omitted_cards": len(cards), "omitted_refs": omitted_refs + len(refs),
             "next_action_hint": _HINTS.get(status, "status")}
    for card_id in cards:
        outcome = latest.get(card_id)
        if card_id in done:
            state = "VERIFIED" if status == "VERIFIED" else "READY_TO_VERIFY"
        elif outcome == "NO_RECEIPT":
            state = "BLOCKED" if status == "BLOCKED" else "RUNNING"
        elif outcome in {"BLOCKED", "REJECTED", "PROVIDER_UNAVAILABLE"}:
            state = "BLOCKED"
        else:
            state = "PENDING"
        block["cards"].append({"id": card_id, "status": state})
        block["omitted_cards"] -= 1
        if block_bytes(block) > MAX_RESUME_BYTES:
            block["cards"].pop()
            block["omitted_cards"] += 1
            break
    for ref in refs:
        block["stored_refs"].append(ref)
        block["omitted_refs"] -= 1
        if block_bytes(block) > MAX_RESUME_BYTES:
            block["stored_refs"].pop()
            block["omitted_refs"] += 1
            break
    return block
