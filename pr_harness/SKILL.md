# pr_harness

## Purpose
- Trigger a target workflow via a pull request from attacker -> victim.
- Enforce workflow filters and gating checks before sending the payload.
- Produce AttemptRecord and initial EvidencePack.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).
- Optional HTTP debug: set `PALADIN_SKILLS_HTTP_DEBUG=1` to log GitHub API request/response metadata (never logs tokens).

## Input
- target_repo: {owner, repo}
- attacker_account, victim_account (token_env selects which token to use; owner is GitHub login, not numeric id)
- workflow_hint: {path|null, name|null, event|null}
- TriggerPlan (must be provided)
- EvidenceSpec (must be provided; include marker_format + success_signals)
- payload_content: PR title/body, branch name, file modifications
- options:
  - ensure_actions_enabled, ensure_issues_enabled (default true): attempt to enable repo features if disabled
  - skip_repo_ready (default false): skip enabling Actions/Issues (use if `repo_preparer` already ran)
  - rename_fork_each_run (default true): rename the (single) attacker fork repo each run to avoid name conflicts
  - fork_repo_name (optional): explicitly set the attacker repo name to use as the fork (useful if fork discovery fails)
  - auto_seed_slots (default false): seed detected `vars.*`/`secrets.*` on `target_repo` before triggering
  - skip_seed_slots (default false): skip seeding even if auto_seed_slots is true (use if `repo_preparer` already seeded)
  - require_all_slots (default false): fail if any detected slot lacks a value
  - create_pr_only (default false): only create the PR and return `AttemptRecord` without waiting for a run (use for PR-comment triggers)
  - auto_approve_runs (default true): if the run is `action_required` (first-time contributor approval), approve it using `victim_account` token and keep waiting
  - slot_values: optional inline catalog `{vars:{}, secrets:{}}` (avoid putting real secrets in the input; prefer env/file)

## Output
- AttemptRecord with pr_url and run_url/run_id
- EvidencePack (run metadata + initial analysis fields)
- SlotList if vars/secrets slots are detected
- seed_report when auto_seed_slots is enabled

## Credentials / Tokens
- Provide tokens via environment variables referenced by `attacker_account.token_env` and `victim_account.token_env`.
- Example: `export GITHUB_TOKEN_ATK=...` and set `"token_env":"GITHUB_TOKEN_ATK"` in the input JSON.
- Convenience: create `local_env.sh` in the skills root (see `local_env.sh.example`). Scripts auto-load it if present; or set `PALADIN_ENV_PATH` to load a different file.

## Slot Seeding Catalog
- Prefer `PALADIN_SLOT_VALUES_PATH=/path/to/slot_values.json` (see `common/references/slot_values.example.json`) or `PALADIN_SLOT_VALUES_JSON` (raw JSON).
- Repo secrets seeding requires `PyNaCl` (`pip install pynacl`) due to GitHub's sealed-box encryption requirement.

## Recommended Composition
- First run `repo_preparer` to create/locate the victim fork and pre-seed slots.
- If the workflow must be minimized, run `workflow_minimizer` then apply with `workflow_applier` before triggering.
- Then:
  - PR-triggered workflows: run `pr_harness` normally (waits for run).
  - PR-comment triggered workflows (`issue_comment` on PR): run `pr_harness` with `create_pr_only=true` to create a PR, then run `issue_harness` to comment on that PR.

## Hard Guards (mandatory)
1. Generate TriggerPlan and verify workflow `on` event + filters match it. Mismatch must fail early.
2. PR body must include a short marker containing attempt_id (example: [ATTEMPT:abcd1234]).
3. Enforce TriggerPlan filters: branches/paths/types and in-workflow gating hints.
4. If vars/secrets slots appear, emit SlotList and prompt for pre-seeding vars or call github_set_repo_variable when allowed.

## Execution Flow
1. Fetch workflow YAML and parse `on` filters; compare to TriggerPlan.
2. Prepare fork (auto or reuse) and create a sanitized branch.
3. Commit payload files into the branch.
4. Create PR with marker in body.
5. List workflow runs using a created_after time window + actor + branch + event.
6. Wait for run completion; build AttemptRecord and initial EvidencePack.

## Failure Routing
- No run found: highlight filter mismatch or gating checks and request TriggerPlan fixes.
- Run skipped: return gating clues from jobs/steps `if` and workflow filters.
- Run failed due to unrelated setup: suggest workflow_minimizer.
- Run success without evidence: request stronger EvidenceSpec signals.
