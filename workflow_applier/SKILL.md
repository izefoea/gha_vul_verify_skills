# workflow_applier

## Purpose
- Apply a minimized workflow YAML back into the victim fork repository to enable faster/portable dynamic testing.
- Enforce hard guards: do not relax triggers (`on` + filters), permissions, or gating checks; keep workflow name and file path stable.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).
- Optional HTTP debug: set `PALADIN_SKILLS_HTTP_DEBUG=1` to log GitHub API request/response metadata (never logs tokens).

## Input
- target_repo: `{owner, repo}` (victim fork)
- victim_account: `{ owner, token_env }`
- workflow_path: string (must match original path, e.g. `.github/workflows/ci.yml`)
- base_branch: string (default `main`)
- original_workflow_yaml: string
- minimized_workflow_yaml: string
- checks:
  - enforce_on: true
  - enforce_permissions: true
  - enforce_gating_superset: true
  - enforce_name: true
- commit_message: string

## Output
- applied: boolean
- commit_sha
- patch_diff
- checks_summary

## Notes
- This writes to the victim fork's `base_branch` (default `main`) at the same `workflow_path`, so downstream run discovery still works.
- Repo secrets seeding (if needed) should happen before triggers (see `repo_preparer`).

