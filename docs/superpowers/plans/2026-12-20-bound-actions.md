# Synthetic Bound Actions Implementation Plan

**Goal:** Bind each action to a read-only view of a synthetic base and, when required, to one explicitly approved exact call.
**Architecture:** The controller observes a dedicated synthetic base tree. The approval request previews a canonical action, approval confirms it, and resume consumes it in the same SQLite transaction that records the intent. The real tree and the SQLite version are checked again before integration.
**Boundaries:** Standard library/local Git only. No arbitrary commands, network, real model, untrusted database, or claim of OS-level isolation. Keep final and partial verification unchanged.
**Tests:** Prove stale-base refusal, no execution without approval, argument mismatch, one-time use, and verified completion. Run the full strict suite and plain settings demo before reporting.
