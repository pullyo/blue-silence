<div align="center">

<img src="docs/kimjang-plate.png" alt="A plate of homemade kimchi and boiled pork" width="240" />

# KIMJANG (김장)

**An agent control plane that separates planning, execution, and verification.**

*Gather context. Prepare work. Execute within scope. Verify independently.*

English · [한국어](README.ko.md)

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Stdlib core](https://img.shields.io/badge/Core-zero%20dependencies-2ea44f?style=flat-square)
![SQLite](https://img.shields.io/badge/State-SQLite-003b57?style=flat-square&logo=sqlite)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![v0.1 prototype](https://img.shields.io/badge/Status-v0.1%20prototype-f59e0b?style=flat-square)
[![CI](https://github.com/pullyo/kimjang/actions/workflows/ci.yml/badge.svg)](https://github.com/pullyo/kimjang/actions/workflows/ci.yml)

</div>

## Why KIMJANG?

*Named after kimjang (김장), the Korean communal tradition of making kimchi together. In kimjang, people carefully prepare ingredients, divide the work, and share the result after tasting and checking it. KIMJANG brings that same spirit to software: tasks run in parallel within separate workspaces, and results are independently verified before they are accepted.*

- **Small, offline core:** Python standard library, SQLite, and local Git. No model API or external Python package is required for the synthetic workflow.
- **Controlled execution:** explicit file scope, one-use approval, durable intent and receipt records, and fail-closed recovery.
- **Independent verification:** the controller checks evidence against the approved snapshot rather than trusting a worker's success message.
- **Bounded context:** retrieve relevant source excerpts, archive large outputs, and resume with a bookmark of at most 2,048 UTF-8 bytes.

> [!IMPORTANT]
> KIMJANG is a v0.1 prototype with a synthetic core and separate, restricted real-file workflows. It is not a general autonomous agent runner or a verified OS sandbox. Optional local-model advice uses an existing separate MLX environment.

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
| 7. Shared data and memory | SQLite, facts, progress graph, context archive, traces, 2 KB bookmark; Kimchi Master is connected in the synthetic lane |

### Component status

| Component | Responsibility | Current status |
| --- | --- | --- |
| **Harvest** (formerly Cake) | Search a bounded snapshot, select relevant source | Real Git project read-only pilot |
| **Doma** | Decompose work and specify scope/dependencies | Real-project read-only card proposal; synthetic preview retained |
| **Controller** | Approval, scheduling, single-writer state, receipts | Implemented; workflow-specific paths |
| **Workers and tools** | Mock worktree jobs; bounded document/file tools | Implemented within defined scopes |
| **Verifier** | Snapshot, structural and separately approved test evidence | Implemented within each path |
| **Steering** | Pause, resume, cancel and safe-boundary intervention | Partial; no live model interrupt |
| **Kimchi Master** | Review, reuse and retire verified memories | Synthetic receipt, approval and bounded recall integration |

Dashed feedback arrows describe the integration goal, not a general-purpose autonomous pipeline. Kimchi Master is connected only to the synthetic path, not real model or project workflows. [Design notes](docs/kimjang-design-v02.md) · [Harvest design](docs/cake-architecture.md) · [Doma design](docs/dynamic-planning.md) · [Memory design](docs/kimchi-master.md).

## Quick start

Requires Python 3.11+ and local Git on macOS or Linux. On Windows, use WSL2 (the state lock uses POSIX `fcntl.flock`).

```sh
git clone https://github.com/pullyo/kimjang.git
cd kimjang
./kimjang
```

At the `kimjang ❯` prompt, enter a natural-language request for registered tools if an optional local model is configured. Use `/demo` explicitly for the no-model synthetic demonstration, `/status` for jobs, and `/inspect <job-id>` for evidence. An empty Enter starts no work.

### Reproduce the offline synthetic workflow

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json
./kimjang --state "$state" status settings
./kimjang --state "$state" verify settings
```

Expected lifecycle: `READY_TO_VERIFY → VERIFIED`. Two ready mock cards can run in separate Git worktrees; the dependent card waits. The synthetic verifier does not execute modified code. Use `resume` for a recoverable job; a missing receipt stays `BLOCKED`.

### Restricted real work

| Workflow | Usage | Verification boundary |
| --- | --- | --- |
| HWPX document | `./kimjang document original.hwpx --list` or console `/document` | Approved text replacement in a copy; structural checks, not meaning or visual layout |
| Selected text/code | Console `/agent "example.py" "./output"` | Unique exact replacement; original preserved; Python/JSON syntax checks |
| Project exploration | `./kimjang project map /path/to/repo` | Read-only tracked UTF-8 source; static Python relationships, not a complete runtime graph |
| Project planning | `./kimjang project plan /path/to/repo --request "fix total_price"`; console `/project-plan` | Proposed files, static dependencies, test references; separate scope, edit and test approval |
| Project edits and tests | `./kimjang project --help` | Up to four explicitly selected files in a copy; separate approval for a fixed unittest run on trusted code; no OS isolation |
| Tools, skills, MCP | `./kimjang tools list`, `./kimjang skills list`, `./kimjang mcp list` | Registered tools; exact-call approval; external local MCP results remain unverified |

The optional local model is configured in ignored `.env.document-model.json` with absolute paths to an existing MLX Python environment and local model. It proposes actions; it cannot grant execution permissions. See [tool, skill and MCP details](docs/tool-skill-mcp.md) and the [Korean usage guide](docs/guide.ko.md).

### Recovery and context

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json --one-batch
./kimjang --state "$state" checkpoint settings
./kimjang --state "$state" checkpoint-inspect settings > settings-checkpoint.json
./kimjang --state "$state" handoff-check settings settings-checkpoint.json
./kimjang --state "$state" resume settings
./kimjang --state "$state" verify settings
```

SQLite retains intent, receipts, progress, and an indexed context archive (FTS5 or LIKE fallback). Synthetic context is capped at 8,000 serialized UTF-8 bytes per call, not measured model tokens. Large results can be stored by reference. Handoff verification checks existing trusted local evidence; it does not authorize execution.

`./kimjang --state "$state" memory list` displays synthetic memory candidates and review history without modifying state. Unapproved memories are never recalled.

## Validation and limitations

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

Local validation of Kimchi Master integration: **283 tests passed** (Python 3.15.2), and Ruff passed. See live [GitHub Actions](https://github.com/pullyo/kimjang/actions) for each OS/Python matrix status; [historical CI and PTY evidence](docs/ci-validation.md) is recorded separately. A passed synthetic test is not proof of universal agent reliability.

**Still in development:** unified selective recovery across real tool paths, fully dynamic work decomposition, live interruption, memory in real model and project workflows, and OS-level isolation. There is no arbitrary shell execution by the model. Run project tests only in explicitly trusted code; a copied directory is not a security sandbox. No measured general model-token or cost-saving claim is made.

## Project layout

| Path | Role |
| --- | --- |
| `kimjang`, `blusil` | Primary CLI and legacy alias |
| `ownerchef/controller.py`, `store.py` | Synthetic controller and SQLite state |
| `ownerchef/project_cake.py`, `project_work.py` | Bounded project exploration and copy-based work |
| `ownerchef/agent_runtime.py`, `document_execution.py` | Local-model tool planning and document jobs |
| `ownerchef/worker.py`, `workspace.py`, `verifier.py` | Synthetic worktree execution and verification |
| `ownerchef/visual/` | Optional terminal visuals |
| `tests/`, `examples/`, `docs/` | Tests, demos and detailed documentation |

Formerly Blue Silence (BluSil). The legacy `./blusil` command, `python3 -B -m ownerchef`, internal package, `.owner-chef-state`, and stored format identifiers remain for compatibility.

## License

Source-available under [PolyForm Noncommercial 1.0.0](LICENSE). Noncommercial use, modification and redistribution are subject to its terms; other commercial uses require separate permission unless permitted by the license.
