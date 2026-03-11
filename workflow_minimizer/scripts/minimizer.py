import argparse
import difflib
import os
import sys
from typing import Any, Dict

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from common.scripts.skill_utils import failure, load_json_input, log_event, success, write_json_output


def _build_prompt(payload: Dict[str, Any]) -> str:
    constraints = payload.get("constraints") or {}
    must_preserve = "\n".join(constraints.get("must_preserve") or [])
    can_simplify = "\n".join(constraints.get("can_simplify") or [])
    return (
        "You are minimizing a GitHub Actions workflow.\n"
        "Return JSON with keys: minimized_workflow_yaml, rationale, preserved_items_checklist.\n"
        "Do not relax triggers, permissions, or gating. Keep vulnerable action@ref intact.\n\n"
        f"Workflow YAML:\n{payload.get('workflow_yaml','')}\n\n"
        f"Must Preserve:\n{must_preserve}\n\n"
        f"Can Simplify:\n{can_simplify}\n\n"
        f"Failure Observation:\n{payload.get('failure_observation','')}\n"
    )


def _diff(original: str, minimized: str) -> str:
    diff = difflib.unified_diff(
        original.splitlines(),
        minimized.splitlines(),
        fromfile="original",
        tofile="minimized",
        lineterm="",
    )
    return "\n".join(diff)


def run_workflow_minimizer(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not payload.get("workflow_yaml"):
        return failure("WORKFLOW_PARSE_ERROR", "workflow_yaml is required")

    llm_output = payload.get("llm_output")
    if not llm_output:
        log_event("workflow_minimizer.prompt", "LLM output missing; returning prompt", workflow_path=payload.get("workflow_path"))
        prompt = _build_prompt(payload)
        return failure(
            "LLM_REQUIRED",
            "LLM output required to produce minimized workflow",
            {"prompt": prompt},
            ["Send prompt to LLM and rerun with llm_output"],
        )

    minimized = llm_output.get("minimized_workflow_yaml")
    rationale = llm_output.get("rationale") or []
    checklist = llm_output.get("preserved_items_checklist") or []
    if not minimized:
        return failure("WORKFLOW_PARSE_ERROR", "llm_output.minimized_workflow_yaml is required")

    patch_diff = llm_output.get("patch_diff")
    if not patch_diff:
        patch_diff = _diff(payload.get("workflow_yaml", ""), minimized)

    log_event("workflow_minimizer.done", "minimized workflow ready", minimized_len=len(minimized))
    return success(
        {
            "minimized_workflow_yaml": minimized,
            "patch_diff": patch_diff,
            "rationale": rationale,
            "preserved_items_checklist": checklist,
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="Path to JSON input (defaults to stdin)")
    args = parser.parse_args()
    payload = load_json_input(args.input)
    result = run_workflow_minimizer(payload)
    write_json_output(result)


if __name__ == "__main__":
    main()
