# Changelog

Changes listed as Unreleased have not been assigned a release tag or published to a package registry.

## Unreleased

### Added
- Real Codex Sol controlled-repair demonstration on a disposable synthetic checkout, repeated under separate authorization: first reviewed proposal passed 3/4 local tests, then a separately approved scoped repair passed 4/4 in both runs. The original source and test suite remained unchanged; independent unittest reruns passed 4/4.
- Actual CLI startup capture and manifest; original 13-second receipt-summary replay and a direct real PTY terminal capture of the second Codex run (37.6-second full video, with separately labeled idle-wait-shortened and English/Korean explanatory-caption versions).
- Local model-connection diagnostics and bounded local generation smoke test; not generic provider generation support.
- Scoped project discovery and bounded single-function improvement workflow for local code models.
- Two independently selected file/function scopes in Codex Sol parallel proposals using repeated `--file-function PATH=FUNCTION` options; isolated regression reported 559 passed/2 skipped, no live Codex test of the newly added two-file selector yet. Final local candidate regression after the interrupt fix: Python 3.11, 565 passed/1 opt-in skip (566 total, 145.727s, exit 0); Python 3.14, 565 passed/1 opt-in skip (566 total, 153.262s, exit 0).
- Package metadata, registry-facing README and source archive manifest; newest local wheel `uvx` execution verified offline on Python 3.11 and 3.14, including the wide English PTY startup and `--file-function` help, with the scoped interrupt fix included. Package hash verification passed. The separate opt-in installation regression and four checkout installation tests passed; PyPI publication is not complete.
- Contributor guidance, public bug/feature forms, pull request checklist and security-report guidance.

### Fixed
- Fixed a scoped project-test SIGINT handling issue caused by inherited ignored SIGINT disposition. Repeated actual Ctrl+C interrupt checks passed 32/32; no global claim of interruption support is made.

### Changed
- Reorganized README installation and evidence documentation, architecture terminology and CLI presentation. English and Korean now share the wide idle startup layout, verified on actual isolated PTY sessions. Other locales, narrow terminals, and other work views are not claimed to use the same layout.
- Proposed CI change pins the macOS runner to macos-15 to test alternate runner allocation. Locally cached Ruff 0.17.3 passed; the pinned remote CI Ruff 0.17.8 and full remote matrix remain unverified on the candidate revision.

### Known limitations / release blockers
- No verified package registry publication; Git-source and checkout-local installation are the documented paths until that changes. A local-wheel smoke test is not registry availability.
- No verified OS sandbox. Project tests run explicitly trusted local code.
- Generic Codex/Claude/provider profiles are not equivalent to implemented Codex Sol project inference.
- Complete remote CI and release build/install validation on the exact reviewed candidate revision before tagging; final local regression and installation checks are not a remote CI pass.
