# blue-silence native scheduler migration

## Design and rollout

1. Add a dependency-free Rust scheduler with a versioned, bounded stdio contract. Test the executable with synthetic DAGs before wiring it to Python.
2. Adapt the existing `project_sol` parallel first pass to dispatch Python callbacks only for Rust-issued tickets. Preserve the existing first-pass barrier and ordered, evidence-gated selective retry. The current workflow sends two independent task indexes to Rust. DAGs with dependencies are exercised at the scheduler boundary.
3. Record the scheduler backend in new plan receipts and the console. Verify the existing approvals, review, copy and test workflow through `./blusil` with a local Codex fixture.

Python owns consent, source packets, worker transport and cancellation, review, plan sealing, storage, copy and test approvals, and verification. Rust owns task eligibility, dependency validation, dispatch, concurrency, attempt limits and terminal states. blue-silence trusts the executable at the fixed local release path and rejects symlinks. A missing executable selects `python-legacy-parallel`. Startup, protocol and shutdown failures block the plan. Sequential plans use `python-sequential`. Older sealed receipts may omit `scheduler_backend`.

## V1 stdio contract

A process handles one graph and at most 512 requests, with the final slot reserved for `STOP`. Each request and response is one LF-terminated ASCII line of at most 2,048 bytes including LF. Use single spaces, canonical unsigned decimal indexes, and no trailing fields or whitespace. Task indexes are implicit in row order, starting at 0. A ticket is `index:attempt` with attempt 1 or 2.

| Request | Successful response |
| --- | --- |
| `V1 INIT cap row…` | `V1 OK`. There are 1–64 rows, a cap of 1–8, and at most eight dependencies per row. A row is `-` or a comma-separated list of distinct ascending indexes. |
| `V1 NEXT` | `V1 RUN ticket…` fills available slots in ascending task order. `V1 WAIT` means work is in flight and no tickets can be issued. `V1 END state…` lists terminal states `S` (succeeded), `F` (failed), and `B` (blocked by a failed dependency) in task order. |
| `V1 DONE ticket S\|F\|R` | `V1 OK`. `R` explicitly requests one retry. A second `R` ends in `F`. |
| `V1 STOP` | `V1 BYE` followed by a clean exit. May stop an active graph. |

A malformed frame, invalid graph, unexpected request or stale ticket emits `V1 ERROR` and exits nonzero. Python validates native replies against the graph, outstanding tickets, and reported results before making callbacks. The scheduler receives no paths, packets, credentials or commands, starts no subprocesses, and uses no network. Its process boundary supplies no OS isolation. Python uses bounded pipe I/O and process shutdown. Its existing Codex callbacks have their own timeout and cancellation path.

## Build and use

From the repository root, with the local Rust toolchain installed:

```sh
export PATH="$HOME/.cargo/bin:$PATH"
cargo test --offline --manifest-path native/blusil-core/Cargo.toml
cargo build --release --offline --manifest-path native/blusil-core/Cargo.toml
```

`./blusil` selects `native/blusil-core/target/release/blusil-core` for an approved `project parallel-plan` with two independent files. Build to the default crate target directory. A normal native receipt reports `rust-stdio-v1`. The existing exact `YES` transfer consent, copy approval and separate trusted-test approval still apply. `project parallel-plan` without `--independent` uses the sequential workflow.

## Local validation (2026-12-27)

- Python baseline before migration: 391 tests passed; source backup retained locally.
- Rust 1.101.0: offline release build and 2 executable integration tests passed (no third-party Rust crates).
- Full Python suite with the release executable built: 407 tests passed, no skips; Ruff and diff whitespace checks passed.
- Real `./blusil project parallel-plan`: two separate authenticated Codex Sol workers overlapped for 3.808 seconds; a third independent Sol session returned PASS. Verified copy, 3 trusted unittest tests, and final status passed; original fixture and tests were unchanged. Scheduler receipt: `rust-stdio-v1`. No production project files were sent for this smoke test.

The native scheduler supports up to 64 task indexes and eight simultaneous tickets, but the real project entry point still limits requests to two independent tracked files. General DAG orchestration, broader provider/tool scheduling, state storage and approval/verification migration, OS-level isolation, and native packaging remain future work. These results are local, not remote CI or production safety evidence.
