# Intermediate checkpoint

A synthetic job may stop at a committed batch boundary. Freeze its tree and
record a fixed local verifier receipt for each completed card, binding the
receipt to the contract, attempt, and immutable snapshot. A separate process
checks the trusted local SQLite record and artifact read-only, then reports
verified and remaining card IDs. It never executes changed files.

Keep the existing final handoff intact. Extending final handoff would blur
partial versus final verification; importing an untrusted JSON assertion or
running the remaining work in a new process is out of scope. The first slice
uses one local trusted state directory, no new libraries, no model, no network,
and does not claim execution authority or OS sandboxing.
