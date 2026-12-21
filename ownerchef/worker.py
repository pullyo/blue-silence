"""Deterministic worker; no model, tool, network, or production inputs."""
import os
import time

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


def run_fixture(card, base, wt, link, allowance, deadline, attempt, feedback, call_limit, crash=False):
    packer = ContextPacker(card, allowance, deadline, feedback, call_limit)
    out = {"started": time.monotonic_ns()}
    try:
        path = card["allow_files"][0]
        packer.pack(base)
        packer.pack(base, (path, 1, 1))
        packer.pack(base, (path, 1, 1))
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
    except Budget as exc:
        out.update(outcome="BLOCKED", reason=str(exc))
    except (Rejected, UnicodeError, OSError) as exc:
        out.update(outcome="REJECTED", reason=str(exc))
    return out | {"ended":time.monotonic_ns(), "calls":packer.calls,
                  "tokens":packer.tokens, "cache_hits":packer.cache_hits}
