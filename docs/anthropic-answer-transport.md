# Anthropic direct API answer-only prototype

This module implements a narrow, provider-specific transport in addition to
the independent loopback answer lane. It is not the Claude Code subscription
adapter, a project worker, a verifier, or a universal model interface. It is
exposed by explicit CLI commands and a pending configuration only; it is not
tested against a live provider.

- Exactly one POST to the official HTTPS Messages endpoint,
  `https://api.anthropic.com:443/v1/messages`. API version `2026-10-21`.
- The typed request holds the explicit native model ID, specialist role,
  language and one user-provided text request. No project files, previous
  messages, skills, memory, tool definitions or provider-side containers.
- One actual user approval must show destination, model, credential variable
  name, version, and exact payload plus the external data/billing notice.
  Only after explicit YES may the controller resolve the credential. The module supplies a confirmation callback interface; a callback hard-coded
  to return YES is not user approval. The CLI requires an interactive stdin and
  stderr terminal to show the exact JSON and receive YES on every invocation;
  piped/noninteractive input is cancelled before credential resolution or
  network access. The TTY and literal YES represent trusted caller-supplied
  authorization, not proof of human identity; an automation controlling a TTY
  can still send input and must not fabricate consent. The CLI rechecks settings
  after consent, before and
  after resolving the key, and before returning the answer. These are
  snapshot comparisons, not a lock across the network request; they cannot
  detect every concurrent ABA edit or undo a request already sent.
- Only `ANTHROPIC_API_KEY` is the approved credential variable name. The
  prototype deliberately accepts the native developer API-key prefix
  `sk-ant-api<two digits>-` with bounded ASCII characters (it rejects
  unknown formats; future formats require review). No OAuth harvesting,
  subscription login, credential discovery, .env loading, arbitrary secret
  variable, key logging, or key persistence. The secret resolver is injected
  by the trusted controller (CLI resolves only the named environment value after consent);
  keys must never enter request text or argv.
- Fixed numeric public-address connection selected by bounded DNS lookup,
  IPv6 site-local, scoped, mapped, transition and NAT64 forms rejected;
  normal public unicast IPv6 remains supported. TLS hostname/SNI and certificate verification using the
  Python/platform trusted CA configuration, TLS 1.2 or newer. No proxy
  handler, base URL override, automatic redirect, retry, alternate provider,
  or model fallback. A system trust-store compromise is outside this
  boundary; this is not certificate pinning or an operating-system sandbox.
- 8000 request bytes, 65536 response bytes, 8192 answer bytes, max 768 output
  tokens, 90-second overall I/O deadline including DNS/TCP/TLS and response.
  These are transport limits, **not** a monetary budget cap. Provider
  retention, rate limits, billing and model entitlement apply. A caller-side
  timeout cannot guarantee cancellation or prevent billing.
- Requests use `system`, one user message, model, max_tokens and stream=false.
  Sampling parameters are omitted because newer Anthropic models/API
  versions reject them. Pre-4.6 moving aliases are rejected; exact response
  model ID must match request. Availability/entitlement is unverified until
  explicit live testing. Model IDs and key format are fail-closed.
- Accept only complete assistant text blocks from a structurally valid
  end_turn response, with no tool activity, nonzero server-tool counters,
  citation objects, containers, incomplete generation or extra block fields.
  Provider-reported usage counts and content are not independently verified.
  The parser is intentionally a selected response schema: unknown top-level or usage fields,
  non-null diagnostics and unfamiliar nested metadata fail closed pending review.
  Any returned text is untrusted (not an instruction to execute). Receipts
  contain hashes, times and usage metadata, not raw messages or keys.
- Authentication failures, malformed responses, non-success status and
  timeouts fail closed without displaying provider error bodies or retrying.

## Explicit CLI path (offline registration, metered generation by approval)

Run the normal Blue Silence setup first. Register a pending specialist model,
using its actual canonical ID from Anthropic, without contacting the provider:

```sh
blusil models connect-anthropic code --model claude-sonnet-4-6
blusil models status
```

This registers the selected ID even if unavailable; status is not a live login
or provider check. A role has one pending connection at a time. Registration
replaces that role's previous pending connection, not its active model. Legacy chat's
chat role, automatic routing and network defaults are unchanged. Legacy loopback
pending rows are supported separately.

Once the owner has securely provisioned the developer API credential in their
environment and authorized its use, explicitly request an answer:

```sh
blusil models answer-anthropic code --request "Explain this synthetic example."
```

Read the exact preview and type YES only if this external, potentially billable
transfer is intended. The command retrieves no credential and sends nothing on
decline. Missing/invalid credentials result in AUTH_REQUIRED; changed settings
result in STALE_PROFILE. A successful answer is labelled COMPLETED_ANSWER,
untrusted_model_text, and execution_authority=false. No output project file is
created. Use `--state` before `models` if a nondefault state is needed.

## Validation scope

Synthetic mocked transport and parser fixtures only. No actual API key
inspection, real provider request, subscription use, or external data/cost
authorization has taken place. The transport uses the Python standard
library and the already-reviewed bounded JSON helpers from the local
answer lane. The CLI path is covered by synthetic tests; user-controlled credential provisioning,
actual consent, live interoperability and external usage charges remain separate gates.

Primary official references:
[Messages API](https://platform.claude.com/docs/en/api/messages/create),
[Messages usage](https://platform.claude.com/docs/en/build-with-claude/working-with-messages),
[API keys](https://platform.claude.com/docs/en/manage-claude/api-keys),
[model IDs](https://platform.claude.com/docs/en/about-claude/models/model-ids-and-versions).
