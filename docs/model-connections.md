# Model connection profiles and explicit specialist answers

Use `blusil setup` to select optional model profiles. Choose Codex project work or the model-free mock demo directly after language selection; no local model pages are required. `setup --advanced` is optional. Existing explicitly configured legacy local chat remains compatible; no new legacy chat profile is suggested. No local model, login or credential is necessary for the mock demo. Neither connection inspection nor a discovered model grants permission to send a work request.

```sh
blusil models status
blusil models status --probe
blusil models discover-local --port 8000
blusil models connect-local code --port 8000 --model LOCAL_MODEL_ID
blusil models test-local code
```

Replace the port and identifier with the ones from the local engine. The connection command can also select `chat`, `document` or `reasoning`. It saves a separate pending connection for that
specialist after the exact ID is observed on the explicit loopback endpoint.
The active model remains unchanged; status displays pending profiles separately. A concurrent settings change causes the registration or setup save to
fail rather than overwrite that change, including the first setup. Reopening setup preserves registered pending connections. The active role is never replaced by this command. The pending chat profile supports only explicit `models answer-local chat --request TEXT` after exact consent; it is not an automatic intent classifier. Registration itself never downloads, starts, or queries a model for completion. The separately requested `test-local` command first checks the exact pending model ID, then posts one fixed synthetic token-only request to `127.0.0.1`. It accepts only the selected model, one complete assistant response and the expected marker. It does not send user prompts or project files, store responses, activate a specialist, or confer execution authority. A successful result verifies only this one request; the profile remains pending an inference adapter and status does not persist a success claim.

## Request a text-only local specialist answer

After registering the exact local endpoint and model, try a no-transfer preview.
Never put secrets in `--request`: command-line text can be exposed in shell
history and process arguments even before BluSil shows the transfer preview.

```sh
printf 'NO\n' | blusil models answer-local code --request 'Explain a binary search algorithm.'
```

`CANCELLED` means no request was sent (not even model discovery). For a real
answer, use the command without piping `NO`, inspect the exact destination,
model, role and complete text payload, then type **YES** only if the data can be
sent to that endpoint:

```sh
blusil models answer-local code --request 'Explain a binary search algorithm.'
```

`document` and `reasoning` are also available if their pending local profiles
have been registered. This is **answer-only**, not a project executor or an
active tool-selection adapter. The request consists of a fixed answer-only
system message and the explicitly supplied text. It includes no automatically
loaded project files, prior results, skills, memory, API keys, or shell tools.
Legacy chat, existing active profiles and pending registration stay unchanged;
ordinary `agent` and `project` inference paths do not start using the endpoint.
There is no model install, credential prompt or fallback. A loopback endpoint
may itself relay to a remote or paid service; BluSil cannot guarantee that the
server is offline, so review the request before consenting and never enter secrets.

The approval covers one model-list preflight (`GET /v1/models`) and at most one
fixed `POST /v1/chat/completions` to the registered numeric `127.0.0.1` port.
Only the exact registered model ID is accepted. The explicit user request is
limited to 1,500 UTF-8 bytes, the serialized payload to 8,000 bytes, with up to
768 requested output tokens. The POST has a 90-second total deadline, including
connection and body read, a 64 KiB response cap, and an 8,192-byte answer cap.
Redirects, proxy routing, encoded or incomplete bodies, conflicting framing,
invalid JSON, wrong model identity, tool activity and unfinished answers fail
closed. Model-list preflight uses the same strict framing and UTF-8 JSON rules;
legacy discovery and synthetic probes may omit Content-Type, but a declared
non-JSON type is rejected. A valid chunked or close-delimited JSON response can
complete within the size and time bounds. At checks after consent, after model
listing and after the request, an observed settings change withholds the answer
(and prevents a POST when detected before it). These comparisons do not detect a
settings change that is restored between checks. No retries or alternate
providers are used.

`COMPLETED_ANSWER` means one complete text response passed the transport checks,
not that the answer is factually correct or that anything was executed or verified.
The CLI prints the answer as `untrusted_model_text`, `execution_authority: false`,
with a receipt containing only profile metadata, a locally generated invocation
ID, request/response/output SHA-256 hashes, monotonic timings and valid reported
usage (or `null` if unavailable). It does not persist the text or receipt into
settings or job history. The receipt is not a provider-signed attestation.
`generation_verified` remains false for this result because the explicit
synthetic generation smoke and pending-profile status are separate. A failure
returns no answer or success receipt, and the CLI exits with code 2.

The implementation is exercised with a synthetic local HTTP test server. This
is not proof that any particular real model runtime implements this contract.
Generic remote API, Claude Code and Gemini adapters are still pending. The next
step is a provider-specific transport contract for scoped, independently reviewed
project proposals with separate explicit transfer consent, copy approval and
trusted test approval; the answer-only lane does not grant those capabilities.

| Profile | Static status | Explicit `--probe` |
| --- | --- | --- |
| Existing legacy local conversation | model files, configured Python path, installed oMLX executable | parses local model/tokenizer metadata, no model load |
| Local MLX specialist | model files and configured Python executable | no generation; Python package dependencies are not verified |
| Codex Sol | configured binary matches installed command | existing bounded login-status and required-feature preflight; no `exec` |
| Generic Codex CLI | configured binary matches installed command | official `codex login status`; recognizes exact local ChatGPT status only |
| Claude CLI | matching installed path | authentication remains unverified until a supported locally verified status check is available |
| Generic API | environment variable **name presence** only | no remote request; key validity and adapter remain unverified |
| Loopback specialist | configured numeric port and exact model ID | one bounded `GET /v1/models` on 127.0.0.1 |

Availability, authentication, connection and inference adapter are separate
fields. `LOCAL_AUTH_CHECKED` means the official CLI reported locally signed-in
status, not a remote credential/model test; `LOCAL_CONNECTED` means an exact
model ID was returned by the loopback endpoint, not that inference is usable.
`PENDING` adapters cannot automatically dispatch a work request. Only the
explicit `test-local`, `answer-local`, and `project model-plan` loopback
commands make bounded requests after the documented consent steps. No automatic API fallback, provider switching,
login/refresh request, or token collection is introduced. A matching PATH executable is a local
installation check, not an attestation of executable provenance.

The loopback probe has an explicit numeric port, fixed host/path, bounded
response/time, complete HTTP body checks, strict JSON and ID parsing, and no proxies, redirect following,
auth headers or generated prompt. Unrecognized auth output and unavailable,
authenticated, malformed or redirected local endpoints remain unverified;
no raw CLI auth or endpoint response body is printed.

The explicit generation smoke is bounded to 15 seconds (after connection listing), 32 requested tokens and 64 KiB response. HTTP redirects, incomplete/oversized or encoded response bodies, unexpected model or finish identities, tool calls, invalid content and concurrent profile changes cannot pass. Test server results do not establish real-provider readiness.


## Bounded project proposal (local endpoint)

After registering the pending `code` loopback profile, request one literal edit
inside a single explicitly selected tracked Python function. For example, in a
synthetic Git project with a `calc.py` function named `total`:

```sh
blusil project model-plan ./fixture --output-dir ./copies --file calc.py \
  --function total --request 'Make total multiply its two arguments'
```

Choose an existing output directory outside the original Git project. The first
exact JSON preview contains the goal, relative path, selected function/window,
and source (at most 4 KiB); a second preview contains the candidate hash and
proposed diff. Each distinct `YES` permits only one local model-list preflight
and at most one generation request to the displayed registered endpoint. No
retry, fallback, credentials, other workspace files, skills or memory are sent.
Each request is limited to 8,000 serialized bytes; oversized input is blocked.
The endpoint may itself relay data to a remote or paid service. Check both
previews carefully; argument text may appear in shell history or process
arguments, and credential detection is only heuristic. Accepted goal/diff are
stored in the normal local project job plan; receipts store metadata and hashes.

The same model's separate review request is not independent model verification
or proof of correctness. A passing candidate is only `WAITING_APPROVAL`, not an
edit or test result. The existing `project edit-run ID --approval TOKEN` creates
a verified copy, and `project test-run ID --approval TEST_TOKEN --trust-project-code`
is a separate explicit execution decision with actual test evidence. Tests are
not OS-sandboxed. Original files are never written. Decline, changed observed
settings/source, malformed responses, tool activity, mismatched review hash or
failed review block the request. No live model interoperability is asserted by
mock fixture tests. Multi-file scheduling, repair, alternate review provider,
hosted API and generic provider execution are deferred. Existing Codex
`parallel-plan` receipts and policy are unchanged.

A separate local job-lane ledger binds the original plan and proposal proof hashes.
Removing the proposal marker or resealing altered plan data cannot silently change
the lane while the ledger remains intact. This checks local consistency, not
provider attestation or protection against an attacker controlling the entire database.

## Explicit Codex code-model selection

The installed Codex CLI is not proof of authentication, account model access, or a
successful project request. The currently implemented Codex project proof binds
both proposal and review to `gpt-6.2-sol` (other coding model IDs are not supported
by this lane). Preview the exact installed absolute path and model:

```sh
blusil models connect-codex --executable "$(command -v codex)" --model gpt-6.2-sol
```

Add `--activate` only to select this active **code** profile. This does not send
a model request, log in, change project policy, or grant execution permission.
Existing legacy Codex Sol settings remain compatible; non-Codex or missing
profiles and nonmatching executable paths cannot silently fall back to PATH.

`blusil models status` is offline; `--probe` explicitly checks supported login
status or local discovery. `ADAPTER_SUPPORTED_ACCOUNT_UNVERIFIED` means the
adapter supports this specified model, not that the account has access.
`ADVERTISED_GENERATION_UNVERIFIED` means a local endpoint lists the model, not
that generation succeeded. A verified proposal/test receipt is job-specific;
status never infers execution success from a login or advertised model.
Claude CLI is pending, Anthropic API answer-only, local loopback answer-only
(and one explicitly scoped code proposal lane); none is an automatic fallback.

To add a new Codex model ID, first extend the model-bound consent, worker/review
receipt and sealed historical proof validation together, explicitly test the
account capability under a separate approved diagnostic, and publish compatibility
tests. Do not replace an unavailable model with another one automatically.
