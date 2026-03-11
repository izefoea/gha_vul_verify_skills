# issue_harness

## Purpose
- Trigger workflows via issues or issue comments in the victim repo.
- Enforce workflow filters and routing rules before sending the payload.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).
- Optional HTTP debug: set `PALADIN_SKILLS_HTTP_DEBUG=1` to log GitHub API request/response metadata (never logs tokens).

## Input
- target_repo, attacker_account, victim_account
- workflow_hint
- TriggerPlan (must specify issues vs issue_comment + activity types)
- EvidenceSpec (must include marker_format + success_signals)
- payload_content (issue title/body or comment body)
- options:
  - ensure_actions_enabled, ensure_issues_enabled (default true): attempt to enable repo features if disabled
  - skip_repo_ready (default false): skip enabling Actions/Issues (use if `repo_preparer` already ran)
  - auto_seed_slots (default false): seed detected `vars.*`/`secrets.*` on `target_repo` before triggering
  - skip_seed_slots (default false): skip seeding even if auto_seed_slots is true (use if `repo_preparer` already seeded)
  - require_all_slots (default false): fail if any detected slot lacks a value
  - slot_values: optional inline catalog `{vars:{}, secrets:{}}` (avoid putting real secrets in the input; prefer env/file)

## Output
- AttemptRecord with issue_url/comment_url and run_url/run_id
- EvidencePack (run metadata + initial analysis fields)
- seed_report when auto_seed_slots is enabled
 - SlotList when slots are detected

## Credentials / Tokens
- Provide tokens via environment variables referenced by `attacker_account.token_env` and `victim_account.token_env`.
- `attacker_account.owner` / `victim_account.owner` are GitHub logins (not numeric ids).
- Convenience: create `local_env.sh` in the skills root (see `local_env.sh.example`). Scripts auto-load it if present; or set `PALADIN_ENV_PATH` to load a different file.

## Slot Seeding Catalog
- Prefer `PALADIN_SLOT_VALUES_PATH=/path/to/slot_values.json` (see `common/references/slot_values.example.json`) or `PALADIN_SLOT_VALUES_JSON`.
- Repo secrets seeding requires `PyNaCl` (`pip install pynacl`) due to GitHub's sealed-box encryption requirement.

## Notes
- `issue_comment` covers both comments on issues and comments on PRs (PRs are issues in the GitHub API). Use `payload_content.issue_number` to target the right object.

## Recommended Composition
- Run `repo_preparer` first so the victim fork is ready and slots are seeded.
- If the workflow must be minimized, run `workflow_minimizer` then apply with `workflow_applier` before triggering.

## Hard Guards (mandatory)
1. TriggerPlan must specify issues vs issue_comment and activity type.
2. Issue/comment body must include short marker; enforce max length and fail if too long.
3. Enforce routing checks in workflow (body keywords, actor constraints, etc.).

## Execution Flow
1. Validate workflow `on` section against TriggerPlan.
2. Create issue or comment with marker.
3. List runs by event/actor and wait for the run.
4. Record AttemptRecord and initial EvidencePack.

## Failure Routing
- Body too long: request shorter payload or artifact-based evidence.
- No run found or run skipped: return gating/filter clues and request TriggerPlan edits.
