from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import GITHUB_API_BASE_URL, github_repo_from_env


@dataclass
class GitHubClientConfig:
    owner: str
    repo: str
    token: str | None
    api_base_url: str


class GitHubClient:
    def __init__(self) -> None:
        owner, repo = github_repo_from_env()
        self.config = GitHubClientConfig(
            owner=owner,
            repo=repo,
            token=os.getenv("GITHUB_TOKEN"),
            api_base_url=GITHUB_API_BASE_URL,
        )

    def set_repo(self, owner: str, repo: str) -> None:
        self.config = GitHubClientConfig(
            owner=owner.strip(),
            repo=repo.strip(),
            token=self.config.token,
            api_base_url=self.config.api_base_url,
        )

    @property
    def repo_full_name(self) -> str:
        return f"{self.config.owner}/{self.config.repo}"

    @property
    def mode(self) -> str:
        return "authenticated" if self.config.token else "unauthenticated"

    def list_issues(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode({"state": state, "per_page": str(limit)})
        data = self._get(f"/repos/{self.repo_full_name}/issues?{params}")
        return [self._normalize_issue(issue) for issue in data if "pull_request" not in issue]

    def list_pulls(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode({"state": state, "per_page": str(limit), "sort": "updated", "direction": "desc"})
        data = self._get(f"/repos/{self.repo_full_name}/pulls?{params}")
        return [self._normalize_pull(pull) for pull in data]

    def get_issue(self, issue_number: int) -> dict[str, Any]:
        data = self._get(f"/repos/{self.repo_full_name}/issues/{issue_number}")
        if "pull_request" in data:
            raise RuntimeError(f"Issue #{issue_number} is a pull request, not a plain issue.")
        return self._normalize_issue(data)

    def get_pull_request(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        """Fetch a pull request and return a normalized view including merge state."""
        owner_q = urllib.parse.quote(owner.strip(), safe="")
        repo_q = urllib.parse.quote(repo.strip(), safe="")
        data = self._get(f"/repos/{owner_q}/{repo_q}/pulls/{number}")
        merged_by = None
        merged_by_obj = data.get("merged_by")
        if isinstance(merged_by_obj, dict):
            merged_by = merged_by_obj.get("login")
        return {
            "number": data["number"],
            "title": data.get("title"),
            "state": data.get("state", "open"),
            "merged": bool(data.get("merged")),
            "merged_at": data.get("merged_at"),
            "closed_at": data.get("closed_at"),
            "merged_by": merged_by,
            "draft": bool(data.get("draft", False)),
            "html_url": data.get("html_url"),
            "head_ref": data.get("head", {}).get("ref"),
            "base_ref": data.get("base", {}).get("ref"),
            "additions": data.get("additions"),
            "deletions": data.get("deletions"),
            "changed_files": data.get("changed_files"),
        }

    def get_repository(self, owner: str, repo: str) -> dict[str, Any]:
        data = self._get(f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repo, safe='')}")
        return {
            "full_name": data["full_name"],
            "html_url": data.get("html_url"),
            "private": bool(data.get("private")),
            "clone_url": data.get("clone_url"),
            "default_branch": data.get("default_branch"),
        }

    def probe_authenticated(self) -> bool:
        if not self.config.token:
            return False
        try:
            self._get("/user")
            return True
        except RuntimeError:
            return False

    def create_issue(self, title: str, body: str, labels: list[str] | None = None) -> dict[str, Any]:
        data = self._request_json(
            f"/repos/{self.repo_full_name}/issues",
            method="POST",
            payload={"title": title, "body": body, "labels": labels or []},
        )
        return self._normalize_issue(data)

    def create_issue_comment(self, issue_number: int, body: str) -> dict[str, Any]:
        return self._request_json(
            f"/repos/{self.repo_full_name}/issues/{issue_number}/comments",
            method="POST",
            payload={"body": body},
        )

    def add_issue_labels(self, issue_number: int, labels: list[str]) -> dict[str, Any]:
        if not labels:
            return {}
        return self._request_json(
            f"/repos/{self.repo_full_name}/issues/{issue_number}/labels",
            method="POST",
            payload={"labels": labels},
        )

    def create_label(self, name: str, color: str = "ededed", description: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "color": color}
        if description:
            payload["description"] = description
        return self._request_json(f"/repos/{self.repo_full_name}/labels", method="POST", payload=payload)

    def search_repositories(self, query: str, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        q = query.strip() or "user:@me"
        params = urllib.parse.urlencode({"q": q, "page": str(page), "per_page": str(per_page)})
        data = self._get(f"/search/repositories?{params}")
        items = []
        for repo in data.get("items", []):
            items.append(
                {
                    "full_name": repo["full_name"],
                    "html_url": repo.get("html_url"),
                    "private": bool(repo.get("private")),
                }
            )
        return {"items": items, "total_count": data.get("total_count", 0)}

    def list_user_repositories(self, page: int = 1, per_page: int = 30) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode(
            {
                "page": str(page),
                "per_page": str(per_page),
                "sort": "updated",
                "affiliation": "owner,collaborator,organization_member",
            }
        )
        data = self._get(f"/user/repos?{params}")
        return [
            {
                "full_name": r["full_name"],
                "html_url": r.get("html_url"),
                "private": bool(r.get("private")),
            }
            for r in data
        ]

    def list_organization_repositories(self, org: str, page: int = 1, per_page: int = 30) -> list[dict[str, Any]]:
        org_enc = urllib.parse.quote(org.strip(), safe="")
        params = urllib.parse.urlencode({"page": str(page), "per_page": str(per_page), "sort": "updated"})
        data = self._get(f"/orgs/{org_enc}/repos?{params}")
        return [
            {
                "full_name": r["full_name"],
                "html_url": r.get("html_url"),
                "private": bool(r.get("private")),
            }
            for r in data
        ]

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "cognition-demo",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.config.token:
            headers["Authorization"] = f"Bearer {self.config.token}"
        return headers

    def _get(self, path: str) -> Any:
        return self._request_json(path, method="GET")

    def _request_json(self, path: str, method: str, payload: dict[str, Any] | None = None) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = self._headers()
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            url=f"{self.config.api_base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"GitHub API request failed with {exc.code}: {details}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"GitHub API request failed: {exc}") from exc

    def _normalize_issue(self, issue: dict[str, Any]) -> dict[str, Any]:
        labels = [label["name"] for label in issue.get("labels", []) if isinstance(label, dict) and label.get("name")]
        pull_ref = issue.get("pull_request") if isinstance(issue.get("pull_request"), dict) else None
        return {
            "number": issue["number"],
            "title": issue["title"],
            "body": issue.get("body") or "",
            "state": issue.get("state", "open"),
            "state_reason": issue.get("state_reason"),
            "closed_at": issue.get("closed_at"),
            "html_url": issue.get("html_url"),
            "labels": labels,
            "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"),
            "user": issue.get("user", {}).get("login"),
            "pull_request_url": (pull_ref or {}).get("html_url"),
        }

    def _normalize_pull(self, pull: dict[str, Any]) -> dict[str, Any]:
        return {
            "number": pull["number"],
            "title": pull["title"],
            "body": pull.get("body") or "",
            "state": pull.get("state", "open"),
            "html_url": pull.get("html_url"),
            "created_at": pull.get("created_at"),
            "updated_at": pull.get("updated_at"),
            "merged_at": pull.get("merged_at"),
            "closed_at": pull.get("closed_at"),
            "user": pull.get("user", {}).get("login"),
            "draft": pull.get("draft", False),
            "head_ref": pull.get("head", {}).get("ref"),
            "base_ref": pull.get("base", {}).get("ref"),
        }
