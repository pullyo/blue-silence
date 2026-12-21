"""Trusted fixed fixture children, with an allowlisted environment (not a sandbox)."""
import json
import os
from pathlib import Path
import subprocess
import sys

from .contracts import Budget, Rejected

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
_BOOTSTRAP = ("import sys;sys.path.insert(0,sys.argv[1]);"
              "from ownerchef.process import child;child(sys.argv[2])")


def minimal_env(parent=None):
    parent = os.environ if parent is None else parent
    return {k: parent[k] for k in ("LANG", "LC_ALL", "LC_CTYPE", "TZ") if k in parent} | {
        "PATH": os.defpath,
    }


def fixture_call(mode, payload, *, cwd, timeout):
    if mode not in {"worker", "verify", "environment"}:
        raise ValueError("unknown trusted fixture command")
    if timeout <= 0:
        raise Budget("fixture subprocess time budget exceeded")
    try:
        run = subprocess.run([sys.executable, "-I", "-B", "-c", _BOOTSTRAP, _PACKAGE_ROOT, mode],
                             cwd=cwd, env=minimal_env(), capture_output=True,
                             input=json.dumps(payload), encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise Budget("fixture subprocess time budget exceeded") from exc
    if run.returncode == 86 and mode == "worker" and payload.get("crash") is True:
        os._exit(86)  # Leave persisted intent without a receipt, as before.
    if run.returncode not in {0, 1} or not run.stdout or len(run.stdout) > 32768:
        raise Rejected("trusted fixture subprocess did not return a valid result")
    try:
        result = json.loads(run.stdout)
    except ValueError as exc:
        raise Rejected("invalid fixture subprocess output") from exc
    if not isinstance(result, dict):
        raise Rejected("invalid fixture subprocess payload")
    return run.returncode, result


def child(mode):
    data = json.load(sys.stdin)
    if mode == "worker":
        from .worker import run_fixture
        data["link"] = bytes.fromhex(data["link"])
        result = run_fixture(wt=Path.cwd(), **data)
        code = 0
    elif mode == "verify":
        from .verifier import verify
        result = verify(**data)
        code = result["exit_code"]
    elif mode == "environment":
        result = {"present": [name for name in data["names"] if name in os.environ]}
        code = 0
    else:
        raise ValueError("unknown mode")
    print(json.dumps(result, ensure_ascii=True))
    raise SystemExit(code)
