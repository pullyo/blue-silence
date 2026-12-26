# Selective repair loop (synthetic only)

```sh
state="$(mktemp -d)/blusil-state"
./blusil --state "$state" start examples/selective-repair-demo.json
./blusil --state "$state" verify selective-demo --repair-loop
```

The fixture intentionally fails the storage check once. The verifier identifies
the failed path in the frozen snapshot. Blue Silence retries its owning card and its
declared downstream dependents, so the attempt log shows
`storage → screen → summary → storage → summary`. Screen's worker result
is retained; the final verifier still checks the whole new snapshot.

If ownership is ambiguous or replay could overwrite a shared path, Blue Silence
blocks instead. Scope and test criteria never expand. A protected card that
needs another attempt must obtain a fresh exact-call approval; previous
approval cannot be reused. Existing budgets still apply, and a second
verification failure ends the job. Without the flag, `verify` retains its
step-by-step behavior and leaves a repaired snapshot ready for another check.

The demo uses fixed synthetic files and a trusted, fixed fixture verifier.
It does not run arbitrary commands or enable a real-project executor.
