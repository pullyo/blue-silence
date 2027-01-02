"""Restricted child defaults. No operating-system sandbox is asserted."""
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

# Machine-readable descriptions accompany new trusted execution receipts.
def execution_policy(tier):
    if tier not in {"fixed_fixture","trusted_project","trusted_external_mcp","untrusted"}:
        raise ValueError("unknown execution tier")
    return {"tier":tier,"os_sandbox_verified":False,
            "execution_allowed":tier!="untrusted",
            "network_os_blocked":False,"host_filesystem_os_blocked":False,
            "explicit_trust_required":tier in {"trusted_project","trusted_external_mcp"},
            "residual_risk":"ordinary local OS permissions; temporary cwd and environment are not isolation"}

@contextmanager
def child_environment():
    """Set a fixed executable search path and temporary HOME/TMPDIR defaults."""
    with tempfile.TemporaryDirectory(prefix="blusil-child-") as folder:
        cwd=Path(folder).resolve()
        yield cwd,{"PATH":os.defpath,"LANG":"C","HOME":str(cwd),"TMPDIR":str(cwd)}
