import argparse
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import json
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.github_api import (
    GithubApiError,
    GithubDependencyError,
    github_ensure_repo_ready,
    github_find_fork_repo,
    github_fork_repo,
    github_get_repo,
    github_get_workflow_file,
    github_update_repo,
    github_wait_fork_ready,
)
from common.scripts.skill_utils import failure, load_json_input, log_event, now_iso, require_fields, success, write_json_output
from common.scripts.slot_values import load_slot_values, seed_slots
from common.scripts.workflow_parser import WorkflowParseError, detect_slots, load_workflow_yaml


def _utc_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")


def _unique_repo_name(base: str, suffix: str, max_len: int = 100) -> str:
    suffix = suffix.strip("-")
    if not suffix:
        return base[:max_len]
    room = max_len - (len(suffix) + 1)
    trimmed = base[: max(room, 1)]
    return f"{trimmed}-{suffix}"


def _parse_workflow_url(url: str) -> Tuple[str, str, str, str]:
    url = url.strip()
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+)$", url)
    if m:
        owner, repo, ref, path = m.group(1), m.group(2), m.group(3), m.group(4)
        return owner, repo, ref, path
    m = re.match(r"^https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", url)
    if m:
        owner, repo, ref, path = m.group(1), m.group(2), m.group(3), m.group(4)
        return owner, repo, ref, path
    raise ValueError("unsupported workflow_url format; expected GitHub blob/raw URL")


def _get_token(account: Dict[str, Any]) -> str:
    token_env = account.get("token_env", "GITHUB_TOKEN")
    return os.getenv(token_env, "")


def _resolve_victim_fork(
    upstream_owner: str,
    upstream_repo: str,
    victim_owner: str,
    victim_token: str,
    explicit_repo_name: Optional[str],
    rename_each_run: bool,
    attempt_id: str,
) -> Tuple[str, str]:
    if explicit_repo_name:
        log_event("repo_preparer.victim_fork_explicit", "using explicitly provided victim fork repo name", repo=explicit_repo_name)
        return victim_owner, explicit_repo_name

    try:
        fork = github_find_fork_repo(upstream_owner, upstream_repo, victim_owner, token=victim_token)
        if fork and fork.get("name"):
            repo_name = fork["name"]
            log_event("repo_preparer.victim_fork_reuse", "found existing victim fork via forks list", repo=repo_name)
            if rename_each_run:
                new_name = _unique_repo_name(upstream_repo, f"{_utc_compact()}-{attempt_id}")
                log_event("repo_preparer.victim_fork_rename", "renaming victim fork for isolation", old=repo_name, new=new_name)
                github_update_repo(victim_owner, repo_name, {"name": new_name}, token=victim_token)
                repo_name = new_name
                github_wait_fork_ready(victim_owner, repo_name, token=victim_token)
            return victim_owner, repo_name
    except GithubApiError:
        pass

    try:
        log_event("repo_preparer.victim_fork_create", "creating victim fork", upstream=f"{upstream_owner}/{upstream_repo}", victim=victim_owner)
        fork_info = github_fork_repo(upstream_owner, upstream_repo, victim_owner, token=victim_token)
        repo_name = fork_info.get("fork_repo") or upstream_repo
        github_wait_fork_ready(victim_owner, repo_name, token=victim_token)
        if rename_each_run:
            new_name = _unique_repo_name(upstream_repo, f"{_utc_compact()}-{attempt_id}")
            log_event("repo_preparer.victim_fork_rename", "renaming victim fork for isolation", old=repo_name, new=new_name)
            github_update_repo(victim_owner, repo_name, {"name": new_name}, token=victim_token)
            repo_name = new_name
            github_wait_fork_ready(victim_owner, repo_name, token=victim_token)
        return victim_owner, repo_name
    except GithubApiError as exc:
        msg = str(exc)
        if "already" in msg.lower() and "fork" in msg.lower():
            try:
                info = github_get_repo(victim_owner, upstream_repo, token=victim_token)
                if info.get("is_fork") and info.get("parent_full_name") == f"{upstream_owner}/{upstream_repo}":
                    repo_name = upstream_repo
                    log_event("repo_preparer.victim_fork_reuse", "victim fork exists at default name", repo=repo_name)
                    if rename_each_run:
                        new_name = _unique_repo_name(upstream_repo, f"{_utc_compact()}-{attempt_id}")
                        log_event("repo_preparer.victim_fork_rename", "renaming victim fork for isolation", old=repo_name, new=new_name)
                        github_update_repo(victim_owner, repo_name, {"name": new_name}, token=victim_token)
                        repo_name = new_name
                        github_wait_fork_ready(victim_owner, repo_name, token=victim_token)
                    return victim_owner, repo_name
            except GithubApiError:
                pass
            raise GithubApiError(
                "victim already forked this upstream, but fork repo name could not be discovered; set options.victim_fork_repo_name"
            )
        raise


def run_repo_preparer(payload: Dict[str, Any]) -> Dict[str, Any]:
    missing = require_fields(payload, ["workflow_url", "victim_account"])
    if missing:
        return failure("WORKFLOW_PARSE_ERROR", f"missing required field: {missing}")

    workflow_url = payload["workflow_url"]
    victim = payload["victim_account"]
    options = payload.get("options") or {}

    attempt_id = os.urandom(6).hex()
    log_event("repo_preparer.start", "starting repo preparer", attempt_id=attempt_id, workflow_url=workflow_url)

    victim_token = _get_token(victim)
    if not victim_token:
        return failure("AUTH_REQUIRED", "victim token missing", {"token_env": victim.get("token_env", "GITHUB_TOKEN")})

    try:
        upstream_owner, upstream_repo, ref, workflow_path = _parse_workflow_url(workflow_url)
    except Exception as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to parse workflow_url: {exc}")

    rename_victim = bool(options.get("rename_victim_fork_each_run", False))
    explicit_victim_repo = options.get("victim_fork_repo_name")

    try:
        victim_owner = victim.get("owner")
        if not victim_owner:
            return failure("WORKFLOW_PARSE_ERROR", "victim_account.owner is required")
        fork_owner, fork_repo = _resolve_victim_fork(
            upstream_owner,
            upstream_repo,
            victim_owner,
            victim_token,
            explicit_repo_name=str(explicit_victim_repo) if explicit_victim_repo else None,
            rename_each_run=rename_victim,
            attempt_id=attempt_id,
        )
    except GithubApiError as exc:
        return failure("API_ERROR", f"failed to prepare victim fork: {exc}")

    ensure_actions = bool(options.get("ensure_actions_enabled", True))
    ensure_issues = bool(options.get("ensure_issues_enabled", True))
    try:
        log_event("repo_preparer.ensure_repo", "ensuring victim fork features", target=f"{fork_owner}/{fork_repo}")
        github_ensure_repo_ready(fork_owner, fork_repo, token=victim_token, ensure_actions=ensure_actions, ensure_issues=ensure_issues)
    except GithubApiError as exc:
        return failure("API_ERROR", f"failed to ensure victim fork features: {exc}")

    try:
        log_event("repo_preparer.fetch_workflow", "fetching workflow file from victim fork", workflow_path=workflow_path, ref=ref)
        wf_file = github_get_workflow_file(fork_owner, fork_repo, workflow_path, ref, token=victim_token)
        workflow_yaml = wf_file.get("content") or ""
    except GithubApiError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"failed to fetch workflow from victim fork: {exc}")

    try:
        _ = load_workflow_yaml(workflow_yaml)
    except WorkflowParseError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"workflow parse error: {exc}")

    slots = detect_slots(workflow_yaml)
    slot_list = [{"name": name, "kind": kind, "usage": "workflow reference", "risk": "unknown"} for name, kind in slots]
    log_event("repo_preparer.slots", "detected workflow slots", slot_count=len(slot_list))

    seed_report = None
    if options.get("auto_seed_slots") and slot_list:
        slot_values = load_slot_values(options)
        require_all = bool(options.get("require_all_slots", False))
        try:
            log_event("repo_preparer.seed_slots", "seeding vars/secrets slots on victim fork", require_all=require_all)
            seed_report = seed_slots(fork_owner, fork_repo, slot_list, slot_values, token=victim_token, require_all=require_all)
        except GithubDependencyError as exc:
            return failure("MISSING_DEPENDENCY", f"failed to seed secrets (missing dependency): {exc}")
        except GithubApiError as exc:
            return failure("API_ERROR", f"failed to seed slots: {exc}")

    warnings = []
    if seed_report and seed_report.get("missing"):
        warnings.append("some slots were detected but not seeded (missing values)")

    data: Dict[str, Any] = {
        "target_repo": {"owner": fork_owner, "repo": fork_repo},
        "workflow_hint": {"path": workflow_path, "ref": ref},
        "workflow_yaml": workflow_yaml,
        "slot_list": {"slots": slot_list},
    }
    if seed_report is not None:
        data["seed_report"] = seed_report

    return success(data, warnings=warnings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_repo_preparer(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()
