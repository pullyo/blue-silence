# Project copy inventory (v2)

The original worktree is never modified. Project maps, search, excerpts, and
model proposals use only eligible ordinary UTF-8 source files; raw copy-only
support files are not model context or model write scope.

Copy verification admits a separate, narrow tracked support inventory:
- extensionless UTF-8 shebang launchers;
- conventional root LICENSE, COPYING, NOTICE, MANIFEST.in and Cargo.lock files;
- GIF, PNG and JPEG runtime assets under an `assets/` path component,
  with matching format signatures.

Tracked entry modes must be regular Git files (100644/100755), and every path
component is opened without following symlinks. Hidden components, heuristic
credential-like path names, unknown types, nonregular entries, unsafe text,
oversized files and files beyond aggregate budgets are excluded. No new
untracked support can be admitted. The older explicit discovery-only
`--include-local-python` option retains its narrow local Python/shebang behavior.

Inventory limits remain 4,096 tracked names, 512 copied files and 8 MiB total
copied bytes, prioritized to source before support, with 1 MiB per Python source or 128 KiB per other file. Valid
unassigned Unicode scalars in Python text are permitted; controls and format
characters are not. Asset signatures are a bounded classification, not proof
that an image is well formed or safe to render. Credential-path filtering is
heuristic, not a guarantee that a tracked file contains no sensitive data.

The manifest binds the content hash and exact owner-only copy mode (0600 or
0700) of every admitted file. Executable Git index entries retain the
owner-executable bit; explicitly opted-in untracked discovery shebang behavior is retained; tracked non-executable launchers stay non-executable. Any
observed source or copy content, membership, source executable bits, executable selection or artifact
mode change invalidates the relevant seal. Pre-v2 plans and test receipts are
not silently upgraded: their old inventory digest cannot authorize a v2 copy;
start a fresh job.

Coverage includes indexed count, copy-only count, total copied bytes and
aggregated omission reasons. Omission of any tracked Python module under
`tests/` blocks test execution with INCOMPLETE_TEST_INVENTORY rather than
reporting a partial suite as passed. Omitted file names or raw private contents are not
added to model packets. Omitted files remain unavailable to tests. This is not
a complete Git checkout: no .git, hidden configuration, arbitrary assets,
submodules, untracked data, dependencies or generated files are copied by
default. Tests that need those resources may still fail; do not use that result
as evidence of a source-code defect. Trusted test execution is not an OS
sandbox.
