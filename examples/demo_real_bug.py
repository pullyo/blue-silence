"""Replay the documented historical intent-router regression without an AI call."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

# The script runs directly from examples/ and must use the local checkout.
from ownerchef import project_work as work  # noqa: E402
from ownerchef.store import connect, locked, state_root  # noqa: E402

BEFORE = "0f5e6c5eec8a4a918df582e2e9e472046c2d9493"
FIXED = "64c89697b25ed24090d31604f0a09395cca31402"
SOURCE = "ownerchef/intent_router.py"
TEST = "tests/test_intent_router.py"
ORIGINAL_GUARD = 'any(unicodedata.category(char).startswith("C") for char in request)'
PARTIAL_GUARD = 'any(unicodedata.category(char).startswith("C") and char not in "\\n\\t" for char in request)'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def local_env():
    return {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}


def git(cwd, *args):
    env = local_env() | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                         "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, *args],
                          cwd=cwd, env=env, capture_output=True, check=True, timeout=10).stdout


def cli(state, action, job, approval=None, *, trusted=False, expected=0):
    args = [sys.executable, "-B", "-m", "ownerchef", "--state", str(state), "project", action, job]
    if approval:
        args += ["--approval", approval]
    if trusted:
        args += ["--trust-project-code"]
    result = subprocess.run(args, cwd=ROOT, env=local_env(), capture_output=True, text=True, timeout=30)
    require(result.returncode == expected, f"unexpected CLI exit: {action}: {result.returncode}: {result.stderr}")
    return result.returncode, json.loads(result.stdout)


def proposal(before, after):
    return json.dumps({"calls": [{"tool": "project.replace", "arguments": {
        "path": SOURCE, "before": before, "after": after,
    }}]}, ensure_ascii=False)


def baseline(repo):
    result = subprocess.run([sys.executable, *work.TEST_COMMAND], cwd=repo, env=local_env(),
                            capture_output=True, text=True, timeout=20)
    log = result.stdout + result.stderr
    matches = re.findall(r"^Ran (\d+) tests? in ", log, re.MULTILINE)
    require(bool(matches), "baseline did not actually run unittest")
    return {"returncode": result.returncode, "reported_tests": int(matches[-1]),
            "output_tail": log[-4096:]}


def demo():
    started = time.perf_counter()
    old = git(ROOT, "show", f"{BEFORE}:{SOURCE}").decode("utf-8")
    corrected = git(ROOT, "show", f"{FIXED}:{SOURCE}").decode("utf-8")
    regressions = git(ROOT, "show", f"{FIXED}:{TEST}")
    require(old.count(ORIGINAL_GUARD) == 1, "historical router guard changed")
    partial = old.replace(ORIGINAL_GUARD, PARTIAL_GUARD, 1)
    with tempfile.TemporaryDirectory(prefix="blusil-real-bug-") as folder:
        base = Path(folder).resolve()
        repo, output = base / "repo", base / "output"
        repo.mkdir()
        output.mkdir()
        (repo / SOURCE).parent.mkdir()
        (repo / TEST).parent.mkdir()
        (repo / SOURCE).write_text(old, encoding="utf-8")
        (repo / TEST).write_bytes(regressions)
        git(repo, "init", "-q", "--template=")
        git(repo, "add", "--", SOURCE, TEST)
        original = baseline(repo)
        require(original["returncode"] == 1 and original["reported_tests"] == 9
                and "ValueError" in original["output_tail"], "historical failure not reproduced")
        state = state_root(base / "state")
        with locked(state), connect(state) as db:
            # Explicit deterministic proposal: only LF and TAB. This is a
            # deliberately incomplete candidate, not a historical model response.
            plan = work.create(
                db, repo, output, [SOURCE], "Allow multiline request input",
                infer=lambda _: proposal(ORIGINAL_GUARD, PARTIAL_GUARD),
            )
        require(plan["status"] == "WAITING_APPROVAL", "initial plan did not require approval")
        _, copied = cli(state, "edit-run", plan["id"], plan["approval"])
        require(copied["status"] == "VERIFIED_COPY", "candidate copy was not verified")
        require((Path(copied["receipt"]["artifact"]) / SOURCE).read_text() == partial,
                "partial candidate does not match deterministic proposal")
        failed_exit, failed = cli(state, "test-run", plan["id"], copied["test_approval"],
                                  trusted=True, expected=2)
        require(failed["status"] == "TESTS_FAILED" and failed["test_receipt"]["returncode"] == 1
                and failed["test_receipt"]["reported_tests"] == 9, "partial patch did not fail the regression suite")

        def repair_editor(raw):
            request = json.loads(raw)
            require(request["prior_test_failure"]["returncode"] == 1, "failed-test receipt not supplied")
            return proposal(partial, corrected)

        with locked(state), connect(state) as db:
            repair = work.repair_plan(db, plan["id"], [SOURCE],
                                      "Apply the committed control-character fix", infer=repair_editor)
        require(repair["status"] == "WAITING_APPROVAL"
                and repair["plan"]["repair"]["parent_job"] == plan["id"], "repair lacks failure binding")
        _, repaired = cli(state, "edit-run", repair["id"], repair["approval"])
        require(repaired["status"] == "VERIFIED_COPY", "repair copy verification failed")
        fixed_exit, fixed = cli(state, "test-run", repair["id"], repaired["test_approval"], trusted=True)
        require(fixed["status"] == "TESTS_PASSED" and fixed["test_receipt"]["returncode"] == 0
                and fixed["test_receipt"]["reported_tests"] == 9, "historical fix did not pass tests")
        final_artifact = Path(repaired["receipt"]["artifact"])
        original_preserved = ((repo / SOURCE).read_text() == old
                              and (repo / TEST).read_bytes() == regressions)
        final_matches = ((final_artifact / SOURCE).read_text() == corrected
                         and (final_artifact / TEST).read_bytes() == regressions)
        fresh = plan["approval"] != repair["approval"] and copied["test_approval"] != repaired["test_approval"]
        require(original_preserved and final_matches and fresh, "original, historical fix, or approvals mismatch")
        evidence = {
            "historical_base": BEFORE, "historical_fix": FIXED, "baseline": original,
            "failed": {"status": failed["status"], "cli_exit": failed_exit,
                       "receipt": failed["test_receipt"]},
            "fixed": {"status": fixed["status"], "cli_exit": fixed_exit,
                      "receipt": fixed["test_receipt"]},
            "original_preserved": original_preserved, "final_matches_commit": final_matches,
            "fresh_approvals": fresh, "os_sandbox_verified": fixed["os_sandbox_verified"],
        }
    evidence["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    evidence = demo()
    if args.json:
        print(json.dumps(evidence, indent=2))
        return
    old, failed, fixed = evidence["baseline"], evidence["failed"], evidence["fixed"]
    print("BLUE SILENCE | Real historical bug replay")
    baseline_errors = re.search(r"FAILED \(errors=(\d+)\)", old["output_tail"])
    partial_errors = re.search(r"FAILED \(errors=(\d+)\)", failed["receipt"]["output_tail"])
    print(f"1. Historical {BEFORE[:7]}: multiline input rejected (exit {old['returncode']}; {old['reported_tests']} tests run)")
    print(f"   unittest: {baseline_errors.group(1) if baseline_errors else 'unknown'} subtest errors")
    print(f"2. Incomplete LF/TAB patch: {failed['status']} (test exit {failed['receipt']['returncode']}; CLI exit {failed['cli_exit']})")
    print(f"   unittest: {partial_errors.group(1) if partial_errors else 'unknown'} subtest errors; CRLF / emoji joiners still rejected")
    print("3. Receipt-bound repair: historical fix 4171662 (same source bytes); new edit + test approvals")
    print(f"4. {fixed['status']}: {fixed['receipt']['reported_tests']}/9 test methods; exit {fixed['receipt']['returncode']}")
    print(f"   Original and regression tests preserved. Final bytes match the historical 4171662 source.")
    print(f"   Measured wall time: {evidence['elapsed_seconds']:.3f} s")
    print("Local scoped source replay; deterministic patches, no AI calls; OS sandbox not verified.")


if __name__ == "__main__":
    main()
