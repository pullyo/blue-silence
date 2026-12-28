"""Offline, synthetic evidence demo through the real Blue Silence CLI."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "examples" / "selective-repair-demo.json"
JOB = "selective-demo"


def cli(state: Path, *args: str) -> dict:
    # The fixture workers are local only. Do not inherit deliberate crash hooks.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("OWNER_CHEF_FIXTURE_")}
    result = subprocess.run(
        [sys.executable, "-B", "-m", "ownerchef", "--state", str(state), *args],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=25,
    )
    if result.returncode:
        raise RuntimeError(f"CLI {args[0]} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def demo() -> dict:
    started = time.perf_counter()
    # State, worktrees, snapshots and receipts are all uniquely temporary.
    with tempfile.TemporaryDirectory(prefix="blusil-demo-") as directory:
        state = Path(directory) / "state"
        before = cli(state, "start", str(SPEC))
        bad = (Path(before["result"]) / "storage.txt").read_text().strip()
        require(before["status"] == "READY_TO_VERIFY" and before["verification"] is None
                and bad == "wrong", "expected an unverified incorrect fixture result")
        repaired = cli(state, "verify", JOB)
        failed_check = repaired["last_check"]
        first_log = before["attempt_log"]
        repair_log = repaired["attempt_log"]
        replay_cards = [x["card"] for x in repair_log[len(first_log):]]
        screen_preserved = first_log[1] == repair_log[1]
        require(failed_check["exit_code"] == 1
                and failed_check["failed_paths"] == ["storage.txt"]
                and failed_check["snapshot_hash"] == before["snapshot_hash"],
                "initial failure receipt did not match the incorrect snapshot")
        require(repaired["status"] == "READY_TO_VERIFY" and repaired["verification"] is None,
                "repair was accepted without a fresh verification")
        require(len(first_log) == 3 and replay_cards == ["storage", "summary"]
                and screen_preserved and repair_log[:3] == first_log,
                "unexpected replay scope or changed original receipts")
        after = cli(state, "verify", JOB)
        good = (Path(after["result"]) / "storage.txt").read_text().strip()
        verified_check = after["verification"]
        require(after["status"] == "VERIFIED" and good == "ready"
                and verified_check["exit_code"] == 0 and not verified_check["failed_paths"]
                and verified_check["snapshot_hash"] == after["snapshot_hash"]
                and before["snapshot_hash"] != after["snapshot_hash"],
                "final receipt did not verify the repaired snapshot")
        repeated = cli(state, "verify", JOB)
        require(repeated["attempt_log"] == after["attempt_log"]
                and repeated["verification"] == verified_check,
                "repeat verification unexpectedly executed new work")
        evidence = {
            "before": {"status": before["status"], "storage": bad,
                       "snapshot_hash": before["snapshot_hash"], "verification": before["verification"]},
            "failed_check": failed_check,
            "replay_cards": replay_cards,
            "screen_receipt_preserved": screen_preserved,
            "after": {"status": after["status"], "storage": good,
                      "snapshot_hash": after["snapshot_hash"]},
            "verified_check": verified_check,
            "attempts_before": before["attempts"],
            "attempts_after": after["attempts"],
            "attempts_after_reverify": repeated["attempts"],
            "os_sandbox_verified": after["os_sandbox_verified"],
        }
    evidence["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit actual measured evidence as JSON")
    args = parser.parse_args()
    evidence = demo()
    if args.json:
        print(json.dumps(evidence, indent=2))
        return
    before = evidence["before"]
    after = evidence["after"]
    failed = evidence["failed_check"]
    passed = evidence["verified_check"]
    print("BLUE SILENCE | Offline synthetic evidence")
    print(f"1. Worker proposed: storage.txt = {before['storage']} [{before['status']}]")
    print(f"2. Verifier rejected: {', '.join(failed['failed_paths'])} (exit {failed['exit_code']})")
    print(f"3. Replay: {', '.join(evidence['replay_cards'])}; screen receipt unchanged")
    print(f"4. Verifier passed: storage.txt = {after['storage']} [{after['status']}] (exit {passed['exit_code']})")
    print(f"   Snapshot: {before['snapshot_hash'][:12]} -> {after['snapshot_hash'][:12]} (receipt bound)")
    print(f"   Attempts: {evidence['attempts_before']} -> {evidence['attempts_after']}; repeat verify: {evidence['attempts_after_reverify']}")
    print(f"   Measured wall time: {evidence['elapsed_seconds']:.3f} s")
    print("Scope: mock workers, fixed verifier, temporary synthetic repository; OS sandbox not verified.")


if __name__ == "__main__":
    main()
