# repo_preparer

## Purpose
- Given an upstream workflow URL, prepare a victim-owned fork repository as a safe local test environment.
- Ensure Actions/Issues are enabled and optionally pre-seed `vars.*` / `secrets.*` required by the workflow before any trigger.
- Output `target_repo` (victim fork) + `workflow_hint` for downstream harnesses.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).
- Optional HTTP debug: set `PALADIN_SKILLS_HTTP_DEBUG=1` to log GitHub API request/response metadata (never logs tokens).

## Input
- workflow_url (GitHub blob/raw URL to `.github/workflows/*.yml`)
- victim_account: `{ owner, token_env }` (owner is GitHub login)
- options:
  - ensure_actions_enabled, ensure_issues_enabled (default true)
  - rename_victim_fork_each_run (default false): rename the victim fork repo each run for isolation
  - victim_fork_repo_name (optional): explicitly set victim fork repo name (useful when fork discovery fails)
  - auto_seed_slots (default false): seed detected `vars.*`/`secrets.*`
  - require_all_slots (default false): fail if any detected slot lacks a value
  - slot_values: optional inline `{vars:{}, secrets:{}}` (prefer env/file)

## Output
- target_repo: `{owner, repo}` (victim fork)
- workflow_hint: `{path, ref}`
- workflow_yaml (raw text)
- slot_list + seed_report (when enabled)

## Credentials / Tokens
- Provide tokens via env vars referenced by `victim_account.token_env`.
- Convenience: create `local_env.sh` in the skills root (see `local_env.sh.example`). Scripts auto-load it if present; or set `PALADIN_ENV_PATH` to load a different file.
- Slot catalog:
  - Prefer `PALADIN_SLOT_VALUES_PATH=/path/to/slot_values.json` (see `common/references/slot_values.example.json`) or `PALADIN_SLOT_VALUES_JSON`.
  - Repo secrets seeding requires `PyNaCl` (`pip install pynacl`) due to GitHub's sealed-box encryption requirement.

## Hard Guards
1. Never write to the upstream repository; always operate on the victim-owned fork.
2. If `auto_seed_slots` is enabled, seed slots before any downstream trigger harness runs.

## Recommended Composition
1. Run `repo_preparer` (victim fork + enable features + optional slot seeding).
2. Decide whether to minimize:
   - If the workflow depends on enterprise-only infra/auth/services or has heavy non-core steps, run `workflow_minimizer`, then apply with `workflow_applier` (same `workflow_path`, same name, same triggers/permissions/gating).
   - Otherwise skip minimization.
3. Trigger dynamically with `pr_harness` / `issue_harness`, then verify with `log_forensics`.
