# Evidence and selective replay in under ten seconds

This is a reproducible local **synthetic** demonstration of a central Blue Silence behavior: a proposed result is not a verified result, and a failed result can be repaired without repeating an unrelated successful task.

## Run

From the repository root, with Python 3.11 or later and Git available:

```sh
python3 -B examples/demo_evidence.py
```

For the actual verification receipts and full snapshot hashes:

```sh
python3 -B examples/demo_evidence.py --json
```

No model downloads, API keys, network requests, or paid model calls are required. The script invokes the existing CLI with the checked-in fixture specification `examples/selective-repair-demo.json`. Each invocation creates fresh temporary job state, a synthetic Git repository and worktrees, then removes them; it does not operate on your project files or default application state.

## Example terminal recording

The following is the captured terminal output from a successful local run. Hashes describe the actual synthetic snapshots. Wall time varies by machine and load.

```text
BLUE SILENCE | Offline synthetic evidence
1. Worker proposed: storage.txt = wrong [READY_TO_VERIFY]
2. Verifier rejected: storage.txt (exit 1)
3. Replay: storage, summary; screen receipt unchanged
4. Verifier passed: storage.txt = ready [VERIFIED] (exit 0)
   Snapshot: f39f84aaf407 -> 5aeedcdf6553 (receipt bound)
   Attempts: 3 -> 5; repeat verify: 5
   Measured wall time: 1.511 s
Scope: mock workers, fixed verifier, temporary synthetic repository; OS sandbox not verified.
```

The four CLI operations are:

1. `start`: run three cards (storage, independent screen, dependent summary). Inject the fixture's deliberate incorrect storage result. It remains unverified.
2. `verify`: fail the original frozen snapshot and record the failed path. The controller repairs storage and its dependent summary. The result is still awaiting verification.
3. `verify`: independently check the new snapshot, bind a successful receipt to it, and mark the job verified.
4. `verify`: confirm idempotence: no further card attempts are appended and the successful verification receipt is unchanged.

The actual evidence shows two replayed cards rather than all three, and the original screen card's receipt is unchanged. This is a count of fixture work, **not** a benchmark of AI token savings, real-world accuracy, security containment, or speed relative to another agent harness. The timing includes the four CLI subprocesses and temporary-state cleanup; the demonstration intentionally does not sleep to reach ten seconds. It uses deterministic mock workers and a fixed readiness verifier, not independent LLM judgment, external commands chosen by a model, or a production OS sandbox.

## Regression test

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -p test_demo_evidence.py -v
```

The regression test runs the same entry point and checks the real failing receipt, repaired snapshot, exact replay scope, preserved receipt, successful final verification, and unchanged attempt count on re-verification.
