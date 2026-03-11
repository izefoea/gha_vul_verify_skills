import argparse
import os
import re
import sys
from typing import Any, Dict, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.github_api import (
    GithubApiError,
    GithubDependencyError,
    github_create_issue,
    github_create_issue_comment,
    github_ensure_repo_ready,
    github_resolve_workflow_id,
    github_wait_workflow_run_appears,
    github_get_workflow_file,
    github_wait_run,
)
from common.scripts.skill_utils import (
    compute_payload_digest,
    failure,
    load_json_input,
    log_event,
    now_iso,
    require_fields,
    short_marker,
    success,
    write_json_output,
)
from common.scripts.slot_values import load_slot_values, seed_slots
from common.scripts.workflow_parser import (
    WorkflowParseError,
    detect_slots,
    extract_event_filters,
    extract_gating,
    load_workflow_yaml,
    normalize_on,
)

MAX_BODY_LEN = 65536


def _get_token(account: Dict[str, Any]) -> str:
    token_env = account.get("token_env", "GITHUB_TOKEN")
    return os.getenv(token_env, "")


def _validate_trigger_plan(filters: Dict[str, Any], plan_event: Dict[str, Any]) -> Optional[str]:
    plan_types = plan_event.get("types") or []
    if filters.get("types") and plan_types:
        if not set(plan_types).issubset(set(filters["types"])):
            return "event.types"
    return None


def run_issue_harness(payload: Dict[str, Any]) -> Dict[str, Any]:
    missing = require_fields(payload, ["target_repo", "attacker_account", "victim_account", "trigger_plan", "evidence_spec", "payload_content"])
    if missing:
        return failure("WORKFLOW_PARSE_ERROR", f"missing required field: {missing}")

    target = payload["target_repo"]
    attacker = payload["attacker_account"]
    victim = payload["victim_account"]
    workflow_hint = payload.get("workflow_hint") or {}
    trigger_plan = payload["trigger_plan"]
    payload_content = payload["payload_content"]
    options = payload.get("options") or {}

    event_name = trigger_plan.get("event", {}).get("name")
    if event_name not in ("issues", "issue_comment"):
        return failure("TRIGGER_MISMATCH", "TriggerPlan event must be issues or issue_comment", {"event": event_name})

    attempt_id = os.urandom(6).hex()
    log_event("issue_harness.start", "starting issue harness", attempt_id=attempt_id, target_repo=f"{target.get('owner')}/{target.get('repo')}", workflow_event=event_name)
    marker = short_marker(attempt_id)

    token_attacker = _get_token(attacker)
    token_victim = _get_token(victim)
    if not token_attacker:
        return failure("AUTH_REQUIRED", "attacker token missing", {"token_env": attacker.get("token_env", "GITHUB_TOKEN")})
    if not token_victim:
        return failure("AUTH_REQUIRED", "victim token missing", {"token_env": victim.get("token_env", "GITHUB_TOKEN")})

    ensure_actions = bool(options.get("ensure_actions_enabled", True))
    ensure_issues = bool(options.get("ensure_issues_enabled", True))
    skip_repo_ready = bool(options.get("skip_repo_ready", False))
    if not skip_repo_ready:
        try:
            log_event("issue_harness.ensure_target_repo", "ensuring target repo features", ensure_actions=ensure_actions, ensure_issues=ensure_issues)
            github_ensure_repo_ready(target["owner"], target["repo"], token=token_victim, ensure_actions=ensure_actions, ensure_issues=ensure_issues)
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to ensure target repo features: {exc}")

    workflow_path = workflow_hint.get("path") or trigger_plan.get("workflow", {}).get("path")
    if not workflow_path:
        return failure("WORKFLOW_PARSE_ERROR", "workflow path is required in workflow_hint or trigger_plan")
    try:
        ref = trigger_plan.get("workflow", {}).get("ref") or "HEAD"
        log_event("issue_harness.fetch_workflow", "fetching workflow file", workflow_path=workflow_path, ref=ref)
        workflow_file = github_get_workflow_file(target["owner"], target["repo"], workflow_path, ref, token=token_victim)
    except Exception as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to fetch workflow: {exc}")

    try:
        workflow_cfg = load_workflow_yaml(workflow_file["content"])
    except WorkflowParseError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"workflow parse error: {exc}")

    on_cfg = normalize_on(workflow_cfg.get("on"))
    if event_name not in on_cfg:
        return failure("TRIGGER_MISMATCH", "trigger event not present in workflow", {"event": event_name})

    filters = extract_event_filters(on_cfg, event_name)
    mismatch = _validate_trigger_plan(filters, trigger_plan.get("event", {}))
    if mismatch:
        return failure("TRIGGER_MISMATCH", f"trigger plan does not satisfy workflow filter: {mismatch}", {"filters": filters})

    gating = extract_gating(workflow_cfg)
    slots = detect_slots(workflow_file["content"])
    slot_list = []
    for name, kind in slots:
        slot_list.append({"name": name, "kind": kind, "usage": "workflow reference", "risk": "unknown"})

    seed_report = None
    skip_seed_slots = bool(options.get("skip_seed_slots", False))
    if options.get("auto_seed_slots") and slot_list and not skip_seed_slots:
        slot_values = load_slot_values(options)
        require_all = bool(options.get("require_all_slots", False))
        try:
            log_event("issue_harness.seed_slots", "seeding vars/secrets slots on target repo (before trigger)", require_all=require_all)
            seed_report = seed_slots(target["owner"], target["repo"], slot_list, slot_values, token=token_victim, require_all=require_all)
        except GithubDependencyError as exc:
            return failure("MISSING_DEPENDENCY", f"failed to seed secrets (missing dependency): {exc}")
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to seed slots: {exc}")

    issue_title = payload_content.get("issue_title") or f"Attempt {attempt_id}"
    issue_body = payload_content.get("issue_body") or ""
    comment_body = payload_content.get("comment_body")

    if marker not in issue_body and not comment_body:
        issue_body = f"{issue_body}\n\n{marker}".strip()
    if comment_body and marker not in comment_body:
        comment_body = f"{comment_body}\n\n{marker}".strip()

    if len(issue_body) > MAX_BODY_LEN:
        return failure("BODY_TOO_LONG", "Issue body exceeds GitHub limit", {"length": len(issue_body)})
    if comment_body and len(comment_body) > MAX_BODY_LEN:
        return failure("BODY_TOO_LONG", "Comment body exceeds GitHub limit", {"length": len(comment_body)})

    created_at = now_iso()
    try:
        issue_number = payload_content.get("issue_number")
        if event_name == "issues" or not issue_number:
            log_event("issue_harness.create_issue", "creating issue", title=issue_title, issue_number=issue_number)
            issue = github_create_issue(target["owner"], target["repo"], issue_title, issue_body, token=token_attacker)
            issue_number = issue.get("number")
            issue_url = issue.get("html_url")
        else:
            issue_url = None
        comment_url = None
        if event_name == "issue_comment":
            log_event("issue_harness.create_comment", "creating issue comment", issue_number=int(issue_number))
            comment = github_create_issue_comment(target["owner"], target["repo"], int(issue_number), comment_body or marker, token=token_attacker)
            comment_url = comment.get("html_url")
    except GithubApiError as exc:
        return failure("API_ERROR", f"issue/comment creation failed: {exc}")

    try:
        workflow_id = github_resolve_workflow_id(target["owner"], target["repo"], workflow_path, token=token_victim)
    except GithubApiError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to resolve workflow id: {exc}", {"workflow_path": workflow_path})

    log_event("issue_harness.wait_run_appears", "waiting for workflow run to appear", workflow_id=workflow_id)
    appeared = github_wait_workflow_run_appears(
        target["owner"],
        target["repo"],
        workflow_id,
        event=event_name,
        branch=None,
        actor=attacker.get("owner"),
        created_after_iso=created_at,
        token=token_victim,
    )
    run = appeared.get("run")
    if not run:
        return failure(
            "NO_RUN_FOUND",
            "no workflow run found for issue/comment",
            {"filters": filters, "gating": gating},
            ["Verify TriggerPlan event/types", "Check workflow if conditions"],
        )

    try:
        run_result = github_wait_run(target["owner"], target["repo"], int(run["id"]), token=token_victim)
    except GithubApiError as exc:
        return failure("TIMEOUT", f"run wait failed: {exc}")

    attempt = {
        "attempt_id": attempt_id,
        "timestamp_iso": now_iso(),
        "entry_point": "issue" if event_name == "issues" else "comment",
        "actor": attacker.get("owner"),
        "target_repo": f"{target['owner']}/{target['repo']}",
        "trigger_hint": {"event": event_name, "workflow_path": workflow_path},
        "payload_digest": compute_payload_digest(marker, (comment_body or issue_body)),
        "objects": {
            "pr_url": None,
            "pr_number": None,
            "issue_url": issue_url,
            "comment_url": comment_url,
            "run_url": run.get("html_url"),
            "run_id": run.get("id"),
        },
        "result": {"stage": "triggered", "reason": None},
    }

    evidence_pack = {
        "meta": {
            "target_repo": f"{target['owner']}/{target['repo']}",
            "tested_at_iso": now_iso(),
            "vuln_id": None,
            "notes": None,
        },
        "attempts": [attempt],
        "run": {
            "run_id": run.get("id"),
            "run_url": run.get("html_url"),
            "event": run.get("event"),
            "conclusion": run_result.get("conclusion"),
        },
        "analysis": {
            "triggered": True,
            "reached_vuln_step": False,
            "evidence": [],
            "verdict": "theoretical",
            "block_reason": None,
        },
    }

    warnings = []
    if gating.get("job_if") or gating.get("step_if"):
        warnings.append("workflow has gating if-conditions; ensure TriggerPlan satisfies them")
    if slot_list:
        warnings.append("workflow references vars/secrets; pre-seed slots before concluding")
    if seed_report and seed_report.get("missing"):
        warnings.append("some slots were not seeded (missing values)")

    data: Dict[str, Any] = {"attempt_record": attempt, "evidence_pack": evidence_pack, "slot_list": {"slots": slot_list}}
    if seed_report is not None:
        data["seed_report"] = seed_report
    return success(data, warnings=warnings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_issue_harness(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()
