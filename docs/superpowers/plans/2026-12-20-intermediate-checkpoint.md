# Intermediate Checkpoint Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop after one synthetic batch, freeze per-card evidence, and inspect it from a separate process.

**Architecture:** Keep Controller responsible for batch boundaries. Add a checkpoint module to publish and inspect evidence against an independently verified fixture snapshot in trusted local state.

**Tech Stack:** Python standard library, SQLite, local Git, unittest.

**Spec:** docs/superpowers/specs/2026-12-20-intermediate-checkpoint-design.md

## Global Constraints

Synthetic fixtures only; no actual models, added packages, network, commits, or sandbox claims.

## Review Focus

Tampered artifact, missing or altered evidence, unresolved execution intent, illegal receipt promotion, and stale snapshot after resume must all fail closed.

- [ ] Test: add CLI integration tests in tests/test_checkpoint.py for a valid 2/3 handoff and each rejection.
- [ ] Verify red with `python3 -B -m unittest discover -s tests -p test_checkpoint.py -q`.
- [ ] Add `start --one-batch` in ownerchef/controller.py and ownerchef/__main__.py; non-opt-in start/resume behavior stays unchanged.
- [ ] Implement publish/inspect in ownerchef/checkpoint.py and add the local SQLite table in ownerchef/store.py. The receiver uses the shared read-only handoff lock and checks the frozen tree and receipts.
- [ ] Document the commands and local trust limits in README.md. Run targeted and full ResourceWarning-strict regression suites and check the diff. Do not auto-commit.
