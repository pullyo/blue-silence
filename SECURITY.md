# Security reports

blue-silence is an early-stage prototype, not a verified OS sandbox. Do not execute untrusted project code, give the harness unreviewed private files, or assume its approvals replace operating-system permissions.

## Reporting a vulnerability

If GitHub private vulnerability reporting is enabled, use the repository's Security tab and its **Report a vulnerability** option. If the option is unavailable, open a public issue asking the maintainers for a private reporting channel; include no vulnerability details, exploit code or private information in that issue.

In a private report, provide the affected revision, a minimal synthetic reproduction, expected and observed behavior and its impact. Redact credentials and tokens, conversation history, model data, local paths or unrelated user information. Never attach actual secret values or raw approval/transport records. If a real credential is exposed, revoke it immediately using the provider's official account controls.

## Scope

Reports concerning approval or authorization bypass, unintended writes or execution, evidence/receipt integrity, isolation assumptions, and unauthorized data transfer are especially useful. No response SLA or production security guarantee is claimed while the project remains a prototype.
