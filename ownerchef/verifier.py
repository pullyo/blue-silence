"""Trusted verifier reads immutable fixture data; never executes worker files."""
from .contracts import BASE, EDITABLE, digest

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
