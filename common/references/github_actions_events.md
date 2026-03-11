# GitHub Actions Events (Quick Notes)

This is a concise reference for interpreting workflow triggers in these skills.

- `pull_request`: runs on PR activity for the base repository; subject to branch/path filters and `types`.
- `pull_request_target`: runs in the context of the base repository and can access secrets; filters still apply.
- `issues`: runs on issue activity; use `types` like `opened`, `edited`, `closed`.
- `issue_comment`: runs on issue/PR comments; use `types` like `created`.
- `push`: runs on pushes to branches/tags; filters by `branches`, `branches-ignore`, `paths`, `paths-ignore`.
- `workflow_dispatch`: manual trigger; inputs defined under `on.workflow_dispatch.inputs`.

Common filter semantics:
- `branches` / `branches-ignore`: match on the Git ref name (no `refs/heads/` prefix).
- `paths` / `paths-ignore`: match files changed; pattern uses gitignore-like syntax.
- `types`: event activity filters; missing `types` means all activities.

Use `TriggerPlan` to spell out expected event, types, branches, and paths.
