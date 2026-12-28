# Read-only workbench

For an existing, committed local state directory, run:

```sh
./blusil --state /path/to/state workbench
./blusil --state /path/to/state workbench job-id
```

The terminal overview lists stored synthetic, document, agent, project-copy
and MCP job records, their recorded status, allowlisted failure codes and
approval requirements/expiry where applicable. Synthetic cards report
prepared/not-prepared and attempt counts; document cards and agent steps
report stored status. Resource paths, request text, receipts, approval
credentials and arbitrary exception messages are omitted.

This is a committed-state snapshot, not a live dashboard: it reuses the
existing handoff shared state lock and immutable SQLite read-only connection.
It refuses an active controller or a nonempty WAL rather than returning
potentially stale committed status. Missing state is never initialized.
Malformed or unsupported state is rejected; absent record types are
explicitly reported. Up to 200 jobs are rendered; select an ID for larger
collections.

A recorded successful status is not fresh artifact verification. A recorded
approval is not permission to run and may be stale. In-flight records do
not demonstrate a currently running process. Native scheduler tickets
are process-local, not stored per-ticket in SQLite; project-copy records
therefore expose job status only. Workbench starts no subprocess, model,
worker, network call, approval, or workflow. Use the appropriate controller
command separately for actual validation or state changes.
