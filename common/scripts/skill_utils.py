import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from common.scripts.env_loader import maybe_load_env_file


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_json_input(path: Optional[str]) -> Dict[str, Any]:
    maybe_load_local_env()
    if path:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    data = sys.stdin.read().strip()
    if not data:
        return {}
    return json.loads(data)

def load_json_file(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json_output(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True))
    sys.stdout.write("\n")


def success(data: Dict[str, Any], warnings: Optional[list] = None) -> Dict[str, Any]:
    return {"ok": True, "data": data, "warnings": warnings or []}


def failure(code: str, message: str, details: Optional[Dict[str, Any]] = None, suggestions: Optional[list] = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "error": {"code": code, "message": message, "details": details or {}},
        "suggested_next_actions": suggestions or [],
    }


def require_fields(data: Dict[str, Any], fields: list) -> Optional[str]:
    for field in fields:
        if field not in data:
            return field
    return None


def log_event(event: str, message: str, **fields: Any) -> None:
    payload = {"ts": now_iso(), "event": event, "message": message, **fields}
    sys.stderr.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    sys.stderr.write("\n")


def short_marker(attempt_id: str) -> str:
    return f"[ATTEMPT:{attempt_id}]"


def compute_payload_digest(marker: str, payload_text: str, note: Optional[str] = None) -> Dict[str, Any]:
    return {
        "marker": marker,
        "sha256": sha256_text(payload_text),
        "note": note,
    }


_LOCAL_ENV_LOADED = False


def maybe_load_local_env() -> None:
    global _LOCAL_ENV_LOADED
    if _LOCAL_ENV_LOADED:
        return
    _LOCAL_ENV_LOADED = True

    explicit = os.getenv("PALADIN_ENV_PATH", "").strip()
    if explicit:
        maybe_load_env_file(explicit, override=False)
        return

    skills_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    default_path = os.path.join(skills_root, "local_env.sh")
    maybe_load_env_file(default_path, override=False)
