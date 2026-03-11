# Git Ref Rules (Branch Names)

This is a short guide for safe branch naming in these skills.

- Avoid spaces and ASCII control characters.
- Do not end with `.lock` and do not contain `..`.
- Do not start with `-` or contain `~`, `^`, `:`, `?`, `*`, `[`, `\`.
- Do not contain `@{` or end with `.`.
- Prefer lowercase with dashes, e.g. `attempt-20240101-abc123`.

If a requested branch name is invalid, the harness will sanitize it and warn.
