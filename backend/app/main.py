from __future__ import annotations

import hashlib
import hmac
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .devin_client import (
    DevinApiError,
    DevinClient,
    PlaybookHandle,
    build_superset_playbook_body,
    build_superset_playbook_prompt,
    build_superset_schedule_prompt,
    build_task_prompt,
    try_list_git_permissions,
)
from .config import (
    DEMO_ALLOWED_REPOS,
    DEVIN_POLLER_ENABLED,
    DEVIN_SUPERSET_SCHEDULE_CRON,
    GITHUB_PICKER_ORG,
    GITHUB_REQUIRE_TRIGGER_LABEL,
    GITHUB_TRIGGER_LABEL,
    GITHUB_WEBHOOK_SECRET,
    GITHUB_WEBHOOK_STRICT_REPO,
)
from .github_client import GitHubClient
from .models import (
    CreateTaskRequest,
    CreateScheduleRequest,
    DevinGitPermissionsResponse,
    GitHubIntegrationResponse,
    GitHubIssueSummary,
    GitHubPullSummary,
    GitHubRepoPickerItem,
    GitHubRepoPickerResponse,
    GitHubWebhookPayload,
    MetricsResponse,
    PlaybookCreateRequest,
    PlaybookRecord,
    PlaybookUpdateRequest,
    RepoSettingsResponse,
    RepoSettingsUpdate,
    SchedulePlaybookInfo,
    ScheduleResponse,
    SchedulesSyncEntry,
    SchedulesSyncResponse,
    TaskRecord,
    TaskTransitionRequest,
    TriggerCreateRequest,
    TriggerRecord,
    TriggerUpdateRequest,
)
from .session_worker import (
    polling_loop,
    reconcile_active_sessions,
    sync_pull_request_state,
)
from .store import DemoStore, now_iso

# The ``demo`` package is optional. The runtime app boots without it; only
# the demo-only baseline seed and dashboard convenience endpoints are skipped.
# Keep the literal ``"demo_seed"`` as a fallback so the reconcile guard still
# matches any rows persisted from a previous demo install.
try:
    from demo import (
        DEMO_SEED_TRIGGER_TYPE,
        has_demo_seed_tasks,
        install_demo_seed,
        register_demo_routes,
    )

    DEMO_PACKAGE_AVAILABLE = True
except ImportError:
    DEMO_SEED_TRIGGER_TYPE = "demo_seed"
    has_demo_seed_tasks = None  # type: ignore[assignment]
    install_demo_seed = None  # type: ignore[assignment]
    register_demo_routes = None  # type: ignore[assignment]
    DEMO_PACKAGE_AVAILABLE = False


ROOT_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = ROOT_DIR / "frontend"
DB_PATH = ROOT_DIR / "data" / "cognition_demo.db"

app = FastAPI(title="Cognition Demo", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/assets", StaticFiles(directory=FRONTEND_DIR), name="assets")

store = DemoStore(DB_PATH)
devin_client = DevinClient()
github_client = GitHubClient()
trigger_label = GITHUB_TRIGGER_LABEL
require_trigger_label = GITHUB_REQUIRE_TRIGGER_LABEL
webhook_strict_repo = GITHUB_WEBHOOK_STRICT_REPO
github_picker_org_env = GITHUB_PICKER_ORG
github_webhook_secret = GITHUB_WEBHOOK_SECRET
poller_thread_started = False
if DEMO_PACKAGE_AVAILABLE:
    register_demo_routes(app, store=store, github_client=github_client)


def derived_https_clone_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}.git"


_QUOTA_ERROR_CODES = {"out_of_quota", "billing_error", "quota_exceeded"}


def _hint_for_devin_error(exc: DevinApiError) -> str | None:
    code = (exc.error_code or "").lower()
    message = (exc.message or "").lower()
    if code in _QUOTA_ERROR_CODES or "quota" in message or "billing" in message:
        return (
            "The Devin organization is out of ACU quota or has a billing error. "
            "Top up ACUs at app.devin.ai, switch to a paid plan, or set "
            "DEVIN_API_KEY/DEVIN_ORG_ID to a different org for the demo."
        )
    if exc.status_code == 401:
        return "DEVIN_API_KEY appears invalid or expired."
    if exc.status_code == 403:
        return "The Devin API key is not authorized for this organization or action."
    if exc.status_code == 404:
        return "Devin returned 404; check DEVIN_ORG_ID and the Devin service URL."
    if exc.status_code >= 500:
        return "Devin API is returning a server error; retry shortly."
    return None


def http_exception_from_devin_error(exc: DevinApiError) -> HTTPException:
    detail: dict[str, Any] = {
        "error": "devin_api_error",
        "devin_status": exc.status_code,
        "message": exc.message,
    }
    if exc.error_code:
        detail["error_code"] = exc.error_code
    hint = _hint_for_devin_error(exc)
    if hint:
        detail["hint"] = hint
    return HTTPException(status_code=502, detail=detail)


def parse_allowed_repos() -> set[str] | None:
    if not DEMO_ALLOWED_REPOS:
        return None
    return {repo.lower() for repo in DEMO_ALLOWED_REPOS}


def parse_allowed_repos_list() -> list[str]:
    return list(DEMO_ALLOWED_REPOS)


def assert_repo_allowed(repo_full_name: str) -> None:
    allowed = parse_allowed_repos()
    if allowed is None:
        return
    if repo_full_name.lower() not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Repository {repo_full_name} is not in the configured demo repository allowlist.",
        )


def resolved_devin_clone_url_for_repo(repo_full_name: str, settings_row: dict) -> str:
    active = f"{settings_row['github_owner']}/{settings_row['github_repo']}"
    if repo_full_name == active:
        ovr = settings_row.get("devin_repo_url")
        if ovr and str(ovr).strip():
            return str(ovr).strip()
    owner, _sep, repo = repo_full_name.partition("/")
    if not repo:
        raise ValueError(f"Invalid repo_full_name: {repo_full_name}")
    return derived_https_clone_url(owner, repo)


def apply_repo_settings_to_github_client() -> None:
    row = store.get_repo_settings_row()
    github_client.set_repo(row["github_owner"], row["github_repo"])


def filter_picker_items(items: list[dict]) -> list[dict]:
    allowed = parse_allowed_repos()
    if allowed is None:
        return items
    return [item for item in items if item.get("full_name", "").lower() in allowed]


def validate_github_repo_access(owner: str, repo: str) -> tuple[bool, str | None]:
    if not github_client.config.token:
        return False, "GITHUB_TOKEN is not set; cannot validate repository access."
    try:
        github_client.get_repository(owner, repo)
        return True, None
    except RuntimeError as exc:
        return False, str(exc)


@app.on_event("startup")
def startup() -> None:
    global poller_thread_started
    store.init_db()
    apply_repo_settings_to_github_client()
    # Auto-install the demo baseline on a fresh DB so Observability has
    # something to show out of the box. Idempotent: skipped when seed rows
    # already exist. Wrapped in try/except because the demo must boot even
    # if the seeder ever raises. Skipped entirely when the optional ``demo``
    # package is not installed.
    if DEMO_PACKAGE_AVAILABLE:
        try:
            if not has_demo_seed_tasks(store):
                summary = install_demo_seed(store)
                if summary.get("inserted_tasks"):
                    print(
                        f"[demo_seed] inserted {summary['inserted_tasks']} tasks "
                        f"and {summary['inserted_events']} events"
                    )
        except Exception as exc:  # pragma: no cover - defensive log
            print(f"[demo_seed] failed to install baseline: {exc}")
    if not poller_thread_started and DEVIN_POLLER_ENABLED:
        poller_thread_started = True
        thread = threading.Thread(
            target=polling_loop,
            args=(store, devin_client, github_client),
            name="devin-session-poller",
            daemon=True,
        )
        thread.start()


def infer_lane(labels: list[str]) -> str:
    label_set = set(labels)
    if "ci-remediation" in label_set:
        return "ci_remediation"
    if "dependency" in label_set:
        return "dependency"
    return "code_health"


def _is_retryable_failed_task(task: TaskRecord) -> bool:
    """Tasks where the previous attempt died at Devin session creation are
    safe to retry transparently — there is no in-flight Devin work and the
    failure is recorded as an explicit ``create_failed`` devin_status."""
    return task.status == "failed" and task.devin_status == "create_failed"


def _attempt_session_for_task(task: TaskRecord, *, retry: bool = False) -> TaskRecord:
    """Create a Devin session for an already-persisted task and update it
    in place. Used both for fresh tasks and for retrying tasks whose previous
    session-creation attempt failed (e.g. transient Devin API errors)."""
    settings_row = store.get_repo_settings_row()
    repo_url = resolved_devin_clone_url_for_repo(task.repo_full_name, settings_row)
    prompt = build_task_prompt(task, repo_url)
    try:
        session = devin_client.create_session(task, prompt, repo_url)
    except DevinApiError as exc:
        failure_summary = (
            f"Devin session creation failed (HTTP {exc.status_code}): {exc.message}"
        )
        blocker_message = failure_summary
        hint = _hint_for_devin_error(exc)
        if hint:
            blocker_message = f"{failure_summary} Hint: {hint}"
        store.update_task(
            task.id,
            {
                "status": "failed",
                "phase": "analyze",
                "devin_status": "create_failed",
                "devin_status_detail": exc.message,
                "summary": failure_summary,
                "blockers": task.blockers + [blocker_message],
                "next_action": "Resolve the Devin API error and retry.",
            },
        )
        store.add_event(
            task.id,
            "session_create_failed",
            {
                "devin_status": exc.status_code,
                "message": exc.message,
                "error_code": exc.error_code,
                "retry": retry,
            },
        )
        raise http_exception_from_devin_error(exc) from exc
    task = store.update_task(
        task.id,
        {
            "devin_mode": session.mode,
            "devin_session_id": session.session_id,
            "devin_session_url": session.session_url,
            "devin_status": "created",
            "devin_status_detail": None,
            "status": "investigating",
            "phase": "analyze",
            "summary": f"Devin session {session.session_id} created and queued for investigation.",
            "next_action": "Review structured output or advance the mock session.",
        },
    )
    maybe_post_github_session_started(task)
    store.add_event(
        task.id,
        "session_created",
        {
            "session_id": session.session_id,
            "session_url": session.session_url,
            "mode": session.mode,
            "lane": task.lane,
            "retry": retry,
        },
    )
    return task


def create_task_and_session(request: CreateTaskRequest) -> TaskRecord:
    existing = store.find_latest_task_for_issue(request.repo_full_name, request.issue_number)
    if existing:
        if _is_retryable_failed_task(existing):
            store.add_event(
                existing.id,
                "session_create_retry",
                {"previous_devin_status_detail": existing.devin_status_detail},
            )
            return _attempt_session_for_task(existing, retry=True)
        return existing

    lane = infer_lane(request.labels)
    task = store.create_task(
        {
            "issue_number": request.issue_number,
            "issue_title": request.issue_title,
            "issue_body": request.issue_body,
            "issue_url": request.issue_url,
            "repo_full_name": request.repo_full_name,
            "lane": lane,
            "severity": request.severity,
            "status": "queued",
            "phase": "reproduce",
            "trigger_type": request.trigger_type,
            "labels": request.labels,
            "summary": "Queued for Devin session creation.",
            "risk_level": "medium" if lane != "dependency" else "low",
        }
    )
    return _attempt_session_for_task(task)


def maybe_post_github_session_started(task: TaskRecord) -> None:
    if task.issue_number <= 0:
        return
    if github_client.mode != "authenticated" or store.has_event(task.id, "github_session_start_comment_posted"):
        return
    owner, repo = task.repo_full_name.split("/", 1)
    previous_owner, previous_repo = github_client.config.owner, github_client.config.repo
    body = (
        "Devin automation picked up this issue.\n\n"
        f"- Session: {task.devin_session_url or task.devin_session_id}\n"
        f"- Lane: `{task.lane}`\n"
        f"- Trigger: `{task.trigger_type}`\n"
        f"- Expected output: PR URL, validation evidence, or blocker details."
    )
    try:
        github_client.set_repo(owner, repo)
        github_client.create_issue_comment(task.issue_number, body)
        try:
            github_client.add_issue_labels(task.issue_number, ["devin-running"])
        except RuntimeError as exc:
            store.add_event(task.id, "github_label_update_failed", {"labels": ["devin-running"], "error": str(exc)})
        store.add_event(task.id, "github_session_start_comment_posted", {"issue_number": task.issue_number})
    except RuntimeError as exc:
        store.add_event(task.id, "github_comment_failed", {"stage": "session_started", "error": str(exc)})
    finally:
        github_client.set_repo(previous_owner, previous_repo)


def verify_github_signature(raw_body: bytes, signature_header: str | None) -> None:
    if not github_webhook_secret:
        return
    if not signature_header or not signature_header.startswith("sha256="):
        raise HTTPException(status_code=401, detail="Missing GitHub webhook signature.")
    expected = "sha256=" + hmac.new(github_webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")


def sync_github_issues() -> dict[str, Any]:
    try:
        issues = github_client.list_issues(limit=25)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    imported = 0
    retried = 0
    skipped_items: list[dict[str, Any]] = []
    failed_items: list[dict[str, Any]] = []
    for issue in issues:
        labels = set(issue["labels"])
        if require_trigger_label and trigger_label not in labels:
            skipped_items.append(
                {
                    "issue_number": issue["number"],
                    "title": issue["title"],
                    "reason": "missing_trigger_label",
                    "trigger_label": trigger_label,
                }
            )
            continue
        existing = store.find_latest_task_for_issue(github_client.repo_full_name, issue["number"])
        will_retry = bool(existing and _is_retryable_failed_task(existing))
        if existing and not will_retry:
            skipped_items.append(
                {
                    "issue_number": issue["number"],
                    "title": issue["title"],
                    "reason": "already_tracked",
                    "task_id": existing.id,
                    "task_status": existing.status,
                    "devin_status": existing.devin_status,
                    "pr_url": existing.pr_url,
                }
            )
            continue
        try:
            task = create_task_and_session(
                CreateTaskRequest(
                    issue_number=issue["number"],
                    issue_title=issue["title"],
                    issue_body=issue["body"],
                    issue_url=issue["html_url"],
                    repo_full_name=github_client.repo_full_name,
                    labels=issue["labels"],
                    severity="high" if "high" in labels else "medium",
                    trigger_type="github_sync",
                )
            )
        except HTTPException as exc:
            failed_items.append(
                {
                    "issue_number": issue["number"],
                    "title": issue["title"],
                    "status_code": exc.status_code,
                    "detail": exc.detail,
                    "retry": will_retry,
                }
            )
            continue
        store.add_event(
            task.id,
            "github_issue_synced",
            {
                "issue_number": issue["number"],
                "repo": github_client.repo_full_name,
                "retry": will_retry,
            },
        )
        if will_retry:
            retried += 1
        else:
            imported += 1
    response: dict[str, Any] = {
        "imported": imported,
        "retried": retried,
        "skipped": len(skipped_items),
        "skipped_items": skipped_items,
        "failed": len(failed_items),
        "failed_items": failed_items,
        "trigger_label": trigger_label,
        "require_trigger_label": require_trigger_label,
    }
    if failed_items and (imported + retried) == 0:
        raise HTTPException(status_code=502, detail=response)
    return response


@app.get("/api/health")
def health() -> dict[str, str | bool]:
    row = store.get_repo_settings_row()
    repo_full = f"{row['github_owner']}/{row['github_repo']}"
    picker_ok = github_client.probe_authenticated()
    return {
        "status": "ok",
        "devin_mode": devin_client.mode,
        "github_mode": github_client.mode,
        "github_repo": repo_full,
        "trigger_label": trigger_label,
        "require_trigger_label": require_trigger_label,
        "webhook_strict_repo": webhook_strict_repo,
        "github_repo_picker_ok": picker_ok,
        "devin_git_permissions_configured": bool(devin_client.api_key and devin_client.org_id),
    }


@app.get("/api/settings/repo", response_model=RepoSettingsResponse)
def get_repo_settings() -> RepoSettingsResponse:
    row = store.get_repo_settings_row()
    owner, repo = row["github_owner"], row["github_repo"]
    full_name = f"{owner}/{repo}"
    derived = derived_https_clone_url(owner, repo)
    resolved = resolved_devin_clone_url_for_repo(full_name, row)
    validated: bool | None = None
    validation_error: str | None = None
    if github_client.config.token:
        ok, err = validate_github_repo_access(owner, repo)
        validated = ok
        validation_error = err
    return RepoSettingsResponse(
        github_owner=owner,
        github_repo=repo,
        repo_full_name=full_name,
        derived_clone_url=derived,
        devin_repo_url=row.get("devin_repo_url"),
        resolved_devin_repo_url=resolved,
        validated=validated,
        validation_error=validation_error,
        demo_allowed_repos=parse_allowed_repos_list(),
    )


@app.put("/api/settings/repo", response_model=RepoSettingsResponse)
def put_repo_settings(body: RepoSettingsUpdate) -> RepoSettingsResponse:
    owner = body.github_owner.strip()
    repo = body.github_repo.strip()
    full_name = f"{owner}/{repo}"
    assert_repo_allowed(full_name)
    override_url = body.devin_repo_url
    if isinstance(override_url, str):
        override_url = override_url.strip() or None
    if github_client.config.token:
        ok, err = validate_github_repo_access(owner, repo)
        if not ok:
            raise HTTPException(status_code=400, detail=err or "GitHub validation failed.")
    try:
        store.set_repo_settings(owner, repo, override_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    apply_repo_settings_to_github_client()
    return get_repo_settings()


@app.delete("/api/settings/repo", response_model=RepoSettingsResponse)
def delete_repo_settings() -> RepoSettingsResponse:
    """Reset persisted active repository to environment defaults (bootstrap values)."""
    store.reset_repo_settings_to_env_defaults()
    apply_repo_settings_to_github_client()
    return get_repo_settings()


@app.get("/api/triggers", response_model=list[TriggerRecord])
def list_triggers() -> list[TriggerRecord]:
    return store.list_triggers()


@app.get("/api/triggers/{slug}", response_model=TriggerRecord)
def get_trigger(slug: str) -> TriggerRecord:
    record = store.get_trigger(slug)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Trigger '{slug}' not found.")
    return record


@app.post("/api/triggers", response_model=TriggerRecord, status_code=201)
def create_trigger(request: TriggerCreateRequest) -> TriggerRecord:
    try:
        return store.create_trigger(
            slug=request.slug,
            name=request.name,
            type=request.type,
            spec=request.spec,
            kind=request.kind,
            playbook_id=request.playbook_id,
            prompt=request.prompt,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/triggers/{slug}", response_model=TriggerRecord)
def update_trigger(slug: str, request: TriggerUpdateRequest) -> TriggerRecord:
    changes = request.model_dump(exclude_unset=True)
    try:
        return store.update_trigger(slug, changes)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Trigger '{slug}' not found.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/triggers/{slug}", status_code=204)
def delete_trigger(slug: str) -> None:
    deleted = store.delete_trigger(slug)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Trigger '{slug}' not found.")
    return None


@app.get("/api/github/repo-picker", response_model=GitHubRepoPickerResponse)
def github_repo_picker(
    q: str | None = Query(None),
    mode: str = Query("mine"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    org: str | None = Query(None),
) -> GitHubRepoPickerResponse:
    if mode not in {"search", "mine", "org"}:
        raise HTTPException(status_code=400, detail="mode must be search, mine, or org.")
    if not github_client.config.token:
        return GitHubRepoPickerResponse(
            mode=mode,
            items=[],
            page=page,
            error="GITHUB_TOKEN is not set; repo picker requires an authenticated token.",
        )
    try:
        if mode == "search":
            if not q or not q.strip():
                raise HTTPException(status_code=400, detail="Query parameter q is required for mode=search.")
            data = github_client.search_repositories(q.strip(), page=page, per_page=per_page)
            items = filter_picker_items(data["items"])
            return GitHubRepoPickerResponse(
                mode=mode,
                items=[GitHubRepoPickerItem(**item) for item in items],
                total_count=data.get("total_count"),
                page=page,
            )
        if mode == "org":
            org_name = (org or github_picker_org_env or "").strip()
            if not org_name:
                raise HTTPException(
                    status_code=400,
                    detail="Organization mode requires an org query parameter.",
                )
            raw = github_client.list_organization_repositories(org_name, page=page, per_page=per_page)
            items = filter_picker_items(raw)
            return GitHubRepoPickerResponse(mode=mode, items=[GitHubRepoPickerItem(**item) for item in items], page=page)
        raw = github_client.list_user_repositories(page=page, per_page=per_page)
        items = filter_picker_items(raw)
        return GitHubRepoPickerResponse(mode="mine", items=[GitHubRepoPickerItem(**item) for item in items], page=page)
    except HTTPException:
        raise
    except RuntimeError as exc:
        return GitHubRepoPickerResponse(mode=mode, items=[], page=page, error=str(exc))


@app.get("/api/devin/git-permissions", response_model=DevinGitPermissionsResponse)
def devin_git_permissions(
    first: int = Query(50, ge=1, le=200),
    after: str | None = None,
) -> DevinGitPermissionsResponse:
    items, err = try_list_git_permissions(
        devin_client.api_key,
        devin_client.org_id,
        devin_client.base_url,
        first=first,
        after=after,
    )
    return DevinGitPermissionsResponse(items=items, error=err)


@app.get("/api/github", response_model=GitHubIntegrationResponse)
def github_overview(
    owner: str | None = Query(None),
    repo: str | None = Query(None),
) -> GitHubIntegrationResponse:
    """Return issues + pulls for a repo.

    If owner and repo are not provided, falls back to the active repo so that
    legacy callers continue to work. When provided, builds an isolated client
    so we don't mutate the global active-repo state for that lookup.
    """
    if owner and repo:
        scoped_client = GitHubClient()
        scoped_client.set_repo(owner, repo)
        client = scoped_client
    else:
        client = github_client
    try:
        issues = [GitHubIssueSummary(**issue) for issue in client.list_issues()]
        pulls = [GitHubPullSummary(**pull) for pull in client.list_pulls()]
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return GitHubIntegrationResponse(
        repo_full_name=client.repo_full_name,
        mode=client.mode,
        issues=issues,
        pulls=pulls,
    )


@app.get("/api/github/issues", response_model=list[GitHubIssueSummary])
def github_issues() -> list[GitHubIssueSummary]:
    try:
        return [GitHubIssueSummary(**issue) for issue in github_client.list_issues()]
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/github/pulls", response_model=list[GitHubPullSummary])
def github_pulls() -> list[GitHubPullSummary]:
    try:
        return [GitHubPullSummary(**pull) for pull in github_client.list_pulls()]
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/github/issues/{issue_number}/import", response_model=TaskRecord)
def import_github_issue(issue_number: int) -> TaskRecord:
    try:
        issue = github_client.get_issue(issue_number)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    labels = list(issue["labels"])
    if require_trigger_label and trigger_label not in labels:
        labels.append(trigger_label)
    task = create_task_and_session(
        CreateTaskRequest(
            issue_number=issue["number"],
            issue_title=issue["title"],
            issue_body=issue["body"],
            issue_url=issue["html_url"],
            repo_full_name=github_client.repo_full_name,
            labels=labels,
            severity="high" if "high" in labels else "medium",
            trigger_type="github_api_import",
        )
    )
    store.add_event(
        task.id,
        "github_issue_imported",
        {"issue_number": issue["number"], "repo": github_client.repo_full_name},
    )
    return task


@app.get("/api/tasks", response_model=list[TaskRecord])
def list_tasks() -> list[TaskRecord]:
    return store.list_tasks()


@app.get("/api/tasks/{task_id}", response_model=TaskRecord)
def get_task(task_id: int) -> TaskRecord:
    task = store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


def _resolve_metrics_repo_filter(repo: str | None) -> str | None:
    """Resolve the ?repo= query into a concrete repo_full_name filter.

    - None or empty -> default to the active repo from settings.
    - "all" -> return None to keep the legacy global view (back-compat for
      external callers and existing tests that rely on cross-repo aggregates).
    - otherwise -> return the literal value as the filter.
    """
    if repo is None or not repo.strip():
        row = store.get_repo_settings_row()
        owner = (row["github_owner"] or "").strip()
        name = (row["github_repo"] or "").strip()
        if owner and name:
            return f"{owner}/{name}"
        return None
    if repo.strip().lower() == "all":
        return None
    return repo.strip()


@app.get("/api/metrics", response_model=MetricsResponse)
def metrics(repo: str | None = Query(None)) -> MetricsResponse:
    repo_filter = _resolve_metrics_repo_filter(repo)
    return MetricsResponse(**store.metrics(repo_full_name=repo_filter))


@app.get("/api/reports/summary")
def summary_report(repo: str | None = Query(None)) -> dict:
    repo_filter = _resolve_metrics_repo_filter(repo)
    metrics_data = store.metrics(repo_full_name=repo_filter)
    return {
        "question": "If I were an engineering leader, how would I know this is working?",
        "answer": {
            "active_tasks": metrics_data["totals"]["active"],
            "completed_tasks": metrics_data["totals"]["completed"],
            "completed_with_pr": metrics_data["operations"]["completed_with_pr"],
            "blocked_tasks": metrics_data["totals"]["blocked"],
            "failed_tasks": metrics_data["totals"]["failed"],
            "success_rate": metrics_data["throughput"]["success_rate"],
            "blocked_rate": metrics_data["throughput"]["blocked_rate"],
            "median_minutes_to_pr": metrics_data["throughput"]["median_minutes_to_pr"],
            "total_acus_consumed": metrics_data["operations"]["total_acus_consumed"],
        },
        "by_lane": metrics_data["by_lane"],
        "blocked_reasons": metrics_data["blocked_reasons"],
        "recent_events": [event.model_dump() for event in metrics_data["recent_events"]],
        "repo_full_name": repo_filter,
    }


@app.post("/api/tasks/{task_id}/transition", response_model=TaskRecord)
def transition_task(task_id: int, request: TaskTransitionRequest) -> TaskRecord:
    task = store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    changes = {}
    if request.status:
        changes["status"] = request.status
    if request.phase:
        changes["phase"] = request.phase
    if request.summary is not None:
        changes["summary"] = request.summary
    if request.blocker:
        changes["blockers"] = task.blockers + [request.blocker]
    updated = store.update_task(task.id, changes)
    store.add_event(updated.id, "task_transitioned", changes)
    return updated


@app.post("/api/github/sync")
def sync_github() -> dict[str, Any]:
    return sync_github_issues()


@app.post("/api/devin/reconcile")
def reconcile_devin_sessions() -> dict[str, int | str]:
    if devin_client.mode != "live":
        return {"status": "skipped", "reason": "Devin is running in mock mode.", "reconciled": 0}
    reconciled = reconcile_active_sessions(store, devin_client, github_client)
    return {"status": "ok", "reconciled": reconciled}


@app.post("/api/github/reconcile")
def reconcile_github_state() -> dict[str, Any]:
    """Reconcile active-repo task state with the live GitHub repo.

    Three concerns, all best-effort:
    - Close tasks whose linked issue is now closed in GitHub but whose task is
      still active (humans/bots may close issues outside the control plane).
    - Discover PRs that closed the issue and populate ``pr_url`` so the
      downstream PR sync can record merge state.
    - Refresh ``pr_merged_at`` / ``pr_closed_at`` for any task that already has
      a ``pr_url`` by delegating to :func:`sync_pull_request_state`.

    Webhook expansion to ``issues.closed`` / ``pull_request.*`` is intentionally
    out of scope; this endpoint is the on-demand path the Observability tab
    calls when the user opens it or clicks Refresh.
    """
    apply_repo_settings_to_github_client()
    active_repo = github_client.repo_full_name
    fetched_at = now_iso()
    closed_tasks = 0
    refreshed_prs = 0
    discovered_prs = 0
    errors: list[dict[str, Any]] = []

    repo_tasks = [task for task in store.list_tasks() if task.repo_full_name == active_repo]
    terminal = {"completed", "blocked", "failed"}

    for task in repo_tasks:
        if task.status in terminal:
            continue
        # Demo baseline rows reference fake issue numbers; never call GitHub
        # for them or the events feed fills with 404 noise.
        if task.trigger_type == DEMO_SEED_TRIGGER_TYPE:
            continue
        try:
            issue = github_client.get_issue(task.issue_number)
        except RuntimeError as exc:
            errors.append(
                {"task_id": task.id, "issue_number": task.issue_number, "error": str(exc)}
            )
            continue

        if issue.get("state") != "closed":
            continue

        changes: dict[str, Any] = {"status": "completed", "phase": "done"}
        pr_url_cross_ref = issue.get("pull_request_url")
        if pr_url_cross_ref and not task.pr_url:
            changes["pr_url"] = pr_url_cross_ref
            discovered_prs += 1
        store.update_task(task.id, changes)
        store.add_event(
            task.id,
            "github_issue_closed_external",
            {
                "issue_number": task.issue_number,
                "closed_at": issue.get("closed_at"),
                "state_reason": issue.get("state_reason"),
                "pull_request_url": pr_url_cross_ref,
            },
        )
        closed_tasks += 1

    for task in store.list_tasks():
        if task.repo_full_name != active_repo or not task.pr_url:
            continue
        if task.trigger_type == DEMO_SEED_TRIGGER_TYPE:
            continue
        try:
            updated = sync_pull_request_state(store, github_client, task)
        except RuntimeError as exc:
            errors.append({"task_id": task.id, "pr_url": task.pr_url, "error": str(exc)})
            continue
        if (
            updated.pr_merged_at != task.pr_merged_at
            or updated.pr_closed_at != task.pr_closed_at
            or updated.pr_state != task.pr_state
        ):
            refreshed_prs += 1

    return {
        "repo_full_name": active_repo,
        "fetched_at": fetched_at,
        "closed_tasks": closed_tasks,
        "refreshed_prs": refreshed_prs,
        "discovered_prs": discovered_prs,
        "errors": errors,
        "github_mode": github_client.mode,
    }


# Module-level TTL cache for /api/github/repo-state. Keyed by repo_full_name,
# values are (expires_at_epoch_seconds, payload). 30s is short enough to feel
# fresh on tab reopens but long enough to absorb rapid Refresh clicks and
# unauthenticated GitHub rate limits.
REPO_STATE_CACHE_TTL_SECONDS = 30
_repo_state_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _compute_repo_state(repo_full_name: str) -> dict[str, Any]:
    """Pull live counts from GitHub for the given repo. The github_client is
    expected to already be pointed at the requested repo."""
    truncated = False
    open_issues_list = github_client.list_issues(state="open", limit=100)
    closed_issues_list = github_client.list_issues(state="closed", limit=100)
    open_pulls_list = github_client.list_pulls(state="open", limit=100)
    closed_pulls_list = github_client.list_pulls(state="closed", limit=100)
    if (
        len(open_issues_list) >= 100
        or len(closed_issues_list) >= 100
        or len(open_pulls_list) >= 100
        or len(closed_pulls_list) >= 100
    ):
        truncated = True
    merged_pulls = sum(1 for pr in closed_pulls_list if pr.get("merged_at"))
    closed_unmerged_pulls = sum(
        1 for pr in closed_pulls_list if not pr.get("merged_at") and pr.get("closed_at")
    )
    return {
        "repo_full_name": repo_full_name,
        "open_issues": len(open_issues_list),
        "closed_issues_recent": len(closed_issues_list),
        "open_pulls": len(open_pulls_list),
        "merged_pulls_recent": merged_pulls,
        "closed_unmerged_pulls_recent": closed_unmerged_pulls,
        "fetched_at": now_iso(),
        "truncated": truncated,
        "github_mode": github_client.mode,
    }


@app.get("/api/github/repo-state")
def get_github_repo_state(
    repo: str | None = Query(None),
    fresh: bool = Query(False),
) -> dict[str, Any]:
    """Live GitHub state for the active repo (or the repo from ``?repo=``).

    Cached for ~30s in-process to protect rate limits. Pass ``fresh=1`` to
    bypass the cache. Errors are returned as ``{ "error", "hint" }`` so the
    Observability panel can render a banner instead of crashing.
    """
    apply_repo_settings_to_github_client()
    target_repo: str
    if repo and repo.strip() and repo.strip().lower() != github_client.repo_full_name.lower():
        target_repo = repo.strip()
        owner, _sep, name = target_repo.partition("/")
        if not owner or not name:
            raise HTTPException(status_code=400, detail="repo must be in 'owner/name' format.")
        github_client.set_repo(owner, name)
    else:
        target_repo = github_client.repo_full_name

    cache_key = target_repo.lower()
    now_epoch = time.monotonic()
    if not fresh:
        cached = _repo_state_cache.get(cache_key)
        if cached and cached[0] > now_epoch:
            return {**cached[1], "cached": True}

    try:
        payload = _compute_repo_state(target_repo)
    except RuntimeError as exc:
        return {
            "repo_full_name": target_repo,
            "error": str(exc),
            "hint": (
                "Set GITHUB_TOKEN or check the repo is reachable. The "
                "Observability live-state panel needs read access to issues "
                "and pull requests."
            ),
            "fetched_at": now_iso(),
            "github_mode": github_client.mode,
        }

    _repo_state_cache[cache_key] = (now_epoch + REPO_STATE_CACHE_TTL_SECONDS, payload)
    return {**payload, "cached": False}


def schedule_response_from_handle(handle, mode: str) -> ScheduleResponse:
    playbook_info: SchedulePlaybookInfo | None = None
    pid = getattr(handle, "playbook_id", None)
    if pid:
        playbook_info = SchedulePlaybookInfo(
            playbook_id=pid,
            title=getattr(handle, "playbook_title", None),
        )
    return ScheduleResponse(
        scheduled_session_id=handle.scheduled_session_id,
        name=handle.name,
        enabled=handle.enabled,
        frequency=handle.frequency,
        schedule_type=handle.schedule_type,
        tags=handle.tags,
        last_executed_at=handle.last_executed_at,
        last_error_message=handle.last_error_message,
        agent=handle.agent,
        mode=mode,
        playbook=playbook_info,
    )


def _require_live_devin() -> None:
    if devin_client.mode != "live":
        raise HTTPException(
            status_code=400,
            detail="DEVIN_API_KEY and DEVIN_ORG_ID are required for Devin operations.",
        )


def _playbook_record_from_handle(
    handle: PlaybookHandle,
    used_by: list[str] | None = None,
) -> PlaybookRecord:
    return PlaybookRecord(
        playbook_id=handle.playbook_id,
        title=handle.title,
        body=handle.body,
        macro=handle.macro,
        access_type=handle.access_type,
        org_id=handle.org_id,
        created_by=handle.created_by,
        updated_by=handle.updated_by,
        created_at=handle.created_at,
        updated_at=handle.updated_at,
        used_by_trigger_slugs=used_by or [],
    )


@app.get("/api/devin/playbooks", response_model=list[PlaybookRecord])
def list_devin_playbooks() -> list[PlaybookRecord]:
    _require_live_devin()
    try:
        handles = devin_client.list_playbooks()
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    triggers = store.list_triggers()
    usage: dict[str, list[str]] = {}
    for trigger in triggers:
        if trigger.playbook_id:
            usage.setdefault(trigger.playbook_id, []).append(trigger.slug)
    return [
        _playbook_record_from_handle(handle, usage.get(handle.playbook_id, []))
        for handle in handles
    ]


@app.post("/api/devin/playbooks", response_model=PlaybookRecord, status_code=201)
def create_devin_playbook(request: PlaybookCreateRequest) -> PlaybookRecord:
    _require_live_devin()
    try:
        handle = devin_client.create_playbook(
            title=request.title,
            body=request.body,
            macro=request.macro,
        )
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _playbook_record_from_handle(handle, [])


@app.get("/api/devin/playbooks/{playbook_id}", response_model=PlaybookRecord)
def get_devin_playbook(playbook_id: str) -> PlaybookRecord:
    _require_live_devin()
    try:
        handle = devin_client.get_playbook(playbook_id)
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    used_by = [t.slug for t in store.list_triggers_using_playbook(playbook_id)]
    return _playbook_record_from_handle(handle, used_by)


@app.put("/api/devin/playbooks/{playbook_id}", response_model=PlaybookRecord)
def update_devin_playbook(
    playbook_id: str, request: PlaybookUpdateRequest
) -> PlaybookRecord:
    _require_live_devin()
    changes = request.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No fields provided to update.")
    title = changes.get("title")
    body = changes.get("body")
    macro = changes.get("macro") if "macro" in changes else None
    unset_macro = "macro" in changes and changes.get("macro") is None
    try:
        handle = devin_client.update_playbook(
            playbook_id,
            title=title,
            body=body,
            macro=macro,
            unset_macro=unset_macro,
        )
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    used_by = [t.slug for t in store.list_triggers_using_playbook(playbook_id)]
    return _playbook_record_from_handle(handle, used_by)


@app.delete("/api/devin/playbooks/{playbook_id}", status_code=204)
def delete_devin_playbook(
    playbook_id: str,
    force: bool = Query(False, description="If true, also unbind any triggers referencing this playbook."),
) -> None:
    _require_live_devin()
    referencing = [t.slug for t in store.list_triggers_using_playbook(playbook_id)]
    if referencing and not force:
        raise HTTPException(
            status_code=409,
            detail={
                "message": (
                    f"Playbook '{playbook_id}' is referenced by "
                    f"{len(referencing)} trigger(s). Pass ?force=true to unbind them and delete."
                ),
                "trigger_slugs": referencing,
            },
        )
    if referencing and force:
        store.clear_triggers_using_playbook(playbook_id)
    try:
        devin_client.delete_playbook(playbook_id)
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return None


@app.get("/api/devin/schedules", response_model=list[ScheduleResponse])
def list_devin_schedules() -> list[ScheduleResponse]:
    """Return every Devin v3 schedule on the org so the UI can show real
    enabled/frequency/last-run state per trigger row."""

    _require_live_devin()
    try:
        handles = devin_client.list_schedules()
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return [schedule_response_from_handle(handle, devin_client.mode) for handle in handles]


def _match_schedule_for_trigger(
    trigger: TriggerRecord, schedules: list, by_id: dict
):
    """Pick the Devin schedule that should back this trigger.

    Preference order: existing id → playbook_id match → exact name match for
    the built-in superset trigger. Returns the matching handle or None.
    """

    if trigger.scheduled_session_id and trigger.scheduled_session_id in by_id:
        return by_id[trigger.scheduled_session_id]
    if trigger.playbook_id:
        for handle in schedules:
            if getattr(handle, "playbook_id", None) == trigger.playbook_id:
                return handle
    if trigger.kind == "superset_schedule":
        for handle in schedules:
            if (handle.name or "").strip() == "Superset nightly remediation sweep":
                return handle
    return None


@app.post("/api/devin/schedules/sync", response_model=SchedulesSyncResponse)
def sync_devin_schedules() -> SchedulesSyncResponse:
    """Reconcile local trigger rows against the live Devin schedule list.

    For every trigger of type=schedule:
      - keep ``scheduled_session_id`` when it still resolves on Devin,
      - clear it when the live Devin schedule is gone,
      - bind to a matching Devin schedule (by playbook_id, or by name for the
        built-in superset trigger) when no id is set yet.

    Returns a summary plus the live schedule list so the UI can render real
    state in one round trip.
    """

    _require_live_devin()
    try:
        handles = devin_client.list_schedules()
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    by_id = {h.scheduled_session_id: h for h in handles if h.scheduled_session_id}
    bound: list[SchedulesSyncEntry] = []
    cleared: list[SchedulesSyncEntry] = []
    unchanged: list[SchedulesSyncEntry] = []

    for trigger in store.list_triggers():
        if trigger.type != "schedule":
            continue
        # Heal stale ids before attempting a fresh match.
        if trigger.scheduled_session_id and trigger.scheduled_session_id not in by_id:
            cleared.append(
                SchedulesSyncEntry(
                    trigger_slug=trigger.slug,
                    scheduled_session_id=trigger.scheduled_session_id,
                )
            )
            store.update_trigger(trigger.slug, {"scheduled_session_id": None})
            trigger = store.get_trigger(trigger.slug) or trigger
        match = _match_schedule_for_trigger(trigger, handles, by_id)
        if match is None:
            continue
        if trigger.scheduled_session_id == match.scheduled_session_id:
            unchanged.append(
                SchedulesSyncEntry(
                    trigger_slug=trigger.slug,
                    scheduled_session_id=match.scheduled_session_id,
                )
            )
            continue
        store.update_trigger(
            trigger.slug, {"scheduled_session_id": match.scheduled_session_id}
        )
        bound.append(
            SchedulesSyncEntry(
                trigger_slug=trigger.slug,
                scheduled_session_id=match.scheduled_session_id,
            )
        )

    return SchedulesSyncResponse(
        devin_schedules=len(handles),
        bound=bound,
        cleared=cleared,
        unchanged=unchanged,
        schedules=[schedule_response_from_handle(h, devin_client.mode) for h in handles],
    )


@app.post("/api/devin/schedules", response_model=ScheduleResponse)
def create_devin_schedule(request: CreateScheduleRequest) -> ScheduleResponse:
    if devin_client.mode != "live":
        raise HTTPException(status_code=400, detail="DEVIN_API_KEY and DEVIN_ORG_ID are required to create schedules.")
    prompt = request.prompt
    if not prompt:
        row = store.get_repo_settings_row()
        repo_full_name = f"{row['github_owner']}/{row['github_repo']}"
        repo_url = resolved_devin_clone_url_for_repo(repo_full_name, row)
        # Use the slim per-repo context if a playbook is linked, otherwise the
        # legacy full prompt so existing demos without a playbook still work.
        if request.playbook_id:
            prompt = build_superset_playbook_prompt(repo_url, repo_full_name)
        else:
            prompt = build_superset_schedule_prompt(repo_url, repo_full_name)
    try:
        handle = devin_client.create_schedule(
            name=request.name,
            prompt=prompt,
            frequency=request.frequency,
            tags=request.tags,
            target_devin_id=request.target_devin_id,
            playbook_id=request.playbook_id,
        )
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return schedule_response_from_handle(handle, devin_client.mode)


SUPERSET_TRIGGER_SLUG = "scheduled-superset-maintenance"
SUPERSET_PLAYBOOK_TITLE = "Superset nightly remediation playbook"


def ensure_default_superset_playbook() -> str:
    """Resolve the playbook id bound to the superset trigger, creating one if missing.

    Persists the binding back onto the trigger row so subsequent calls reuse
    the same playbook. Heals dangling ids (deleted in Devin) by recreating.
    """

    _require_live_devin()
    trigger = store.get_trigger(SUPERSET_TRIGGER_SLUG)
    if trigger is None:
        raise HTTPException(
            status_code=404,
            detail=f"Built-in trigger '{SUPERSET_TRIGGER_SLUG}' is missing.",
        )
    playbook_id = trigger.playbook_id
    if playbook_id:
        try:
            devin_client.get_playbook(playbook_id)
            return playbook_id
        except DevinApiError as exc:
            if exc.status_code != 404:
                raise http_exception_from_devin_error(exc) from exc
            # Fall through and recreate when Devin lost the playbook.
    handle = devin_client.create_playbook(
        title=SUPERSET_PLAYBOOK_TITLE,
        body=build_superset_playbook_body(),
    )
    store.update_trigger(SUPERSET_TRIGGER_SLUG, {"playbook_id": handle.playbook_id})
    return handle.playbook_id


@app.post("/api/devin/schedules/superset-maintenance", response_model=ScheduleResponse)
def create_superset_maintenance_schedule() -> ScheduleResponse:
    _require_live_devin()
    row = store.get_repo_settings_row()
    repo_full_name = f"{row['github_owner']}/{row['github_repo']}"
    try:
        playbook_id = ensure_default_superset_playbook()
    except DevinApiError as exc:
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    repo_url = resolved_devin_clone_url_for_repo(repo_full_name, row)
    base_prompt = build_superset_playbook_prompt(repo_url, repo_full_name)
    trigger = store.get_trigger(SUPERSET_TRIGGER_SLUG)
    override = (trigger.prompt if trigger else "") or ""
    final_prompt = (
        f"{base_prompt}\n\nOperator override (trigger {SUPERSET_TRIGGER_SLUG}):\n{override.strip()}"
        if override.strip()
        else base_prompt
    )
    tags = [
        "repo:superset",
        "source:cognition-demo",
        "trigger:scheduled",
        "lane:maintenance",
        f"playbook:{playbook_id[:8]}",
    ]
    if override.strip():
        tags.append("trigger:override")
    request = CreateScheduleRequest(
        name="Superset nightly remediation sweep",
        frequency=DEVIN_SUPERSET_SCHEDULE_CRON,
        prompt=final_prompt,
        tags=tags,
        playbook_id=playbook_id,
    )
    response = create_devin_schedule(request)
    # Persist the live Devin schedule id so the UI can render real state and
    # the sync flow can heal stale bindings later.
    try:
        store.update_trigger(
            SUPERSET_TRIGGER_SLUG,
            {"scheduled_session_id": response.scheduled_session_id},
        )
    except KeyError:
        # Trigger row was deleted between the playbook ensure and now.
        pass
    return response


@app.post("/api/devin/schedules/superset-maintenance/run-now", response_model=TaskRecord)
def run_superset_maintenance_now() -> TaskRecord:
    """Trigger the superset maintenance sweep immediately.

    The Devin schedules API does not expose a dedicated "run now" endpoint, so
    we replay the schedule's prompt by creating a one-off Devin session and
    tracking it locally as a synthetic task.

    In live mode we resolve the linked playbook (creating a default one for
    the superset trigger if missing) and concatenate its body with the
    per-repo context, so the playbook remains the single source of truth for
    the maintenance policy. In mock mode we fall back to the legacy inline
    prompt so the demo still runs without API keys.
    """
    row = store.get_repo_settings_row()
    repo_full_name = f"{row['github_owner']}/{row['github_repo']}"
    repo_slug = repo_full_name.split("/")[-1]
    repo_url = resolved_devin_clone_url_for_repo(repo_full_name, row)
    trigger = store.get_trigger(SUPERSET_TRIGGER_SLUG)
    override = (trigger.prompt if trigger else "") or ""
    override = override.strip()
    playbook_id: str | None = None
    if devin_client.mode == "live":
        try:
            playbook_id = ensure_default_superset_playbook()
            playbook = devin_client.get_playbook(playbook_id)
        except DevinApiError as exc:
            raise http_exception_from_devin_error(exc) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        slim_prompt = build_superset_playbook_prompt(repo_url, repo_full_name)
        prompt = (
            f"{playbook.body}\n\n"
            f"Run-now context (playbook {playbook.playbook_id}):\n{slim_prompt}"
        )
    else:
        prompt = build_superset_schedule_prompt(repo_url, repo_full_name)
    if override:
        # Append the operator override last so it has final say over anything
        # earlier in the prompt (matches the "layer on top of playbook body"
        # semantic the operator picked).
        prompt = f"{prompt}\n\nOperator override (trigger {SUPERSET_TRIGGER_SLUG}):\n{override}"
    triggered_at = now_iso()

    task = store.create_task(
        {
            "issue_number": 0,
            "issue_title": f"Scheduled maintenance sweep · {triggered_at}",
            "issue_body": "Triggered manually via the control plane Run-now action.",
            "issue_url": None,
            "repo_full_name": repo_full_name,
            "lane": "code_health",
            "severity": "low",
            "status": "queued",
            "phase": "reproduce",
            "trigger_type": "schedule_run_now",
            "labels": ["scheduled", "run-now", "automation-candidate"],
            "summary": "Awaiting Devin maintenance sweep results.",
            "risk_level": "low",
        }
    )

    title = f"{repo_slug} maintenance sweep ({triggered_at})"
    tags = [
        f"repo:{repo_slug}",
        "source:cognition-demo",
        "trigger:run_now",
        "lane:maintenance",
    ]
    if playbook_id:
        tags.append(f"playbook:{playbook_id[:8]}")
    if override:
        tags.append("trigger:override")
    try:
        session = devin_client.create_freeform_session(
            title=title,
            prompt=prompt,
            repo_url=repo_url,
            tags=tags,
        )
    except DevinApiError as exc:
        failure_summary = (
            f"Devin run-now session failed (HTTP {exc.status_code}): {exc.message}"
        )
        store.update_task(
            task.id,
            {
                "status": "failed",
                "phase": "analyze",
                "devin_status": "create_failed",
                "devin_status_detail": exc.message,
                "summary": failure_summary,
                "blockers": task.blockers + [failure_summary],
                "next_action": "Resolve the Devin API error and retry.",
            },
        )
        store.add_event(
            task.id,
            "schedule_run_now_failed",
            {
                "devin_status": exc.status_code,
                "message": exc.message,
                "error_code": exc.error_code,
                "repo_full_name": repo_full_name,
            },
        )
        raise http_exception_from_devin_error(exc) from exc
    except RuntimeError as exc:
        store.add_event(
            task.id,
            "schedule_run_now_failed",
            {"error": str(exc), "repo_full_name": repo_full_name},
        )
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    task = store.update_task(
        task.id,
        {
            "devin_mode": session.mode,
            "devin_session_id": session.session_id,
            "devin_session_url": session.session_url,
            "devin_status": "created",
            "status": "investigating",
            "phase": "analyze",
            "summary": (
                f"Devin maintenance sweep session {session.session_id} kicked off "
                "as a run-now replay of the recurring schedule."
            ),
            "next_action": "Poll Devin session for structured output and PRs.",
        },
    )
    store.add_event(
        task.id,
        "schedule_run_now_triggered",
        {
            "session_id": session.session_id,
            "session_url": session.session_url,
            "mode": session.mode,
            "repo_full_name": repo_full_name,
            "trigger": "run_now",
        },
    )
    return task


@app.post("/api/webhooks/github", response_model=TaskRecord)
async def handle_github_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(None),
    x_github_delivery: str | None = Header(None),
    x_github_event: str | None = Header(None),
) -> TaskRecord:
    raw_body = await request.body()
    verify_github_signature(raw_body, x_hub_signature_256)
    if x_github_event and x_github_event != "issues":
        raise HTTPException(status_code=400, detail="Only GitHub issues events are supported.")
    try:
        payload = GitHubWebhookPayload.model_validate_json(raw_body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid GitHub webhook payload: {exc}") from exc
    supported_actions = {"opened", "reopened", "labeled"}
    if payload.action not in supported_actions:
        raise HTTPException(status_code=400, detail="Only issues.opened, issues.reopened, and issues.labeled events are supported.")
    labels = [label.name for label in payload.issue.labels]
    if require_trigger_label and trigger_label not in labels:
        raise HTTPException(status_code=400, detail=f"Webhook is ignored unless the issue has the {trigger_label} label.")
    apply_repo_settings_to_github_client()
    active_repo = github_client.repo_full_name
    if webhook_strict_repo and payload.repository.full_name != active_repo:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Webhook repository {payload.repository.full_name} does not match active repository {active_repo}. "
                "Change the active repo in settings."
            ),
        )
    if x_github_delivery:
        recorded = store.record_webhook_delivery(
            x_github_delivery,
            x_github_event or "issues",
            payload.repository.full_name,
            payload.issue.number,
        )
        if not recorded:
            existing = store.find_latest_task_for_issue(payload.repository.full_name, payload.issue.number)
            if existing:
                return existing
            raise HTTPException(status_code=409, detail="Duplicate webhook delivery.")
    task = create_task_and_session(
        CreateTaskRequest(
            issue_number=payload.issue.number,
            issue_title=payload.issue.title,
            issue_body=payload.issue.body or "",
            repo_full_name=payload.repository.full_name,
            issue_url=payload.issue.html_url,
            labels=labels,
            severity="high" if "high" in labels else "medium",
            trigger_type=f"github_issue_{payload.action}",
        )
    )
    store.add_event(task.id, "github_webhook_received", {"action": payload.action, "repo": payload.repository.full_name})
    return task


@app.get("/", include_in_schema=False)
def frontend_index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")
