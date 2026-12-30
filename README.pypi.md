# Blue Silence

**A local control harness for multiple agents with scoped execution, explicit approvals and independent execution evidence.**

Workers' success reports do not by themselves establish completion. Blue Silence records evidence, independently checks the approved snapshot, and can rerun only failed work and affected dependents in its supported workflows.

## Quick start

Requires Python 3.11+ and Git on macOS or Linux (WSL2 on Windows).

Run the offline synthetic demonstration directly from the accessible GitHub repository without installing a permanent tool:

```sh
uvx --from 'git+https://github.com/pullyo/blue-silence.git' blusil-demo
```

Once the `blue-silence` distribution is published to PyPI, the equivalent registry command is:

```sh
uvx --from blue-silence blusil-demo
```

After publication, open the command help with:

```sh
uvx --from blue-silence blusil --help
```

For a persistent isolated install from PyPI after publication:

```sh
uv tool install blue-silence
blusil-demo
```

The demonstration uses mock workers and a temporary synthetic repository; it deliberately detects a failed verification, repairs only affected work, and verifies the new snapshot. It needs no model, API key, or paid service.

## What is included

- Zero Python runtime dependencies in the core.
- Bounded context and durable checkpoint/receipt records.
- Explicit file scope, single-use approvals and independent verification.
- Synthetic workflows and separate restricted real-file workflows.

**Prototype v0.1:** this is not a verified OS sandbox or a general autonomous agent runner. Optional model runtimes and external tools require separate configuration.

[Source and complete documentation](https://github.com/pullyo/blue-silence) · [Recorded Codex recovery example](https://github.com/pullyo/blue-silence/blob/main/docs/codex-recovery-demo.md) · [Issues](https://github.com/pullyo/blue-silence/issues)

Apache-2.0.
