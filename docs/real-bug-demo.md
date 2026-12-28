# Real historical bug: multiline input rejection

Unlike the synthetic fixture demo, this replay exercises actual historical Blue Silence source code and its committed regression tests.

```sh
python3 -B examples/demo_real_bug.py
python3 -B examples/demo_real_bug.py --json
```

Requires Python 3.11+, Git and the two historical commit objects in the local repository. A shallow checkout may omit those objects; use a checkout with the repository history for the replay. The new regression test explicitly skips if those commits are unavailable. No network or model call is made by the demo.

![Terminal transcript replay showing an actual failed regression and a verified repair](real-bug-demo.gif)

## What is reproduced?

The historical source at `822bfcf8dacaafe5e383ec42395e51b6e9009891` rejected all Unicode category C characters. This included ordinary newline/tab input as well as emoji joiners. The real regression suite added at `4171662c02e3fb40f0073ff1c7b481e7a2eeb564` reproduces the failure against those original bytes.

1. Copy only the historical router source and committed router regression test into a fresh local Git repository in temporary storage. Execute the actual regression suite; the original source fails.
2. Submit a deliberately incomplete, deterministic LF/TAB-only replacement to Blue Silence's real project planner. The copy is approval-bound and byte-verified. The public `project test-run` CLI actually runs the regression suite, records its failure and returns `TESTS_FAILED`.
3. Blue Silence's repair planner consumes that failed-test evidence and permits one new proposal on the original edit scope. The demo supplies the exact historical committed repair, not a model-generated answer.
4. Using new edit and trusted-code test approvals, Blue Silence produces a new verified copy and reruns the same unchanged tests. The new source bytes match the historical fix; original source and test bytes are unchanged.

## Actual local run

```text
BLUE SILENCE | Real historical bug replay
1. Historical 822bfcf: multiline input rejected (exit 1; 9 tests run)
   unittest: 10 subtest errors
2. Incomplete LF/TAB patch: TESTS_FAILED (test exit 1; CLI exit 2)
   unittest: 8 subtest errors; CRLF / emoji joiners still rejected
3. Receipt-bound repair: committed fix 4171662; new edit + test approvals
4. TESTS_PASSED: 9/9 test methods; exit 0
   Original and regression tests preserved. Final bytes match 4171662.
   Measured wall time: 0.940 s
Local scoped source replay; deterministic patches, no AI calls; OS sandbox not verified.
```

There are nine unittest methods, some with multiple subtests; therefore ten initial subtest errors does **not** mean ten distinct test methods failed. The wall time includes reading historical source, preparing temporary state, the actual test runs, CLI startup and cleanup. The terminal GIF is a paced visualization of captured terminal output, not a live desktop recording; its playback duration is not the execution benchmark.

## Historical remote CI evidence

The historical GitHub Actions run 52300056745 (retained in the private backup, not a current public CI link) for commit `4171662c02e3fb40f0073ff1c7b481e7a2eeb564` completed successfully: macOS Python 3.11 and 3.14, Ubuntu Python 3.11 and 3.14 (four of four jobs succeeded). This is historical remote CI on that committed fix, independently checked via GitHub metadata; it is not a fresh CI run of the present local working tree. See the current public repository's [CI workflow](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml) for new runs.

## Limits

The local replay is a small source-and-test projection from the true historical repository, not a checkout or retest of the complete project. The initial partial patch is intentionally authored for this demo and was not claimed to be a historical AI output. Deterministic proposals use the planner's injected inference interface; actual copy and test execution use the public CLI. The demo's approvals are scoped to its temporary trusted code. No real LLM, token savings, remote CI execution, or OS-level sandbox containment is measured. No production source or application settings are changed.

Regression:

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -p test_real_bug_demo.py -v
```

## Privacy-preserving history replay

The existing historical commits were rewritten in a separate local review copy only to replace the local-machine author/committer address with the GitHub noreply address. All non-portrait files in original and sanitized commit trees are byte-identical. The two historical portrait paths were removed from every commit for publication; original history remains private and unchanged. The replay uses rewritten commit IDs: source 0f5e6c5eec8a4a918df582e2e9e472046c2d9493, fix 64c89697b25ed24090d31604f0a09395cca31402. The historical GIF and CI link refer to the original pre-redaction commit IDs; the historical CI is evidence for identical historical source, not a new run on the rewritten history or current unpublished changes.
