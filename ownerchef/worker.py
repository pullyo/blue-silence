"""Deterministic worker; no model, tool, network, or production inputs."""
import os
import time

from . import cake

from .contracts import Budget, Rejected, SYSTEM, canonical, digest
from .workspace import scan, changes
from .process import fixture_call

class ContextPacker:
    def __init__(self, card, allowance, deadline, feedback, call_limit):
        self.card = card
        self.allowance = allowance
        self.deadline = deadline
        self.feedback = feedback
        self.call_limit = call_limit
        self.cache = {}
        self.tokens = self.calls = self.cache_hits = 0

    def check(self):
        if time.time() >= self.deadline:
            raise Budget("time budget exceeded")

    def pack(self, tree, request=None):
        self.check()
        excerpt = None
        if request:
            path, first, last = request
            if path not in self.card["allow_files"] or not 1 <= first <= last <= first + 31:
                raise Rejected("context request outside card scope")
            text = tree[path]
            key = (path, digest(text), first, last)
            if key in self.cache:
                self.cache_hits += 1
            else:
                self.cache[key] = "\n".join(text.splitlines()[first-1:last])
            excerpt = {"path":path, "text":self.cache[key]}
        pack = [SYSTEM, {"card":self.card, "verification_feedback":self.feedback}, excerpt]
        units = len(canonical(pack).encode("utf-8"))
        if units > 8000 or self.tokens + units > self.allowance or self.calls >= self.call_limit:
            raise Budget("context budget exceeded")
        self.tokens += units
        self.calls += 1
        return pack

def run(card, base, wt, link, allowance, deadline, attempt, feedback, call_limit, *, provider="mock"):
    data = dict(card=card, base=base, link=link.hex(), allowance=allowance, deadline=deadline,
                attempt=attempt, feedback=feedback, call_limit=call_limit,
                crash=os.environ.get("OWNER_CHEF_FIXTURE_CRASH") == "after-write")
    try:
        _, result = fixture_call("worker", data, cwd=wt, timeout=deadline-time.time())
        return result
    # No child receipt means actual usage is unknown. Charge the reserved
    # budget rather than treating a failed child as having done no work.
    except Budget as exc:
        return {"outcome":"BLOCKED","reason":str(exc),"tokens":allowance,"calls":call_limit}
    except (Rejected, OSError) as exc:
        return {"outcome":"REJECTED","reason":str(exc),"tokens":allowance,"calls":call_limit}


def cake_request(card, base, feedback, attempt, allowance, deadline):
    """Optional fixed synthetic source selection; never traverses real files."""
    if not isinstance(feedback, dict) or not isinstance(feedback.get("cake_scope"), dict):
        raise Rejected("missing Cake context scope")
    scope = feedback["cake_scope"]
    if scope != cake.card_scope(base, card, scope.get("job_id")):
        raise Rejected("invalid Cake context scope")
    if time.time() >= deadline:
        raise Budget("time budget exceeded")
    index = cake.build_map(base, card["allow_files"])
    # This is an advisory observation identifier, not an execution approval.
    session = cake.Exploration(index, job_id=scope["job_id"], card_id=card["id"],
                               attempt_id="preview-" + str(attempt),
                               observation_id=index.snapshot_sha256[:32],
                               budget_bytes=min(allowance, 8000), query_limit=2)
    graph = session.graph_map(base)
    path = card["allow_files"][0]
    ref, = [node["source_ref"] for node in graph["nodes"] if node["path"] == path]
    source = session.excerpt(base, ref, 1, 1)
    measured = session.finish("SUFFICIENT_CONTEXT")
    expected = cake.context_evidence(base, card)
    if measured["queries"] != expected["expected_queries"] or measured["excerpts"] != 1:
        raise Rejected("invalid Cake context evidence")
    evidence = expected | {
        "queries": measured["queries"],  # legacy display alias
        "observed_queries": measured["queries"],
        "observed_excerpts": measured["excerpts"],
        "exploration_bytes": measured["used_bytes"],
        "scope": measured["scope"],
        "coverage_status": "FIXED_FIRST_LINE_ONLY",
        "verification_status": "UNCONFIRMED",
        "model_input_tokens": None,
        "model_output_tokens": None,
        "billed_cost": None,
    }
    return tuple(source["context_request"]), evidence


def _pack_fixture(packer, base, request):
    packer.pack(base)
    packer.pack(base, request)
    packer.pack(base, request)


def _cake_accounting(evidence, packer):
    return evidence | {"delivered_context_bytes": packer.tokens,
                       "combined_units": evidence["exploration_bytes"] + packer.tokens}


def expected_cake_accounting(card, base, feedback, attempt, allowance, call_limit):
    """Independent replay of the fixed synthetic data flow, not proof of worker activity."""
    deadline = time.time() + 5
    request, evidence = cake_request(card, base, feedback, attempt, allowance, deadline)
    packer = ContextPacker(card, allowance - evidence["exploration_bytes"], deadline,
                           feedback, call_limit)
    _pack_fixture(packer, base, request)
    return _cake_accounting(evidence, packer)


def run_fixture(card, base, wt, link, allowance, deadline, attempt, feedback, call_limit, crash=False):
    packer = ContextPacker(card, allowance, deadline, feedback, call_limit)
    out = {"started": time.monotonic_ns()}
    exploration_bytes = 0
    try:
        path = card["allow_files"][0]
        request = (path, 1, 1)
        if card.get("cake_context") is True:
            # If exploration fails before a complete receipt, conservatively charge
            # the reservation rather than claiming unknown partial work was free.
            exploration_bytes = allowance
            request, evidence = cake_request(card, base, feedback, attempt, allowance, deadline)
            exploration_bytes = evidence["exploration_bytes"]
            packer.allowance = allowance - exploration_bytes
        _pack_fixture(packer, base, request)
        if card.get("cake_context") is True:
            out["cake_context"] = _cake_accounting(evidence, packer)
        # A fixed short fixture delay makes overlapping mock work observable.
        if deadline - time.time() <= .12:
            raise Budget("time budget exceeded")
        time.sleep(.12)
        if card["fixture"].startswith("bad-"):
            target = card.get("target", "tests/contract.txt")
            if target == ".git":
                raise Rejected("worktree metadata is protected")
            if card["fixture"] == "bad-delete":
                (wt / target).unlink()
            else:
                (wt / target).write_text("skip\n" if card["fixture"] == "bad-skip" else "changed\n")
        elif card["fixture"] != "claim-only":
            for target in card["allow_files"]:
                (wt / target).write_text("wrong\n" if card["fixture"] == "repair" and attempt == 1
                                         else "ready\n", encoding="utf-8")
        if crash:
            os._exit(86)
        packer.check()
        out.update(outcome="PROPOSED", patch=changes(base, scan(wt, link), card))
        if (feedback or {}).get("kimchi_recall"):
            out["memory_recall_sha256"] = digest(feedback["kimchi_recall"])
    except Budget as exc:
        out.update(outcome="BLOCKED", reason=str(exc))
    except (Rejected, UnicodeError, OSError) as exc:
        out.update(outcome="REJECTED", reason=str(exc))
    return out | {"ended":time.monotonic_ns(), "calls":packer.calls,
                  "tokens":packer.tokens + exploration_bytes, "cache_hits":packer.cache_hits}
