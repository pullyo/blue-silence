# Selective repair loop (synthetic only)

```sh
state="$(mktemp -d)/blusil-state"
./blusil --state "$state" start examples/selective-repair-demo.json
./blusil --state "$state" verify selective-demo --repair-loop
```

The fixture intentionally fails the storage check once. The verifier identifies
the failed path in the frozen snapshot. blue-silence retries its owning card and its
declared downstream dependents, so the attempt log shows
`storage → screen → summary → storage → summary`. Screen's worker result
is retained; the final verifier still checks the whole new snapshot.

If ownership is ambiguous or replay could overwrite a shared path, blue-silence
blocks instead. Scope and test criteria never expand. A protected card that
needs another attempt must obtain a fresh exact-call approval; previous
approval cannot be reused. Before replay, the controller checks the remaining
attempt, context/call and time budgets of every affected card, including its
downstream dependents. If any is already exhausted, it blocks without
invalidating the failed snapshot or starting a partial repair. All budgets
and exact-call approvals are checked again at dispatch; preflight is not
authorization or a guarantee that the future work fits. A second
verification failure ends the job. Without the flag, `verify` retains its
step-by-step behavior and leaves a repaired snapshot ready for another check.

### Existing recovery boundaries

| Observed condition | Controller behavior |
|---|---|
| Stale observation, missing or invalid receipt, or forbidden write | Block or reject; no automatic replay. A missing or empty execution receipt, or a completed card without a recorded successful proposal, also prevents or revokes a verified status. |
| Missing/invalid context or exhausted budget | Block or reject; do not expand context or execution limits. |
| No dependency-ready card | Block; do not invent a replacement plan. |
| Provider-specific mock failure | Cool down that provider and consider only a bounded, eligible retry. |
| Trusted verifier reports a failed path | Check unique ownership and all affected budgets, then replay only that owner and its declared dependents. |
| A replay needs approval | Require a fresh exact-call approval before that call. |
| Second verification fails | Stop. |
| Verification passes | Mark the frozen snapshot verified. |

These are checks at the relevant controller boundaries, not a general
automatic failure classifier for arbitrary programs. Unknown failures do
not grant additional execution authority.

The demo uses fixed synthetic files and a trusted, fixed fixture verifier.
It does not run arbitrary commands or enable a real-project executor.
