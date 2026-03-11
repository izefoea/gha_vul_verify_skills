import os
from typing import Dict, Optional


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and ((value[0] == value[-1] == '"') or (value[0] == value[-1] == "'")):
        return value[1:-1]
    return value


def parse_env_file(text: str) -> Dict[str, str]:
    env: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = _strip_quotes(value.strip())
        if not key:
            continue
        env[key] = value
    return env


def load_env_file(path: str) -> Dict[str, str]:
    with open(path, "r", encoding="utf-8") as handle:
        return parse_env_file(handle.read())


def apply_env(env: Dict[str, str], override: bool = False) -> None:
    for key, value in env.items():
        if not override and key in os.environ:
            continue
        os.environ[key] = value


def maybe_load_env_file(path: str, override: bool = False) -> Optional[Dict[str, str]]:
    if not path:
        return None
    if not os.path.exists(path):
        return None
    env = load_env_file(path)
    apply_env(env, override=override)
    return env

