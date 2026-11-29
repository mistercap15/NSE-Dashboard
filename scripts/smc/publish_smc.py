#!/usr/bin/env python3
"""Read and write smc_setups.json in the private data repo.

Auth: SMC_DATA_GITHUB_TOKEN (fine-scoped PAT, contents:read/write on the
private repo). The token is never printed, logged, or included in errors.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request

DEFAULT_REPO = "mistercap15/nse-data-mcp"
DEFAULT_BRANCH = "smc-data"
DEFAULT_PATH = "data/smc/smc_setups.json"
API = "https://api.github.com"
UA = "nse-dashboard-smc-publisher"


def scrub(text: str) -> str:
    tok = os.environ.get("SMC_DATA_GITHUB_TOKEN") or ""
    if tok:
        text = text.replace(tok, "[REDACTED]")
    return re.sub(r"(?i)(token |bearer )[A-Za-z0-9_\-.=]{12,}", r"\1[REDACTED]", text)


def _token() -> str:
    tok = os.environ.get("SMC_DATA_GITHUB_TOKEN") or ""
    if not tok.strip():
        raise RuntimeError(
            "SMC_DATA_GITHUB_TOKEN is not set. Add a fine-scoped PAT with "
            "Contents read/write on the private data repo (see scripts/smc/README.md)."
        )
    return tok


def _headers(token: str, accept: str = "application/vnd.github+json") -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "User-Agent": UA,
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _request(method: str, url: str, token: str, body: dict | None = None, accept: str | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = _headers(token, accept or "application/vnd.github+json")
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as res:
            raw = res.read()
            if not raw:
                return res.status, None
            if "raw" in (accept or ""):
                return res.status, raw
            return res.status, json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", "replace")[:500]
        if e.code == 404:
            return 404, None
        raise RuntimeError(scrub(f"GitHub API {e.code} for {method} {url}: {err}")) from None


def repo_parts(repo: str) -> tuple[str, str]:
    owner, name = repo.split("/", 1)
    return owner, name


def get_file(repo: str, path: str, branch: str) -> tuple[dict | None, str | None]:
    """Return (parsed JSON or None, sha or None). 404 -> (None, None)."""
    token = _token()
    owner, name = repo_parts(repo)
    url = f"{API}/repos/{owner}/{name}/contents/{path}?ref={branch}"
    status, payload = _request("GET", url, token)
    if status == 404 or payload is None:
        return None, None
    sha = payload.get("sha")
    content = payload.get("content") or ""
    decoded = base64.b64decode(content.replace("\n", "")).decode("utf-8")
    return json.loads(decoded), sha


def _get_default_sha(repo: str, token: str) -> str:
    owner, name = repo_parts(repo)
    status, payload = _request("GET", f"{API}/repos/{owner}/{name}", token)
    if status != 200 or not payload:
        raise RuntimeError(scrub("Could not read the data repo metadata."))
    default = payload.get("default_branch") or "main"
    status, ref = _request("GET", f"{API}/repos/{owner}/{name}/git/ref/heads/{default}", token)
    if status != 200 or not ref:
        raise RuntimeError(scrub(f"Could not read default branch {default}."))
    return ref["object"]["sha"]


def ensure_branch(repo: str, branch: str) -> None:
    token = _token()
    owner, name = repo_parts(repo)
    status, _ = _request("GET", f"{API}/repos/{owner}/{name}/git/ref/heads/{branch}", token)
    if status == 200:
        return
    sha = _get_default_sha(repo, token)
    status, _ = _request(
        "POST",
        f"{API}/repos/{owner}/{name}/git/refs",
        token,
        {"ref": f"refs/heads/{branch}", "sha": sha},
    )
    if status not in (200, 201):
        raise RuntimeError(scrub(f"Could not create branch {branch} (HTTP {status})."))


def put_file(repo: str, path: str, branch: str, payload: dict, message: str) -> None:
    token = _token()
    ensure_branch(repo, branch)
    _, sha = get_file(repo, path, branch)
    owner, name = repo_parts(repo)
    body = {
        "message": message,
        "content": base64.b64encode(json.dumps(payload, indent=1).encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha
    status, _ = _request("PUT", f"{API}/repos/{owner}/{name}/contents/{path}", token, body)
    if status not in (200, 201):
        raise RuntimeError(scrub(f"Could not write {path} on {branch} (HTTP {status})."))


def log(*a):
    print(*a, file=sys.stderr, flush=True)
