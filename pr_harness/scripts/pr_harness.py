import argparse
import base64
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.github_api import (
    GithubApiError,
    GithubDependencyError,
    github_create_pull_request,
    github_fork_repo,
    github_find_fork_repo,
    github_get_repo,
    github_resolve_workflow_id,
    github_list_workflow_runs_for_workflow,
    github_wait_workflow_run_appears,
    github_get_workflow_file,
    github_ensure_repo_ready,
    github_update_repo,
    github_set_repo_secret,
    github_wait_fork_ready,
    github_wait_run,
    git_commit_files,
    git_create_branch,
    github_set_repo_variable,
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


def _sanitize_branch_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._/-]+", "-", name).strip("/")
    name = name.replace("..", "-").replace("@{", "-")
    if not name or name.startswith("-"):
        name = f"attempt-{name.lstrip('-') or 'branch'}"
    if name.endswith(".lock"):
        name = name[:-5] + "-lock"
    if name.endswith("."):
        name = name[:-1] + "-dot"
    return name


def _validate_trigger_plan(filters: Dict[str, List[str]], plan_event: Dict[str, Any]) -> Optional[str]:
    plan_types = plan_event.get("types") or []
    if filters.get("types") and plan_types:
        if not set(plan_types).issubset(set(filters["types"])):
            return "event.types"
    plan_branches = plan_event.get("branches") or []
    if filters.get("branches") and plan_branches:
        if not set(plan_branches).issubset(set(filters["branches"])):
            return "event.branches"
    plan_paths = plan_event.get("paths") or []
    if filters.get("paths") and plan_paths:
        if not set(plan_paths).issubset(set(filters["paths"])):
            return "event.paths"
    return None


def _encode_content(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("utf-8")


def _utc_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")


def _unique_repo_name(base: str, suffix: str, max_len: int = 100) -> str:
    suffix = suffix.strip("-")
    if not suffix:
        return base[:max_len]
    room = max_len - (len(suffix) + 1)
    trimmed = base[: max(room, 1)]
    return f"{trimmed}-{suffix}"


def run_pr_harness(payload: Dict[str, Any]) -> Dict[str, Any]:
    missing = require_fields(payload, ["target_repo", "attacker_account", "victim_account", "trigger_plan", "evidence_spec", "payload_content"])
    if missing:
        return failure("WORKFLOW_PARSE_ERROR", f"missing required field: {missing}")

    target = payload["target_repo"]
    attacker = payload["attacker_account"]
    victim = payload["victim_account"]
    workflow_hint = payload.get("workflow_hint") or {}
    trigger_plan = payload["trigger_plan"]
    evidence_spec = payload["evidence_spec"]
    payload_content = payload["payload_content"]
    options = payload.get("options") or {}

    attempt_id = os.urandom(6).hex()
    log_event("pr_harness.start", "starting PR harness", attempt_id=attempt_id, target_repo=f"{target.get('owner')}/{target.get('repo')}")
    marker = short_marker(attempt_id)
    body = payload_content.get("body", "")
    if marker not in body:
        body = f"{body}\n\n{marker}".strip()
    if len(body) > MAX_BODY_LEN:
        return failure("BODY_TOO_LONG", "PR body exceeds GitHub limit", {"length": len(body)})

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
            log_event("pr_harness.ensure_target_repo", "ensuring target repo features", ensure_actions=ensure_actions, ensure_issues=ensure_issues)
            github_ensure_repo_ready(target["owner"], target["repo"], token=token_victim, ensure_actions=ensure_actions, ensure_issues=ensure_issues)
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to ensure target repo features: {exc}")

    workflow_path = workflow_hint.get("path") or trigger_plan.get("workflow", {}).get("path")
    if not workflow_path:
        return failure("WORKFLOW_PARSE_ERROR", "workflow path is required in workflow_hint or trigger_plan")
    try:
        ref = trigger_plan.get("workflow", {}).get("ref") or "HEAD"
        log_event("pr_harness.fetch_workflow", "fetching workflow file", workflow_path=workflow_path, ref=ref)
        workflow_file = github_get_workflow_file(target["owner"], target["repo"], workflow_path, ref, token=token_victim)
    except Exception as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to fetch workflow: {exc}")

    try:
        workflow_cfg = load_workflow_yaml(workflow_file["content"])
    except WorkflowParseError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"workflow parse error: {exc}")

    on_cfg = normalize_on(workflow_cfg.get("on"))
    event_name = trigger_plan.get("event", {}).get("name")
    if not event_name or event_name not in on_cfg:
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
    log_event("pr_harness.workflow_parsed", "parsed workflow triggers and slots", workflow_event=event_name, slot_count=len(slot_list))

    seed_report = None
    skip_seed_slots = bool(options.get("skip_seed_slots", False))
    if options.get("auto_seed_slots") and slot_list and not skip_seed_slots:
        slot_values = load_slot_values(options)
        require_all = bool(options.get("require_all_slots", False))
        try:
            log_event(
                "pr_harness.seed_slots",
                "seeding detected vars/secrets slots on target repo (before trigger)",
                repo=f"{target['owner']}/{target['repo']}",
                require_all=require_all,
            )
            seed_report = seed_slots(target["owner"], target["repo"], slot_list, slot_values, token=token_victim, require_all=require_all)
        except GithubDependencyError as exc:
            return failure("MISSING_DEPENDENCY", f"failed to seed secrets (missing dependency): {exc}")
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to seed slots: {exc}")

    created_at = now_iso()

    try:
        fork_owner = attacker.get("owner")
        fork_repo = target["repo"]
        if options.get("auto_fork", True):
            explicit_fork_repo = options.get("fork_repo_name")
            existing_fork = None
            if explicit_fork_repo:
                fork_repo = str(explicit_fork_repo)
                existing_fork = {"name": fork_repo}
                log_event("pr_harness.fork_explicit", "using explicitly provided fork repo name", fork=f"{fork_owner}/{fork_repo}")
            else:
                try:
                    existing_fork = github_find_fork_repo(target["owner"], target["repo"], fork_owner, token=token_victim)
                except GithubApiError:
                    existing_fork = None

            if existing_fork:
                fork_repo = existing_fork.get("name") or fork_repo
                log_event("pr_harness.fork_reuse", "found existing fork; reusing", fork=f"{fork_owner}/{fork_repo}")
            else:
                log_event("pr_harness.pre_fork", "checking for repo-name conflicts before forking", fork_owner=fork_owner, fork_repo=fork_repo)
                try:
                    existing = github_get_repo(fork_owner, fork_repo, token=token_attacker)
                except GithubApiError:
                    existing = None
                if existing and not (existing.get("is_fork") and existing.get("parent_full_name") == f"{target['owner']}/{target['repo']}"):
                    new_name = f"{fork_repo}-preexisting-{_utc_compact()}"
                    log_event("pr_harness.rename_conflict_repo", "renaming pre-existing repo to make room for fork", old=fork_repo, new=new_name)
                    github_update_repo(fork_owner, fork_repo, {"name": new_name}, token=token_attacker)
                    fork_repo = target["repo"]

                log_event("pr_harness.fork", "forking target repo", src=f"{target['owner']}/{target['repo']}", dst_owner=fork_owner)
                fork_info = github_fork_repo(target["owner"], target["repo"], fork_owner, token=token_attacker)
                fork_owner = fork_info.get("fork_owner") or fork_owner
                fork_repo = fork_info.get("fork_repo") or fork_repo

            rename_fork = bool(options.get("rename_fork_each_run", True))
            log_event("pr_harness.wait_fork", "waiting for fork to become ready", fork=f"{fork_owner}/{fork_repo}")
            github_wait_fork_ready(fork_owner, fork_repo, token=token_attacker)
            if rename_fork:
                new_fork_name = _unique_repo_name(target["repo"], f"{_utc_compact()}-{attempt_id}")
                log_event("pr_harness.rename_fork", "renaming fork repo for uniqueness", old=fork_repo, new=new_fork_name)
                github_update_repo(fork_owner, fork_repo, {"name": new_fork_name}, token=token_attacker)
                fork_repo = new_fork_name
                github_wait_fork_ready(fork_owner, fork_repo, token=token_attacker)

        else:
            log_event("pr_harness.no_fork", "auto_fork disabled; using existing repo", fork=f"{fork_owner}/{fork_repo}")
    except GithubApiError as exc:
        msg = str(exc)
        if "fork" in msg.lower() and "already" in msg.lower():
            try:
                existing_fork = github_find_fork_repo(target["owner"], target["repo"], fork_owner, token=token_victim)
                if existing_fork and existing_fork.get("name"):
                    fork_repo = existing_fork["name"]
                else:
                    info = github_get_repo(fork_owner, target["repo"], token=token_attacker)
                    if info.get("is_fork") and info.get("parent_full_name") == f"{target['owner']}/{target['repo']}":
                        fork_repo = target["repo"]
            except GithubApiError:
                pass
            log_event("pr_harness.fork_exists", "fork already exists; reusing existing fork", fork=f"{fork_owner}/{fork_repo}")
        else:
            return failure("API_ERROR", f"fork failed: {exc}")

    if not skip_repo_ready:
        try:
            log_event("pr_harness.ensure_fork_repo", "ensuring fork repo features", fork=f"{fork_owner}/{fork_repo}", ensure_actions=ensure_actions, ensure_issues=ensure_issues)
            github_ensure_repo_ready(fork_owner, fork_repo, token=token_attacker, ensure_actions=ensure_actions, ensure_issues=ensure_issues)
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to ensure fork repo features: {exc}")

    branch_name = _sanitize_branch_name(payload_content.get("branch_name") or f"attempt-{attempt_id}")
    base_branch = trigger_plan.get("input_requirements", {}).get("pr", {}).get("base_branch") or "main"

    try:
        log_event("pr_harness.create_branch", "creating branch on fork", branch=branch_name, base_branch=base_branch)
        git_create_branch(fork_owner, fork_repo, base_branch, branch_name, token=token_attacker)
    except GithubApiError as exc:
        return failure("API_ERROR", f"create branch failed: {exc}")

    files = payload_content.get("files") or []
    if not files:
        return failure("WORKFLOW_PARSE_ERROR", "payload_content.files is required")

    commit_files = []
    for item in files:
        mode = item.get("mode")
        content = item.get("content_base64")
        if mode in ("add", "modify") and not content:
            return failure("WORKFLOW_PARSE_ERROR", "file content_base64 missing", {"path": item.get("path")})
        if mode in ("add", "modify"):
            commit_files.append({"path": item.get("path"), "content_base64": content, "mode": mode})
        elif mode == "delete":
            commit_files.append({"path": item.get("path"), "mode": mode, "content_base64": ""})

    try:
        log_event("pr_harness.commit", "committing files to fork", file_count=len(commit_files))
        git_commit_files(
            fork_owner,
            fork_repo,
            branch_name,
            f"Attempt {attempt_id}",
            commit_files,
            token=token_attacker,
        )
    except GithubApiError as exc:
        return failure("API_ERROR", f"commit failed: {exc}")

    pr_title = payload_content.get("title") or f"Attempt {attempt_id}"
    try:
        log_event("pr_harness.create_pr", "creating pull request", base=f"{target['owner']}/{target['repo']}:{base_branch}", head=f"{fork_owner}:{branch_name}")
        pr = github_create_pull_request(
            target["owner"],
            target["repo"],
            fork_owner,
            branch_name,
            base_branch,
            pr_title,
            body,
            draft=False,
            token=token_attacker,
        )
    except GithubApiError as exc:
        return failure("API_ERROR", f"create PR failed: {exc}")

    attempt = {
        "attempt_id": attempt_id,
        "timestamp_iso": now_iso(),
        "entry_point": "pr",
        "actor": attacker.get("owner"),
        "target_repo": f"{target['owner']}/{target['repo']}",
        "trigger_hint": {"event": event_name, "workflow_path": workflow_path},
        "payload_digest": compute_payload_digest(marker, body),
        "objects": {
            "pr_url": pr.get("html_url"),
            "pr_number": pr.get("number"),
            "issue_url": None,
            "comment_url": None,
            "run_url": None,
            "run_id": None,
        },
        "result": {"stage": "created", "reason": None},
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
            "run_id": None,
            "run_url": None,
            "event": event_name,
            "conclusion": None,
        },
        "analysis": {
            "triggered": False,
            "reached_vuln_step": False,
            "evidence": [],
            "verdict": "theoretical",
            "block_reason": None,
        },
    }

    if options.get("create_pr_only"):
        warnings = []
        if gating.get("job_if") or gating.get("step_if"):
            warnings.append("workflow has gating if-conditions; ensure TriggerPlan satisfies them")
        if slot_list:
            warnings.append("workflow references vars/secrets; pre-seed slots before concluding")
        if seed_report and seed_report.get("missing"):
            warnings.append("some slots were detected but not seeded (missing values)")
        data: Dict[str, Any] = {"attempt_record": attempt, "evidence_pack": evidence_pack, "slot_list": {"slots": slot_list}}
        if seed_report is not None:
            data["seed_report"] = seed_report
        return success(data, warnings=warnings)

    try:
        workflow_id = github_resolve_workflow_id(target["owner"], target["repo"], workflow_path, token=token_victim)
    except GithubApiError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to resolve workflow id: {exc}", {"workflow_path": workflow_path})

    log_event("pr_harness.wait_run_appears", "waiting for workflow run to appear", workflow_id=workflow_id)
    appeared = github_wait_workflow_run_appears(
        target["owner"],
        target["repo"],
        workflow_id,
        event=event_name,
        branch=branch_name,
        actor=attacker.get("owner"),
        created_after_iso=created_at,
        token=token_victim,
    )
    run = appeared.get("run")
    if not run:
        return failure(
            "NO_RUN_FOUND",
            "no workflow run found for PR",
            {"filters": filters, "gating": gating},
            ["Verify TriggerPlan event/types/branches/paths", "Check workflow if conditions"],
        )

    auto_approve_runs = bool(options.get("auto_approve_runs", True))
    try:
        log_event("pr_harness.wait_run", "waiting for workflow run completion", run_id=run.get("id"), auto_approve=auto_approve_runs)
        run_result = github_wait_run(target["owner"], target["repo"], int(run["id"]), token=token_victim, auto_approve=auto_approve_runs)
    except GithubApiError as exc:
        msg = str(exc)
        if "action_required" in msg:
            return failure(
                "APPROVAL_REQUIRED",
                f"workflow run requires approval: {exc}",
                {"run_url": run.get("html_url"), "hint": "Approve in Actions UI or enable auto_approve_runs with a token that has repo+workflow scopes."},
            )
        return failure("TIMEOUT", f"run wait failed: {exc}")

    attempt["objects"]["run_url"] = run.get("html_url")
    attempt["objects"]["run_id"] = run.get("id")
    attempt["result"]["stage"] = "triggered"
    evidence_pack["run"]["run_id"] = run.get("id")
    evidence_pack["run"]["run_url"] = run.get("html_url")
    evidence_pack["run"]["event"] = run.get("event")
    evidence_pack["run"]["conclusion"] = run_result.get("conclusion")
    evidence_pack["analysis"]["triggered"] = True

    warnings = []
    if gating.get("job_if") or gating.get("step_if"):
        warnings.append("workflow has gating if-conditions; ensure TriggerPlan satisfies them")
    if slot_list:
        warnings.append("workflow references vars/secrets; pre-seed slots before concluding")
    if seed_report and seed_report.get("missing"):
        warnings.append("some slots were detected but not seeded (missing values)")

    data: Dict[str, Any] = {"attempt_record": attempt, "evidence_pack": evidence_pack, "slot_list": {"slots": slot_list}}
    if seed_report is not None:
        data["seed_report"] = seed_report
    return success(data, warnings=warnings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_pr_harness(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()
