"""Trusted fixed fixture children, with an allowlisted environment (not a sandbox)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .contracts import Budget, Rejected
from .process_lifecycle import TerminationUnverified, managed_child, terminate_group, wait_leader

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
_BOOTSTRAP = ("import sys;sys.path.insert(0,sys.argv[1]);"
              "from ownerchef.process import child;child(sys.argv[2])")


def minimal_env(parent=None):
    parent = os.environ if parent is None else parent
    return {k: parent[k] for k in ("LANG", "LC_ALL", "LC_CTYPE", "TZ") if k in parent} | {
        "PATH": os.defpath,
    }


def fixture_call(mode, payload, *, cwd, timeout, backend=None):
    if mode not in {"worker", "verify", "environment"}:
        raise ValueError("unknown trusted fixture command")
    if timeout <= 0:
        raise Budget("fixture subprocess time budget exceeded")
    if backend is None:
        # Only an explicit host opt-in changes the production fixture path.
        backend = "rust" if os.environ.get("BLUSIL_NATIVE_SUPERVISOR") == "1" else "python"
    if backend not in {"python", "rust"}:
        raise ValueError("unknown fixture supervisor backend")
    if backend == "rust":
        from .native_supervisor import supervise
        code, stdout = supervise(mode, json.dumps(payload).encode("utf-8"), cwd=cwd,
                                 timeout=timeout, env=minimal_env())
        try:
            stdout = stdout.decode("utf-8")
        except UnicodeError as exc:
            raise Rejected("invalid fixture subprocess output") from exc
    else:
        # Fixed trusted fixtures use temporary descriptors; leader exit is
        # observed without reaping until the dedicated group is cleaned.
        deadline = time.monotonic() + timeout
        normal = False
        with tempfile.TemporaryFile() as data, tempfile.TemporaryFile() as out:
            data.write(json.dumps(payload).encode("utf-8"))
            data.seek(0)
            with managed_child([sys.executable, "-I", "-B", "-c", _BOOTSTRAP, _PACKAGE_ROOT, mode],
                               cwd=cwd, env=minimal_env(), stdin=data, stdout=out,
                               stderr=subprocess.DEVNULL) as child:
                try:
                    wait_leader(child, deadline=deadline)
                    normal = True
                except TerminationUnverified as exc:
                    raise Rejected("fixture group cleanup could not be verified") from exc
                except subprocess.TimeoutExpired as exc:
                    raise Budget("fixture subprocess time budget exceeded") from exc
                finally:
                    try:
                        code = terminate_group(child, normal=normal).returncode
                    except TerminationUnverified as exc:
                        raise Rejected("fixture group cleanup could not be verified") from exc
            out.seek(0)
            try:
                stdout = out.read(32769).decode("utf-8")
            except UnicodeError as exc:
                raise Rejected("invalid fixture subprocess output") from exc
    if code == 86 and mode == "worker" and payload.get("crash") is True:
        os._exit(86)  # Leave persisted intent without a receipt, as before.
    if code not in {0, 1} or not stdout or len(stdout) > 32768:
        raise Rejected("trusted fixture subprocess did not return a valid result")
    try:
        result = json.loads(stdout)
    except ValueError as exc:
        raise Rejected("invalid fixture subprocess output") from exc
    if not isinstance(result, dict):
        raise Rejected("invalid fixture subprocess payload")
    return code, result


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
