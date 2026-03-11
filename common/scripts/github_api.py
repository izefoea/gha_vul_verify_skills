import base64
import json
import os
import sys
import time
import zipfile
from io import BytesIO
from typing import Any, Dict, List, Optional

import requests

DEFAULT_API = os.getenv("GITHUB_API_URL", "https://api.github.com")
DEFAULT_TOKEN = os.getenv("GITHUB_TOKEN", "")
HTTP_DEBUG = os.getenv("PALADIN_SKILLS_HTTP_DEBUG", "").lower() in ("1", "true", "yes", "on")


class GithubApiError(Exception):
    pass


class GithubDependencyError(GithubApiError):
    pass


def _log_http(event: str, payload: Dict[str, Any]) -> None:
    if not HTTP_DEBUG:
        return
    payload = {"event": event, **payload}
    try:
        sys.stderr.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        sys.stderr.write("\n")
    except Exception:
        return


def _headers(token: Optional[str]) -> Dict[str, str]:
    hdrs = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "paladin-skills",
    }
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    return hdrs


def _request(method: str, url: str, token: Optional[str], **kwargs: Any) -> requests.Response:
    _log_http("http.request", {"method": method, "url": url})
    response = requests.request(method, url, headers=_headers(token), **kwargs)
    if response.status_code >= 400:
        request_id = response.headers.get("X-GitHub-Request-Id")
        _log_http(
            "http.error",
            {
                "method": method,
                "url": url,
                "status": response.status_code,
                "request_id": request_id,
                "body": response.text[:2000],
            },
        )
        suffix = f" request_id={request_id}" if request_id else ""
        raise GithubApiError(f"{method} {url} failed: {response.status_code}{suffix} {response.text}")
    _log_http("http.response", {"method": method, "url": url, "status": response.status_code})
    return response


def github_get_repo(owner: str, repo: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}", token)
    data = resp.json()
    return {
        "id": data.get("id"),
        "default_branch": data.get("default_branch"),
        "is_fork": data.get("fork"),
        "visibility": data.get("visibility"),
        "html_url": data.get("html_url"),
        "has_issues": data.get("has_issues"),
        "parent_full_name": (data.get("parent") or {}).get("full_name") if isinstance(data.get("parent"), dict) else None,
    }


def github_get_workflows(owner: str, repo: str, ref: Optional[str] = None, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/workflows", token)
    data = resp.json()
    workflows = []
    for wf in data.get("workflows", []):
        workflows.append({
            "id": wf.get("id"),
            "path": wf.get("path"),
            "name": wf.get("name"),
            "state": wf.get("state"),
        })
    return {"workflows": workflows}


def github_list_forks(owner: str, repo: str, per_page: int = 100, page: int = 1, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request(
        "GET",
        f"{api_url}/repos/{owner}/{repo}/forks",
        token,
        params={"per_page": per_page, "page": page},
    )
    forks = []
    for item in resp.json() or []:
        forks.append(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "full_name": item.get("full_name"),
                "owner": (item.get("owner") or {}).get("login"),
                "html_url": item.get("html_url"),
            }
        )
    return {"forks": forks}


def github_find_fork_repo(
    src_owner: str,
    src_repo: str,
    fork_owner: str,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Optional[Dict[str, Any]]:
    data = github_list_forks(src_owner, src_repo, per_page=100, page=1, token=token, api_url=api_url)
    for fork in data.get("forks", []):
        if fork.get("owner") == fork_owner:
            return fork
    return None


def github_get_workflow_file(owner: str, repo: str, path: str, ref: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/contents/{path}", token, params={"ref": ref})
    data = resp.json()
    if data.get("encoding") == "base64":
        content = base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")
    else:
        content = data.get("content", "")
    return {"content": content, "sha": data.get("sha")}


def github_fork_repo(src_owner: str, src_repo: str, dst_owner: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("POST", f"{api_url}/repos/{src_owner}/{src_repo}/forks", token, json={"owner": dst_owner})
    data = resp.json()
    return {"fork_owner": data.get("owner", {}).get("login"), "fork_repo": data.get("name"), "html_url": data.get("html_url")}


def github_wait_fork_ready(owner: str, repo: str, timeout_sec: int = 600, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    start = time.time()
    while time.time() - start < timeout_sec:
        try:
            info = github_get_repo(owner, repo, token=token, api_url=api_url)
            return {"ready": True, "default_branch": info.get("default_branch")}
        except GithubApiError:
            time.sleep(3)
    raise GithubApiError("fork not ready within timeout")


def github_update_repo(owner: str, repo: str, updates: Dict[str, Any], token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("PATCH", f"{api_url}/repos/{owner}/{repo}", token, json=updates)
    data = resp.json()
    return {"name": data.get("name"), "full_name": data.get("full_name"), "html_url": data.get("html_url"), "has_issues": data.get("has_issues")}


def github_ensure_issues_enabled(owner: str, repo: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    info = github_get_repo(owner, repo, token=token, api_url=api_url)
    if info.get("has_issues") is True:
        return {"enabled": True, "changed": False}
    github_update_repo(owner, repo, {"has_issues": True}, token=token, api_url=api_url)
    return {"enabled": True, "changed": True}


def github_get_actions_permissions(owner: str, repo: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/permissions", token)
    data = resp.json()
    return {"enabled": data.get("enabled"), "allowed_actions": data.get("allowed_actions")}


def github_set_actions_permissions(
    owner: str,
    repo: str,
    enabled: bool,
    allowed_actions: str = "all",
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    _request(
        "PUT",
        f"{api_url}/repos/{owner}/{repo}/actions/permissions",
        token,
        json={"enabled": bool(enabled), "allowed_actions": allowed_actions},
    )
    return {"enabled": bool(enabled), "allowed_actions": allowed_actions}


def github_ensure_actions_enabled(owner: str, repo: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    current = github_get_actions_permissions(owner, repo, token=token, api_url=api_url)
    if current.get("enabled") is True:
        return {"enabled": True, "changed": False, "allowed_actions": current.get("allowed_actions")}
    updated = github_set_actions_permissions(owner, repo, True, allowed_actions="all", token=token, api_url=api_url)
    return {"enabled": True, "changed": True, "allowed_actions": updated.get("allowed_actions")}


def github_ensure_repo_ready(
    owner: str,
    repo: str,
    token: Optional[str] = None,
    ensure_actions: bool = True,
    ensure_issues: bool = True,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {"owner": owner, "repo": repo, "actions": None, "issues": None}
    if ensure_issues:
        result["issues"] = github_ensure_issues_enabled(owner, repo, token=token, api_url=api_url)
    if ensure_actions:
        result["actions"] = github_ensure_actions_enabled(owner, repo, token=token, api_url=api_url)
    return result


def github_get_repo_secret_public_key(owner: str, repo: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/secrets/public-key", token)
    data = resp.json()
    return {"key_id": data.get("key_id"), "key": data.get("key")}


def _encrypt_actions_secret_value(public_key_b64: str, value: str) -> str:
    try:
        from nacl import encoding, public  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise GithubDependencyError(
            "PyNaCl is required to set repo secrets via the GitHub API (pip install pynacl). "
            f"Import error: {exc}"
        )

    public_key = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(public_key)
    encrypted = sealed_box.encrypt(value.encode("utf-8"))
    return base64.b64encode(encrypted).decode("utf-8")


def github_set_repo_secret(
    owner: str,
    repo: str,
    name: str,
    value: str,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    pk = github_get_repo_secret_public_key(owner, repo, token=token, api_url=api_url)
    encrypted_value = _encrypt_actions_secret_value(pk.get("key") or "", value)
    _request(
        "PUT",
        f"{api_url}/repos/{owner}/{repo}/actions/secrets/{name}",
        token,
        json={"encrypted_value": encrypted_value, "key_id": pk.get("key_id")},
    )
    return {"name": name, "updated": True}


def github_set_repo_variables_bulk(
    owner: str,
    repo: str,
    variables: Dict[str, str],
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    updated = []
    for name, value in variables.items():
        github_set_repo_variable(owner, repo, name, value, token=token, api_url=api_url)
        updated.append(name)
    return {"updated": updated}


def github_set_repo_secrets_bulk(
    owner: str,
    repo: str,
    secrets: Dict[str, str],
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    updated = []
    for name, value in secrets.items():
        github_set_repo_secret(owner, repo, name, value, token=token, api_url=api_url)
        updated.append(name)
    return {"updated": updated}


def github_resolve_workflow_id(owner: str, repo: str, workflow_path: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> int:
    workflows = github_get_workflows(owner, repo, token=token, api_url=api_url).get("workflows", [])
    for wf in workflows:
        if wf.get("path") == workflow_path:
            return int(wf.get("id"))
    raise GithubApiError(f"workflow id not found for path: {workflow_path}")


def github_list_workflow_runs_for_workflow(
    owner: str,
    repo: str,
    workflow_id: int,
    event: Optional[str] = None,
    branch: Optional[str] = None,
    actor: Optional[str] = None,
    created_after_iso: Optional[str] = None,
    per_page: int = 50,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {"per_page": per_page}
    if event:
        params["event"] = event
    if branch:
        params["branch"] = branch
    if actor:
        params["actor"] = actor
    if created_after_iso:
        params["created"] = f">={created_after_iso}"

    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/workflows/{workflow_id}/runs", token, params=params)
    data = resp.json()
    runs = []
    for run in data.get("workflow_runs", []):
        runs.append(
            {
                "id": run.get("id"),
                "html_url": run.get("html_url"),
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "event": run.get("event"),
                "head_branch": run.get("head_branch"),
                "head_sha": run.get("head_sha"),
                "created_at": run.get("created_at"),
            }
        )
    return {"runs": runs}


def github_wait_workflow_run_appears(
    owner: str,
    repo: str,
    workflow_id: int,
    event: Optional[str],
    branch: Optional[str],
    actor: Optional[str],
    created_after_iso: str,
    timeout_sec: int = 120,
    poll_sec: int = 5,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    start = time.time()
    while time.time() - start < timeout_sec:
        runs = github_list_workflow_runs_for_workflow(
            owner,
            repo,
            workflow_id,
            event=event,
            branch=branch,
            actor=actor,
            created_after_iso=created_after_iso,
            per_page=10,
            token=token,
            api_url=api_url,
        ).get("runs", [])
        if runs:
            return {"run": runs[0], "runs": runs}
        time.sleep(poll_sec)
    return {"run": None, "runs": []}


def git_create_branch(owner: str, repo: str, base_ref: str, new_branch: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    ref_resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/git/ref/heads/{base_ref}", token)
    base_sha = ref_resp.json().get("object", {}).get("sha")
    create_resp = _request("POST", f"{api_url}/repos/{owner}/{repo}/git/refs", token, json={"ref": f"refs/heads/{new_branch}", "sha": base_sha})
    data = create_resp.json()
    return {"ref": data.get("ref"), "sha": data.get("object", {}).get("sha")}


def _get_branch_commit(owner: str, repo: str, branch: str, token: Optional[str], api_url: str) -> str:
    ref_resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/git/ref/heads/{branch}", token)
    return ref_resp.json().get("object", {}).get("sha")


def _get_commit_tree(owner: str, repo: str, commit_sha: str, token: Optional[str], api_url: str) -> str:
    commit_resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/git/commits/{commit_sha}", token)
    return commit_resp.json().get("tree", {}).get("sha")


def _create_blob(owner: str, repo: str, content_base64: str, token: Optional[str], api_url: str) -> str:
    raw = base64.b64decode(content_base64)
    blob_resp = _request(
        "POST",
        f"{api_url}/repos/{owner}/{repo}/git/blobs",
        token,
        json={"content": raw.decode("utf-8", errors="replace"), "encoding": "utf-8"},
    )
    return blob_resp.json().get("sha")


def git_commit_files(
    owner: str,
    repo: str,
    branch: str,
    commit_message: str,
    files: List[Dict[str, Any]],
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    commit_sha = _get_branch_commit(owner, repo, branch, token, api_url)
    tree_sha = _get_commit_tree(owner, repo, commit_sha, token, api_url)

    tree_entries = []
    for item in files:
        path = item.get("path")
        mode = item.get("mode")
        if mode == "delete":
            tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            continue
        blob_sha = _create_blob(owner, repo, item.get("content_base64", ""), token, api_url)
        tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob_sha})

    tree_resp = _request(
        "POST",
        f"{api_url}/repos/{owner}/{repo}/git/trees",
        token,
        json={"base_tree": tree_sha, "tree": tree_entries},
    )
    new_tree_sha = tree_resp.json().get("sha")

    commit_resp = _request(
        "POST",
        f"{api_url}/repos/{owner}/{repo}/git/commits",
        token,
        json={"message": commit_message, "tree": new_tree_sha, "parents": [commit_sha]},
    )
    new_commit_sha = commit_resp.json().get("sha")

    _request(
        "PATCH",
        f"{api_url}/repos/{owner}/{repo}/git/refs/heads/{branch}",
        token,
        json={"sha": new_commit_sha, "force": False},
    )

    return {"commit_sha": new_commit_sha, "tree_sha": new_tree_sha}


def github_create_pull_request(
    base_owner: str,
    base_repo: str,
    head_owner: str,
    head_branch: str,
    base_branch: str,
    title: str,
    body: str,
    draft: bool = False,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    resp = _request(
        "POST",
        f"{api_url}/repos/{base_owner}/{base_repo}/pulls",
        token,
        json={
            "title": title,
            "body": body,
            "head": f"{head_owner}:{head_branch}",
            "base": base_branch,
            "draft": draft,
        },
    )
    data = resp.json()
    return {"number": data.get("number"), "html_url": data.get("html_url")}


def github_create_issue(owner: str, repo: str, title: str, body: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("POST", f"{api_url}/repos/{owner}/{repo}/issues", token, json={"title": title, "body": body})
    data = resp.json()
    return {"number": data.get("number"), "html_url": data.get("html_url")}


def github_create_issue_comment(owner: str, repo: str, issue_number: int, body: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request(
        "POST",
        f"{api_url}/repos/{owner}/{repo}/issues/{issue_number}/comments",
        token,
        json={"body": body},
    )
    data = resp.json()
    return {"id": data.get("id"), "html_url": data.get("html_url")}


def github_list_workflow_runs(
    owner: str,
    repo: str,
    event: Optional[str] = None,
    branch: Optional[str] = None,
    actor: Optional[str] = None,
    created_after_iso: Optional[str] = None,
    per_page: int = 50,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {"per_page": per_page}
    if event:
        params["event"] = event
    if branch:
        params["branch"] = branch
    if actor:
        params["actor"] = actor
    if created_after_iso:
        params["created"] = f">={created_after_iso}"

    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs", token, params=params)
    data = resp.json()
    runs = []
    for run in data.get("workflow_runs", []):
        runs.append({
            "id": run.get("id"),
            "html_url": run.get("html_url"),
            "status": run.get("status"),
            "conclusion": run.get("conclusion"),
            "event": run.get("event"),
            "head_branch": run.get("head_branch"),
            "head_sha": run.get("head_sha"),
            "created_at": run.get("created_at"),
        })
    return {"runs": runs}


def github_approve_workflow_run(owner: str, repo: str, run_id: int, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    _request("POST", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}/approve", token)
    return {"approved": True}


def github_wait_run(
    owner: str,
    repo: str,
    run_id: int,
    timeout_sec: int = 1800,
    poll_sec: int = 10,
    token: Optional[str] = None,
    api_url: str = DEFAULT_API,
    auto_approve: bool = False,
) -> Dict[str, Any]:
    start = time.time()
    approved_once = False
    while time.time() - start < timeout_sec:
        resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}", token)
        data = resp.json()
        if data.get("status") == "action_required":
            if auto_approve and not approved_once:
                github_approve_workflow_run(owner, repo, run_id, token=token, api_url=api_url)
                approved_once = True
                time.sleep(2)
                continue
            if not auto_approve:
                raise GithubApiError("workflow run requires approval (action_required)")
            time.sleep(poll_sec)
            continue
        if data.get("status") == "completed":
            return {"status": "completed", "conclusion": data.get("conclusion"), "html_url": data.get("html_url")}
        time.sleep(poll_sec)
    raise GithubApiError("run did not complete within timeout")


def github_get_run(owner: str, repo: str, run_id: int, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}", token)
    data = resp.json()
    return {
        "id": data.get("id"),
        "html_url": data.get("html_url"),
        "status": data.get("status"),
        "conclusion": data.get("conclusion"),
        "event": data.get("event"),
    }


def github_get_run_jobs(owner: str, repo: str, run_id: int, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}/jobs", token)
    data = resp.json()
    jobs = []
    for job in data.get("jobs", []):
        steps = []
        for step in job.get("steps", []) or []:
            steps.append({"name": step.get("name"), "conclusion": step.get("conclusion"), "number": step.get("number")})
        jobs.append({"id": job.get("id"), "name": job.get("name"), "conclusion": job.get("conclusion"), "steps": steps})
    return {"jobs": jobs}


def github_download_run_logs(owner: str, repo: str, run_id: int, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}/logs", token)
    content_type = resp.headers.get("Content-Type", "")
    if "zip" in content_type or resp.content.startswith(b"PK"):
        zipped = zipfile.ZipFile(BytesIO(resp.content))
        texts = []
        for name in zipped.namelist():
            with zipped.open(name) as handle:
                texts.append(handle.read().decode("utf-8", errors="replace"))
        return {"logs_text": "\n".join(texts), "source": "zip"}
    return {"logs_text": resp.text, "source": "text"}


def github_list_artifacts(owner: str, repo: str, run_id: int, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    resp = _request("GET", f"{api_url}/repos/{owner}/{repo}/actions/runs/{run_id}/artifacts", token)
    data = resp.json()
    artifacts = []
    for art in data.get("artifacts", []):
        artifacts.append({
            "id": art.get("id"),
            "name": art.get("name"),
            "size_in_bytes": art.get("size_in_bytes"),
            "expired": art.get("expired"),
        })
    return {"artifacts": artifacts}


def github_set_repo_variable(owner: str, repo: str, name: str, value: str, token: Optional[str] = None, api_url: str = DEFAULT_API) -> Dict[str, Any]:
    _request(
        "PUT",
        f"{api_url}/repos/{owner}/{repo}/actions/variables/{name}",
        token,
        json={"name": name, "value": value},
    )
    return {"name": name, "updated": True}
