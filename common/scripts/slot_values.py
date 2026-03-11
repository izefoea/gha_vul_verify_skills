import json
import os
from typing import Any, Dict, List, Tuple

from common.scripts.github_api import GithubApiError, github_set_repo_secret, github_set_repo_variable
from common.scripts.skill_utils import load_json_file


def load_slot_values(options: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    direct = options.get("slot_values")
    if isinstance(direct, dict):
        return {"vars": dict(direct.get("vars") or {}), "secrets": dict(direct.get("secrets") or {})}

    raw = os.getenv("PALADIN_SLOT_VALUES_JSON", "").strip()
    if raw:
        try:
            data = json.loads(raw)
            return {"vars": dict(data.get("vars") or {}), "secrets": dict(data.get("secrets") or {})}
        except Exception:
            return {"vars": {}, "secrets": {}}

    path = os.getenv("PALADIN_SLOT_VALUES_PATH", "").strip()
    if path:
        try:
            data = load_json_file(path)
            return {"vars": dict(data.get("vars") or {}), "secrets": dict(data.get("secrets") or {})}
        except Exception:
            return {"vars": {}, "secrets": {}}

    return {"vars": {}, "secrets": {}}


def seed_slots(
    owner: str,
    repo: str,
    slots: List[Dict[str, str]],
    slot_values: Dict[str, Dict[str, str]],
    token: str,
    require_all: bool = False,
) -> Dict[str, Any]:
    seeded = {"vars": [], "secrets": [], "missing": []}
    for slot in slots:
        name = slot.get("name")
        kind = slot.get("kind")
        if not name or kind not in ("var", "secret"):
            continue
        if kind == "var":
            if name in slot_values.get("vars", {}):
                github_set_repo_variable(owner, repo, name, slot_values["vars"][name], token=token)
                seeded["vars"].append(name)
            else:
                seeded["missing"].append({"name": name, "kind": "var"})
        else:
            if name in slot_values.get("secrets", {}):
                github_set_repo_secret(owner, repo, name, slot_values["secrets"][name], token=token)
                seeded["secrets"].append(name)
            else:
                seeded["missing"].append({"name": name, "kind": "secret"})
    if require_all and seeded["missing"]:
        raise GithubApiError(f"missing slot values: {seeded['missing']}")
    return seeded

