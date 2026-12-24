# CI validation — e85f229

Checked: 2026-12-22 03:07 KST.
Commit: `e85f229ad781ad80c28b13d3bcff0968f61227c6`.
[GitHub Actions run 50862096493](https://github.com/pullyo/blue-silence/actions/runs/50862096493): **success**.

| Environment | Test result | Duration | Ruff |
|---|---:|---:|---|
| [Ubuntu / Python 3.11](https://github.com/pullyo/blue-silence/actions/runs/50862096493/job/156986360389) | 155/155 | 46.203 s | Passed |
| [Ubuntu / Python 3.14](https://github.com/pullyo/blue-silence/actions/runs/50862096493/job/156986360355) | 155/155 | 58.541 s | Not scheduled |
| [macOS / Python 3.11](https://github.com/pullyo/blue-silence/actions/runs/50862096493/job/156986360343) | 155/155 | 82.120 s | Passed |
| [macOS / Python 3.14](https://github.com/pullyo/blue-silence/actions/runs/50862096493/job/156986359787) | 155/155 | 112.296 s | Not scheduled |

All four individual jobs were completed successfully. The GitHub logs explicitly showed
the following PTY regressions passing in each job:

- `test_animation_preserves_terminal_echo_while_waiting`
- `test_console_natural_language_pauses_and_resumes_without_slash_commands`
- `test_queued_normal_lines_do_not_delay_pause_past_first_batch`

The test command was `python3 -B -W error::ResourceWarning -m unittest discover -s tests -v`.
Ruff is scheduled only for Python 3.11 in the matrix; skipped on 3.14 is expected.

These are actual pseudo-terminal and synthetic fixture test results. They are not proof of
all interactive terminal applications, real model streaming interruption, production
project execution, security isolation, or later uncommitted changes. The local follow-up
is separately verified.
