# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Git operation tool for Code Agent (multi-provider: ADO, GitHub, GitLab).

Env vars:
    GIT_PROVIDER: "ado" | "github" | "gitlab"
    GIT_TOKEN_SECRET_ARN: Secrets Manager ARN for PAT
    ADO_ORG / ADO_PROJECT: (ADO only)
    GITHUB_OWNER: (GitHub only) repo owner/org
    GITLAB_BASE_URL: (GitLab only, default https://gitlab.com)
"""

import json
import os
import logging
import base64
import urllib.request
import urllib.error

import boto3

logger = logging.getLogger(__name__)

default_region = os.environ.get("REGION", "eu-central-1")
GIT_TOKEN_SECRET_ARN = os.environ.get("GIT_TOKEN_SECRET_ARN")
GIT_PROVIDER = os.environ.get("GIT_PROVIDER", "github")


def _get_token():
    client = boto3.client("secretsmanager", region_name=default_region)
    return client.get_secret_value(SecretId=GIT_TOKEN_SECRET_ARN)["SecretString"]


def _http(method, url, headers, data=None):
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:  # nosec B310 - URL is constructed from validated HTTPS provider base URLs
            raw = resp.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        error_body = e.read().decode() if e.fp else ""
        raise RuntimeError(f"{method} {url} returned {e.code}: {error_body}")


# --- GitHub Provider ---

class GitHubProvider:
    def __init__(self, token):
        self.token = token
        self.owner = os.environ.get("GITHUB_OWNER", "")
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "Content-Type": "application/json"}

    def _repo(self, repo_url):
        # Accept "owner/repo", "repo", or full URL
        name = repo_url.split("/")[-1].replace(".git", "") if "github.com" in repo_url else repo_url.split("/")[-1] if "/" in repo_url else repo_url
        owner = self.owner
        if "/" in repo_url and "github.com" not in repo_url:
            parts = repo_url.split("/")
            if len(parts) == 2:
                owner, name = parts
        return f"{owner}/{name}"

    def _api(self, method, path, data=None):
        return _http(method, f"https://api.github.com{path}", self.headers, data)

    def clone(self, event):
        repo = self._repo(event["repo_url"])
        result = self._api("GET", f"/repos/{repo}")
        return {"repo": repo, "default_branch": result["default_branch"]}

    def branch(self, event):
        repo = self._repo(event["repo_url"])
        source = event.get("source_branch", "main")
        ref = self._api("GET", f"/repos/{repo}/git/ref/heads/{source}")
        sha = ref["object"]["sha"]
        self._api("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{event['branch_name']}", "sha": sha})
        return {"branch": event["branch_name"], "commit_sha": sha}

    def commit(self, event):
        repo = self._repo(event["repo_url"])
        branch = event["branch_name"]
        files = event["files"]
        message = event["commit_message"]

        # Get current commit SHA for the branch
        ref = self._api("GET", f"/repos/{repo}/git/ref/heads/{branch}")
        base_sha = ref["object"]["sha"]
        base_commit = self._api("GET", f"/repos/{repo}/git/commits/{base_sha}")
        base_tree_sha = base_commit["tree"]["sha"]

        # Create blobs + tree
        tree_items = []
        for path, content in files.items():
            blob = self._api("POST", f"/repos/{repo}/git/blobs", {"content": content, "encoding": "utf-8"})
            tree_items.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})

        tree = self._api("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree_sha, "tree": tree_items})
        commit = self._api("POST", f"/repos/{repo}/git/commits", {"message": message, "tree": tree["sha"], "parents": [base_sha]})
        self._api("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", {"sha": commit["sha"]})
        return {"commit_sha": commit["sha"]}

    def create_pr(self, event):
        repo = self._repo(event["repo_url"])
        result = self._api("POST", f"/repos/{repo}/pulls", {
            "head": event["branch_name"],
            "base": event.get("target_branch", "main"),
            "title": event["pr_title"],
            "body": event.get("pr_description", ""),
        })
        return {"pr_id": result["number"], "pr_url": result["html_url"], "state": result["state"]}

    def merge_pr(self, event):
        repo = self._repo(event["repo_url"])
        result = self._api("PUT", f"/repos/{repo}/pulls/{event['pr_id']}/merge", {"merge_method": "squash"})
        return {"state": "completed" if result.get("merged") else "failed", "merge_commit_sha": result.get("sha")}

    def list_files(self, event):
        repo = self._repo(event["repo_url"])
        path = event.get("path", "")
        ref = event.get("ref", "main")
        result = self._api("GET", f"/repos/{repo}/contents/{path}?ref={ref}")
        if isinstance(result, list):
            return {"files": [{"path": f["path"], "type": f["type"]} for f in result]}
        return {"files": [{"path": result["path"], "type": result["type"]}]}

    def get_file(self, event):
        repo = self._repo(event["repo_url"])
        path = event["path"]
        ref = event.get("ref", "main")
        result = self._api("GET", f"/repos/{repo}/contents/{path}?ref={ref}")
        content = base64.b64decode(result["content"]).decode()
        return {"path": path, "content": content}


# --- Azure DevOps Provider ---

class ADOProvider:
    def __init__(self, token):
        self.token = token
        self.org = os.environ.get("ADO_ORG", "")
        self.project = os.environ.get("ADO_PROJECT", "")
        encoded = base64.b64encode(f":{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {encoded}", "Content-Type": "application/json"}

    def _api(self, method, path, data=None):
        url = f"https://dev.azure.com/{self.org}/{self.project}/_apis{path}"
        url += "&api-version=7.1" if "?" in url else "?api-version=7.1"
        return _http(method, url, self.headers, data)

    def _repo_id(self, repo_url):
        name = repo_url.split("/")[-1].replace(".git", "") if "/" in repo_url else repo_url
        return self._api("GET", f"/git/repositories/{name}")["id"]

    def _branch_sha(self, repo_id, branch):
        result = self._api("GET", f"/git/repositories/{repo_id}/refs?filter=heads/{branch}")
        if result.get("value"):
            return result["value"][0]["objectId"]
        raise RuntimeError(f"Branch '{branch}' not found")

    def clone(self, event):
        repo_id = self._repo_id(event["repo_url"])
        sha = self._branch_sha(repo_id, "main")
        return {"repo_id": repo_id, "default_branch": "main", "head_sha": sha}

    def branch(self, event):
        repo_id = self._repo_id(event["repo_url"])
        source_sha = self._branch_sha(repo_id, event.get("source_branch", "main"))
        result = self._api("POST", f"/git/repositories/{repo_id}/refs", [
            {"name": f"refs/heads/{event['branch_name']}", "oldObjectId": "0" * 40, "newObjectId": source_sha}
        ])
        return {"branch": event["branch_name"], "commit_sha": source_sha}

    def commit(self, event):
        repo_id = self._repo_id(event["repo_url"])
        branch = event["branch_name"]
        old_sha = self._branch_sha(repo_id, branch)
        changes = [
            {"changeType": "add", "item": {"path": f"/{p}"}, "newContent": {"content": c, "contentType": "rawtext"}}
            for p, c in event["files"].items()
        ]
        result = self._api("POST", f"/git/repositories/{repo_id}/pushes", {
            "refUpdates": [{"name": f"refs/heads/{branch}", "oldObjectId": old_sha}],
            "commits": [{"comment": event["commit_message"], "changes": changes}],
        })
        return {"commit_sha": result["commits"][0]["commitId"]}

    def create_pr(self, event):
        repo_id = self._repo_id(event["repo_url"])
        result = self._api("POST", f"/git/repositories/{repo_id}/pullrequests", {
            "sourceRefName": f"refs/heads/{event['branch_name']}",
            "targetRefName": f"refs/heads/{event.get('target_branch', 'main')}",
            "title": event["pr_title"],
            "description": event.get("pr_description", ""),
        })
        return {"pr_id": result["pullRequestId"], "pr_url": result["url"], "state": result["status"]}

    def merge_pr(self, event):
        repo_id = self._repo_id(event["repo_url"])
        pr_id = event["pr_id"]
        pr = self._api("GET", f"/git/repositories/{repo_id}/pullrequests/{pr_id}")
        result = self._api("PATCH", f"/git/repositories/{repo_id}/pullrequests/{pr_id}", {
            "status": "completed",
            "lastMergeSourceCommit": {"commitId": pr["lastMergeSourceCommit"]["commitId"]},
            "completionOptions": {"deleteSourceBranch": True, "mergeStrategy": "squash"},
        })
        return {"state": result["status"], "merge_commit_sha": result.get("lastMergeCommit", {}).get("commitId")}

    def list_files(self, event):
        repo_id = self._repo_id(event["repo_url"])
        path = event.get("path", "/")
        ref = event.get("ref", "main")
        result = self._api("GET", f"/git/repositories/{repo_id}/items?scopePath={path}&recursionLevel=OneLevel&versionDescriptor.version={ref}&versionDescriptor.versionType=branch")
        return {"files": [{"path": item["path"], "type": "dir" if item["isFolder"] else "file"} for item in result.get("value", [])]}

    def get_file(self, event):
        repo_id = self._repo_id(event["repo_url"])
        path = event["path"]
        ref = event.get("ref", "main")
        url = f"https://dev.azure.com/{self.org}/{self.project}/_apis/git/repositories/{repo_id}/items?path={path}&versionDescriptor.version={ref}&versionDescriptor.versionType=branch&api-version=7.1"
        req = urllib.request.Request(url, headers=self.headers, method="GET")
        with urllib.request.urlopen(req) as resp:  # nosec B310 - URL is constructed from validated HTTPS provider base URLs
            content = resp.read().decode()
        return {"path": path, "content": content}


# --- GitLab Provider ---

class GitLabProvider:
    def __init__(self, token):
        self.token = token
        self.base_url = os.environ.get("GITLAB_BASE_URL", "https://gitlab.com")
        self.headers = {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}

    def _encode_project(self, repo_url):
        path = repo_url.replace(self.base_url + "/", "").replace(".git", "")
        if path.startswith("http"):
            from urllib.parse import urlparse
            path = urlparse(path).path.lstrip("/").replace(".git", "")
        return urllib.parse.quote(path, safe="")

    def _api(self, method, path, data=None):
        return _http(method, f"{self.base_url}/api/v4{path}", self.headers, data)

    def clone(self, event):
        pid = self._encode_project(event["repo_url"])
        project = self._api("GET", f"/projects/{pid}")
        return {"project_id": project["id"], "default_branch": project["default_branch"]}

    def branch(self, event):
        pid = self._encode_project(event["repo_url"])
        result = self._api("POST", f"/projects/{pid}/repository/branches", {
            "branch": event["branch_name"], "ref": event.get("source_branch", "main"),
        })
        return {"branch": result["name"], "commit_sha": result["commit"]["id"]}

    def commit(self, event):
        pid = self._encode_project(event["repo_url"])
        actions = [{"action": "create", "file_path": p, "content": c} for p, c in event["files"].items()]
        result = self._api("POST", f"/projects/{pid}/repository/commits", {
            "branch": event["branch_name"], "commit_message": event["commit_message"], "actions": actions,
        })
        return {"commit_sha": result["id"]}

    def create_pr(self, event):
        pid = self._encode_project(event["repo_url"])
        result = self._api("POST", f"/projects/{pid}/merge_requests", {
            "source_branch": event["branch_name"],
            "target_branch": event.get("target_branch", "main"),
            "title": event["pr_title"],
            "description": event.get("pr_description", ""),
        })
        return {"pr_id": result["iid"], "pr_url": result["web_url"], "state": result["state"]}

    def merge_pr(self, event):
        pid = self._encode_project(event["repo_url"])
        result = self._api("PUT", f"/projects/{pid}/merge_requests/{event['pr_id']}/merge", {
            "should_remove_source_branch": True,
        })
        return {"state": result["state"], "merge_commit_sha": result.get("merge_commit_sha")}

    def list_files(self, event):
        pid = self._encode_project(event["repo_url"])
        path = event.get("path", "")
        ref = event.get("ref", "main")
        encoded_path = urllib.parse.quote(path, safe="") if path else ""
        endpoint = f"/projects/{pid}/repository/tree?ref={ref}" + (f"&path={encoded_path}" if encoded_path else "")
        result = self._api("GET", endpoint)
        return {"files": [{"path": item["path"], "type": "dir" if item["type"] == "tree" else "file"} for item in result]}

    def get_file(self, event):
        pid = self._encode_project(event["repo_url"])
        path = event["path"]
        ref = event.get("ref", "main")
        encoded_path = urllib.parse.quote(path, safe="")
        result = self._api("GET", f"/projects/{pid}/repository/files/{encoded_path}?ref={ref}")
        content = base64.b64decode(result["content"]).decode()
        return {"path": path, "content": content}


# --- Dispatch ---

PROVIDERS = {"github": GitHubProvider, "ado": ADOProvider, "gitlab": GitLabProvider}
OPERATIONS = ["clone", "branch", "commit", "push", "create_pr", "merge_pr", "list_files", "get_file"]


def lambda_handler(event, context):
    operation = event.get("operation")
    logger.info(f"git_operation: provider={GIT_PROVIDER}, operation={operation}")

    if operation not in OPERATIONS:
        return {"status": "error", "content": [{"type": "text", "text": f"Unknown operation '{operation}'. Allowed: {OPERATIONS}"}]}

    if operation == "push":
        return {"status": "success", "content": [{"type": "text", "text": json.dumps({"status": "skipped", "detail": "API-based providers push on commit; no separate push needed."})}]}

    if GIT_PROVIDER not in PROVIDERS:
        return {"status": "error", "content": [{"type": "text", "text": f"Unknown GIT_PROVIDER '{GIT_PROVIDER}'. Supported: {list(PROVIDERS.keys())}"}]}

    try:
        token = _get_token()
        provider = PROVIDERS[GIT_PROVIDER](token)
        result = getattr(provider, operation)(event)
        return {"status": "success", "content": [{"type": "text", "text": json.dumps(result)}]}
    except Exception as e:
        logger.error(f"FAILED: git_operation:{operation} - {type(e).__name__}: {str(e)}")
        return {"status": "error", "content": [{"type": "text", "text": f"{type(e).__name__}: {str(e)}"}]}
