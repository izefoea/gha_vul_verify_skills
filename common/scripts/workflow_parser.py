import re
from typing import Any, Dict, List, Tuple

try:
    import yaml
except Exception as exc:  # pragma: no cover - handled by caller
    yaml = None
    _yaml_import_error = exc
else:
    _yaml_import_error = None


class WorkflowParseError(Exception):
    pass


def load_workflow_yaml(text: str) -> Dict[str, Any]:
    if yaml is None:
        raise WorkflowParseError(f"PyYAML not available: {_yaml_import_error}")
    try:
        data = yaml.safe_load(text) or {}
        # PyYAML follows YAML 1.1 by default and may parse the top-level key `on` as boolean True.
        # GitHub Actions uses `on` as a literal key, so normalize this common pitfall.
        if isinstance(data, dict) and "on" not in data and True in data and isinstance(data.get(True), (dict, list, str)):
            data["on"] = data.pop(True)
        return data
    except Exception as exc:
        raise WorkflowParseError(str(exc))


def normalize_on(on_value: Any) -> Dict[str, Any]:
    if isinstance(on_value, str):
        return {on_value: {}}
    if isinstance(on_value, list):
        return {event: {} for event in on_value}
    if isinstance(on_value, dict):
        return on_value
    return {}


def extract_event_filters(on_config: Dict[str, Any], event_name: str) -> Dict[str, List[str]]:
    event_cfg = on_config.get(event_name, {}) or {}
    if isinstance(event_cfg, list):
        event_cfg = {"types": event_cfg}
    if not isinstance(event_cfg, dict):
        event_cfg = {}

    def _as_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item) for item in value]
        return [str(value)]

    return {
        "types": _as_list(event_cfg.get("types")),
        "branches": _as_list(event_cfg.get("branches")),
        "branches_ignore": _as_list(event_cfg.get("branches-ignore")),
        "paths": _as_list(event_cfg.get("paths")),
        "paths_ignore": _as_list(event_cfg.get("paths-ignore")),
    }


def extract_gating(config: Dict[str, Any]) -> Dict[str, List[str]]:
    job_if = []
    step_if = []
    script_checks = []

    jobs = config.get("jobs") or {}
    if isinstance(jobs, dict):
        for job in jobs.values():
            if isinstance(job, dict) and "if" in job:
                job_if.append(str(job.get("if")))
            steps = job.get("steps") if isinstance(job, dict) else None
            if isinstance(steps, list):
                for step in steps:
                    if isinstance(step, dict) and "if" in step:
                        step_if.append(str(step.get("if")))
                    if isinstance(step, dict) and "run" in step:
                        run_text = str(step.get("run"))
                        if "if " in run_text or "${{" in run_text:
                            script_checks.append(run_text[:200])

    return {"job_if": job_if, "step_if": step_if, "script_checks": script_checks}


def detect_slots(workflow_text: str) -> List[Tuple[str, str]]:
    slots = []
    for match in re.findall(r"secrets\.([A-Za-z0-9_]+)", workflow_text):
        slots.append((match, "secret"))
    for match in re.findall(r"vars\.([A-Za-z0-9_]+)", workflow_text):
        slots.append((match, "var"))
    return sorted(set(slots))
