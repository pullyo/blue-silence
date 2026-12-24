"""In-memory, synthetic-only advisory memory experiment.

Inputs are trusted fixture records, not model output. This module does not prove
real receipt provenance, authorize work, or integrate with the runtime.
"""
from dataclasses import dataclass, field
import json
import re

_CLAIMS = {
    "fixture.ready-evidence": "합성 검수 영수증과 스냅샷의 일치를 확인한 기록.",
}
_MAX_RECORDS = 512


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", value) is not None


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _time(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid synthetic time")


@dataclass(frozen=True)
class Event:
    job_id: str
    source_ref: str
    kind: str
    scope_digest: str
    outcome: str
    snapshot_hash: str | None = None
    receipt_snapshot_hash: str | None = None

    def __post_init__(self):
        if not all(_identifier(v) for v in (self.job_id, self.source_ref)):
            raise ValueError("invalid event identifier")
        if not _digest(self.scope_digest):
            raise ValueError("invalid scope digest")
        if self.kind not in ("INTENT", "ATTEMPT", "VERIFY", "STATUS"):
            raise ValueError("invalid event kind")
        if self.outcome not in ("PASS", "FAIL", "UNKNOWN", "NO_RECEIPT"):
            raise ValueError("invalid observed outcome")
        for value in (self.snapshot_hash, self.receipt_snapshot_hash):
            if value is not None and not _digest(value):
                raise ValueError("invalid snapshot digest")

    @property
    def bound_check(self):
        return (self.kind == "VERIFY" and self.snapshot_hash is not None
                and self.snapshot_hash == self.receipt_snapshot_hash
                and self.outcome in ("PASS", "FAIL"))


@dataclass(frozen=True)
class ReviewDecision:
    decision: str
    reason: str


@dataclass
class _Memory:
    memory_id: str
    version: int
    scope: str
    claim_key: str
    refs: tuple[str, ...]
    decision: ReviewDecision
    status: str
    approval: tuple[int, int] | None = None
    reuses: dict[str, str] = field(default_factory=dict)
    successes: set[str] = field(default_factory=set)
    feedback: dict[str, str] = field(default_factory=dict)


class Kimchi:
    def __init__(self):
        self._journal = {}
        self._items = {}
        self._history = []
        self._latest = {}

    @property
    def journal(self):
        return tuple(self._journal.values())

    @property
    def history(self):
        return tuple(dict(event) for event in self._history)

    def record_event(self, event):
        if type(event) is not Event:
            raise ValueError("typed synthetic event required")
        old = self._journal.get(event.source_ref)
        if old is not None and old != event:
            raise ValueError("conflicting event")
        if old is None and len(self._journal) >= _MAX_RECORDS:
            raise ValueError("journal capacity reached")
        self._journal[event.source_ref] = event
        return event.source_ref

    def _transition(self, item, status, reason):
        item.status = status
        self._history.append({"memory_id": item.memory_id, "version": item.version,
                              "status": status, "reason": reason})

    def review_candidate(self, memory_id, version, scope, claim_key, refs, *, reusable=True):
        if (not _identifier(memory_id) or type(version) is not int or version < 1
                or not _digest(scope) or claim_key not in _CLAIMS or type(reusable) is not bool
                or not isinstance(refs, (tuple, list)) or len(refs) > 16
                or not all(_identifier(r) for r in refs) or len(set(refs)) != len(refs)):
            raise ValueError("invalid synthetic candidate")
        key = memory_id, version
        refs = tuple(sorted(refs))
        old = self._items.get(key)
        if old:
            if (old.scope, old.claim_key, old.refs) != (scope, claim_key, refs):
                raise ValueError("revision is immutable")
            return old.decision
        last = self._latest.get(memory_id, 0)
        if version != last + 1 or len(self._items) >= _MAX_RECORDS:
            raise ValueError("new revision required or capacity reached")
        evidence = [self._journal.get(ref) for ref in refs]
        if not reusable:
            decision = ReviewDecision("DROP", "NOT_REUSABLE")
        elif not evidence or not all(e and e.bound_check and e.outcome == "PASS"
                                     and e.scope_digest == scope for e in evidence):
            decision = ReviewDecision("DEFER", "INDEPENDENT_EVIDENCE_REQUIRED")
        elif any(m.memory_id != memory_id and m.scope == scope and m.claim_key == claim_key
                 and m.status in ("ACTIVE_CANDIDATE", "MATURE_ADVISORY")
                 for m in self._items.values()):
            decision = ReviewDecision("DROP", "DUPLICATE")
        else:
            decision = ReviewDecision("KEEP", "EVIDENCE_BOUND")
        if last:
            previous = self._items[memory_id, last]
            previous.approval = None
            if previous.status != "RETIRED":
                self._transition(previous, "RETIRED", "NEW_VERSION")
        status = {"KEEP": "ACTIVE_CANDIDATE", "DEFER": "DEFERRED", "DROP": "DROPPED"}[decision.decision]
        item = _Memory(memory_id, version, scope, claim_key, refs, decision, status)
        self._items[key] = item
        self._latest[memory_id] = version
        self._transition(item, status, decision.reason)
        return decision

    def _current(self, memory_id, version, scope):
        item = self._items.get((memory_id, version))
        if not item or self._latest.get(memory_id) != version or item.scope != scope:
            raise ValueError("memory version or scope mismatch")
        return item

    def approve(self, memory_id, version, scope, *, now, expires_at):
        """Record an explicit synthetic caller decision, not a real permission."""
        _time(now)
        _time(expires_at)
        item = self._current(memory_id, version, scope)
        if item.status not in ("ACTIVE_CANDIDATE", "MATURE_ADVISORY") or expires_at <= now:
            raise ValueError("memory is not eligible for approval")
        if item.approval == (now, expires_at):
            return
        item.approval = now, expires_at
        self._transition(item, item.status, "APPROVED")

    def revoke(self, memory_id, version, scope):
        item = self._current(memory_id, version, scope)
        if item.status == "NEEDS_RECHECK" and item.approval is None:
            return
        if item.status not in ("ACTIVE_CANDIDATE", "MATURE_ADVISORY"):
            raise ValueError("memory is not eligible for revocation")
        item.approval = None
        self._transition(item, "NEEDS_RECHECK", "REVOKED")

    def retire(self, memory_id, version, scope, *, reason_code):
        """Explicit synthetic review decision; keep the old version and its history."""
        item = self._current(memory_id, version, scope)
        if reason_code not in ("OBSOLETE", "RECHECK_FAILED"):
            raise ValueError("invalid retirement reason")
        if item.status == "RETIRED":
            if any(e["memory_id"] == memory_id and e["version"] == version
                   and e["status"] == "RETIRED" and e["reason"] == reason_code
                   for e in self._history):
                return
            raise ValueError("retirement decision is immutable")
        if item.status not in ("NEEDS_RECHECK", "DEFERRED"):
            raise ValueError("memory must be rechecked before retirement")
        item.approval = None
        self._transition(item, "RETIRED", reason_code)

    @staticmethod
    def _eligible(item, now):
        return (item.status in ("ACTIVE_CANDIDATE", "MATURE_ADVISORY")
                and item.approval is not None
                and item.approval[0] <= now < item.approval[1])

    def record_reuse(self, memory_id, version, scope, job_id, snapshot_hash, *, now):
        """Fixture caller records actual advisory use, not a reuse from a search."""
        _time(now)
        item = self._current(memory_id, version, scope)
        if (not self._eligible(item, now) or not _identifier(job_id) or not _digest(snapshot_hash)
                or any(self._journal[r].job_id == job_id for r in item.refs)):
            raise ValueError("reuse is not eligible")
        old = item.reuses.get(job_id)
        if old is not None and old != snapshot_hash:
            raise ValueError("conflicting reuse")
        if old is None:
            if len(item.reuses) >= _MAX_RECORDS:
                raise ValueError("reuse capacity reached")
            item.reuses[job_id] = snapshot_hash

    def evaluate_reuse(self, memory_id, version, job_id, check_ref, *, now):
        _time(now)
        item = self._items.get((memory_id, version))
        event = self._journal.get(check_ref)
        if (not item or not event or not event.bound_check or event.scope_digest != item.scope
                or event.job_id != job_id or item.reuses.get(job_id) != event.snapshot_hash
                or self._latest.get(memory_id) != version or item.status == "RETIRED"):
            raise ValueError("verification evidence does not bind to reuse")
        if item.feedback.get(job_id) == check_ref or job_id in item.feedback and event.outcome == "PASS":
            return
        if event.outcome == "FAIL":
            item.successes.discard(job_id)
            item.feedback[job_id] = check_ref
            item.approval = None
            self._transition(item, "NEEDS_RECHECK", "REUSE_FAILED")
        elif self._eligible(item, now):
            item.feedback[job_id] = check_ref
            item.successes.add(job_id)
        else:
            raise ValueError("memory no longer eligible")

    def mature(self, memory_id, version, scope, *, now):
        _time(now)
        item = self._current(memory_id, version, scope)
        if not self._eligible(item, now) or len(item.successes) < 2:
            raise ValueError("insufficient approved independent reuse")
        if item.status != "MATURE_ADVISORY":
            self._transition(item, "MATURE_ADVISORY", "EXPLICIT_MATURITY_REVIEW")

    def review_freshness(self, old_scope, current_scope, *, now):
        _time(now)
        if not _digest(old_scope) or not _digest(current_scope):
            raise ValueError("invalid scope digest")
        for item in self._items.values():
            if item.scope == old_scope and item.status in ("ACTIVE_CANDIDATE", "MATURE_ADVISORY"):
                if old_scope != current_scope or item.approval and now >= item.approval[1]:
                    item.approval = None
                    self._transition(item, "NEEDS_RECHECK", "SCOPE_CHANGED_OR_EXPIRED")

    def recall(self, scope, *, now, budget_bytes=2048, limit=3):
        _time(now)
        if not _digest(scope) or type(budget_bytes) is not int or type(limit) is not int or limit < 0:
            raise ValueError("invalid recall bounds")
        budget_bytes = min(budget_bytes, 2048)
        candidates = sorted((m for m in self._items.values()
                             if m.scope == scope and self._eligible(m, now)),
                            key=lambda m: (m.status != "MATURE_ADVISORY", -len(m.successes), m.memory_id))
        pack = {"items": [], "omitted": len(candidates), "execution_authority": False}

        def size():
            return len(json.dumps(pack, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        if size() > budget_bytes:
            raise ValueError("budget cannot hold empty recall envelope")
        for item in candidates[:min(limit, 3)]:
            entry = {"memory_id": item.memory_id, "version": item.version,
                     "scope_digest": item.scope, "claim": _CLAIMS[item.claim_key],
                     "evidence_refs": item.refs, "status": item.status,
                     "independent_verified_reuses": len(item.successes)}
            pack["items"].append(entry)
            pack["omitted"] -= 1
            if size() > budget_bytes:
                pack["items"].pop()
                pack["omitted"] += 1
        return pack
