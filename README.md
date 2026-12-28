<div align="center">

<img src="docs/legacy-artwork.png" alt="blue-silence artwork" width="280" />

# blue-silence

**A control harness that runs multiple agents safely on your machine and rejects work without execution evidence.**

*Safety here means scoped execution, explicit approvals and evidence checks, not verified OS isolation.*

English · [한국어](README.ko.md)

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Stdlib core](https://img.shields.io/badge/Core-zero%20dependencies-2ea44f?style=flat-square)
![SQLite](https://img.shields.io/badge/State-SQLite-003b57?style=flat-square&logo=sqlite)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![v0.1 prototype](https://img.shields.io/badge/Status-v0.1%20prototype-f59e0b?style=flat-square)
[![CI](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml/badge.svg)](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml)

</div>

<div align="center">

<img src="docs/real-bug-demo.gif" alt="Historical multiline input bug: failure, evidence rejection, repair, tests pass" width="960" />

</div>

A real historical input regression is reproduced locally. An incomplete patch is rejected by the test gate; an approved repair passes **9/9 tests**. The original fix commit's historical GitHub Actions run in the private backup passed **4/4 jobs**. New public CI has its own badge. Local replay takes about one second; the GIF is paced captured output, not a live AI-generated fix or new remote CI on the uncommitted working tree. [Reproduction and evidence](docs/real-bug-demo.md).

## Why blue-silence?

blue-silence separates planning, execution and independent verification. Within its supported workflows, a worker's success message alone is not enough to accept a result.

- **Small, offline core:** Python standard library, SQLite, and local Git. No model API or external Python package is required for the synthetic workflow.
- **Controlled execution:** explicit file scope, one-use approval, durable intent and receipt records, and fail-closed recovery.
- **Independent verification:** the controller checks evidence against the approved snapshot rather than trusting a worker's success message.
- **Bounded context:** retrieve relevant source excerpts, archive large outputs, and resume with a bookmark of at most 2,048 UTF-8 bytes.

> [!IMPORTANT]
> blue-silence is a v0.1 prototype with a synthetic core and separate, restricted real-file workflows. It is not a general autonomous agent runner or a verified OS sandbox. Optional local-model advice uses an existing separate MLX environment.

## Architecture

### Selective feedback

**Harvest → Doma → Controller → Workers → Verifier → Result**

The intended workflow revisits only the necessary stage. Repair requires the controller to review scope and approve the action again.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 26, "rankSpacing": 30, "padding": 10, "useMaxWidth": true}}}%%
flowchart TB
    H["Harvest<br/>Gather context"] --> D["Doma<br/>Prepare task plan"]
    D --> C["Controller<br/>Review and approve"]
    C --> W["Workers / tools<br/>Execute in scope"]
    W --> V["Verifier<br/>Check evidence"]
    V -->|Pass| R(["Result"])
    V -. "Missing context" .-> H
    V -. "Revise plan" .-> D
    V -. "Review repair" .-> C
    V -. "Verified experience" .-> K["Kimchi Master<br/>Experimental memory"]
    K -. "Future reference" .-> H
    S["Steering<br/>User intervention"] --> C

    classDef control stroke:#58a6ff,stroke-width:2px,font-weight:bold;
    classDef check stroke:#3fb950,stroke-width:2px,font-weight:bold;
    classDef memory stroke:#8c959f,stroke-dasharray:5 3;
    class C control;
    class V,R check;
    class K,S memory;
```

### Seven responsibility layers

| Layer | Responsibility |
| --- | --- |
| 1. Interaction | CLI, natural language, Steering, review and progress |
| 2. Control plane | Controller, state, approvals, budget, scheduling, pause / resume |
| 3. Harvest | Map, static relations, source excerpts |
| 4. Doma | Task cards, scope, dependencies |
| 5. Execution | Worker, model adapter, registered tools, skills, MCP, receipts |
| 6. Independent verification | Scope, snapshot, structure, approved test evidence |
| 7. Shared data and memory | SQLite, facts, progress graph, context archive, traces, 2 KB bookmark; Kimchi Master is connected in the synthetic and narrow verified text-skill lanes |

### Component status

| Component | Responsibility | Current status |
| --- | --- | --- |
| **Harvest** (formerly Cake) | Search a bounded snapshot, select relevant source | Real Git project read-only pilot |
| **Doma** | Decompose work and specify scope/dependencies | Real-project read-only card proposal; synthetic preview retained |
| **Controller** | Approval, scheduling, single-writer state, receipts | Implemented; workflow-specific paths |
| **Workers and tools** | Mock worktree jobs; bounded document/file tools | Implemented within defined scopes |
| **Verifier** | Snapshot, structural and separately approved test evidence | Implemented within each path |
| **Steering** | Pause, resume, cancel and safe-boundary intervention | Partial; no live model interrupt |
| **Kimchi Master** | Review, reuse and retire verified memories | Synthetic receipt and narrow verified text-skill use; human review and bounded recall |

Dashed feedback arrows describe the integration goal, not a general-purpose autonomous pipeline. Kimchi Master is connected to the synthetic path and independently verified first-party text-skill uses; general model and project memory remains unconnected. [Design notes](docs/blusil-design-v02.md) · [Harvest design](docs/cake-architecture.md) · [Doma design](docs/dynamic-planning.md) · [Memory design](docs/kimchi-master.md).

## Quick start

Requires Python 3.11+ and local Git on macOS or Linux. On Windows, use WSL2 (the state lock uses POSIX `fcntl.flock`).

One-line package installation directly from GitHub (clone is optional):

```sh
uv tool install 'git+https://github.com/pullyo/blue-silence.git'
# Or: pipx install 'git+https://github.com/pullyo/blue-silence.git'
blusil-demo
```

From a local checkout, use `uv tool install .` instead.

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
```

The offline uv install and standalone commands were tested. pipx uses the same standard packaging metadata but was not directly tested. The installed synthetic demo took about 1.3 seconds in one run; installer time varies. The dependency-free checkout launcher `./install` remains available. The direct URL installs from the accessible repository. [Installation, removal and limitations](docs/install.md).

For interactive setup and the console, run `./blusil`. At the `blusil ❯` prompt, enter a natural-language request for registered tools if an optional local model is configured. Use `/demo` explicitly for the no-model synthetic demonstration, `/status` for jobs, and `/inspect <job-id>` for evidence. An empty Enter starts no work.

### See verification and selective repair in action

```sh
python3 -B examples/demo_evidence.py
```


A mock worker produces an incorrect result. The verifier rejects it, replays only the affected work and its dependent card, then verifies the repaired snapshot. The unaffected card's receipt stays unchanged. This demo took 1.511 seconds in one local run. It runs the real CLI against a temporary synthetic repository, with no model or model API. It does not establish production performance or OS-level isolation. [Demo transcript and evidence](docs/demo.md).

### Inspect the offline workflow manually

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json
./blusil --state "$state" status settings
./blusil --state "$state" verify settings
```

Expected lifecycle: `READY_TO_VERIFY → VERIFIED`. Two ready mock cards can run in separate Git worktrees; the dependent card waits. The synthetic verifier does not execute modified code. Use `resume` for a recoverable job; a missing receipt stays `BLOCKED`.

### Inspect saved work

`./blusil workbench` shows recorded job/card states, allowlisted failure reasons and approval status without modifying the state. It is a committed-state snapshot, not live worker monitoring. [Workbench](docs/workbench.md) · [Extension quickstart](docs/extensions-quickstart.md) · [Purify integration pilot](docs/purify-workflow.md).

### Quick setup wizard

```sh
./blusil setup
./blusil setup --show
./blusil chat --request "Hello, Saku"
./blusil project session   # if a default project and output were selected
```

On the first interactive launch of `./blusil`, choose English (default), Korean, Japanese, Traditional Chinese (Taiwan),
Spanish, French or Brazilian Portuguese before
the setup wizard opens. The selected language is saved only with the final YES
and retained on restart. Setup and the startup home screen support all seven
languages; older task-specific messages may still appear in Korean. Use
`./blusil shell` for the explicit legacy console without automatic onboarding.
The setup wizard discovers local model folders and lets you select
separate conversation, code, document and reasoning/tool-planning profiles.
Conversation is reserved for Saku: select a locally installed Saku release
folder, or leave conversation disabled until one is available. Specialist roles
remain independent; no other model is substituted for Saku. Folder naming
identifies candidates, not their provenance or runtime compatibility.
Interactive terminals show one setting at a time (nine steps, including review);
redirected input/output retains a plain, append-only transcript.
Use Up/Down and Enter in model and permission menus; Escape cancels the
wizard, and settings still require an explicit YES on the final page.
With a configuration, ordinary console input is classified by Saku and routed
to conversation, code, document or reasoning. Answer-only requests go to the
selected specialist without tools. Actual project/file/tool work uses the
existing scoped plan, approval and independent verification path; ambiguous
requests ask for clarification instead of executing. Selected workspaces
remain explicit and no model can choose paths or grant permissions.
The Saku conversation adapter uses an installed local oMLX CLI in a temporary,
loopback-only server, with per-request output-character constraints for all
seven configured locales. Korean mode blocks Han characters, declines explicit
Han output requests, and allows translation into Korean; Japanese and Taiwan
Traditional Chinese allow their needed characters. Script constraints do not
prove language quality or distinguish every Simplified/Traditional character.
No unguarded conversation fallback is used. The owned Saku session is released
before a specialist loads, and when the console exits. Local MLX specialist
paths are replaceable independently.
The generic Codex CLI, Claude Code and API profiles remain pending. **Codex
Sol** is a separate code-role choice for project proposals. The project policy
controls whether blue-silence can make copies and run tests. The offline core
and legacy local configuration also work without setup.

### Restricted real work

| Workflow | Usage | Verification boundary |
| --- | --- | --- |
| HWPX document | `./blusil document original.hwpx --list` or console `/document` | Approved text replacement in a copy; structural checks, not meaning or visual layout |
| Selected text/code | Console `/agent "example.py" "./output"` | Unique exact replacement; original preserved; Python/JSON syntax checks |
| Project exploration | `./blusil project map /path/to/repo` | Read-only tracked UTF-8 source; static Python relationships, not a complete runtime graph |
| Project session | `./blusil project session /path/to/repo --output-dir /existing/output` | Natural-language goal, scoped plan, copy, separate test approval, guided one-round repair |
| Project planning | `./blusil project plan /path/to/repo --request "fix total_price"`; console `/project-plan` | Proposed files, static dependencies, test references; separate scope, edit and test approval |
| Project edits and tests | `./blusil project --help` | Up to four explicitly selected files in a copy; separate approval for a fixed unittest run on trusted code; no OS isolation |
| Project repair | Console `/project-repair FAILED_JOB_ID calc.py` | One bounded, freshly approved repair from a failed verified copy; other changes and original preserved |
| Tools, skills, MCP | `./blusil tools list`, `./blusil skills list`, `./blusil mcp list` | Registered tools; exact-call approval; external local MCP results remain unverified |

The optional local model is configured in ignored `.env.document-model.json` with absolute paths to an existing MLX Python environment and local model. It proposes actions; it cannot grant execution permissions. See [tool, skill and MCP details](docs/tool-skill-mcp.md) and the [Korean usage guide](docs/guide.ko.md).

### Codex Sol project proposals

Choose **Codex Sol** in the code step of `./blusil setup` to use it for natural-language project work in the console and `project session`. Doma finds candidates locally by keyword. Name the tracked files in your goal to narrow the scope. For a one-off request, use console `/project-parallel <repo> <output>` or run:

```sh
./blusil project parallel-plan /path/to/repo --output-dir /existing/output \
  --file calc.py --file label.py --request 'Multiply in calc.py and update the label in label.py' \
  --independent
```

Use `--independent` only when you know the edits can be proposed in isolation. By default, two files run sequentially. blue-silence defers a pair connected by a detected Python import path through indexed files. Static imports cover only part of the runtime graph. The command accepts one or two tracked UTF-8 files of at most 4 KiB each and one exact replacement per file. Larger or ambiguous requests need a narrower scope.

Inspect the displayed goal and full selected file contents and enter **YES** to send them to OpenAI via the official Codex CLI using its existing ChatGPT login. Each worker receives only its own displayed packet. The separate reviewer receives the goal and exact proposed replacements. A malformed or timed-out worker can get one retry on the same packet. Declining stops before any Codex invocation, and resuming a saved job takes you back to local approval. Secret screening covers common patterns. Inspect the preview for credentials, private data and confidential content before approving it.

The CLI must support the required flags and report ChatGPT authentication. blue-silence fixes the requested model to `gpt-6.2-sol`, strips inherited API keys and endpoint overrides, and uses fresh empty working directories, ephemeral threads, read-only mode and disabled shell tools, hooks, plugins and subagents. blue-silence rejects tool activity in the CLI event stream. It requires an installation reachable with the standard system or Homebrew executable paths for any wrapper dependencies. It refuses ambient `AGENTS.md` instructions in the default Codex home and temporary-directory ancestors. The installed CLI still uses the real home for authentication and can access resources allowed by the OS. These controls provide no verified OS read isolation. `network_enabled` remains false for arbitrary tools. The per-request Codex transport is the explicit exception.

A successful review opens the existing exact-copy approval. Supply the returned job ID and its approval token to `project edit-run`. A verified copy returns a second token for `project test-run <id> --approval <token> --trust-project-code`. Run that command only on code you trust. `project edit-status <id>` includes sealed worker and reviewer thread IDs, requested model, token usage reported by the CLI, input/output hashes and overlap measured locally for worker subprocesses. The review verdict binds to the exact candidate. Test results come from the separately approved local unittest run. For a failed tested copy, `project repair-plan --codex-sol <id> --file <path> --request <goal>` requests fresh transfer, copy and test approvals for a scoped repair. Test logs stay local.

### Recovery and context

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json --one-batch
./blusil --state "$state" checkpoint settings
./blusil --state "$state" checkpoint-inspect settings > settings-checkpoint.json
./blusil --state "$state" handoff-check settings settings-checkpoint.json
./blusil --state "$state" resume settings
./blusil --state "$state" verify settings
```

SQLite retains intent, receipts, progress, and an indexed context archive (FTS5 or LIKE fallback). Synthetic context is capped at 8,000 serialized UTF-8 bytes per call, not measured model tokens. Large results can be stored by reference. Handoff verification checks existing trusted local evidence; it does not authorize execution.

`./blusil --state "$state" memory list` displays synthetic memory candidates and review history without modifying state. Unapproved memories are never recalled.

## Validation and limitations

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

Local validation after adding the opt-in Codex Sol project workflow: **391 tests passed** (Python 3.15.2), and Ruff passed. On December 27, 2026, a disposable real CLI project run used two distinct actual Sol workers (3.71 seconds of observed subprocess overlap), a third independent Sol review (PASS), and three passing trusted unittest tests. The source snapshot and test files were unchanged. A separate Korean natural-language project session demonstrated 4.18 seconds of worker overlap and paused without writing before exact approval. These are bounded local demonstrations, not a production reliability or OS-isolation claim. See live [GitHub Actions](https://github.com/pullyo/blue-silence/actions) for each OS/Python matrix status; [historical CI and PTY evidence](docs/ci-validation.md) is recorded separately. A passed synthetic test is not proof of universal agent reliability.

**Rust migration, phase 1:** The optional native scheduler is now built and connected to real Codex Sol parallel project work. Local validation: 407 Python tests, 2 Rust executable tests, 3.808 seconds of actual two-worker overlap, distinct independent review, and three passing copy tests. See [native build, protocol and remaining scope](docs/rust-migration.md).

**Still in development:** unified selective recovery across real tool paths, fully dynamic work decomposition, live interruption, general memory in real model and project workflows, and OS-level isolation. There is no arbitrary shell execution by the model. Run project tests only in explicitly trusted code; a copied directory is not a security sandbox. No measured general model-token or cost-saving claim is made.

## Project layout

| Path | Role |
| --- | --- |
| `blusil`, `kimjang` | Primary CLI and legacy alias |
| `ownerchef/controller.py`, `store.py` | Synthetic controller and SQLite state |
| `ownerchef/project_cake.py`, `project_work.py` | Bounded project exploration and copy-based work |
| `ownerchef/agent_runtime.py`, `document_execution.py` | Local-model tool planning and document jobs |
| `ownerchef/worker.py`, `workspace.py`, `verifier.py` | Synthetic worktree execution and verification |
| `ownerchef/visual/` | Optional terminal visuals |
| `tests/`, `examples/`, `docs/` | Tests, demos and detailed documentation |

blue-silence is the product name and `blusil` is the primary CLI. The legacy `./kimjang` command, `python3 -B -m ownerchef`, internal package, `.owner-chef-state`, and stored format identifiers remain for compatibility.

### Registered skill lifecycle

Explicitly register a local SKILL.md with task and keyword metadata; the local agent selects matching guidance, and the interactive Doma review binds the same version to its edit plan. Reviewed verified first-party text-tool uses can be recalled as bounded advisory evidence only. No scripts are executed from skills, and no automatic permission is granted. [Skill commands and limitations](docs/tool-skill-mcp.md#5-registered-skill-lifecycle-and-project-integration).

## License

Licensed under the [Apache License 2.0](LICENSE). Commercial use, modification and redistribution are permitted subject to the license terms. See [NOTICE](NOTICE) for attribution.
