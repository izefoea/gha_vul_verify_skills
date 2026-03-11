import argparse
import base64
import difflib
import os
import sys
from typing import Any, Dict, List, Tuple

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.github_api import GithubApiError, git_commit_files
from common.scripts.skill_utils import failure, load_json_input, log_event, now_iso, require_fields, success, write_json_output
from common.scripts.workflow_parser import WorkflowParseError, extract_gating, load_workflow_yaml, normalize_on


def _get_token(account: Dict[str, Any]) -> str:
    token_env = account.get("token_env", "GITHUB_TOKEN")
    return os.getenv(token_env, "")


def _encode_text(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("utf-8")


def _diff(original: str, minimized: str) -> str:
    diff = difflib.unified_diff(
        original.splitlines(),
        minimized.splitlines(),
        fromfile="original",
        tofile="minimized",
        lineterm="",
    )
    return "\n".join(diff)


def _as_jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _as_jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_jsonable(v) for v in value]
    return value


def _compare_on(original_cfg: Dict[str, Any], minimized_cfg: Dict[str, Any]) -> bool:
    return _as_jsonable(normalize_on(original_cfg.get("on"))) == _as_jsonable(normalize_on(minimized_cfg.get("on")))


def _compare_permissions(original_cfg: Dict[str, Any], minimized_cfg: Dict[str, Any]) -> bool:
    return _as_jsonable(original_cfg.get("permissions")) == _as_jsonable(minimized_cfg.get("permissions"))


def _compare_name(original_cfg: Dict[str, Any], minimized_cfg: Dict[str, Any]) -> bool:
    if "name" not in original_cfg:
        return True
    return str(original_cfg.get("name")) == str(minimized_cfg.get("name"))


def _gating_superset(original_cfg: Dict[str, Any], minimized_cfg: Dict[str, Any]) -> Tuple[bool, List[str]]:
    orig = extract_gating(original_cfg)
    mini = extract_gating(minimized_cfg)
    warnings: List[str] = []

    def _subset(field: str) -> bool:
        a = set(str(x) for x in orig.get(field) or [])
        b = set(str(x) for x in mini.get(field) or [])
        return a.issubset(b)

    ok_job = _subset("job_if")
    ok_step = _subset("step_if")
    ok_script = _subset("script_checks")
    ok = ok_job and ok_step and ok_script

    if not ok_job:
        warnings.append("minimized workflow removed some job if-conditions")
    if not ok_step:
        warnings.append("minimized workflow removed some step if-conditions")
    if not ok_script:
        warnings.append("minimized workflow removed some script gating checks")
    return ok, warnings


def run_workflow_applier(payload: Dict[str, Any]) -> Dict[str, Any]:
    missing = require_fields(
        payload,
        ["target_repo", "victim_account", "workflow_path", "original_workflow_yaml", "minimized_workflow_yaml"],
    )
    if missing:
        return failure("WORKFLOW_PARSE_ERROR", f"missing required field: {missing}")

    target = payload["target_repo"]
    victim = payload["victim_account"]
    workflow_path = payload["workflow_path"]
    base_branch = payload.get("base_branch") or "main"
    original_text = payload["original_workflow_yaml"]
    minimized_text = payload["minimized_workflow_yaml"]
    checks = payload.get("checks") or {}
    commit_message = payload.get("commit_message") or "Apply minimized workflow"

    token = _get_token(victim)
    if not token:
        return failure("AUTH_REQUIRED", "victim token missing", {"token_env": victim.get("token_env", "GITHUB_TOKEN")})

    log_event(
        "workflow_applier.start",
        "applying minimized workflow",
        target_repo=f"{target.get('owner')}/{target.get('repo')}",
        workflow_path=workflow_path,
        base_branch=base_branch,
    )

    try:
        original_cfg = load_workflow_yaml(original_text)
        minimized_cfg = load_workflow_yaml(minimized_text)
    except WorkflowParseError as exc:
        return failure("WORKFLOW_PARSE_ERROR", f"workflow parse error: {exc}")

    summary = {
        "on_unchanged": True,
        "permissions_unchanged": True,
        "gating_superset": True,
        "name_unchanged": True,
        "warnings": [],
    }

    if bool(checks.get("enforce_on", True)):
        summary["on_unchanged"] = _compare_on(original_cfg, minimized_cfg)
        if not summary["on_unchanged"]:
            return failure("TRIGGER_MISMATCH", "minimized workflow changed triggers/on-filters (not allowed)")

    if bool(checks.get("enforce_permissions", True)):
        summary["permissions_unchanged"] = _compare_permissions(original_cfg, minimized_cfg)
        if not summary["permissions_unchanged"]:
            return failure("WORKFLOW_PARSE_ERROR", "minimized workflow changed permissions (not allowed)")

    if bool(checks.get("enforce_name", True)):
        summary["name_unchanged"] = _compare_name(original_cfg, minimized_cfg)
        if not summary["name_unchanged"]:
            return failure("WORKFLOW_PARSE_ERROR", "minimized workflow changed workflow name (not allowed)")

    if bool(checks.get("enforce_gating_superset", True)):
        ok, warnings = _gating_superset(original_cfg, minimized_cfg)
        summary["gating_superset"] = ok
        summary["warnings"].extend(warnings)
        if not ok:
            return failure("WORKFLOW_PARSE_ERROR", "minimized workflow removed gating checks (not allowed)", {"warnings": warnings})

    patch_diff = _diff(original_text, minimized_text)

    try:
        result = git_commit_files(
            target["owner"],
            target["repo"],
            base_branch,
            commit_message,
            [{"path": workflow_path, "content_base64": _encode_text(minimized_text), "mode": "modify"}],
            token=token,
        )
    except GithubApiError as exc:
        return failure("API_ERROR", f"failed to commit minimized workflow: {exc}")

    data = {
        "applied": True,
        "commit_sha": result.get("commit_sha"),
        "patch_diff": patch_diff,
        "checks_summary": summary,
    }
    warnings = summary.get("warnings") or []
    log_event("workflow_applier.done", "minimized workflow applied", commit_sha=result.get("commit_sha"), ts=now_iso())
    return success(data, warnings=warnings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_workflow_applier(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()

