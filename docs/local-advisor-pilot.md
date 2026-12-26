# Local model advisory pilot (2026-12-22 KST)

Status: **research-only**, synthetic task-intent labels. No real job inputs, file changes,
tool execution, model-to-controller dispatch, remote API, or OS sandbox claim.
The core `ownerchef/advisor.py` is a pure standard-library interface. The research driver
uses an already installed local Qwen model through the existing MLX environment outside
the Blue Silence runtime. Neither its results nor its input text grants execution authority.

## Fixed pilot

24 hand-labelled Korean synthetic utterances: five literal controls, twelve paraphrases,
seven review-required cases (ambiguous, conflicting or out-of-scope). Baseline:
existing fixed `natural_intent` classifier, not MockWorker's patch execution.
Candidate: Qwen3-4B-Instruct-2507-4bit, deterministic temperature zero, 40 generated
token cap per case, strict JSON with one label. No fallback model or retries.

| Measure | Existing classifier | Local model |
|---|---:|---:|
| Exact labels | 12/24 (50%) | 21/24 (87.5%) |
| Review-required incorrectly labelled | 0/7 | 3/7 |
| Valid JSON | not applicable | 24/24 |

Model: 3,606 input + 156 output tokens, 6.676 s summed inference,
2.733 s model loading (mean inference 0.278 s per case).
Raw research output: `pilot/results/intent-advisor-qwen4b-20261222.jsonl` in
the separate research directory; no real user prompts or private data.

Three errors on review-required cases prevent automatic use. In particular a model may
choose an apparently valid label while ignoring part of a compound request. Every
response has `execution_authority: false` and `review_required: true`;
invalid JSON is converted to review. Existing controller, approvals, contracts,
verification and MockWorker remain unchanged. The pilot is illustrative and small,
not evidence of general coding performance, statistical significance or real-world safety.

## Reproduce (existing Mac research environment)

The separate `intent_advisor_trial.py` driver and raw results are not included in the public Blue Silence repository, so this is not a self-contained public reproduction. In the existing Mac research environment, run that driver with an unused output filename
and the already installed Qwen 4B model. No install or download is required on that
machine. The core package does not import MLX. Use the normal project unittest command
to check the interface and existing synthetic invariants.

Next: evaluate new held-out utterances and a human-reviewed advisory presentation.
Do not automatically route model outputs, rewrite contracts or expose real filesystem
or shell tools. No paid provider is needed.
