# workflow_minimizer

## Purpose
- Minimize a workflow while preserving core vulnerable logic and gating constraints.
- Produce a simplified workflow YAML (LLM-generated) with rationale and checklist.

## Runtime Logging
- Emits structured progress logs to stderr (stdout remains the JSON result).

## Input
- target_repo, workflow_path, ref
- workflow_yaml (raw text)
- minimization_goal
- constraints: must_preserve and can_simplify
- optional failure_observation

## Output
- minimized_workflow_yaml
- patch_diff
- rationale (why steps removed/kept)
- preserved_items_checklist

## Notes
- This skill does not run an LLM itself: if `llm_output` is missing, it returns `LLM_REQUIRED` with a ready-to-send prompt.

## When To Use
- Use only when needed (not mandatory for every workflow):
  - Environment cannot be replicated in a fork (enterprise auth, internal infra/services, self-hosted runners, org-only resources).
  - Confirmed non-core steps are redundant/slow (lint/build/test/cache/matrix) and can be removed without changing the vulnerable chain.
- If the workflow runs cleanly in the victim fork with available vars/secrets, skip minimization and proceed directly to dynamic triggering.

## Hard Guards (mandatory)
- Never replace third-party actions with custom scripts.
- Never relax `on` filters, `permissions`, or `if` gating.
- Preserve vulnerable step action@ref and inputs unchanged.
- If environment dependencies exist (self-hosted runners, enterprise tokens), stub with explicit rationale and limitations.

## Execution Flow
1. Assemble an LLM prompt containing workflow_yaml, constraints, and failure_observation.
2. LLM returns minimized workflow YAML + rationale + checklist.
3. Emit output including a diff against the original.
