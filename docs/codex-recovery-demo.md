# Real Codex recovery demonstration

**Run date:** December 30, 2026. This is a small, deliberately seeded synthetic checkout, not a production project. It is distinct from the no-model [offline demonstration](demo.md) and the [historical regression reproduction](real-bug-demo.md).

![Actual PTY terminal capture with English explanatory captions, idle waits shortened](codex-recovery-terminal.en.gif)

[한국어 설명 자막 / Korean explanatory captions](codex-recovery-terminal.ko.gif) · [Original uncaptioned terminal capture](codex-recovery-terminal.gif)

The approximately 22-second GIF is a direct rendering of terminal output collected during a second, separately approved execution of the same synthetic fixture. Actual commands were entered in a PTY, native CLI JSON was saved separately and only safe output fields were displayed using jq. The terminal captured the consent preview, exact change, failed test, repair, passing tests and original-file hash checks. Idle waits were shortened; explanatory captions were added in a dedicated band below the terminal. The captioned MP4s were checked frame-for-frame: all 326 decoded terminal-viewport frames matched the uncaptioned source exactly. The GIFs are resized and palette-quantized for README display. This is not GUI screen footage or a designed summary. [Sanitized terminal-run evidence](codex-recovery-terminal-evidence.json) includes the command timings, exit codes and observed results.

An earlier, separate run produced a [13-second visual summary replay](codex-recovery-replay.gif) with its own [sanitized evidence](codex-recovery-evidence.json). It presents selected facts from the execution receipts as designed summary frames rather than actual terminal footage. Both runs observed the same 3/4 → 4/4 outcome. Approval tokens, session identifiers, absolute machine paths and original raw receipts are not part of the published documentation.

## What ran

The fixture's Python function calculated a checkout total in cents. It deliberately added the discount rather than subtracting it. Four fixed unittest cases covered standard shipping, a free-shipping threshold, the discount, and no extra costs. The first task was explicitly scoped to the shipping assignment so the known discount bug would remain.

| Phase | Recorded result |
| --- | --- |
| Real Codex Sol first proposal | Independent reviewer PASS; fresh scoped copy approval |
| Approved copy + local tests | `TESTS_FAILED`: 3/4 passed. Discount assertion: 3800 != 3200 |
| Real Codex Sol repair of the same function | Independent reviewer PASS; new scoped copy/test approvals |
| Repaired copy + same tests | `TESTS_PASSED`: 4/4 passed |
| Separate local unittest rerun | 4/4 passed |
| Preservation checks | Original checkout.py and test file unchanged; test suite hash matches across both test runs |

The worker first proposed `shipping = 0 if subtotal_cents >= 5000 else shipping_cents`. The second worker changed the discount arithmetic to `return subtotal_cents - discount_cents + shipping`. Two worker sessions and two independent reviewer sessions were distinct. Their responses were not simulated. The same checked test suite ran on both copies.

## Workflow and scope

1. `project parallel-plan` proposes a bounded one-file/function change through the real Codex Sol adapter. This example used a single worker (not a parallel-worker benchmark). The external source/goal and independent review transfer were explicitly approved.
2. `project edit-run` applies the reviewed change to a separate copy using a one-use approval, then `project test-run` executes its fixed unittest suite under a separate approval.
3. The failed, checked receipt anchors `project repair-plan --codex-sol`. Only the earlier selected file/function can be repaired. The synthetic failure assertion was included in the newly approved repair request.
4. The independently reviewed repair receives new copy and test approvals. `project edit-status` verifies the stored receipts; the original hashes and the unchanged test suite are checked separately.

These are two observed successes on the same small synthetic fixture, not a production success-rate, security or latency benchmark. It does not prove arbitrary failure localization, unlimited automatic recovery, or verified OS isolation. Tests execute trusted local code without an OS sandbox, and actual model calls require the existing authenticated Codex CLI; no separate API or GPU was purchased for this run. The first failure was the intentionally seeded problem, not a defect claimed to have been authored by Codex.
