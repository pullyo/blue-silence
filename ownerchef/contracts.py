"""Strict synthetic work orders; no user-supplied executable commands."""
import hashlib
import json
import re
from pathlib import PurePosixPath

BASE = {"storage.txt": "todo\n", "screen.txt": "todo\n", "summary.txt": "todo\n",
        "README.txt": "synthetic fixture only\n", "tests/contract.txt": "trusted fixture contract\n"}
EDITABLE = frozenset(("storage.txt", "screen.txt", "summary.txt"))
SYSTEM = "Owner-Chef mock v1: return a bounded proposal, not a completion verdict."
FIELDS = {"id", "goal", "requires", "ensures", "allow_files", "forbid_files", "max_tokens",
          "max_attempts", "max_seconds", "verify_cmd"}
FIXTURES = {"normal", "repair", "bad-edit", "bad-delete", "bad-skip", "claim-only"}

class Rejected(ValueError):
    pass

class Budget(ValueError):
    pass

def canonical(obj):
    return json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(",", ":"))

def digest(obj):
    # SHA-256 is used for local content identity, not signatures.
    return hashlib.sha256(canonical(obj).encode()).hexdigest()

def identifier(s):
    if not isinstance(s, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", s) is None:
        raise ValueError("invalid job/card ID")
    return s

def pathname(s):
    if not isinstance(s, str) or not s or len(s) > 150:
        raise ValueError("invalid fixture path")
    p = PurePosixPath(s)
    if p.is_absolute() or p.as_posix() != s or any(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", k) is None for k in p.parts) or not p.parts:
        raise ValueError("invalid fixture path")
    return s

def strings(xs, check):
    if not isinstance(xs, list) or len(xs) > 8:
        raise ValueError("invalid list")
    out = [check(x) for x in xs]
    if len(set(out)) != len(out):
        raise ValueError("duplicate list entry")
    return out

def validate(raw):
    if not isinstance(raw, dict):
        raise ValueError("spec must be a JSON object")
    routing = {k:raw[k] for k in ("provider_chain","rotate") if k in raw}
    raw = {k:v for k,v in raw.items() if k not in routing}
    if "provider_chain" in routing:
        routing["provider_chain"] = strings(routing["provider_chain"], identifier)
        if not 1 <= len(routing["provider_chain"]) <= 3:
            raise ValueError("expected 1 to 3 mock provider names")
    if "rotate" in routing and type(routing["rotate"]) is not bool:
        raise ValueError("rotate must be a boolean")
    if "cards" in raw:
        if set(raw) != {"id", "cards"} or not isinstance(raw["cards"], list):
            raise ValueError("invalid workflow")
        cards = raw["cards"]
    else:
        cards = [raw]
    if not 1 <= len(cards) <= 8:
        raise ValueError("expected 1 to 8 cards")
    result = []
    for c in cards:
        if not isinstance(c, dict) or not FIELDS <= set(c) <= FIELDS | {"fixture", "target", "requires_approval", "cake_context"}:
            raise ValueError("unexpected or missing card fields")
        c = dict(c)
        if "cake_context" in c and type(c["cake_context"]) is not bool:
            raise ValueError("cake_context must be a boolean")
        if "requires_approval" in c and type(c["requires_approval"]) is not bool:
            raise ValueError("requires_approval must be a boolean")
        identifier(c["id"])
        if not isinstance(c["goal"], str) or not c["goal"].strip() or len(c["goal"]) > 600:
            raise ValueError("invalid goal")
        c["requires"] = strings(c["requires"], identifier)
        c["allow_files"] = strings(c["allow_files"], pathname)
        c["forbid_files"] = strings(c["forbid_files"], pathname)
        if not c["allow_files"] or not set(c["allow_files"]) <= EDITABLE:
            raise ValueError("only supported synthetic paths are writable")
        if set(c["forbid_files"]) & set(c["allow_files"]):
            raise ValueError("allowed and forbidden paths overlap")
        if c["verify_cmd"] != "fixture-ready" or c["ensures"] != ["ready"]:
            raise ValueError("use fixed verifier fixture-ready with ensures [ready]")
        for key, high in {"max_tokens":96000, "max_attempts":12, "max_seconds":300}.items():
            if type(c[key]) is not int or not 1 <= c[key] <= high:
                raise ValueError("invalid budget: " + key)
        c.setdefault("fixture", "normal")
        if not isinstance(c["fixture"], str) or c["fixture"] not in FIXTURES:
            raise ValueError("unknown mock fixture")
        if "target" in c and (not isinstance(c["target"], str) or c["target"] not in {*BASE, ".git"}):
            raise ValueError("unknown synthetic target")
        result.append(c)
    ids = {c["id"] for c in result}
    if len(ids) != len(result):
        raise ValueError("duplicate card ID")
    reached = set()
    while (new := {c["id"] for c in result if set(c["requires"]) <= reached} - reached):
        reached |= new
    if reached != ids:
        raise ValueError("missing dependency or dependency cycle")
    return {"id":identifier(raw.get("id")), "cards":result} | routing
