# log_forensics

## Purpose
- Given a run_id or run_url, extract evidence and complete EvidencePack.
- Decide whether the vulnerable step was reached using EvidenceSpec signals.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).
- Optional HTTP debug: set `PALADIN_SKILLS_HTTP_DEBUG=1` to log GitHub API request/response metadata (never logs tokens).

## Local Env Convenience
- Create `local_env.sh` in the skills root (see `local_env.sh.example`). Scripts auto-load it if present; or set `PALADIN_ENV_PATH` to load a different file.

## Input
- target_repo
- run_id or run_url
- token_env (optional; defaults to GITHUB_TOKEN) for private repos
- EvidenceSpec
- optional TriggerPlan (for explaining skip reasons)
- optional attempts (for marker correlation)

## Output
- EvidencePack (analysis.evidence, verdict, block_reason)
- jobs_summary

## Hard Guards (fixed order)
1. Confirm run is triggered (if only run_url provided, parse run_id).
2. Confirm run completed and capture conclusion.
3. Check whether vulnerable step evidence is present using success_signals.

## Failure Routing
- triggered=false: return filter/gating mismatch hints.
- conclusion=skipped: classify as blocked and report gating clues.
- conclusion=failure: locate failing job/step; suggest workflow_minimizer or missing vars.
- conclusion=success but no evidence: mark not_reproducible and request stronger EvidenceSpec.

## Implementation Notes
- Use run jobs + logs for signal matching.
- Limit log snippets to keep EvidencePack compact.
