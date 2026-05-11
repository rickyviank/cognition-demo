from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

from .config import DEVIN_BASE_URL
from .models import TaskRecord


STRUCTURED_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "issue_number",
        "lane",
        "status",
        "phase",
        "summary",
        "files_touched",
        "commands_run",
        "validation",
        "blockers",
        "risk_level",
    ],
    "properties": {
        "issue_number": {"type": "integer"},
        "lane": {"type": "string", "enum": ["dependency", "code_health", "ci_remediation"]},
        "status": {
            "type": "string",
            "enum": ["queued", "investigating", "implementing", "waiting", "completed", "blocked", "failed"],
        },
        "phase": {"type": "string", "enum": ["reproduce", "analyze", "edit", "validate", "open_pr", "done"]},
        "summary": {"type": "string"},
        "finding": {"type": "string"},
        "root_cause": {"type": "string"},
        "files_touched": {"type": "array", "items": {"type": "string"}},
        "commands_run": {"type": "array", "items": {"type": "string"}},
        "validation": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["command", "result"],
                "properties": {
                    "command": {"type": "string"},
                    "result": {"type": "string", "enum": ["pass", "fail", "not_run"]},
                    "notes": {"type": "string"},
                },
            },
        },
        "pr_url": {"type": ["string", "null"]},
        "blockers": {"type": "array", "items": {"type": "string"}},
        "risk_level": {"type": "string", "enum": ["low", "medium", "high"]},
        "review_notes": {"type": "string"},
        "next_action": {"type": "string"},
    },
}


class DevinApiError(RuntimeError):
    """Structured error raised when the Devin API returns a non-2xx response.

    Subclasses ``RuntimeError`` so existing ``except RuntimeError`` blocks
    continue to work while also exposing the parsed status code, message, and
    optional error code (e.g. ``out_of_quota``) for callers that want to
    surface a friendlier UI/HTTP error.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_code: str | None = None,
        raw_detail: str | None = None,
    ) -> None:
        super().__init__(f"Devin API request failed with {status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.error_code = error_code
        self.raw_detail = raw_detail


def _parse_devin_error_detail(raw: str) -> tuple[str, str | None]:
    """Best-effort extraction of (message, error_code) from a Devin error body.

    Devin currently returns shapes like ``{"detail": "Your organization has a
    billing error. Error: out_of_quota"}`` or ``{"detail": {"message": "...",
    "code": "..."}}``. This helper tolerates both, plus plain text bodies.
    """

    if not raw:
        return ("", None)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return (raw.strip(), None)
    if not isinstance(data, dict):
        return (raw.strip(), None)
    detail = data.get("detail", data)
    if isinstance(detail, str):
        message = detail.strip()
        error_code: str | None = None
        marker = "Error:"
        if marker in message:
            tail = message.split(marker, 1)[1].strip()
            error_code = tail.split()[0].rstrip(".,;") if tail else None
        return (message, error_code)
    if isinstance(detail, dict):
        message = str(detail.get("message") or detail.get("error") or detail).strip()
        code = detail.get("code") or detail.get("error_code")
        return (message, str(code) if code else None)
    return (str(detail), None)


@dataclass
class SessionHandle:
    session_id: str
    session_url: str
    mode: str


@dataclass
class SessionDetails:
    session_id: str
    session_url: str
    status: str
    status_detail: str | None
    structured_output: dict[str, Any]
    pull_requests: list[dict[str, Any]]
    acus_consumed: float
    updated_at: str | None
    num_user_messages: int | None = None
    num_devin_messages: int | None = None
    session_size: str | None = None


@dataclass
class ScheduleHandle:
    scheduled_session_id: str
    name: str
    enabled: bool
    frequency: str | None
    schedule_type: str
    tags: list[str]
    last_executed_at: str | None
    last_error_message: str | None
    agent: str
    playbook_id: str | None = None
    playbook_title: str | None = None


@dataclass
class PlaybookHandle:
    """Devin org-level playbook (v3 /v3/organizations/{org_id}/playbooks)."""

    playbook_id: str
    title: str
    body: str
    macro: str | None
    access_type: str
    org_id: str | None
    created_by: str
    updated_by: str
    created_at: int
    updated_at: int


class DevinClient:
    def __init__(self) -> None:
        self.api_key = os.getenv("DEVIN_API_KEY")
        self.org_id = os.getenv("DEVIN_ORG_ID")
        self.base_url = DEVIN_BASE_URL

    @property
    def mode(self) -> str:
        if self.api_key and self.org_id:
            return "live"
        return "mock"

    def create_session(self, task: TaskRecord, prompt: str, repo_url: str) -> SessionHandle:
        if self.mode == "mock":
            return self._mock_session_handle()

        repo_slug = task.repo_full_name.split("/")[-1][:48]
        title = f"{repo_slug} issue #{task.issue_number} {task.lane}"
        tags = [
            f"repo:{repo_slug}",
            f"issue:{task.issue_number}",
            f"lane:{task.lane}",
            f"severity:{task.severity}",
            f"trigger:{task.trigger_type}",
        ]
        return self._post_session(title=title, prompt=prompt, repo_url=repo_url, tags=tags)

    def create_freeform_session(
        self,
        title: str,
        prompt: str,
        repo_url: str,
        tags: list[str] | None = None,
    ) -> SessionHandle:
        """Create a Devin session that is not tied to a specific GitHub issue.

        Used to simulate a schedule firing immediately ("run now"), since the
        Devin schedule API surface does not expose a dedicated trigger endpoint.
        """
        if self.mode == "mock":
            return self._mock_session_handle()
        return self._post_session(title=title, prompt=prompt, repo_url=repo_url, tags=tags or [])

    def _mock_session_handle(self) -> SessionHandle:
        session_id = f"mock-{uuid.uuid4().hex[:12]}"
        return SessionHandle(
            session_id=session_id,
            session_url=f"https://app.devin.ai/sessions/{session_id}",
            mode="mock",
        )

    def _post_session(
        self,
        title: str,
        prompt: str,
        repo_url: str,
        tags: list[str],
    ) -> SessionHandle:
        payload: dict[str, Any] = {
            "title": title,
            "prompt": prompt,
            "repos": [repo_url],
            "tags": tags,
            "structured_output_schema": STRUCTURED_OUTPUT_SCHEMA,
            "structured_output_required": True,
            "max_acu_limit": 120,
        }
        data = self._request_json(
            f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/sessions",
            method="POST",
            payload=payload,
            timeout=30,
        )
        session_id = data.get("session_id") or data.get("id") or data.get("devin_session_id")
        if not session_id:
            raise RuntimeError(f"Unexpected Devin response: {data}")
        session_url = data.get("url") or f"https://app.devin.ai/sessions/{session_id}"
        return SessionHandle(session_id=session_id, session_url=session_url, mode="live")

    def get_session(self, session_id: str) -> SessionDetails:
        data = self._request_json(
            f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/sessions/{self._devin_id(session_id)}",
            method="GET",
            timeout=25,
        )
        return self._details_from_response(data)

    def get_session_insights(self, session_id: str) -> SessionDetails:
        data = self._request_json(
            (
                f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/sessions/"
                f"{self._devin_id(session_id)}/insights"
            ),
            method="GET",
            timeout=25,
        )
        return self._details_from_response(data)

    def create_schedule(
        self,
        name: str,
        prompt: str,
        frequency: str,
        tags: list[str] | None = None,
        target_devin_id: str | None = None,
        playbook_id: str | None = None,
    ) -> ScheduleHandle:
        payload: dict[str, Any] = {
            "name": name,
            "prompt": prompt,
            "schedule_type": "recurring",
            "frequency": frequency,
            "agent": "devin",
            "notify_on": "failure",
            "bypass_approval": False,
            "tags": tags or [],
        }
        if target_devin_id:
            payload["target_devin_id"] = target_devin_id
        if playbook_id:
            payload["playbook_id"] = playbook_id
        data = self._request_json(
            f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/schedules",
            method="POST",
            payload=payload,
            timeout=30,
        )
        return self._schedule_from_response(data)

    def _schedules_path(self, schedule_id: str | None = None) -> str:
        base = f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/schedules"
        if schedule_id:
            return f"{base}/{urllib.parse.quote(schedule_id, safe='')}"
        return base

    def list_schedules(self, limit: int = 200) -> list[ScheduleHandle]:
        results: list[ScheduleHandle] = []
        cursor: str | None = None
        page_cap = max(1, min(limit, 200))
        while True:
            params: dict[str, str] = {"first": str(page_cap)}
            if cursor:
                params["after"] = cursor
            qs = urllib.parse.urlencode(params)
            data = self._request_json(
                f"{self._schedules_path()}?{qs}",
                method="GET",
                timeout=25,
            )
            items = data.get("items") if isinstance(data, dict) else None
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        try:
                            results.append(self._schedule_from_response(item))
                        except RuntimeError:
                            # Skip malformed rows rather than failing the whole list.
                            continue
            if not isinstance(data, dict) or not data.get("has_next_page"):
                break
            cursor = data.get("end_cursor")
            if not cursor:
                break
        return results

    def get_schedule(self, schedule_id: str) -> ScheduleHandle:
        data = self._request_json(
            self._schedules_path(schedule_id),
            method="GET",
            timeout=25,
        )
        return self._schedule_from_response(data)

    def _playbooks_path(self, playbook_id: str | None = None) -> str:
        base = f"/v3/organizations/{urllib.parse.quote(self.org_id or '', safe='')}/playbooks"
        if playbook_id:
            return f"{base}/{urllib.parse.quote(playbook_id, safe='')}"
        return base

    def list_playbooks(self, limit: int = 200) -> list[PlaybookHandle]:
        results: list[PlaybookHandle] = []
        cursor: str | None = None
        page_cap = max(1, min(limit, 200))
        while True:
            params: dict[str, str] = {"first": str(page_cap)}
            if cursor:
                params["after"] = cursor
            qs = urllib.parse.urlencode(params)
            data = self._request_json(
                f"{self._playbooks_path()}?{qs}",
                method="GET",
                timeout=25,
            )
            items = data.get("items") if isinstance(data, dict) else None
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        results.append(self._playbook_from_response(item))
            if not isinstance(data, dict) or not data.get("has_next_page"):
                break
            cursor = data.get("end_cursor")
            if not cursor:
                break
        return results

    def get_playbook(self, playbook_id: str) -> PlaybookHandle:
        data = self._request_json(
            self._playbooks_path(playbook_id),
            method="GET",
            timeout=25,
        )
        return self._playbook_from_response(data)

    def create_playbook(
        self,
        title: str,
        body: str,
        macro: str | None = None,
    ) -> PlaybookHandle:
        payload: dict[str, Any] = {"title": title, "body": body}
        if macro:
            payload["macro"] = macro
        data = self._request_json(
            self._playbooks_path(),
            method="POST",
            payload=payload,
            timeout=30,
        )
        return self._playbook_from_response(data)

    def update_playbook(
        self,
        playbook_id: str,
        *,
        title: str | None = None,
        body: str | None = None,
        macro: str | None = None,
        unset_macro: bool = False,
    ) -> PlaybookHandle:
        """Partial update on top of v3's PUT-with-full-body contract.

        v3 PUT requires both title and body in the payload, so we read the
        current playbook first and overlay any fields the caller provided.
        Pass ``unset_macro=True`` to explicitly clear an existing macro
        (otherwise a None ``macro`` argument is treated as "leave unchanged").
        """

        existing = self.get_playbook(playbook_id)
        next_title = title if title is not None else existing.title
        next_body = body if body is not None else existing.body
        if unset_macro:
            next_macro: str | None = None
        elif macro is not None:
            next_macro = macro
        else:
            next_macro = existing.macro
        payload: dict[str, Any] = {"title": next_title, "body": next_body}
        if next_macro is not None:
            payload["macro"] = next_macro
        data = self._request_json(
            self._playbooks_path(playbook_id),
            method="PUT",
            payload=payload,
            timeout=30,
        )
        return self._playbook_from_response(data)

    def delete_playbook(self, playbook_id: str) -> None:
        self._request_json(
            self._playbooks_path(playbook_id),
            method="DELETE",
            timeout=25,
        )

    def _devin_id(self, session_id: str) -> str:
        if session_id.startswith("devin-"):
            return urllib.parse.quote(session_id, safe="")
        return urllib.parse.quote(f"devin-{session_id}", safe="")

    def _request_json(
        self,
        path: str,
        method: str,
        payload: dict[str, Any] | None = None,
        timeout: int = 25,
    ) -> dict[str, Any]:
        if not self.api_key or not self.org_id:
            raise RuntimeError("Devin API key or org id not configured.")
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url=f"{self.base_url.rstrip('/')}{path}",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw_detail = exc.read().decode("utf-8", errors="ignore")
            message, error_code = _parse_devin_error_detail(raw_detail)
            if not message:
                message = exc.reason or f"HTTP {exc.code}"
            raise DevinApiError(
                status_code=exc.code,
                message=message,
                error_code=error_code,
                raw_detail=raw_detail,
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Devin API request failed: {exc}") from exc

    def _details_from_response(self, data: dict[str, Any]) -> SessionDetails:
        structured = data.get("structured_output")
        if not isinstance(structured, dict):
            structured = {}
        pulls = data.get("pull_requests")
        if not isinstance(pulls, list):
            pulls = []
        return SessionDetails(
            session_id=str(data.get("session_id") or ""),
            session_url=str(data.get("url") or ""),
            status=str(data.get("status") or "unknown"),
            status_detail=data.get("status_detail"),
            structured_output=structured,
            pull_requests=[pull for pull in pulls if isinstance(pull, dict)],
            acus_consumed=float(data.get("acus_consumed") or 0.0),
            updated_at=str(data["updated_at"]) if data.get("updated_at") is not None else None,
            num_user_messages=data.get("num_user_messages"),
            num_devin_messages=data.get("num_devin_messages"),
            session_size=data.get("session_size"),
        )

    def _schedule_from_response(self, data: dict[str, Any]) -> ScheduleHandle:
        scheduled_session_id = data.get("scheduled_session_id")
        if not scheduled_session_id:
            raise RuntimeError(f"Unexpected Devin schedule response: {data}")
        tags = data.get("tags")
        if not isinstance(tags, list):
            tags = []
        playbook_id: str | None = None
        playbook_title: str | None = None
        playbook = data.get("playbook")
        if isinstance(playbook, dict):
            pid = playbook.get("playbook_id")
            playbook_id = str(pid) if pid else None
            ptitle = playbook.get("title")
            playbook_title = str(ptitle) if ptitle else None
        return ScheduleHandle(
            scheduled_session_id=str(scheduled_session_id),
            name=str(data.get("name") or ""),
            enabled=bool(data.get("enabled")),
            frequency=data.get("frequency"),
            schedule_type=str(data.get("schedule_type") or "recurring"),
            tags=[str(tag) for tag in tags],
            last_executed_at=data.get("last_executed_at"),
            last_error_message=data.get("last_error_message"),
            agent=str(data.get("agent") or "devin"),
            playbook_id=playbook_id,
            playbook_title=playbook_title,
        )

    def _playbook_from_response(self, data: dict[str, Any]) -> PlaybookHandle:
        playbook_id = data.get("playbook_id")
        if not playbook_id:
            raise RuntimeError(f"Unexpected Devin playbook response: {data}")

        def _as_int(value: Any) -> int:
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, (int, float)):
                return int(value)
            if isinstance(value, str) and value.isdigit():
                return int(value)
            return 0

        macro_raw = data.get("macro")
        org_id_raw = data.get("org_id")
        return PlaybookHandle(
            playbook_id=str(playbook_id),
            title=str(data.get("title") or ""),
            body=str(data.get("body") or ""),
            macro=str(macro_raw) if macro_raw else None,
            access_type=str(data.get("access_type") or "org"),
            org_id=str(org_id_raw) if org_id_raw else None,
            created_by=str(data.get("created_by") or ""),
            updated_by=str(data.get("updated_by") or ""),
            created_at=_as_int(data.get("created_at")),
            updated_at=_as_int(data.get("updated_at")),
        )


def build_task_prompt(task: TaskRecord, repo_url: str) -> str:
    return f"""
You are working in repository {task.repo_full_name}.

Goal:
Remediate GitHub issue #{task.issue_number} in a safe, reviewable way and open a PR if you complete the fix.

Operating rules:
- Work only within the scope defined below.
- Prefer the smallest safe change that satisfies the acceptance criteria.
- Do not perform unrelated cleanup.
- Run only the minimum validation needed to prove the fix.
- Update structured output whenever status, phase, blockers, commands_run, validation, files_touched, or pr_url changes.
- If blocked, set status=blocked and explain exactly why.

Issue title:
{task.issue_title}

Issue body:
{task.issue_body}

Repo:
{repo_url}

Lane:
{task.lane}

Output requirements:
- Keep structured output current.
- If successful, open a PR and include the PR URL in structured output.
- If unsuccessful, explain the blocker and the next required human action.
""".strip()


def build_superset_schedule_prompt(repo_url: str, repo_full_name: str) -> str:
    return f"""
You are running a scheduled maintenance sweep for {repo_full_name}.

Goal:
Find or advance one safe, bounded remediation task in the Superset fork and produce an observable output.

Repository:
{repo_url}

Operating policy:
- Prefer existing GitHub issues labeled devin-fix, automation-candidate, dependency, code-health, or ci-remediation.
- If no suitable issue exists, inspect only these known surfaces:
  - requirements/
  - pyproject.toml
  - superset-frontend/package.json
  - superset-frontend/package-lock.json
  - superset-frontend/src/visualizations/dashboardComponents/ExampleComponent/
  - .github/workflows/superset-frontend.yml
- Select at most one bounded task per scheduled run.
- Open a PR only when the change is safe, scoped, and validated.
- If a PR is not safe, create or update a GitHub issue with exact blocker evidence and next action.
- Do not perform broad dependency refreshes, unrelated cleanup, or speculative product changes.

Remediation lanes:
- dependency: vulnerability or dependency-policy work with exact package, current version, target range, and validation.
- code_health: deterministic lint, type, deprecated API, or stale POC cleanup work in a constrained path.
- ci_remediation: reproducible CI inefficiency or failure with exact workflow/job evidence.

Structured output requirements:
- issue_number: GitHub issue number if one exists, otherwise 0.
- lane: dependency, code_health, or ci_remediation.
- status: queued, investigating, implementing, waiting, completed, blocked, or failed.
- phase: reproduce, analyze, edit, validate, open_pr, or done.
- summary: concise technical status.
- files_touched: changed files or inspected files if blocked.
- commands_run: commands executed.
- validation: command/result/notes entries.
- blockers: exact blockers, empty when none.
- risk_level: low, medium, or high.
- pr_url: PR URL when opened, otherwise null.
- next_action: what a human or the next scheduled run should do.
""".strip()


def build_superset_playbook_body() -> str:
    """Durable, repo-agnostic body for the Devin Superset maintenance playbook.

    The per-repo identifiers (clone URL, owner/name) are intentionally absent
    so the same playbook can be reused across forks. The runtime fills those
    in via build_superset_playbook_prompt.
    """

    return """
You are running a scheduled maintenance sweep for an Apache Superset fork.

Goal:
Find or advance one safe, bounded remediation task in the Superset fork and produce an observable output.

Operating policy:
- Prefer existing GitHub issues labeled devin-fix, automation-candidate, dependency, code-health, or ci-remediation.
- If no suitable issue exists, inspect only these known surfaces:
  - requirements/
  - pyproject.toml
  - superset-frontend/package.json
  - superset-frontend/package-lock.json
  - superset-frontend/src/visualizations/dashboardComponents/ExampleComponent/
  - .github/workflows/superset-frontend.yml
- Select at most one bounded task per scheduled run.
- Open a PR only when the change is safe, scoped, and validated.
- If a PR is not safe, create or update a GitHub issue with exact blocker evidence and next action.
- Do not perform broad dependency refreshes, unrelated cleanup, or speculative product changes.

Remediation lanes:
- dependency: vulnerability or dependency-policy work with exact package, current version, target range, and validation.
- code_health: deterministic lint, type, deprecated API, or stale POC cleanup work in a constrained path.
- ci_remediation: reproducible CI inefficiency or failure with exact workflow/job evidence.

Structured output requirements:
- issue_number: GitHub issue number if one exists, otherwise 0.
- lane: dependency, code_health, or ci_remediation.
- status: queued, investigating, implementing, waiting, completed, blocked, or failed.
- phase: reproduce, analyze, edit, validate, open_pr, or done.
- summary: concise technical status.
- files_touched: changed files or inspected files if blocked.
- commands_run: commands executed.
- validation: command/result/notes entries.
- blockers: exact blockers, empty when none.
- risk_level: low, medium, or high.
- pr_url: PR URL when opened, otherwise null.
- next_action: what a human or the next scheduled run should do.
""".strip()


def build_superset_playbook_prompt(repo_url: str, repo_full_name: str) -> str:
    """Slim per-repo context that complements the playbook body.

    Sent as the schedule's ``prompt`` field whenever a playbook backs the
    schedule, so the schedule still satisfies v3's required ``prompt`` field
    while delegating the durable instructions to the linked playbook.
    """

    return f"""
Run the linked Devin Superset maintenance playbook against {repo_full_name}.

Repository:
{repo_url}

Honor the playbook's lane definitions, scope, and structured-output requirements.
""".strip()


def try_list_git_permissions(
    api_key: str | None,
    org_id: str | None,
    base_url: str,
    first: int = 100,
    after: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Returns (items, error_message). Enterprise-only; org tenants often get 403."""
    if not api_key or not org_id:
        return [], "Devin API key or org id not configured."
    params: dict[str, str] = {"first": str(min(max(first, 1), 200))}
    if after:
        params["after"] = after
    query = urllib.parse.urlencode(params)
    url = f"{base_url.rstrip('/')}/v3/enterprise/organizations/{urllib.parse.quote(org_id, safe='')}/git-providers/permissions?{query}"
    request = urllib.request.Request(
        url=url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        return [], f"Devin git-permissions HTTP {exc.code}: {detail}"
    except urllib.error.URLError as exc:
        return [], f"Devin git-permissions request failed: {exc}"
    items_raw = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items_raw, list):
        return [], "Unexpected Devin git-permissions response shape."
    out: list[dict[str, Any]] = []
    for item in items_raw:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "git_permission_id": item.get("git_permission_id"),
                "git_connection_id": item.get("git_connection_id"),
                "repo_path": item.get("repo_path"),
                "prefix_path": item.get("prefix_path"),
                "group_prefix": item.get("group_prefix"),
            }
        )
    return out, None
