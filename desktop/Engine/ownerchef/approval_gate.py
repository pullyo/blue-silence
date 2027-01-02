"""Pure, fail-closed authorization for synthetic worker requests."""
import time
import hmac
import re

from .contracts import EDITABLE, digest, identifier, pathname

APPROVAL_TTL = 900


def approval_matches(token, expected):
    """Opaque digest token equality, including fail-closed invalid Unicode/types."""
    return (type(token) is str and type(expected) is str
            and re.fullmatch(r"[0-9a-f]{64}", token) is not None
            and re.fullmatch(r"[0-9a-f]{64}", expected) is not None
            and hmac.compare_digest(token, expected))


def action_binding(action, target, run_id):
    paths = [target] if isinstance(target, str) else target
    if not isinstance(paths, (tuple, list)) or not paths:
        raise ValueError("invalid action target")
    return digest([action, sorted({pathname(p) for p in paths}), identifier(run_id)])


def authorize_action(action, target, run_id, approval=None, policy=None):
    """Evaluate a request without mutating state; a grant never overrides policy."""
    def result(decision, reason):
        return {"decision": decision, "reason": reason}

    try:
        binding = action_binding(action, target, run_id)
        paths = {target} if isinstance(target, str) else set(target)
    except Exception:
        return result("DENY", "INVALID_TARGET")
    if action != "synthetic-worker/v1":
        return result("DENY", "ACTION_NOT_ALLOWED")
    if not paths <= EDITABLE:
        return result("DENY", "PROTECTED_TARGET")
    try:
        rules = policy(action, target, run_id) if callable(policy) else policy
        if not isinstance(rules, dict) or type(rules["requires_approval"]) is not bool:
            raise ValueError("missing policy")
        if not isinstance(rules["allow_files"], (list, tuple, set, frozenset)) or not isinstance(
                rules["forbid_files"], (list, tuple, set, frozenset)):
            raise ValueError("incomplete policy")
        allow = {pathname(p) for p in rules["allow_files"]}
        forbid = {pathname(p) for p in rules["forbid_files"]}
    except Exception:
        return result("DENY", "POLICY_UNAVAILABLE")
    if not paths <= allow or paths & forbid:
        return result("DENY", "PROTECTED_TARGET")
    if not rules["requires_approval"]:
        return result("ALLOW", "POLICY_ALLOWED")
    if approval is None:
        return result("ASK", "APPROVAL_REQUIRED")
    if (not isinstance(approval, dict) or approval.get("binding") != binding or
            approval.get("approved") is not True or approval.get("consumed") is not False):
        return result("DENY", "APPROVAL_MISMATCH")
    expires_at = approval.get("expires_at")
    if type(expires_at) not in (int, float) or not time.time() < expires_at < float("inf"):
        return result("DENY", "APPROVAL_EXPIRED")
    return result("ALLOW", "APPROVAL_MATCHED")


def notify_lease(run_id, channel_available, state):
    """Describe a local approval notification lease; no message is sent."""
    identifier(run_id)
    scope = {"run_id": run_id, "channel_available": channel_available is True}
    if channel_available is not True:
        return scope | {"decision": "DENY", "reason": "NO_CHANNEL", "state": "CANCELLED"}
    if state in {"BLOCKED", "REJECTED", "FAILED", "VERIFIED", "CANCELLED"}:
        return scope | {"decision": "DENY", "reason": "RUN_ENDED", "state": "CANCELLED"}
    return scope | {"decision": "ASK", "reason": "APPROVAL_REQUIRED", "state": "PENDING"}


def review_plan_preview(tree, approved_read_scope, proposal, *, graph=None):
    """Require human review of a synthetic preview, never authorize execution.

    This is deliberately independent of authorize_action and consumes no token.
    """
    from .planning import build_plan_preview

    try:
        preview = build_plan_preview(tree, approved_read_scope, proposal, graph=graph)
    except Exception:
        return {"decision": "DENY", "reason": "INVALID_PLAN_PREVIEW",
                "execution_authority": False}
    return {"decision": "REVIEW_REQUIRED", "reason": preview["review_reason"],
            "plan_digest": digest(preview), "status": preview["status"],
            "execution_authority": False}
