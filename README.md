<div align="center">

<a href="https://pullyo.github.io/blue-silence/"><img src="docs/brand-mark.svg" alt="Blue Silence" width="88" height="88" /></a>

# Blue Silence

**A control harness that runs multiple agents safely on your machine and rejects work without execution evidence.**

*Safety here means scoped execution, explicit approvals and evidence checks, not verified OS isolation.*

[Project website](https://pullyo.github.io/blue-silence/?lang=en) · [Quick start](#quick-start) · [Architecture](#architecture) · [한국어](README.ko.md)

[![CI](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml/badge.svg)](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml)
[![PyPI v0.1.0](https://img.shields.io/badge/PyPI-v0.1.0-2874FF?style=flat-square)](https://pypi.org/project/blue-silence/0.1.0/)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-555555?style=flat-square)
![Prototype](https://img.shields.io/badge/Status-prototype-555555?style=flat-square)
[![Apache 2.0](https://img.shields.io/badge/License-Apache--2.0-555555?style=flat-square)](LICENSE)

</div>

- **Independent verification:** require execution evidence, not a worker’s success message.
- **Selective recovery:** retry the failed work and affected dependents, not everything.
- **Scoped execution:** explicit file scope and one-use approvals.

**Try the free offline demo**

```sh
uvx --from 'blue-silence==0.1.0' blusil-demo
```

No model or API key is required for the mock-worker demo. [PyPI 0.1.0](https://pypi.org/project/blue-silence/0.1.0/)

## Stage 8: evidence-first project work (review branch)

The latest review branch extends blue-silence from a bounded proposal runner into a more explicit project workflow. It keeps model output, approval, execution evidence and final review separate.

| Step | What the harness does |
| --- | --- |
| Understand and plan | Inspect relevant files, dependencies and risk; preview a bounded write scope before any change. |
| Propose and isolate | Run scoped model proposals, with optional parallel work for explicitly independent tasks. Copy only the approved candidate; preserve the original. |
| Test and recover | Bind trusted test receipts to the candidate. On failure, prepare a scoped repair from the recorded failure. An optional before/after audit checks the same operator-attested test set and still requires independent review. |
| Review and control cost | Keep independent review, opt-in review-trial budgets and inspectable delegation state; optional review experiments and external delegation need explicit consent. |

**Verified implementation:** at source commit [`d1d8393`](https://github.com/pullyo/blue-silence/commit/d1d8393ff02a8eb8a48d587b4a528ddfdd67bcfe), all 893 Python tests passed locally on each of Python 3.11 and 3.14, both Rust scheduler tests passed, and [GitHub Actions passed all four OS/Python jobs](https://github.com/pullyo/blue-silence/actions/runs/53104958792). These checks validate software behavior, not model accuracy or end-to-end token savings. A comparable Terminal-Bench performance result has not yet been established.

This is an **unreleased review-branch implementation**, not a change to the published PyPI 0.1.0 package. See [Stage 8 architecture (Korean)](docs/stage8-architecture.ko.md), [Stage 7 review budget and delegation (Korean)](docs/stage7.ko.md), and [Stage 6 review experiments (Korean)](docs/review-v2.ko.md). The offline core requires no model.

## Real Codex run: catch a failure, repair, verify

<div align="center">

<img src="docs/codex-recovery-terminal.en.gif" alt="Actual Codex run: reviewed change, one failed test, scoped repair, all four tests pass, original unchanged" width="960" />

</div>

In a disposable synthetic checkout with a deliberately seeded discount bug, a real Codex Sol proposal implemented free shipping. Its independent review passed, but local tests caught the remaining bug: **3/4 passed** (3800 instead of 3200). A separately approved Codex repair was independently reviewed, and the same tests then passed **4/4**. A separate unittest rerun also passed 4/4, and the original source and test files were unchanged.

This 22-second GIF renders the actual PTY terminal output captured during a second, separately approved run of the same fixture. Only selected safe CLI fields were displayed, idle waits were shortened, and English explanatory captions were added below the unchanged terminal viewport. It is not a GUI screen recording or a reconstructed summary. This demonstrates a bounded workflow, not verified OS sandboxing or general agent reliability. [Procedure and limitations](docs/codex-recovery-demo.md) · [Sanitized terminal-run evidence](docs/codex-recovery-terminal-evidence.json) · [Try the separate offline demo below](#quick-start).

## Quick start

Requires Python 3.11+ and local Git on macOS or Linux. On Windows, use WSL2 (the state lock uses POSIX `fcntl.flock`).

Run the published [blue-silence 0.1.0 package](https://pypi.org/project/blue-silence/0.1.0/) in one command, without a permanent installation or repository clone:

```sh
uvx --from 'blue-silence==0.1.0' blusil-demo
```

The first package fetch may require internet access; the demonstration itself uses mock workers locally.

The published v0.1.0 package is immutable. The Stage 8 workflow and new pending-provider answer/project features and contract-aware Codex review described below are **unreleased source-checkout features**, not claims about that PyPI wheel. See the [current review branch](https://github.com/pullyo/blue-silence/tree/stage8-final-review) to try them.

The offline demo deliberately rejects a wrong result, repairs only the failed work and its dependent card, and verifies the new snapshot. **No model, API key or paid service is required for this demo.**

### Reproduce a historical bug

<div align="center">

<img src="docs/real-bug-demo.gif" alt="Historical multiline input bug: failure, evidence rejection, repair, tests pass" width="960" />

</div>

A real historical input regression is reproduced locally. An incomplete patch is rejected by the test gate; an approved repair passes **9/9 tests**. The original fix commit's historical GitHub Actions run in the private backup passed **4/4 jobs**. New public CI has its own badge. Local replay takes about one second; the GIF is paced captured output, not a live AI-generated fix or new remote CI on the uncommitted working tree. [Reproduction and evidence](docs/real-bug-demo.md).

### Current CLI

<div align="center">

<img src="docs/screenshots/cli-startup-current.en.png" alt="Interactive console · English locale" width="960" />

</div>

Actual terminal output from a fresh isolated session, rendered from ANSI cells. No model or project is configured; no work has started. [Capture details](docs/screenshots/cli-startup-current.en.manifest.json).

## Why blue-silence?

blue-silence separates planning, execution and independent verification. Within its supported workflows, a worker's success message alone is not enough to accept a result.

- **Small, offline core:** Python standard library, SQLite, and local Git. No model API or external Python package is required for the synthetic workflow.
- **Controlled execution:** explicit file scope, one-use approval, durable intent and receipt records, and fail-closed recovery.
- **Independent verification:** the controller checks evidence against the approved snapshot rather than trusting a worker's success message.
- **Bounded context:** retrieve relevant source excerpts, archive large outputs, and resume with a bookmark of at most 2,048 UTF-8 bytes.

> [!IMPORTANT]
> blue-silence is a v0.1 prototype with a synthetic core and separate, restricted real-file workflows. It is not a general autonomous agent runner or a verified OS sandbox. Optional local-model advice uses an existing separate MLX environment.

### Other installation options

For a persistent isolated installation of the same published version:

```sh
uv tool install 'blue-silence==0.1.0'
blusil-demo
```

Or, to reproduce the exact source revision used for the v0.1.0 preview, run the pinned Git fallback:

```sh
uvx --from 'git+https://github.com/pullyo/blue-silence.git@9479301a4a8fd7f41a136922e288e2f4f2520057' blusil-demo
```

From a local checkout, use `uv tool install .` instead.

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
```

The pinned PyPI package was verified in a fresh uv cache with `uvx --no-config --default-index https://pypi.org/simple --from blue-silence==0.1.0 blusil-demo`: one package installed, demo `VERIFIED`, exit 0. The demo itself took 1.580 seconds (excluding installation). The pinned Git installation and local-wheel tests were also verified. The dependency-free checkout launcher `./install` remains available. These are package/demo checks, not evidence of a live model invocation. [Installation, removal and limitations](docs/install.md).

For interactive setup and the console, run `./blusil`. At the `blusil ❯` prompt, enter a natural-language request for registered tools if an optional local model is configured. Use `/demo` explicitly for the no-model synthetic demonstration, `/status` for jobs, and `/inspect <job-id>` for evidence. An empty Enter starts no work.

For the installed tool, run `blusil`; from a checkout, run `./blusil`.

A successful worker report is not evidence of completion. The offline demo exercises that distinction with a fixed verifier and a temporary Git repository.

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

## Architecture

### Implemented Stage 8 project workflow

The diagram below maps the restricted real-project Codex proposal path. The default path independently reviews the proposed change **before** copy and testing. The bounded verification-first option uses preflight before separately approved copying and trusted tests, then requires post-test review. A test pass is evidence, not automatic adoption.

```mermaid
flowchart TB
    U["User request / Steering"] --> H["Context Retrieval<br/>Read-only snapshot, relations and risk"]
    H --> P["Task Planner<br/>Task cards and explicit write scope"]
    P --> O{"Orchestrator<br/>Approve model input and scope"}
    O -->|Approved| W["Execution Engine<br/>Scoped proposal, optional independent workers"]
    O -->|Denied| B["Blocked / paused"]
    W --> D{"Selected review policy"}
    D -->|Default| V{"Independent proposal review"}
    D -->|Opt-in, bounded| F["Verification-first preflight"]
    V -->|Reject| B
    V -->|Accept| A{"Separate copy approval"}
    F -->|Eligible| A
    F -->|Unresolved risk| B
    A -->|Approved| C["Verified copy<br/>Original preserved; manifest checked"]
    A -->|Denied| B
    C --> X{"Separate trusted-test approval"}
    X -->|Approved| T["Run tests<br/>Bind receipts to exact candidate"]
    X -->|Denied| B
    T -->|Fail| R["Bounded repair from failure receipt"]
    R -->|New scope and approval| O
    T -->|Incomplete| B
    T -->|Pass| E["Recorded test evidence"]
    E --> Q{"Additional review required?"}
    Q -->|Yes| J["Independent post-test review<br/>Await decision"]
    Q -->|No| K["Evidence available<br/>Separate adoption decision"]
    J -->|Accept| K
    J -->|Reject or unresolved| B
    E -.->|Optional before/after audit| I["Same attested tests, parent-child receipts<br/>Await independent review"]
    I -.-> J
    O -.-> S[("SQLite state / approvals / review budgets")]
    T -.-> S
    classDef control stroke:#58a6ff,stroke-width:2px;
    classDef check stroke:#3fb950,stroke-width:2px;
    classDef hold stroke:#d29922,stroke-width:2px;
    classDef optional stroke:#8c959f,stroke-dasharray:5 3;
    class O,A,X control;
    class V,T,E,J,K check;
    class B,R hold;
    class F,I,S optional;
```

Dashed connections identify optional audit and state records rather than an automatically autonomous loop. The synthetic mock-worker path remains separately supported; no OS sandbox or general autonomous execution is claimed. See [Stage 8 implementation details](docs/stage8-architecture.ko.md).

### Adaptive Recovery (original design / integration goal)

**Context Retrieval → Task Planner → Orchestrator → Execution Engine → Independent Verifier → Result**

The intended workflow revisits only the necessary stage. Repair requires the controller to review scope and approve the action again.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 26, "rankSpacing": 30, "padding": 10, "useMaxWidth": true}}}%%
flowchart TB
    H["Context Retrieval<br/>Gather context"] --> D["Task Planner<br/>Prepare task plan"]
    D --> C["Orchestrator<br/>Review and approve"]
    C --> W["Execution Engine<br/>Execute in scope"]
    W --> V["Independent Verifier<br/>Check evidence"]
    V -->|Pass| R(["Result"])
    V -. "Missing context" .-> H
    V -. "Revise plan" .-> D
    V -. "Review repair" .-> C
    V -. "Verified experience" .-> K["Verified Memory<br/>Scoped memory reuse"]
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

[Component naming and legacy compatibility](docs/component-names.md). The public names are descriptive labels, not changes to commands, state schemas or implementation boundaries.

| Layer | Responsibility |
| --- | --- |
| 1. Interaction | CLI, natural language, Steering, review and progress |
| 2. Orchestrator | Control plane, state, approvals, budget, scheduling, pause / resume |
| 3. Context Retrieval | Map, static relations, source excerpts |
| 4. Task Planner | Task cards, scope, dependencies |
| 5. Execution Engine | Worker, model adapter, registered tools, skills, MCP, receipts |
| 6. Independent Verifier | Scope, snapshot, structure, approved test evidence |
| 7. Shared data and memory | SQLite, facts, progress graph, context archive, traces, 2 KB bookmark; Verified Memory is connected in the synthetic and narrow verified text-skill lanes |

### Component status

| Component | Responsibility | Current status |
| --- | --- | --- |
| **Context Retrieval** | Search a bounded snapshot, select relevant source | Real Git project read-only pilot |
| **Task Planner** | Decompose work and specify scope/dependencies | Real-project read-only card proposal; synthetic preview retained |
| **Orchestrator** | Approval, scheduling, single-writer state, receipts | Implemented; workflow-specific paths |
| **Execution Engine** | Mock worktree jobs; bounded document/file tools | Implemented within defined scopes |
| **Independent Verifier** | Snapshot, structural and separately approved test evidence | Implemented within each path |
| **Steering** | Pause, resume, cancel and safe-boundary intervention | Partial; no live model interrupt |
| **Verified Memory** | Review, reuse and retire verified memories | Synthetic receipt and narrow verified text-skill use; human review and bounded recall |

Dashed feedback arrows describe the integration goal, not a general-purpose autonomous pipeline. Verified Memory is connected to the synthetic path and independently verified first-party text-skill uses; general model and project memory remains unconnected. [Design notes](docs/blusil-design-v02.md) · [Context Retrieval design](docs/cake-architecture.md) · [Task Planner design](docs/dynamic-planning.md) · [Memory design](docs/kimchi-master.md).

### Quick setup wizard

```sh
./blusil setup
./blusil setup --show
./blusil models status
./blusil shell   # type /demo; no model or login required
./blusil project session   # if a default project and output were selected
```

On the first interactive launch of `./blusil`, choose English (default), Korean, Japanese, Traditional Chinese (Taiwan),
Spanish, French or Brazilian Portuguese before
the setup wizard opens. The selected language is saved only with the final YES
and retained on restart. The quick setup currently uses Korean or English; other selected locales are
retained, with an explicit English quick-setup fallback notice. Advanced
menus and localized home guidance remain available; older task-specific
messages may still appear in Korean. Use
`./blusil shell` for the explicit legacy console without automatic onboarding.
To start a project from the main shell, use `/work`. If the workspace is unset, choose an existing Git root, separate existing copy
output and execution policy, then confirm saving and entering the session.
A configured workspace is displayed for confirmation. Neither admission calls
a model; enter a goal and confirm its scoped planning separately.
For Codex, local candidate retrieval precedes the separate exact OpenAI
transfer approval; generated edits, copy creation and tests still have separate
review and approval. A disabled or merely pending code profile cannot enter
this mode. If setup changes, select `/work` again; use `/back` to leave without
running anything. Existing explicit `project session` remains available.
Without active legacy chat, ordinary text in the main shell only suggests the
explicit work route; it does not guess a project or dispatch a model.

First-run setup starts with a language choice and then offers **Codex project
work**, a **model-free mock demo**, or **advanced settings**. The Codex route
uses the installed executable and the single supported model `gpt-6.2-sol`
with fixed medium reasoning. It does not check login or model entitlement;
those are unverified until an explicit runtime request. If the executable
is missing, return to the start menu or retry detection. The initial flow
registers the selected provider/model only; workspace and execution policy
are selected later through `/work`. No paths are created or guessed. Nothing
is saved until the exact final `YES`.
No local model, MLX Python, login, downloads or external requests are needed
for setup or the mock demo. `setup --advanced` opens specialist settings;
`setup --show` is read-only. Existing profiles remain unchanged except for
explicitly selected settings. The short route uses Korean/English prompts;
other selected languages are retained for the existing localized interface.
Generic local conversation is separately opt-in: use `models connect-local
chat --port PORT --model ID`, then `models answer-local chat --request TEXT`
with separate request consent. Existing explicitly configured legacy local
conversation profiles remain compatible, but are not recommended or selected
automatically, and advanced setup only retains or disables them. No default
conversation model is required. Use `/work`, `/demo`, `/help` or an explicit
project command; ambiguous input without an opted-in conversation profile
cannot trigger a provider. Project actions retain separate review and approvals.
Connection inspection is separate from model generation: `./blusil models
status` reads the profiles without probing, and `./blusil models status --probe`
checks explicitly configured localhost endpoints and supported official CLI
login status. `models discover-local --port PORT` reads only the fixed
`127.0.0.1:PORT/v1/models` route; `models connect-local code --port PORT --model ID`
registers a discovered model as a pending specialist connection without
replacing the active model or generating anything.
`models test-local code` sends a fixed synthetic smoke request. An explicitly
registered loopback specialist can also answer text through `models answer-local
code --request "..."` after reviewing the exact payload and typing YES. This
answer-only lane never activates the profile or feeds project/tool execution;
a loopback server may relay externally. The unreleased checkout also has an explicit
Anthropic answer-only path: register a pending profile with `models connect-anthropic code --model ID`,
then use `models answer-anthropic code --request "..."` with exact payload consent. It reads the
specified credential only after consent and sends one bounded answer request; live API interoperability
has not been verified. No default provider activation or project/tool execution is implied.
Generic Codex CLI, Claude Code, and other provider work-execution adapters remain pending; diagnostics
do not establish generation readiness. See [Anthropic answer-only boundaries](docs/anthropic-answer-transport.md).
**Codex Sol** is a separate
code-role choice for project proposals. See [model connections](docs/model-connections.md).
The project policy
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

### Edit one function in a large Python file

Tracked UTF-8 Python files can be up to 1 MiB each within the 8 MiB project budget. This offline example proposes a unique literal replacement within one function. Create an output directory outside the repository first.

```sh
./blusil project edit-plan /path/to/repo --output-dir /existing/output \
  --file calc.py --function Bill.total --request 'Multiply the inputs' \
  --before 'return a+b' --after 'return a*b'
```

Check `changes[].scope` before separately approving the copy with `edit-run`. Trusted tests need separate approval. Omit both `--before` and `--after` to use a configured local model. Keep sensitive text out of command-line arguments.

With one file, `edit-plan` and `parallel-plan` accept `--function name` or `--function Class.method`. For definitions larger than 4 KiB, use `--function Bill.total@230` to select up to 4 KiB around an absolute line number. Requests can name a function in larger files, e.g. `Fix Bill.total in calc.py`. Ambiguous names and out-of-scope edits are rejected. Renaming functions and editing decorators are unsupported.

### Improve one Python function after a test failure

Use `project improve` only on trusted projects. Tests and generated code run without OS isolation.

```sh
./blusil project improve /path/to/repo --output-dir /existing/output \
  --file calc.py --function Bill.total --request 'Correct the calculation using the existing tests' \
  --attempts 2 --approve-copies --trust-project-code
```

The controller runs unittest discovery in `tests/` on an unchanged indexed copy first. If tests already pass, no model is called. On failure, the local code model receives the current function window and up to three failure records with test names, exceptions, frames and available assertions. Review each proposal and type `YES` to authorize its copy and test together. **`--auto-retest` also authorizes execution of generated code without further review.** Use this option only in a trusted isolated environment. Treat model diagnoses as hypotheses and check `history` for measured results.

- Two attempts by default, at most three. Invalid proposals consume attempts. Repeated file contents, suite changes or unverified tests stop the loop. Originals are never automatically replaced.
- For a failed single-function edit tested with this runner, supply `--from-job ID` instead of the root, output, file and function. Completed repairs and automatic chains cannot be extended.
- Use the configured local code model or pass `--qwen-gguf /path/to/model.gguf` for a local Qwen3 Instruct model with `llama-completion` on PATH. Execution and model policies still apply. No external inference is requested.
- Use `project edit-status ID` to recheck each copy and its receipts. Only indexed files are copied. Check missing dependencies and fixtures before attempting a code repair.

### Discover a failing function without specifying a target

```sh
./blusil project improve /path/to/repo --discover --output-dir /existing/output \
  --approve-copies --trust-project-code --attempts 3
```

Omit `--file`, `--function` and `--from-job`. A request is optional. Discovery scans indexed Python implementations, runs unittest discovery under `tests/` on an unchanged copy, then uses structured traceback frames or a direct imported call inside a failed assertion. Ambiguous, unrelated or incomplete failures stop automatic editing. Check `discovery` for coverage and localization, and `history` for outcomes.

- `--probe-strings` exercises simple module-level predicates that explicitly guard string arguments. It adds Unicode cases and requires rejection of previously exceptional inputs on retry. Use it only where this contract is appropriate.
- `--include-local-python` includes non-ignored untracked Python files and top-level Python launchers. Copies omit Git history and native build products. Check skipped tests separately.
- Review each proposal by default. `--auto-retest` executes generated changes without individual confirmation. Use only in a trusted isolated environment. No OS sandbox is provided.

### Codex Sol project proposals

Choose **Codex Sol** in the code step of `./blusil setup` to use it for natural-language project work in the console and `project session`. Task Planner finds candidates locally by keyword. Name the tracked files in your goal to narrow the scope. For a one-off request, use console `/project-parallel <repo> <output>` or run:

```sh
./blusil project parallel-plan /path/to/repo --output-dir /existing/output \
  --file calc.py --file label.py --request 'Multiply in calc.py and update the label in label.py' \
  --independent
```

Use `--independent` only when you know the edits can be proposed in isolation. By default, two files run sequentially. blue-silence defers a pair connected by a detected Python import path through indexed files. Static imports cover only part of the runtime graph. The command accepts one or two tracked files, one exact replacement per file and up to 4 KiB of source per worker. For larger Python files select a function.

Inspect the displayed goal and selected source excerpts and enter **YES** to send them to OpenAI via the official Codex CLI using its existing ChatGPT login. Each worker receives only its own displayed packet. The separate reviewer receives the goal and exact proposed replacements. A malformed or timed-out worker can get one retry on the same packet. Declining stops before any Codex invocation, and resuming a saved job takes you back to local approval. Secret screening covers common patterns. Inspect the preview for credentials, private data and confidential content before approving it.

**Unreleased contract-aware review:** add `--review-contracts` with explicit `--function NAME` or
one `--file-function PATH=NAME` per selected file. Each complete top-level Python function must
have a docstring and fit the existing bounded worker scope. The independent reviewer receives
the exact signature/docstring prefixes already visible in the approved worker previews, plus the
goal and proposed diff. No unrelated source is sent. Missing, partial or oversized contracts fail
closed before transfer. Rejected contract-aware reviews may include a fixed reason code and an
affected selected path; they never authorize or retain a usable rejected patch. See
[contract review scope](docs/extensions-quickstart.md#optional-contract-aware-review).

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

## Planned / remaining features

This roadmap distinguishes **partially implemented capabilities** from **not yet implemented capabilities**. It is not a claim that the items below are available in the current release. Features under development are tested in isolated candidates before adoption.

### Partial implementation — expand existing capabilities

| Current building block | Remaining work |
|---|---|
| Scoped project inspection | Multi-language parsing, dynamic dependencies and richer build/configuration context |
| Task cards and execution planning | Dynamic decomposition, dependency-aware re-planning and task-level budgets |
| Bounded parallel dispatch and DAG scheduling | Dynamic 3–8 worker assignment, dependency-aware execution and conflict handling for larger projects |
| Bounded repair and evidence-based retries | Classify failures, selectively re-run affected tasks and preserve independent successful work |
| Model selection and bounded escalation | Policy-driven selection by task, capability, risk and budget; safe provider/model switching |
| Independent review and execution receipts | Improve false-pass/false-reject and insufficient-information handling; preserve evidence through recovery |
| Verified state and project history | Retrieval and re-use of validated project knowledge, with provenance and invalidation |
| Scoped commands, copies and child-process control | Verified OS isolation, resource limits and fail-closed handling of untrusted execution |
| CLI, tool and testing integrations | Broader build/debug/test tools, multi-file workflows and interactive steering |
| Optional native components | Expand the verified native scheduling boundary without changing higher-level approval contracts |

### Not yet implemented as a complete execution path

- General autonomous development loop: plan, edit, build, debug, verify and repair across larger projects.
- Dynamic multi-agent graph assignment, conflict management and selective re-execution beyond bounded independent tasks.
- General multi-language project intelligence and extensible worker/tool plugins.
- Actual OS-level sandboxing for untrusted code; scoped local execution is not a sandbox.
- Optional external runtime integration through a narrow public interface, without making an external runtime mandatory.

**Validation is separate from implementation.** Fair, same-model Terminal-Bench comparisons, actual token/cost efficiency, and larger real-project success rates will be published only after reproducible measurements. No unmeasured performance claim belongs in this roadmap.

## Validation and limitations

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

Historical local validation (December 27, 2026) after adding the opt-in Codex Sol project workflow: **391 tests passed** (Python 3.15.2), and Ruff passed. On December 27, 2026, a disposable real CLI project run used two distinct actual Sol workers (3.71 seconds of observed subprocess overlap), a third independent Sol review (PASS), and three passing trusted unittest tests. The source snapshot and test files were unchanged. A separate Korean natural-language project session demonstrated 4.18 seconds of worker overlap and paused without writing before exact approval. These are bounded local demonstrations, not a production reliability or OS-isolation claim. See live [GitHub Actions](https://github.com/pullyo/blue-silence/actions) for each OS/Python matrix status; [historical CI and PTY evidence](docs/ci-validation.md) is recorded separately. A passed synthetic test is not proof of universal agent reliability.

**Rust migration, phase 1:** The optional native scheduler is now built and connected to real Codex Sol parallel project work. Historical phase-1 local validation (December 27, 2026): 407 Python tests, 2 Rust executable tests, 3.808 seconds of actual two-worker overlap, distinct independent review, and three passing copy tests. See [native build, protocol and remaining scope](docs/rust-migration.md).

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

Explicitly register a local SKILL.md with task and keyword metadata; the local agent selects matching guidance, and the interactive Task Planner review binds the same version to its edit plan. Reviewed verified first-party text-tool uses can be recalled as bounded advisory evidence only. No scripts are executed from skills, and no automatic permission is granted. [Skill commands and limitations](docs/tool-skill-mcp.md#7-registered-skill-lifecycle-and-project-integration).

## License

Licensed under the [Apache License 2.0](LICENSE). Commercial use, modification and redistribution are permitted subject to the license terms. See [NOTICE](NOTICE) for attribution.
