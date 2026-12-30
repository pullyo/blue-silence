# Contributing to blue-silence

Thanks for helping improve the project. blue-silence is a v0.1 local agent-control harness: small changes, explicit execution scope, and verifiable results matter more than broad feature claims.

## Before opening an issue or pull request

- Use the bug report or feature request forms under the repository's Issues tab.
- For vulnerabilities or leaked credentials, follow [SECURITY.md](SECURITY.md) instead of submitting a public issue.
- Use a disposable synthetic fixture to reproduce problems. Do not paste real prompts, source code, model authentication data, local absolute paths, chats or raw approval receipts into reports.

## Local development

Python 3.11+ and Git are needed. Use macOS, Linux or WSL2. The Python runtime has no external package dependencies. From the repository root:

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
./blusil --help
python3 -B examples/demo_evidence.py
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

The example uses a temporary synthetic repository and no model or paid service. Prefer offline tests and deterministic fake transports; do not require contributors to authenticate to an AI service.

The CI configuration runs the stdlib suite on macOS and Linux using Python 3.11 and 3.14, plus Ruff on Python 3.11. The optional development tools are documented in [developer setup](docs/development.md). With the documented Ruff version installed:

```sh
python3 -m ruff check ownerchef tests
```

If you change the optional Rust scheduler, install a Rust toolchain separately, then run:

```sh
cargo test --offline --manifest-path native/blusil-core/Cargo.toml
```

See [native scheduler details](docs/rust-migration.md) and [installation and packaging checks](docs/install.md). Report skipped tests explicitly; a missing optional runtime is not a passing integration test.

## Making a change

1. Fork the repository if you do not have write access, and create a focused branch from the current default branch.
2. Keep the patch small. Add or update regression tests that reproduce the reported behavior.
3. Run relevant tests, then the full stdlib suite. Update documentation if the user-facing behavior changes.
4. Review the diff, including generated assets and hidden files. Do not include local state, authentication files, private model data, personal logs, build products or unrelated changes.
5. Open a pull request with a concrete before/after explanation, actual test commands and results, and any limitations or remaining failures.

Changes to scope, approvals, execution or verification should preserve the existing evidence binding, one-use approvals, original-file preservation and fail-closed behavior. The Python implementation is not a verified OS sandbox; do not describe process or worktree isolation as stronger than it is. Provider/model integration must keep explicit transfer consent and should not send private files during tests.

Use [the architecture and verification documentation](README.md) to understand the current bounded workflows. Korean project context is also available in [README.ko.md](README.ko.md). Contributions follow the repository's [Apache-2.0 license](LICENSE) and [NOTICE](NOTICE); submit only material you have the right to contribute.
