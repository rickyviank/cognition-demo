from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


TaskStatus = Literal[
    "queued",
    "investigating",
    "implementing",
    "waiting",
    "completed",
    "blocked",
    "failed",
]
TaskPhase = Literal["reproduce", "analyze", "edit", "validate", "open_pr", "done"]
TaskLane = Literal["dependency", "code_health", "ci_remediation"]


class GitHubLabel(BaseModel):
    name: str


class GitHubIssue(BaseModel):
    number: int
    title: str
    body: str | None = ""
    html_url: str | None = None
    labels: list[GitHubLabel] = Field(default_factory=list)


class GitHubRepository(BaseModel):
    full_name: str
    html_url: str | None = None


class GitHubWebhookPayload(BaseModel):
    action: str
    issue: GitHubIssue
    repository: GitHubRepository
    label: GitHubLabel | None = None


class TaskRecord(BaseModel):
    id: int
    issue_number: int
    issue_title: str
    issue_body: str
    issue_url: str | None = None
    repo_full_name: str
    lane: TaskLane
    severity: str
    status: TaskStatus
    phase: TaskPhase
    trigger_type: str
    labels: list[str] = Field(default_factory=list)
    devin_mode: str
    devin_session_id: str | None = None
    devin_session_url: str | None = None
    devin_status: str | None = None
    devin_status_detail: str | None = None
    devin_updated_at: str | None = None
    last_polled_at: str | None = None
    poll_attempts: int = 0
    poll_failures: int = 0
    acus_consumed: float = 0.0
    pr_url: str | None = None
    pr_state: str | None = None
    pr_detected_at: str | None = None
    pr_merged_at: str | None = None
    pr_closed_at: str | None = None
    pr_merged_by: str | None = None
    summary: str = ""
    finding: str = ""
    root_cause: str = ""
    blockers: list[str] = Field(default_factory=list)
    validation: list[dict[str, Any]] = Field(default_factory=list)
    commands_run: list[str] = Field(default_factory=list)
    files_touched: list[str] = Field(default_factory=list)
    risk_level: str = "low"
    next_action: str = ""
    created_at: str
    updated_at: str
    completed_at: str | None = None


class TaskEvent(BaseModel):
    id: int
    task_id: int
    event_type: str
    payload: dict[str, Any]
    created_at: str


class CreateTaskRequest(BaseModel):
    issue_number: int
    issue_title: str
    issue_body: str
    repo_full_name: str = "your-org/superset"
    issue_url: str | None = None
    labels: list[str] = Field(default_factory=list)
    severity: str = "medium"
    trigger_type: str = "github_sync"


class TaskTransitionRequest(BaseModel):
    status: TaskStatus | None = None
    phase: TaskPhase | None = None
    summary: str | None = None
    blocker: str | None = None


class MetricsResponse(BaseModel):
    totals: dict[str, int]
    throughput: dict[str, float]
    by_lane: dict[str, dict[str, int]]
    recent_events: list[TaskEvent]
    blocked_reasons: dict[str, int] = Field(default_factory=dict)
    operations: dict[str, float] = Field(default_factory=dict)


class GitHubIssueSummary(BaseModel):
    number: int
    title: str
    body: str = ""
    state: str
    state_reason: str | None = None
    closed_at: str | None = None
    html_url: str | None = None
    labels: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    user: str | None = None
    pull_request_url: str | None = None


class GitHubPullSummary(BaseModel):
    number: int
    title: str
    body: str = ""
    state: str
    html_url: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    merged_at: str | None = None
    closed_at: str | None = None
    user: str | None = None
    draft: bool = False
    head_ref: str | None = None
    base_ref: str | None = None


class GitHubIntegrationResponse(BaseModel):
    repo_full_name: str
    mode: str
    issues: list[GitHubIssueSummary]
    pulls: list[GitHubPullSummary]


class RepoSettingsResponse(BaseModel):
    github_owner: str
    github_repo: str
    repo_full_name: str
    derived_clone_url: str
    devin_repo_url: str | None = None
    resolved_devin_repo_url: str
    validated: bool | None = None
    validation_error: str | None = None
    demo_allowed_repos: list[str] = Field(default_factory=list)


class RepoSettingsUpdate(BaseModel):
    github_owner: str
    github_repo: str
    devin_repo_url: str | None = None


class GitHubRepoPickerItem(BaseModel):
    full_name: str
    html_url: str | None = None
    private: bool = False


class GitHubRepoPickerResponse(BaseModel):
    mode: str
    items: list[GitHubRepoPickerItem]
    total_count: int | None = None
    page: int = 1
    error: str | None = None


class DevinGitPermissionsResponse(BaseModel):
    items: list[dict[str, Any]]
    error: str | None = None


class CreateScheduleRequest(BaseModel):
    name: str = "Superset nightly remediation sweep"
    frequency: str = "0 9 * * 1-5"
    prompt: str | None = None
    tags: list[str] = Field(default_factory=list)
    target_devin_id: str | None = None
    playbook_id: str | None = None


class SchedulePlaybookInfo(BaseModel):
    playbook_id: str
    title: str | None = None


class ScheduleResponse(BaseModel):
    scheduled_session_id: str
    name: str
    enabled: bool
    frequency: str | None = None
    schedule_type: str
    tags: list[str] = Field(default_factory=list)
    last_executed_at: str | None = None
    last_error_message: str | None = None
    agent: str = "devin"
    mode: str
    playbook: SchedulePlaybookInfo | None = None


class SchedulesSyncEntry(BaseModel):
    trigger_slug: str
    scheduled_session_id: str | None = None


class SchedulesSyncResponse(BaseModel):
    """Summary of what `POST /api/devin/schedules/sync` reconciled."""

    devin_schedules: int
    bound: list[SchedulesSyncEntry] = Field(default_factory=list)
    cleared: list[SchedulesSyncEntry] = Field(default_factory=list)
    unchanged: list[SchedulesSyncEntry] = Field(default_factory=list)
    schedules: list[ScheduleResponse] = Field(default_factory=list)


TriggerType = Literal["schedule", "webhook", "manual", "other"]
# `kind` distinguishes built-in triggers (which the UI wires to live actions)
# from user-defined ones. Built-ins are seeded on first start and can be
# edited/deleted; their `kind` is what the frontend keys behavior off of.
TriggerKind = Literal[
    "superset_schedule",
    "github_webhook",
    "github_sync",
    "custom",
]


class TriggerRecord(BaseModel):
    slug: str
    name: str
    type: TriggerType
    spec: str = ""
    kind: TriggerKind = "custom"
    builtin: bool = False
    playbook_id: str | None = None
    # Optional operator-supplied prompt. When set, this layers on top of the
    # bound playbook body at firing time. Empty string means "no override".
    prompt: str = ""
    # Id of the live Devin schedule this trigger is bound to (when one
    # has been created). Allows the UI to render the real schedule state
    # (enabled/frequency/last_run) by joining against ``GET /api/devin/schedules``.
    scheduled_session_id: str | None = None
    created_at: str
    updated_at: str


class TriggerCreateRequest(BaseModel):
    slug: str
    name: str
    type: TriggerType
    spec: str = ""
    kind: TriggerKind = "custom"
    playbook_id: str | None = None
    prompt: str = ""
    scheduled_session_id: str | None = None


class TriggerUpdateRequest(BaseModel):
    slug: str | None = None
    name: str | None = None
    type: TriggerType | None = None
    spec: str | None = None
    # Routes use ``model_dump(exclude_unset=True)`` to distinguish an omitted
    # ``playbook_id`` (leave unchanged) from an explicit ``null`` (clear).
    playbook_id: str | None = None
    # ``prompt`` follows the same convention: omitted means leave unchanged,
    # explicit None or empty string clears the override.
    prompt: str | None = None
    # Same partial-update semantics; the schedules sync flow uses this to
    # rebind triggers to existing Devin schedules (or clear stale bindings).
    scheduled_session_id: str | None = None


class PlaybookRecord(BaseModel):
    playbook_id: str
    title: str
    body: str
    macro: str | None = None
    access_type: str = "org"
    org_id: str | None = None
    created_by: str = ""
    updated_by: str = ""
    created_at: int = 0
    updated_at: int = 0
    used_by_trigger_slugs: list[str] = Field(default_factory=list)


class PlaybookCreateRequest(BaseModel):
    title: str
    body: str
    macro: str | None = None


class PlaybookUpdateRequest(BaseModel):
    # ``model_dump(exclude_unset=True)`` differentiates omitted fields (leave
    # alone) from ``null`` macros (explicit unset) at the route layer.
    title: str | None = None
    body: str | None = None
    macro: str | None = None
