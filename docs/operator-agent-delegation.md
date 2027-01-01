# Operator-mediated agent delegation (local)

The CLI can issue exact, bounded work and review packets to an orchestrator or a human operator. It does not contact an agent service, authenticate external agent identities, or verify provider token usage. Only share the reviewed payload with authorized recipients.

1. `blusil --state STATE project delegate-open ROOT --output-dir OUT --file PATH --function NAME[@LINE] --request GOAL`
2. Send the returned worker envelope to a worker. Submit its exact response JSON on stdin: `blusil --state STATE project delegate-submit ID < worker.json`.
3. If a review envelope is returned, send it to a separate reviewer and submit the exact PASS/FAIL response the same way.
4. A PASS creates a normal project job awaiting a separate copy approval. Use `project edit-run JOB --approval TOKEN`; then a separate trusted test approval with `project test-run JOB --approval TOKEN --trust-project-code`. Use `--long-suite` explicitly for a trusted large suite.
5. `project delegate-status ID` reports the handoff state. Add `--packet` to re-export the current pending envelope.

The first version allows one explicitly scoped tracked Python function and a per-envelope limit of 8000 bytes. Wrong scope, stale snapshot, expired/replayed submission, rejected review, malformed response, or oversized review packet cannot authorize edits. The original remains unchanged. Trusted tests are not an OS sandbox. A source and diff that cannot fit inside the review packet must be reduced or deferred rather than skipping review. Packet bytes are not model tokens.

Verification: on 2026-12-31 actual Dot worker and reviewer submissions rejected inappropriate patches, then accepted a corrected legacy settings patch. The independently reproduced regression passed on the precise verified copy. Full copy tests: 712 reported, 694 passed, 18 skipped, 0 failed. Full new CLI source regression: 722 reported, 704 passed, 18 skipped, 0 failed. This proves the operator-mediated transport and evidence workflow, not automatic external-agent invocation.
