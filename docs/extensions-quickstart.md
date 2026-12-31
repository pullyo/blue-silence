# Extension quickstart

Blue Silence (BluSil) is a controller for selected local work, not a universal plugin host. A skill is guidance data, a tool has a registered schema, and an execution adapter is a separate capability. None of these grants permission to run a command or send a file.

## What works today

| Extension | Current support | What it does not do |
| --- | --- | --- |
| Local `SKILL.md` | Explicit registration, task and keyword selection, immutable revisions and approval-binding | Execute included scripts, resolve referenced files, install packages or load another application's plugin |
| Built-in tools and local MCP | Registered tool calls; bounded local stdio MCP bridge with explicit trust for an external installed server | Arbitrary shell execution, automatic discovery, remote HTTP, OAuth or unrestricted network access |
| Official Codex CLI | **Codex Sol**, a dedicated external project-proposal adapter with per-request transfer consent | Import the user's normal Codex skills, execute its shell tools, or run general chat through the generic Codex profile |
| Claude Code | A recorded CLI profile, marked `pending-adapter` | Launch Claude, transfer requests or execute Claude tools through BluSil |
| API provider | A recorded provider and environment-variable name, marked `pending-adapter` | API requests, credential storage or automatic paid fallback |

Existing Codex or Claude skill files can be reviewed and imported as bounded SKILL.md text if they fit the parser; BluSil does not scan or install their skill directories, commands or hooks.

Provider support is intentionally narrow. The generic Codex CLI profile is also `pending-adapter`; select **Codex Sol** for the implemented coding proposal path.

## 1. Try an existing skill with disposable state

Run these commands from the repository. They do not use or modify the default `.owner-chef-state`, user model settings, or provider credentials.

```sh
work="$(mktemp -d)"
state="$work/state"

./blusil --state "$state" skills list
./blusil --state "$state" skills inspect examples/skills/text-check/SKILL.md
./blusil --state "$state" skills register examples/skills/text-check/SKILL.md \
  --task text --keyword '글자 수' --keyword 'SHA-256'
./blusil --state "$state" skills select --task text \
  --request '"한글 test"의 글자 수를 계산해 줘'
./blusil --state "$state" skills show text-check
```

Expected selection: `text-check`, revision `1`, origin `registered`, task `text`, and `execution_authority: false`. The response contains the snapshot SHA-256. This is a preview, not an executed task.

A different task or unmatched request does not select this text skill:

```sh
./blusil --state "$state" skills select --task file --request '글자 수 계산'
```

Expected: `"skill": null`.

The registered file is an ordinary UTF-8 `SKILL.md` with a maximum size of 4,096 bytes. It must contain simple single-line `name` and `description` front matter and a nonempty body. Inspect third-party instructions before importing a copy. Names have a lowercase ASCII letter followed by up to 63 lowercase letters, digits or hyphens. There are four task categories (`text`, `file`, `document`, `project`) and one to eight keywords (at most 80 UTF-8 bytes each). The lexical matcher selects at most one skill; ties abstain, and the built-in HWPX skill remains the document fallback where appropriate. Registration is not general YAML parsing, semantic matching, or plugin execution.

## 2. Update or withdraw a skill

Registering the identical file and metadata again returns the same revision. To create a revised snapshot, work on a disposable copy, then explicitly replace it:

```sh
cp examples/skills/text-check/SKILL.md "$work/SKILL.md"
printf '\nOnly count the exact requested string.\n' >> "$work/SKILL.md"
./blusil --state "$state" skills register "$work/SKILL.md" \
  --task text --keyword '글자 수' --keyword 'SHA-256' --replace
./blusil --state "$state" skills versions text-check
./blusil --state "$state" skills disable text-check
./blusil --state "$state" skills select --task text --request '글자 수 계산'
```

Expected: revision `2` with a different hash; both revisions remain listed after disabling, while the selection becomes null. A registered skill is stored as an immutable snapshot, so editing the source file alone does not alter the selected revision. Explicit replacement or disabling invalidates pending plans bound to that revision (`SKILL_CHANGED`); it cannot add files, tools or execution authority to an approved plan. The registry supports up to 32 names and 32 revisions per name.

The local agent includes selected guidance inside its bounded 8,000-byte packet. An independently verified text-tool use with an active registered text skill becomes a candidate for human review. This is not automatic training or permission escalation; only explicitly retained, unexpired verified uses of the same revision can be recalled as bounded advisory evidence.

## 3. Verify the local tool and approval boundary without a model

The following built-in MCP operation is a **separate** tool test; the earlier skill preview does not itself execute a tool. No local inference model, Codex CLI, Claude CLI or paid request is required.

```sh
./blusil --state "$state" mcp list
./blusil --state "$state" mcp plan text.stats --args '{"text":"한글 test"}'
# Review the exact JSON arguments. Copy the ID and approval from the preceding
# response into the command below (replace the placeholders; do not type them literally).
./blusil --state "$state" mcp run JOB_ID --approval APPROVAL_TOKEN
./blusil --state "$state" mcp status JOB_ID
```

Expect `WAITING_APPROVAL` before execution, then 7 characters, 11 UTF-8 bytes and 2 words in the tool result. The direct `mcp run` status is **COMPLETED_UNVERIFIED**, and repeating the consumed approval fails. The status records untrusted output. It does not imply independent verification, even for a built-in call made through this direct MCP command.

To verify registered skill selection **inside the agent** with real first-party text tool calls without an actual model, run the deterministic fixture below. It injects a synthetic model proposal, checks the selected skill and exact arguments, and exercises independently recomputed `VERIFIED` receipts, a consumed approval, a stale revision, and rejection of an unregistered tool.

```sh
PYTHONPATH=tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_skill_workflow.RegisteredSkillTests
```

For ordinary natural-language agent planning with an already configured compatible local model, the separate path is `agent plan --request ...`, `agent run JOB_ID --approval TOKEN`, and `agent status JOB_ID` with the same explicit state. It is not an offline unit-test substitute: the plan may load a local model, so this quickstart does not run it.

### Optional: preview the external local MCP lane

This example uses a second copy of the bundled, reviewed text-server process as the external endpoint, so it does not install or contact a third-party service. The configuration selects only `text.sha256`. It demonstrates the trust and approval boundary, not support for arbitrary external MCP servers.

```sh
python3 -B - "$work/mcp.json" "$PWD" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
server = Path(sys.argv[2]).resolve() / "ownerchef" / "mcp_server.py"
config = {
    "name": "local-text-example",
    "command": str(Path(sys.executable).resolve()),
    "args": ["-I", "-B", str(server)],
    "protocol": "2025-11-25",
    "allow_tools": ["text.sha256"],
}
path.write_text(json.dumps(config), encoding="utf-8")
PY
./blusil --state "$state" mcp list --config "$work/mcp.json" --trust-local-server
./blusil --state "$state" mcp plan text.sha256 --config "$work/mcp.json" \
  --trust-local-server --args '{"text":"abc"}'
# Review the exact planned call, then use the returned ID and approval:
./blusil --state "$state" mcp run JOB_ID --approval APPROVAL_TOKEN --trust-local-server
```

The only exposed tool is `text.sha256`; the result for `abc` is the SHA-256 hex digest `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad`. The direct call still ends in `COMPLETED_UNVERIFIED`. The adapter rechecks the configuration and tool descriptor before executing the approved call, and rejects a changed configuration. Treat an actual third-party executable as code with your local OS permissions: `--trust-local-server` is explicit trust, not sandboxing, and discovery can start the executable before the separate call approval. Review its command, arguments and side effects before using this option.

## 4. Adopt an already installed official CLI

Do not paste API keys, passwords or access tokens into the setup wizard or tool arguments. Manage provider authentication within the official CLI outside BluSil. No CLI is installed or authenticated automatically by this quickstart.

For coding work, the implemented option is **Codex Sol** (`gpt-6.2-sol`). In an isolated setup state, open:

```sh
./blusil --state "$work/setup-state" setup
# After completing the wizard and typing YES to save:
./blusil --state "$work/setup-state" setup --show
```

Choose a language and **Codex project work**. The existing executable path is verified as a local file, not authenticated; supported model `gpt-6.2-sol` and medium reasoning are fixed. Select an explicit Git worktree and existing separate output directory, choose a policy, and save with `YES`. No conversation model or MLX Python is required. The optional advanced settings and explicit [answer-only loopback commands](model-connections.md#request-a-text-only-local-specialist-answer) are separate from project execution. Legacy profiles remain compatible without automatic selection. No natural-language input automatically invokes Codex without an explicit work route.

If using Codex Sol for actual external work, the installed official CLI must report `Logged in using ChatGPT` and support the required disabled-feature and ephemeral/read-only flags. Authentication is checked by BluSil only after explicit external transfer consent; existing login and feature compatibility are not tested by the offline steps here. Provider requests can consume service usage. There is no automatic fallback to an API key or paid adapter.

### From the main shell (unreleased source)

Choose an active code profile in `setup` (Codex Sol or explicitly configured
local MLX). Enter `/work` in `blusil shell`. If the workspace is unset, choose an
existing Git root, a separate existing output directory and execution policy.
Review the workspace and profile, then type YES to select the session without calling a model.
Enter a goal naming the tracked file and function if possible. Confirm scope
planning; Codex's exact external input preview still requires its own YES,
then edit copy and tests each require separate approval. With a local profile,
the goal prompt explicitly authorizes bounded local model context instead.
No automatic fallback to a pending profile or another model is performed.
Use `/back` to return to the main shell, or `/work` again after settings change.
Ordinary text outside the work session never silently chooses a workspace;
explicitly selected legacy local conversation continues to work as before.

### A no-transfer Codex proposal preview

A selected project must be a real local Git worktree. Make a disposable, synthetic worktree instead of pointing at a real private project:

```sh
mkdir -p "$work/repo" "$work/out"
printf 'def total(a, b):\n    return a + b\n' > "$work/repo/calc.py"
git -C "$work/repo" init -q
git -C "$work/repo" add calc.py

printf 'NO\n' | ./blusil --state "$work/state" project parallel-plan "$work/repo" \
  --output-dir "$work/out" --file calc.py --request 'Multiply a and b in calc.py'
```

Expected: `CANCELLED`, with the local transfer preview on stderr and the file unchanged. The synthetic preview requires no real Codex invocation. No commit or push is needed. A plain `NO` (or anything other than exact uppercase `YES`) cancels before transport.

### Select exactly one function in each file

Use `--file-function PATH=NAME[@LINE]` to name a function or qualified `Class.method` in each selected Python file. This also works on larger eligible Python files: each worker receives at most 4 KiB of source from the named function, not the full file. Use `@LINE` (inside the named function) when the definition is too long to fit. Provide exactly one `--file-function` for every `--file`; missing, duplicate, unknown and ambiguous bindings are rejected before transfer consent. Do not combine it with the single-file `--function` option.

Try an independent two-file synthetic preview without transmitting anything:

```sh
pair="$(mktemp -d)"
mkdir -p "$pair/repo" "$pair/out"
printf 'def total(a, b):\n    return a + b\n' > "$pair/repo/calc.py"
printf 'def label_text():\n    return "old"\n' > "$pair/repo/label.py"
git -C "$pair/repo" init -q
git -C "$pair/repo" add calc.py label.py

printf 'NO\n' | ./blusil --state "$pair/state" project parallel-plan "$pair/repo" \
  --output-dir "$pair/out" --file calc.py --file label.py \
  --file-function calc.py=total --file-function label.py=label_text \
  --request 'Multiply in total and return new in label_text' --independent
```

Expected: two separately scoped source previews, `CANCELLED`, unchanged files, no output copy, and no model invocation. A request accepts at most two distinct tracked files, one exact replacement per file, and up to 4 KiB of source per worker (the full eligible small file or selected function window). Two files are sequential by default; use `--independent` only when their requested edits can be proposed independently. A detected import dependency, including through indexed intermediary files, rejects the pair with `CODEX_DEPENDENCY_DEFERRED`; split it into one-file requests. The absence of a static edge does not prove runtime independence.

For actual usage, replace the disposable worktree with an expressly selected project and inspect the local transfer preview. Only type **YES** if the displayed goal and selected source contents are safe to send to OpenAI. The separate reviewer checks exact proposed replacements, scope and candidate hash. A successfully reviewed proposal then requires separate `project edit-run JOB_ID --approval TOKEN` approval; a verified copy requires a different approval for `project test-run JOB_ID --approval TEST_TOKEN --trust-project-code`. The original worktree is preserved. Only test code you trust.

The Codex subprocess uses an empty temporary directory, a fixed text-only model, a read-only request, ephemeral threads, disabled shell tools, plugins, hooks, subagents, external MCP and web search. Its event stream rejects tool calls. It uses the CLI's own existing home for authentication, not a verified OS read sandbox. General shell or provider plugin execution is not authorized by this adapter.

## 5. Next step for an external extension developer

- For reusable text guidance: write a small, reviewed `SKILL.md`, register it explicitly, and test the precise task and keywords.
- For actual local tools: use the bounded local stdio MCP bridge only for an already installed, expressly trusted executable with an allowlisted tool catalog. No shell launcher or inline interpreter code. External server output remains unverified, and the executable may use local OS/network permissions. Trust and execution consent must be obtained separately.
- For another model CLI: implement a distinct adapter with strict argument/environment and event schemas, explicit data-transfer approval, bounded timeout/output, independent verification and failure/receipt tests. Claude Code is the smallest obvious pending model integration, not an implemented execution option.
- Do not try to make SKILL.md scripts execute or silently route unknown tooling into a provider CLI. Preserve current registry and approval bindings.

See [the tool, skill and MCP contract](tool-skill-mcp.md), [the project proposal workflow](../README.md#codex-sol-project-proposals), and the [Korean usage guide](guide.ko.md).

## Verification of this quickstart

In a disposable local state, the commands were checked against the actual implementation: skill registration selected revision 1, identical registration stayed at revision 1, explicit replacement created revision 2, disable preserved the history and stopped selection, and the actual built-in MCP text operation produced the expected 7 characters, 11 bytes, 2 words. A wrong approval and reuse of the correct consumed approval were both rejected. The explicitly trusted bundled text-server fixture also verified the external stdio lane, tool allowlist, expected SHA-256 digest and rejection of a stale configuration. The no-transfer Codex CLI preview and mocked Codex transport tests exercised decline, exact approval, stale scopes and strict provider authentication/event checks. Seventeen selected local tests passed. No real Codex/Claude request, paid model call, provider login, external installation, or user configuration change was performed. This is local/synthetic evidence, not proof of third-party compatibility or OS isolation.


### Optional contract-aware review

Unreleased source-checkout feature; not part of the published v0.1.0 wheel.
Use `--review-contracts` with `--function NAME` for a single explicit file or
exactly one `--file-function PATH=NAME` per selected file. The selected definition
must be a complete, top-level Python function with a docstring and fit the
existing 4 KiB worker source window. Partial line windows, nested functions and
methods are not supported by this option. It fails before transfer consent when
the required contract cannot be extracted; no fallback sends a larger file.

The worker packets and original source scopes are unchanged. The YES preview
explicitly covers a second transfer of the exact already shown signature and
docstring prefixes (maximum 2 KiB each, 4 KiB total) to the separate reviewer,
along with the original goal, exact proposed replacements and candidate hash.
Each prefix is bound to its originating worker input digest; the complete review
packet remains limited to 12 KiB and copy verification re-extracts the prefixes
from the unchanged source. This is not a guarantee of correctness. Copy approval
and separately trusted local unittest execution remain required.

A FAIL may return only the fixed reason codes LOGIC_ERROR, REQUIREMENT_MISMATCH,
SCOPE_CONFLICT, MISSING_CONTEXT, REGRESSION_RISK, SAFETY_RISK or OTHER, plus a
selected affected path or null. Free-form reviewer rationale, unknown codes and
out-of-scope paths are not accepted. No rejected patch is retained for execution.
