<div align="center">

# KIMJANG (김장)

**Run tasks in parallel. Verify results independently. Zero dependencies.**

<p>
  <strong>English</strong> · <a href="README.ko.md">한국어</a>
</p>

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![Zero dependencies](https://img.shields.io/badge/Zero-dependencies-2ea44f?style=flat-square)
![Offline only](https://img.shields.io/badge/Offline-only-1e3a8a?style=flat-square)
![v0.1 prototype](https://img.shields.io/badge/v0.1-prototype-f59e0b?style=flat-square)

</div>

---

Named after the Korean communal tradition of kimjang, the project separates gathering context (Harvest), preparing work (Doma), approving and dispatching, executing, and independently checking results. Kimchi Master is a separate experimental memory module, not a connected learning loop.

Most multi-agent demos blur planning, execution, and verification into one loop. When something fails or changes on disk, it is hard to tell what actually ran or whether the result can still be trusted.

**KIMJANG (`kimjang`)** separates those roles into a minimal, deterministic, offline prototype built only on **Python 3.11+** and **local Git**:

- **Parallel by isolation** — up to 2 ready task cards execute concurrently inside separate Git worktrees.
- **Single-writer state** — only the controller writes to SQLite, recording intent and idempotency keys before receipts and integration results in the same transaction.
- **Independent verification** — the verifier never runs worker code; it checks snapshot hashes and fixed conditions instead.
- **No black boxes** — zero external packages, zero network calls, zero model APIs required.

> [!NOTE]
> `v0.1` is an **offline synthetic execution demo**. It operates on known synthetic text files, builds plans from fixed recipes (or explicit `{id, cards}` JSON specs), and does not execute arbitrary shell commands or act as an OS sandbox.

## Architecture

```mermaid
flowchart LR
    A["Chef<br/>(fixed recipe)"] --> B["Card validation"]
    B --> C["Dispatcher<br/>(up to 2 concurrent)"]
    C --> D["Isolated Git worktrees<br/>Mock chefs A / B"]
    D --> E["Controller merge<br/>(SQLite single-writer)"]
    E --> F["Independent verifier<br/>(snapshot hash check)"]
```

## Requirements and compatibility

Python 3.11+ and local Git; macOS and Linux (POSIX) are target platforms. On Windows use WSL2 because the state lock uses `fcntl.flock`. Commit e85f229 passed all four Ubuntu/macOS and Python 3.11/3.14 jobs with 155 tests each. See [CI and PTY evidence](docs/ci-validation.md); newer working changes require separate verification. Formerly Blue Silence (BluSil), the project is now KIMJANG. The public CLI is `kimjang`; `./blusil`, `python3 -B -m ownerchef`, the internal `ownerchef` package, `.owner-chef-state`, and existing persisted formats remain compatible.

## New in the synthetic prototype

- Event-driven scheduling, shared facts, progress graph, bounded trace search and mock provider rotation.
- Observation-bound integration and one-use exact-call approvals, with fail-closed policy checks.
- Local context archive (FTS5 or LIKE fallback), bounded previews and a 2 KB resume bookmark.
- Read-only handoff and partial checkpoint verification. The receiver compares an exported report with the same trusted local state, **not** an unverified external report.
- **Harvest (formerly Cake, exploration):** optional `cake_context: true` on an explicit synthetic card selects bounded source context through controller/worker integration; the original scope and independent verification remain unchanged. [Design](docs/cake-architecture.md)
- **Steering (control):** safe boundary pauses and priority changes among existing ready cards; no actual LLM streaming interrupt.
- Optional visual modules now live in `ownerchef/visual/`, retaining legacy imports.

These implemented features are local synthetic demonstrations. Cake's optional integration does not establish actual model-token savings or arbitrary-project exploration. The separate limited local-model file/document workflows are described below; arbitrary-project execution, external harness integration and OS isolation remain unverified. See the [detailed Korean guide](docs/guide.ko.md) for commands and limitations.

### Preview and research prototypes (not runtime features)

- **Kimchi Master (memory):** standalone in-memory synthetic record/review/maturity/retirement and bounded advisory recall; no runtime memory hooks. [Design](docs/kimchi-master.md).
- **Doma / dynamic planning (task decomposition):** read-only validation of hand-authored bounded synthetic card proposals and human-review-only gate; no automatic route, scheduling or execution. [Design](docs/dynamic-planning.md).
- **Cake preview loader (exploration input):** validates supplied text/hash/alias bundles and optional unverified structural counts in memory, not actual project AST discovery. No controller integration.
- **Local advisor (intent assistance):** isolated synthetic intent-classification pilot; [research only](docs/local-advisor-pilot.md). No automatic routing or tool authority.
- [v0.2 design and review priorities](docs/blusil-design-v02.md): proposed measurements distinguish exploration bytes, delivered context bytes and any separately measured model tokens/cost; no model savings are claimed.

### Partial handoff demonstration

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json --one-batch
./kimjang --state "$state" checkpoint settings
./kimjang --state "$state" checkpoint-inspect settings > settings-checkpoint.json
./kimjang --state "$state" handoff-check settings settings-checkpoint.json
./kimjang --state "$state" resume settings
./kimjang --state "$state" verify settings
```

The receiving check identifies two reusable cards and one pending card without running workers or granting execution authority.

## Quick Start

```sh
git clone https://github.com/pullyo/kimjang.git
cd kimjang
./kimjang
```

Type a natural-language request at the `kimjang ❯` prompt. Use `/demo` explicitly to launch the synthetic demo; an empty Enter does nothing. The legacy module entrypoint `python3 -B -m ownerchef` remains available.

### Run via JSON CLI

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json
./kimjang --state "$state" status settings
./kimjang --state "$state" verify settings
```

- Normal lifecycle: `READY_TO_VERIFY → VERIFIED`.
- In `start`'s `attempt_log`, `storage` and `screen` overlap in time while `summary` starts only after both finish (monotonic nanosecond timestamps). Git workspace setup is serial; only the mock worker execution windows overlap.
- Operator steering (synthetic terminal only): during `./kimjang --state "$state" start examples/settings-demo.json --interactive`, enter a line (including `/pause`) to pause at the next safe batch boundary. Completed receipts remain intact; no new batch is dispatched until explicit resume. Use `resume settings --prefer summary` after both prerequisites are complete, or `/resume settings summary` in the console. Only existing ready, ungated cards can be prioritized. In the normal interactive console, entering text during a batch requests a pause, and the limited Korean phrases `잠깐 멈춰줘`, `계속해줘`, and `요약 먼저 해줘` work without slash commands. Unrecognized instructions stay paused and are not executed. Contract changes, live model interruption and arbitrary shell commands are not supported.
- Advisory quality score in JSON status: a rejected proposal with a recognized contract violation adds 3 points; an independently verified unsuccessful check adds 2 points, or 4 if it repeats a failed path. Each receipt is counted once; a later pass does not erase history. Provider errors, approval waits, ordinary pauses and incomplete evidence are not penalized. Scores never grant authority or change scheduling.
- Resume an interrupted run with `./kimjang --state "$state" resume settings`. Execution intents without a receipt stay `BLOCKED` and are never re-run automatically.
- On verification failure, the affected card and downstream cards are reassigned once within budget. Re-run `verify` when status returns to `READY_TO_VERIFY`.
- Parse JSON `status` for automation. Exit code `2` indicates invalid input or runtime environment error.

## Guarantees & Boundaries

| Area | Guarantee / Boundary |
| --- | --- |
| **Controller / SQLite** | Single writer only. Intent and idempotency key are persisted before recording the receipt and integration result in one transaction. |
| **File Scope** | Only known synthetic paths may be modified; new files, deletions, and test edits are rejected. Overlapping concurrent edits never auto-overwrite. |
| **Independent Verification** | Changed code is never executed. The verifier validates stored snapshots against current artifact hashes and fixed checks. After artifacts change, prior PASS records are kept as history but no longer count toward current completion. |
| **Context Cap** | 8,000 serialized UTF-8 bytes per call (token approximation), per-card cumulative input cap, and 12 total calls max (cache hits count toward input). Not a real tokenizer or model cost metric. |
| **Trust Boundary** | The state directory is trusted local storage. Defending against adversarial processes, concurrent external writes, or running real-world projects is out of scope. |

## Interactive Console

```sh
./kimjang
```

At `kimjang ❯`:
- `/demo` — start a new synthetic run.
- `/inspect` (or `/inspect <job-id>`) — view changed files, check names, exit codes, logs, and snapshot hashes.
- `/status` — list jobs and current states.
- `/start "path with spaces.json"` — run a custom task spec.
- `/help` / `/exit` — show all commands or quit.

The console uses natural-language prompts to propose registered tool calls, not arbitrary shell commands. Use `./kimjang shell` to specify console mode explicitly, or `./kimjang ui` for the legacy numbered menu. State defaults to `.owner-chef-state` unless `--state <path>` is passed.

<details>
<summary><strong>Banner & Optional Visual Modes (cauldron, split, video)</strong></summary>

#### Terminal Banners
- Default macOS Terminal view is minimal text (name, mode, quick commands).
- Active console work uses an integrated card board: an orbit for planning, graph-flow packets for running cards, and a rotating radar sweep for verification. Only independently verified results show 100%. Reduced motion, narrow terminals, redirected output and nested multiplexers use static output; set `OWNER_CHEF_NO_MOTION=1` to disable animation.
- Set `OWNER_CHEF_BANNER=cauldron ./kimjang` for the animated cauldron banner (`OWNER_CHEF_NO_MOTION=1` disables motion).
- Direct iTerm2 sessions show the embedded GIF without `imgcat`. Set `OWNER_CHEF_BANNER=minimal ./kimjang` to force text mode.

#### Split & Full Video Modes (local silent playback)
```sh
./kimjang split
```
Plays a local grayscale ASCII video on the left alongside the console and verification logs on the right (FFmpeg required, muted). Defaults to `~/.local/share/owner-chef/bad-apple.mp4` or pass `split --video "/path/to/file.mp4"`. Commands: `/video`, `/stop`, `/exit`. No video files are bundled in this repo.

Source reference: [Bad Apple!! shadow art PV](https://www.nicovideo.jp/watch/sm8628149) · [Internet Archive](https://archive.org/details/nicovideo-sm8628149).

For full-bleed silent background-cell playback, run `./kimjang video` (`video --fit` preserves aspect ratio with letterboxing). Press `q` or `Esc` to quit.

</details>

## Project Layout

- `ownerchef/chef.py`, `contracts.py` — recipe decomposition and card validation
- `ownerchef/controller.py`, `store.py` — dispatcher, state machine, resume logic, SQLite store
- `ownerchef/worker.py`, `workspace.py` — mock workers, context assembly, synthetic Git worktrees
- `ownerchef/verifier.py`, `__main__.py` — snapshot verifier and CLI entrypoint
- `ownerchef/console.py`, `ui.py` — interactive terminal console and legacy numbered menu
- `ownerchef/visual/` — optional banner and silent video modes (legacy module aliases retained)
- `ownerchef/checkpoint.py`, `handoff.py`, `context_filter.py`, `resume_block.py` — read-only handoff, context archive and recovery
- `examples/settings-demo.json`, `tests/test_cli.py`, `docs/implementation-plan.md`, `docs/console-workboard.md`
- `docs/blue-silence-art.png` — historical Blue Silence artwork

## Tests

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

## License

KIMJANG is distributed as source-available software under the [PolyForm Noncommercial License 1.0.0](LICENSE). Noncommercial use, modifications and redistribution are allowed subject to the license terms. Commercial applications require separate permission from the relevant rights holders unless permitted by those terms (including the specified organization exceptions).

The earlier [AGPL-3.0-only revision](https://github.com/pullyo/kimjang/tree/4d41664148bb3ada9e02d81f5ec88261e4455d31) remains available under its original license; previously granted rights are not revoked. Third-party materials, if any, remain subject to their respective rights and licenses.

## Real HWPX document editing

Separate from the synthetic scheduler, the offline stdlib document command edits whole text runs of an explicitly selected HWPX file.


```sh
./kimjang document original.hwpx --list
./kimjang document original.hwpx --replace "old text" "new text" --output-dir ./output
# Review the returned digest; rerun with identical arguments and --approve <digest>.
```

The interactive console supports `/document <HWPX> <existing-output-dir>` for natural-language editing with an optional locally configured model. Review all proposed replacements and type YES. Use `/document-exact` for direct editing without a model. Repeat --replace for multiple pairs on the CLI. A fresh directory contains edited.hwpx and verification.json; the source remains unchanged. Verification checks document structure, unchanged package parts, counts and SHA-256. Visual layout and cached preview are not refreshed or verified by the command. Legacy HWP and split text runs remain unsupported. The bounded real document controller is described below.

### Optional local model

For an existing MLX model environment, set the ignored repository-local `.env.document-model.json` to absolute paths `{"python":"/path/to/venv/bin/python","model":"/path/to/local-model"}`. The stdlib core remains dependency-free; the advisory subprocess uses that separate runtime. The model receives at most 8 KB of selected document text and layout hints and can propose up to 8 exact replacements, not paths or commands. `--request "Change the title"` returns a read-only plan; the interactive console applies it only after explicit confirmation. Neither semantic correctness nor OS sandbox isolation is guaranteed.

### Real document job controller

```sh
./kimjang document-job plan original.hwpx --request "Change the title and event schedule" --output-dir ./output
# Review all cards and the approval value before executing.
./kimjang document-job run <id> --approval <approval> --one-batch
./kimjang document-job status <id>
./kimjang document-job resume <id>
```

The optional local model proposes up to eight distinct whole-text replacement cards. The existing state lock and SQLite single writer record exact one-use approval, observation hashes, card intents, and independently checked receipts. Up to two workers produce real in-memory HWPX copies per batch; the controller integrates only approved, verified replacements and reopens the final output for structural verification. Safe batch pauses can resume without re-executing completed cards. Unknown in-flight work and stale input fail closed. `document-job cancel <id>` cancels pending or safely paused jobs. Interactive `/document` and `/document-exact` use the same controller; `/document-status` and `/document-resume` expose its state.

This is a restricted real document workflow, not a general autonomous shell, multi-model worker system, or verified OS sandbox. Workers are deterministic tools, not independent LLMs. Repeated original text is replaced everywhere, visual layout and meaning require separate review, and the original synthetic commands plus the legacy direct `document` command remain supported.

### Tools, skills and MCP

Use `./kimjang tools list`, `./kimjang skills list` and `./kimjang mcp list`. Real document and file cards use registered tools; SKILL.md supplies bounded guidance; local MCP calls require exact approval. See [usage and safety boundaries](docs/tool-skill-mcp.md).

### Bounded code and text file work

Use `/agent "example.py" "./output"` with an existing output directory, then describe the change. The model can search a selected UTF-8 file (up to 128 KiB) and propose one exact unique replacement in a new copy. Python syntax is compiled without executing it; JSON syntax is parsed. Other supported formats are checked byte-for-byte only. The original is preserved, each plan requires approval, and the resulting file is rechecked by hash. This single-file path does not execute runtime tests. The separate bounded `project` pilot supports copy-based edits to up to four explicitly selected files and a separately approved unittest run for trusted project code. It does not provide OS isolation or automatic repair. See [file tool details](docs/tool-skill-mcp.md).
