# Model connection profiles and explicit generation preflight

Use `blusil setup` to select Saku and specialist profiles first. Existing
settings remain compatible; the chat role is fixed to a selected local Saku
release or disabled. Neither connection inspection nor a discovered model
grants permission to send a work request.

```sh
blusil models status
blusil models status --probe
blusil models discover-local --port 8000
blusil models connect-local code --port 8000 --model LOCAL_MODEL_ID
blusil models test-local code
```

Replace the port and identifier with the ones from the local engine. The
last command can also select `document` or `reasoning`. It saves a separate pending connection for that
specialist after the exact ID is observed on the explicit loopback endpoint.
The active model remains unchanged; status displays pending profiles separately. A concurrent settings change causes the registration or setup save to
fail rather than overwrite that change, including the first setup. Reopening setup preserves registered pending connections. The Saku role cannot be replaced
through this command. Registration itself never downloads, starts, or queries a model for completion. The separately requested `test-local` command first checks the exact pending model ID, then posts one fixed synthetic token-only request to `127.0.0.1`. It accepts only the selected model, one complete assistant response and the expected marker. It does not send user prompts or project files, store responses, activate a specialist, or confer execution authority. A successful result verifies only this one request; the profile remains pending an inference adapter and status does not persist a success claim.

| Profile | Static status | Explicit `--probe` |
| --- | --- | --- |
| Local Saku | model files, configured Python path, installed oMLX executable | parses local model/tokenizer metadata, no model load |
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
`PENDING` adapters cannot dispatch a generation request. No automatic API
fallback, provider switching, login/refresh request, token collection, or
external paid request is introduced. A matching PATH executable is a local
installation check, not an attestation of executable provenance.

The loopback probe has an explicit numeric port, fixed host/path, bounded
response/time, complete HTTP body checks, strict JSON and ID parsing, and no proxies, redirect following,
auth headers or generated prompt. Unrecognized auth output and unavailable,
authenticated, malformed or redirected local endpoints remain unverified;
no raw CLI auth or endpoint response body is printed.

The explicit generation smoke is bounded to 15 seconds (after connection listing), 32 requested tokens and 64 KiB response. HTTP redirects, incomplete/oversized or encoded response bodies, unexpected model or finish identities, tool calls, invalid content and concurrent profile changes cannot pass. Test server results do not establish real-provider readiness.
