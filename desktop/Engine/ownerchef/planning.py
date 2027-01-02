"""Pure, bounded review display for manually written synthetic plan proposals.

This module has no execution, scheduling, state writes, filesystem discovery, model
calls or authorization. The caller supplies the already selected synthetic tree and
explicit read scope. A preview is not an executable TaskSpec.
"""
from .cake import Exploration, build_map
from .contracts import EDITABLE, Budget, Rejected, canonical, identifier

VERSION = "planning-preview/v1"
MAX_CARDS = 8
MAX_PREVIEW_BYTES = 8000
MAX_CARD_BYTES = 8000
PLAN_FIELDS = frozenset((
    "schema_version", "plan_id", "revision", "goal", "observation_id", "cards",
))
CARD_FIELDS = frozenset((
    "card_id", "goal", "read_scope", "write_scope", "depends_on",
    "verification_conditions", "unknowns", "estimated_budget",
))
LIMITS = {"max_bytes": MAX_CARD_BYTES, "max_calls": 6, "max_seconds": 300}


def _fields(value, expected):
    if type(value) is not dict or value.keys() != expected:
        raise Rejected("unexpected or missing proposal fields")


def _text(value):
    if (type(value) is not str or not value.strip() or len(value) > 600
            or any(not char.isprintable() for char in value)):
        raise Rejected("invalid proposal text")
    return value


def _id(value):
    try:
        return identifier(value)
    except ValueError as exc:
        raise Rejected("invalid proposal identifier") from exc


def _items(value, check, *, required=False):
    if type(value) is not list or len(value) > MAX_CARDS or (required and not value):
        raise Rejected("invalid proposal list")
    items = [check(item) for item in value]
    if len(set(items)) != len(items):
        raise Rejected("duplicate proposal item")
    return items


def _limits(value):
    _fields(value, LIMITS.keys())
    if any(type(value[key]) is not int or not 1 <= value[key] <= high
           for key, high in LIMITS.items()):
        raise Rejected("invalid preview budget")
    return dict(value)


def _scope_path(path, scope):
    if type(path) is not str or path not in scope:
        raise Rejected("proposed path outside approved synthetic scope")
    return path


def _condition(value):
    if type(value) is not str or value != "fixture-ready":
        raise Rejected("unknown synthetic verification condition")
    return value


def _validate_dependencies(cards):
    ids = {card["card_id"] for card in cards}
    if len(ids) != len(cards):
        raise Rejected("duplicate proposed card ID")
    # A consistency check only. This reached set does not produce an execution order.
    reached = set()
    while new := ({c["card_id"] for c in cards
                   if set(c["depends_on"]) <= reached} - reached):
        reached |= new
    if reached != ids:
        raise Rejected("missing dependency or dependency cycle")


def build_plan_preview(tree, approved_read_scope, proposal, *, graph=None):
    """Validate and display one hand-authored, non-executable synthetic proposal."""
    _fields(proposal, PLAN_FIELDS)
    if proposal["schema_version"] != VERSION:
        raise Rejected("unsupported preview version")
    if type(proposal["revision"]) is not int or not 1 <= proposal["revision"] <= 1_000_000:
        raise Rejected("invalid preview revision")
    plan_id = _id(proposal["plan_id"])
    observation_id = _id(proposal["observation_id"])
    goal = _text(proposal["goal"])
    raw_cards = proposal["cards"]
    if type(raw_cards) is not list or not 1 <= len(raw_cards) <= MAX_CARDS:
        raise Rejected("invalid proposed card count")

    if (type(approved_read_scope) not in (list, tuple, set, frozenset)
            or not 1 <= len(approved_read_scope) <= len(EDITABLE)):
        raise Rejected("invalid approved synthetic scope")
    index = build_map(tree, approved_read_scope)
    observation = Exploration(index, job_id=plan_id, card_id="preview",
                              attempt_id="preview", observation_id=observation_id,
                              query_limit=1, budget_bytes=2048)
    try:
        verified_graph = observation.graph_map(tree)
    except Budget as exc:
        raise Rejected("preview map exceeds budget") from exc
    if graph is not None and (type(graph) is not dict or graph != verified_graph
                              or canonical(graph) != canonical(verified_graph)):
        raise Rejected("preview graph mismatch")
    scope = frozenset(index.permitted_paths)
    nodes = {node["path"]: node["source_ref"] for node in verified_graph["nodes"]}

    cards = []
    for raw in raw_cards:
        _fields(raw, CARD_FIELDS)
        reads = _items(raw["read_scope"], lambda p: _scope_path(p, scope), required=True)
        writes = _items(raw["write_scope"], lambda p: _scope_path(p, scope), required=True)
        if not set(writes) <= set(reads):
            raise Rejected("write proposal requires matching approved read material")
        conditions = _items(raw["verification_conditions"], _condition, required=True)
        card = {
            "card_id": _id(raw["card_id"]), "goal": _text(raw["goal"]),
            "read_scope": reads, "write_scope": writes,
            "depends_on": _items(raw["depends_on"], _id),
            "verification_conditions": [{
                "condition_id": condition,
                "description": "Review fixed synthetic ready condition",
                "expected_result": "Existing independent synthetic verifier passes",
                "evidence_required": "Snapshot-bound independent verification receipt",
                "review_status": "UNCONFIRMED",
            } for condition in conditions],
            "evidence_refs": [nodes[path] for path in reads],
            "unknowns": _items(raw["unknowns"], _text),
            "estimated_budget": _limits(raw["estimated_budget"]),
        }
        if len(canonical(card).encode("utf-8")) > card["estimated_budget"]["max_bytes"]:
            raise Rejected("proposed card exceeds byte budget")
        cards.append(card)
    _validate_dependencies(cards)

    # Overlaps are displayed as unresolved matters for human review, not scheduled.
    overlap = any(
        set(a["write_scope"]) & set(b["write_scope"])
        for i, a in enumerate(cards) for b in cards[i+1:]
    )
    read_write = any(
        set(a["write_scope"]) & set(b["read_scope"])
        or set(b["write_scope"]) & set(a["read_scope"])
        for i, a in enumerate(cards) for b in cards[i+1:]
    )
    partial = scope != EDITABLE
    unknowns = []
    if partial:
        unknowns.append("UNKNOWN_OUTSIDE_APPROVED_SCOPE")
    if overlap:
        unknowns.append("UNKNOWN_OVERLAPPING_WRITE_PROPOSALS")
    if read_write:
        unknowns.append("UNKNOWN_READ_WRITE_RELATIONSHIP")
    if any(c["unknowns"] for c in cards):
        unknowns.append("UNKNOWN_CARD_OBSERVATIONS")
    preview = {
        "schema_version": VERSION, "mode": "PREVIEW_ONLY",
        "plan_id": plan_id, "revision": proposal["revision"], "goal": goal,
        "observation_id": observation_id, "snapshot_sha256": index.snapshot_sha256,
        "approved_read_scope": list(index.permitted_paths),
        "coverage_status": "PARTIAL" if partial else "FIXTURE_ONLY",
        "unknowns": unknowns, "status": "DEFERRED" if unknowns else "PROPOSED",
        "review_reason": "UNRESOLVED_OBSERVATIONS" if unknowns else "HUMAN_REVIEW_REQUIRED",
        "execution_authority": False, "cards": cards,
    }
    if len(canonical(preview).encode("utf-8")) > MAX_PREVIEW_BYTES:
        raise Rejected("preview exceeds byte budget")
    return preview
