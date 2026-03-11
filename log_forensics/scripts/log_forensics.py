import argparse
import os
import re
import sys
from typing import Any, Dict, List, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.github_api import (
    GithubApiError,
    github_download_run_logs,
    github_get_run,
    github_get_run_jobs,
    github_list_artifacts,
)
from common.scripts.skill_utils import (
    failure,
    load_json_input,
    log_event,
    now_iso,
    require_fields,
    success,
    write_json_output,
)


def _parse_run_id(run_id: Optional[int], run_url: Optional[str]) -> Optional[int]:
    if run_id:
        return int(run_id)
    if not run_url:
        return None
    match = re.search(r"/runs/(\d+)", run_url)
    if match:
        return int(match.group(1))
    return None


def _match_signals(logs: str, signals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    evidence = []
    for signal in signals:
        kind = signal.get("kind")
        if kind == "log_regex":
            pattern = signal.get("pattern")
            if pattern and re.search(pattern, logs, re.MULTILINE):
                snippet = _extract_snippet(logs, pattern)
                evidence.append({"type": "log", "snippet": snippet, "marker": pattern})
    return evidence


def _extract_snippet(logs: str, pattern: str, max_lines: int = 12) -> str:
    lines = logs.splitlines()
    for idx, line in enumerate(lines):
        if re.search(pattern, line):
            start = max(idx - 3, 0)
            end = min(idx + 3, len(lines))
            snippet = "\n".join(lines[start:end])
            return "\n".join(snippet.splitlines()[:max_lines])
    return ""


def run_log_forensics(payload: Dict[str, Any]) -> Dict[str, Any]:
    missing = require_fields(payload, ["target_repo", "evidence_spec"])
    if missing:
        return failure("WORKFLOW_PARSE_ERROR", f"missing required field: {missing}")

    target = payload["target_repo"]
    evidence_spec = payload["evidence_spec"]
    run_id = _parse_run_id(payload.get("run_id"), payload.get("run_url"))
    token_env = payload.get("token_env") or "GITHUB_TOKEN"
    token = os.getenv(token_env, "")
    log_event("log_forensics.start", "starting log forensics", target_repo=f"{target.get('owner')}/{target.get('repo')}", run_id=run_id)

    if not run_id:
        return failure("NO_RUN_FOUND", "run_id or run_url is required")

    try:
        run_info = github_get_run(target["owner"], target["repo"], run_id, token=token)
        jobs = github_get_run_jobs(target["owner"], target["repo"], run_id, token=token)
        logs_result = github_download_run_logs(target["owner"], target["repo"], run_id, token=token)
    except GithubApiError as exc:
        return failure("API_ERROR", f"run fetch failed: {exc}")

    if run_info.get("status") != "completed":
        return failure("TIMEOUT", "run not completed", {"status": run_info.get("status")})

    logs_text = logs_result.get("logs_text", "")
    success_signals = evidence_spec.get("success_signals") or []
    negative_signals = evidence_spec.get("negative_signals") or []

    evidence = _match_signals(logs_text, success_signals)
    negative_hits = _match_signals(logs_text, negative_signals)

    artifacts = github_list_artifacts(target["owner"], target["repo"], run_id, token=token).get("artifacts", [])
    for signal in success_signals:
        if signal.get("kind") == "artifact_exists":
            name_regex = signal.get("name_regex")
            for artifact in artifacts:
                if name_regex and re.search(name_regex, artifact.get("name", "")):
                    evidence.append({"type": "artifact", "name": artifact.get("name"), "id": artifact.get("id")})

    verdict = "exploitable" if evidence else "not_reproducible"
    block_reason = None
    if negative_hits:
        verdict = "blocked"
        block_reason = "filters"
    if run_info.get("conclusion") == "skipped":
        verdict = "blocked"
        block_reason = "filters"
    if run_info.get("conclusion") == "failure" and not evidence:
        verdict = "blocked"
        block_reason = "env"

    evidence_pack = {
        "meta": {
            "target_repo": f"{target['owner']}/{target['repo']}",
            "tested_at_iso": now_iso(),
            "vuln_id": None,
            "notes": None,
        },
        "attempts": payload.get("attempts") or [],
        "run": {
            "run_id": run_id,
            "run_url": payload.get("run_url") or run_info.get("html_url"),
            "event": run_info.get("event"),
            "conclusion": run_info.get("conclusion"),
        },
        "analysis": {
            "triggered": True,
            "reached_vuln_step": bool(evidence),
            "evidence": evidence,
            "verdict": verdict,
            "block_reason": block_reason,
        },
    }

    jobs_summary = {"jobs": [job.get("name") for job in jobs.get("jobs", [])]}
    warnings = []
    if not evidence:
        warnings.append("no success signals matched; consider stronger EvidenceSpec patterns")

    return success({"evidence_pack": evidence_pack, "jobs_summary": jobs_summary}, warnings=warnings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_log_forensics(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()
