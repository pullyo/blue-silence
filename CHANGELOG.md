# Changelog

Changes listed as Unreleased have not been assigned a release tag or published to a package registry.

## Unreleased

- Explicit console `/work` and `/back`: use the configured project and code profile with separate session/goal confirmation and existing exact transfer, copy and test approval gates; no implicit project/model selection or fallback.

- Standalone setup: no required local model, no implicit legacy model scan, existing profiles preserved by default, direct Codex work routes and explicit generic loopback chat answers without automatic model selection.

### Added
- Opt-in contract-aware independent Codex review for explicit complete top-level Python function scopes. The reviewer receives exact already approved signature/docstring prefixes, bound to the original worker input and revalidated before copying. Fixed rejection reason codes and affected selected paths are retained without a usable rejected patch; legacy review and local proposal receipt bindings are preserved.
- Bounded local specialist answer and one-function project proposal workflows; explicit consent and separate independent review or copy/test approvals are required as appropriate. Direct Anthropic API answer-only profile support is locally mock-tested; live provider interoperability and charges remain unverified. These are unreleased source capabilities, not published v0.1.0 features.

### Changed
- Corrected installation guidance to reference the independently verified published v0.1.0 PyPI package while distinguishing subsequent source changes.

## 0.1.0

### Added
- Real Codex Sol controlled-repair demonstration on a disposable synthetic checkout, repeated under separate authorization: first reviewed proposal passed 3/4 local tests, then a separately approved scoped repair passed 4/4 in both runs. The original source and test suite remained unchanged; independent unittest reruns passed 4/4.
- Actual CLI startup capture and manifest; original 13-second receipt-summary replay and a direct real PTY terminal capture of the second Codex run (37.6-second full video, with separately labeled idle-wait-shortened and English/Korean explanatory-caption versions).
- Local model-connection diagnostics and bounded local generation smoke test; not generic provider generation support.
- Scoped project discovery and bounded single-function improvement workflow for local code models.
- Two independently selected file/function scopes in Codex Sol parallel proposals using repeated `--file-function PATH=FUNCTION` options; isolated regression reported 559 passed/2 skipped, no live Codex test of the newly added two-file selector yet. Final local candidate regression after the interrupt fix: Python 3.11, 565 passed/1 opt-in skip (566 total, 145.727s, exit 0); Python 3.14, 565 passed/1 opt-in skip (566 total, 153.262s, exit 0).
- Package metadata, registry-facing README and source archive manifest; newest local wheel `uvx` execution verified offline on Python 3.11 and 3.14, including the wide English PTY startup and `--file-function` help, with the scoped interrupt fix included. Package hash verification passed. The separate opt-in installation regression and four checkout installation tests passed. The package was subsequently published as v0.1.0; the tagged wheel is unchanged.
- Contributor guidance, public bug/feature forms, pull request checklist and security-report guidance.

### Fixed
- Fixed a scoped project-test SIGINT handling issue caused by inherited ignored SIGINT disposition. Repeated actual Ctrl+C interrupt checks passed 32/32; no global claim of interruption support is made.

### Changed
- Reorganized README installation and evidence documentation, architecture terminology and CLI presentation. English and Korean now share the wide idle startup layout, verified on actual isolated PTY sessions. Other locales, narrow terminals, and other work views are not claimed to use the same layout.
- CI uses ubuntu-latest and macos-15 with Python 3.11 and 3.14, and runs Ruff on the 3.11 matrix jobs. The v0.1.0 tagged revision passed its four remote matrix jobs; later source changes require their own CI run.

### Known limitations of v0.1.0
- PyPI v0.1.0 is published and its pinned uvx demo was separately verified. Later source changes are not included in that artifact.
- No verified OS sandbox. Project tests run explicitly trusted local code.
- Generic Codex/Claude/provider profiles are not equivalent to implemented Codex Sol project inference.
- Local test and installation checks are not a remote CI pass for subsequent unreleased revisions.
