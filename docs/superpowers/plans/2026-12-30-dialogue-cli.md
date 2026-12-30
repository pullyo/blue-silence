# Dialogue-first CLI Implementation Plan
**Goal:** Apply the approved compact brand, dense startup, and actual event-driven work board.
**Architecture:** Pure cell-bounded raster/presentation functions with existing input and LoadingMotion controller event ownership. Existing wide route and narrow fallback remain.
**Tech stack:** Python 3.11+, standard library, ANSI terminal cells.
**Spec:** docs/superpowers/specs/2026-12-30-dialogue-cli-design.md
- [x] Add tests for 10x8 selected sprite, 3-row wordmark, dense metadata/footer, actual event board and verified-only mint. Run red.
- [x] Add pure sprite/wordmark functions, dense startup with real metadata and safe width/height clipping. Preserve legacy rendering in non-Korean locales.
- [x] Wire compact event board into existing LoadingMotion, use canonical console input and retain resize/restore behavior. No controller, state schema, feature authorization alterations.
- [x] Run focused pure and real-PTY tests, including resized, narrow, and no-motion cases. Capture actual terminal evidence and run full suite. Do not commit or push.

Verification: 556 tests run, 555 passed, 1 skipped, 0 failures; actual 92x21 isolated PTY startup and demo work panel capture verified. No commit/push. Wide route and non-Korean home retain their existing paths.
