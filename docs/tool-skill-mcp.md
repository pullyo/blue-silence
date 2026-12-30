# Registered tools, skills and MCP (v0.1)

The controller owns authorization. A tool descriptor or SKILL.md is never a permission grant. The real document workflow and MCP calls share the existing SQLite database and controller lock, while synthetic jobs continue unchanged.

## 1. Registered tools

`./blusil tools list` shows the five built-in document and file tool schemas. `./blusil tools inspect FILE.hwpx --limit 20` reads bounded untrusted text from a selected file. Real document cards invoke `document.replace` through the same registry; the card intent binds the tool version/schema, exact arguments, and source bytes to SHA-256. The independent document verifier still checks the resulting file. Unknown tools, extra arguments, stale observations, and out-of-scope tool names fail closed. There is no dynamic Python import or shell tool.

## 2. Skills

`./blusil skills list`, `./blusil skills show document`, and `./blusil skills inspect /path/to/SKILL.md` expose bounded guidance. Document requests automatically select the bundled `hwpx-edit` skill. An explicitly selected alternative can be used with:

```sh
./blusil document-job plan original.hwpx --request 'Update the title' --skill-file /path/to/SKILL.md --output-dir ./output
```

The loader accepts UTF-8 SKILL.md (max 4096 bytes), with simple single-line `name` and `description` front matter. The full prompt payload remains at most 8000 UTF-8 bytes. Skill text is untrusted guidance; scripts, references and permission declarations are not executed or loaded automatically. The job records skill name and content hash. Model proposals are still restricted to exact, human-reviewed replacements.

## 3. MCP local stdio

The dependency-free first-party text server provides actual UTF-8 byte/character/word counts and SHA-256. Example:

```sh
./blusil mcp list
./blusil mcp plan text.stats --args '{"text":"한글 test"}'
# Review the plan and use its job ID and approval exactly once:
./blusil mcp run <id> --approval <approval>
./blusil mcp status <id>
```

For an explicitly trusted, already-installed local stdio server, supply a JSON config (no credentials in arguments):

```json
{"name":"local-server","command":"/absolute/path/to/executable","args":["/absolute/path/to/server"],"protocol":"2025-11-25","allow_tools":["approved_tool"]}
```

Use `mcp list --config ./your-mcp.json --trust-local-server` and `mcp plan approved_tool --config ./your-mcp.json --trust-local-server --args '{}'` only after reviewing the executable. The `mcp run` command also requires `--trust-local-server` for an external configuration. The server's configuration and tool descriptor are rechecked against the reviewed call before execution; consumed approvals cannot be retried. Unknown in-flight calls fail closed. The bridge uses JSON-RPC newline stdio, supports `2026-07-28` request metadata or the `2025-11-25` initialization handshake, a ten-second per-message timeout, bounded payloads, and a closed string/integer object schema subset. It rejects paginated tool catalogs, unrequested follow-up input, server-initiated messages and unsupported schemas. Tool results are recorded as **COMPLETED_UNVERIFIED**, not proof of completion or truth. No remote HTTP, OAuth, auto-install, arbitrary model-provided executable, shell/package launcher, inline interpreter code, or independent OS sandbox. External servers run with local OS permissions and may have their own network/filesystem behavior; stripping environment tokens is not isolation.

References: [MCP 2026-07-28 tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), [protocol metadata](https://modelcontextprotocol.io/specification/2026-07-28/basic), [MCP 2025-11-25 tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools).

## 4. Local natural-language agent

Run `./blusil` and type a natural-language request, for example:
`"블루씰 도구"의 글자 수와 SHA-256을 계산해 줘`. The installed local
model selects registered tools and exact arguments, then presents a plan.
Type YES to approve only that plan. For a selected HWPX use
`/agent "source.hwpx" "output-folder"`. `/agent-status JOB_ID` displays
the recorded steps and results. Shell-like `!` input is still rejected.

JSON CLI:

```sh
./blusil agent plan --request 'Count UTF-8 bytes in "hello" and calculate SHA-256'
./blusil agent run JOB_ID --approval TOKEN
./blusil agent status JOB_ID
./blusil agent plan --source source.hwpx --output-dir ./output --request 'Change the title'
```

The model receives an at-most 8000-byte tool/observation payload and is limited
to eight exact calls. A plan is bound to source bytes, tool descriptors, schemas,
arguments, selected skill, and local MCP config. One-time approval is consumed
before execution; steps record intents and receipts in SQLite. Unknown
in-flight work blocks rather than replays. Document edits must be the final
contiguous group; their independently checked child job preserves the original.
The two first-party MCP text operations are independently recomputed by the
agent controller before a VERIFIED result. An external MCP response remains
COMPLETED_UNVERIFIED even if it claims success. For an already installed,
explicitly trusted external local server, add `--mcp-config config.json
--trust-local-server` to plan, and `--trust-local-server` to run. This never
grants OS isolation; no automatic discovery of arbitrary executables.

## Remaining work

A further approved plan can be proposed using `./blusil agent next JOB_ID --request "use the previous result ..."` or `/agent-next JOB_ID` in the console. The previous receipts are rechecked before use, bounded to 2048 UTF-8 bytes, marked untrusted, and bound to the new approval. A chain cannot repeat an exact call, exceed three planning rounds or eight total calls. A new plan cannot run without new approval.

Fully unattended adaptive next-step planning, general JSON Schema and MCP
capabilities, external service authentication, domain-specific external MCP
verifiers, remote transports and general autonomous coding execution are not
implemented. The execution loop uses a bounded approved sequence; it does not
allow a model to invent additional calls after approval. A local MCP server is not evidence that every third-party server works.

### 선택한 HWPX 전체 본문 검색

`./blusil tools search "<파일.hwpx>" "검색어" --limit 5` 는 선택한 파일을
읽기 전용으로 검사한다. 에이전트도 `document.search`를 선택할 수 있다.
첫 8KB 모델 관찰에서 생략된 일반 본문 문단까지 검색한다. 문단 내 연속된
일반 텍스트 구간만 찾으며 다른 문단·표 셀을 연결하지 않는다.
원본 SHA-256, 섹션/문단 위치, 원문 발췌, 반환/생략 건수를 포함하고
8,192 UTF-8 바이트 이하로 제한한다. 구형 HWP, OCR, 복잡한 특수 필드는
이 단계의 범위가 아니다.

`/agent "<파일.hwpx>" "<기존 출력폴더>"`에서 자연어로 검색을 요청하고
승인한다. `/agent-next <작업 ID>`로 결과를 참고하여 편집할 수 있다.
이전 선택 문서(이전 편집이 검증됐다면 그 산출물)와 출력 폴더를 이어 쓰되 관찰 경로/해시가 달라지면 거부하고
새로운 1회성 승인으로만 실행한다. 검색 원문은 신뢰하지 않는 데이터이며
후속 문맥은 기존 2KB 상한을 유지한다. 여러 런을 가로지르는 검색 결과는
직접 편집 대상으로 간주하지 않는다. 검색은 `COMPLETED_READ_ONLY`,
편집은 독립 구조 검수 통과 시에만 `VERIFIED_STRUCTURE`이다.

### General UTF-8 file and code work

The same approval-bound agent supports explicitly selected UTF-8 files (up to
128 KiB): Python, JSON, Markdown, text, CSV, TOML, YAML, JS/TS, HTML and CSS.
Use `/agent "example.py" "./output"` (existing output directory), then describe
the requested change in natural language. For direct read-only search use
`./blusil tools search example.py "keyword"`. The local model receives a bounded
line preview and may select `file.search` or `file.replace`.
The latter requires a unique exact matching fragment, one edit as the final
call, and a fresh approval; it writes a separate new artifact, never changes
the original, and independently checks the exact changed bytes and artifact
digest. Python is compiled without execution; JSON is parsed. Other supported
formats receive only byte-level verification, not semantic or syntax validation.
A follow-up inherits the verified copy and must be approved again. No arbitrary
code execution, multi-file project editing, shell access or runtime test execution
is granted by this adapter.

## 5. Initial setup and model profiles

On the first interactive `./blusil` launch, or when running `./blusil setup`
or `/setup`, choose English (default), Korean, Japanese, Traditional Chinese (Taiwan),
Spanish, French or Brazilian Portuguese before the nine setup pages. This
preference is included in the final confirmed settings; existing older files
without a language remain Korean. Explicit `./blusil shell` bypasses automatic
onboarding. Language support currently covers setup and the startup home screen. The wizard finds models next
to the existing MLX configuration, recommends an installed Saku 4-bit model
for chat and the previously configured model for specialist roles, and also
accepts explicit model paths. The conversation role accepts only Saku release
folders (or disabled); the known Saku vision helper is excluded. No specialist
model is substituted when Saku is absent. Folder names and file presence are
not proof of provenance or runtime compatibility.
Interactive terminals display nine separate pages and restore the prior terminal
screen on save, cancellation or error; redirected streams remain append-only.
Model and permission menus support arrow navigation, scrolling, and Escape to
cancel. Final saving still requires a separately typed YES.
A confirmed setup saves a local owner-only settings file in the selected state;
re-running setup changes the settings only after confirmation. `setup --show`
reads them without running a model. The configured ordinary console uses a
bounded Saku classifier with eight exact categories. It separates conversation
and text-only specialist answers from explicit project, document and registered
tool tasks. A category has no execution authority: user-selected source paths,
exact-call approvals and independent receipts still govern execution. Ambiguous
requests are clarified. Explicit `/agent` and project sessions remain available.
The installed macOS oMLX CLI is used only through a temporary authenticated
loopback server for Saku. Per-request grammar and a separate output check apply
the selected locale's script constraints; explicit prohibited Korean Han output
requests receive deterministic refusals without loading a different model.
The owned session closes before a specialist loads or at console exit. No
unguarded model or paid fallback runs if the local adapter is unavailable.
These constraints are not proof of factuality, complete language identification,
or exact Simplified/Traditional Chinese orthography.

Codex CLI, Claude Code and named API environment variables can be selected for
future adapters. This version records those profiles as pending and refuses
inference through them. Do not enter credentials into the wizard. Use provider
login mechanisms separately. No external network model adapter or automatic paid fallback
is enabled. Existing built-in tools, registered skills and separately trusted
local MCP support retain their explicit approval policies; this wizard does not
configure or sandbox an external MCP server.

The optional project workspace permits `./blusil project session` without paths.
Project policies: approved-copy (separate edit and test approvals), plan-only
(no project copy/test execution), and strong-isolation-pending (also no execution
until a real isolation adapter exists). These checks cover project CLI and
interactive project workflows, not an OS-level boundary or a global tool policy.

## 6. Selected-project natural language session

```sh
./blusil project session /path/to/repo --output-dir /existing/output
```

Select a real local Git worktree and an existing output directory outside it
once. Type a project goal as natural language, not a shell command. Context Retrieval and
Task Planner propose the files and cards, then display a scope review. Exact copy edits
and the trusted fixed unittest run require separate YES confirmations. If the
tests fail, the console displays the bounded failure output and previously
edited files; select only the files to rework by number, or press Enter to stop.
The original goal and verified failed-copy evidence are retained. One additional
clarification is accepted if required, without widening the selected scope.
The repair proposal and its test run both need fresh approval. A second failed
round stops; no work is silently replayed. The original project and previous
copy remain unchanged. This is a bounded human-in-the-loop session, not a
fully autonomous agent, a parallel scheduler, or an OS sandbox. The default
non-project console remains the general tool/chat entry point.

## 7. Registered skill lifecycle and project integration

A skill is an explicitly imported, immutable guidance snapshot in the same
local SQLite state, not an executable plugin. The user chooses a task category
(document, file, text, project) and up to eight keywords. No automatic scanning
of installed skill directories or scripts occurs.

```sh
./blusil skills register examples/skills/text-check/SKILL.md --task text --keyword '글자 수' --keyword 'SHA-256'
./blusil skills list
./blusil skills show text-check
./blusil skills select --task text --request '"한글 test"의 글자 수를 계산해 줘'
./blusil
```

Natural-language agent requests automatically use a matching registered skill.
The bounded lexical matcher selects at most one skill in the task category;
equal highest scores abstain, unrelated skills are omitted, and the built-in
document fallback remains available when no registered skill matches. This is
not semantic model-based skill discovery or multi-skill composition. Registration
supports 32 names and 32 revisions per name; `--replace` explicitly creates a new
revision, `skills versions NAME` lists history, and `skills disable NAME` removes
an active selection without deleting the history. The source file is not changed.
The approved plan binds the skill name, raw content hash, task, keywords and
revision. Inactive or changed registered skills block pending execution.

Project Task Planner receives selected guidance inside the same 8,000-byte model budget.
The interactive `/project-plan` path carries the reviewed skill binding into the
exact edit proposal; no skill may add a file or approve a tool. The CLI project
edit-plan independently selects a currently active skill and displays its
binding for its own review. Copy verification and the separately approved fixed
trusted unittest run remain distinct. Real project parallel card scheduling
and unattended selective repair are not implemented. A failed project test can now be followed by one bounded
human-selected repair proposal:

```sh
./blusil project repair-plan FAILED_JOB_ID --file calc.py --request 'Fix the failed calculation'
# Review the exact new edit and approve it once:
./blusil project edit-run REPAIR_JOB_ID --approval TOKEN
# Review the new copy and separately approve the fixed unittest command:
./blusil project test-run REPAIR_JOB_ID --approval TEST_TOKEN --trust-project-code
```

Console: `/project-repair FAILED_JOB_ID calc.py`. The tool uses the previously
verified copied files and a bounded untrusted excerpt of the test failure;
the original Git worktree and failed copy remain unchanged. Only previously
edited, explicitly selected paths can be repaired. Unselected edits carry
over unchanged; the controller rechecks the parent copy, source snapshot,
plan and receipt hashes before proposing, creating the next copy, and testing.
The parent has at most one repair child; a failed child cannot recurse. The
new copy and its fixed unittest execution both require fresh approvals, and
test failure never grants new authority or proves a particular file is at
fault.

### Verified skill-use memory (first-party text tools only)

```sh
./blusil skills evidence text-check
./blusil skills review AGENT_JOB_ID --decision keep
```

Only a completed, independently recomputed first-party text.stats/text.sha256
agent job with a registered text skill becomes a memory candidate. The original
sealed plan and receipt hashes are rechecked and the results recomputed on
recall. The candidate is pending until an explicit KEEP decision; DEFER and
DROP decisions are also retained. KEEP expires after 30 days, and a disabled or
changed revision cannot be recalled. At most three reviewed verified uses of
that exact revision are summarized as advisory evidence in a later tool plan.
No raw logs or free-form model claims are injected. A verified use is evidence
of an outcome, **not** causal proof that the skill improved model performance.
Project/test memory, automatic skill promotion and general learning are not
implemented. This narrow lane does not alter the synthetic Verified Memory
invariants or grant execution authority.
