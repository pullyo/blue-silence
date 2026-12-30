# Blue Silence

**A local control harness for multiple agents with scoped execution, explicit approvals and independent execution evidence.**

Workers' success reports do not by themselves establish completion. Blue Silence records evidence, independently checks the approved snapshot, and can rerun only failed work and affected dependents in its supported workflows.

## Quick start

Requires Python 3.11+ and Git on macOS or Linux (WSL2 on Windows).

Run the published v0.1.0 offline synthetic demonstration without permanent installation:

```sh
uvx --from 'blue-silence==0.1.0' blusil-demo
uvx --from 'blue-silence==0.1.0' blusil --help
```

For a persistent isolated install of that published version:

```sh
uv tool install 'blue-silence==0.1.0'
blusil-demo
```

The first fetch may require internet access. Source-checkout changes after the
v0.1.0 tag are unreleased; their presence on GitHub does not update this package.
For development, use a reviewed checkout and `uvx --from . blusil-demo`.

The demonstration uses mock workers and a temporary synthetic repository; it deliberately detects a failed verification, repairs only affected work, and verifies the new snapshot. It needs no model, API key, or paid service.

## What is included

- Zero Python runtime dependencies in the core.
- Bounded context and durable checkpoint/receipt records.
- Explicit file scope, single-use approvals and independent verification.
- Synthetic workflows and separate restricted real-file workflows.

**Prototype v0.1:** this is not a verified OS sandbox or a general autonomous agent runner. Optional model runtimes and external tools require separate configuration.

[Source and complete documentation](https://github.com/pullyo/blue-silence) · [Recorded Codex recovery example](https://github.com/pullyo/blue-silence/blob/main/docs/codex-recovery-demo.md) · [Issues](https://github.com/pullyo/blue-silence/issues)

Apache-2.0.
