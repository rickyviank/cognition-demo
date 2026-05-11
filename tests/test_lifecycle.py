from __future__ import annotations

import hashlib
import hmac

import pytest
from fastapi import HTTPException

from backend.app.devin_client import (
    DevinApiError,
    DevinClient,
    SessionDetails,
    _parse_devin_error_detail,
    build_superset_playbook_body,
    build_superset_playbook_prompt,
    build_superset_schedule_prompt,
)
from backend.app.github_client import GitHubClient
from backend.app.main import (
    _hint_for_devin_error,
    _is_retryable_failed_task,
    http_exception_from_devin_error,
    infer_lane,
    verify_github_signature,
)
from backend.app.session_worker import apply_session_details, sync_pull_request_state
from backend.app.store import DemoStore


def test_reset_repo_settings_to_env_defaults(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("GITHUB_REPO_URL", "git@github.com:envowner/envrepo.git")
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    store.set_repo_settings("other", "repo", "https://example.com/x.git")
    row = store.reset_repo_settings_to_env_defaults()
    assert row["github_owner"] == "envowner"
    assert row["github_repo"] == "envrepo"
    assert row["devin_repo_url"] == "git@github.com:envowner/envrepo.git"


def test_infer_lane_from_labels() -> None:
    assert infer_lane(["dependency", "devin-fix"]) == "dependency"
    assert infer_lane(["ci-remediation", "devin-fix"]) == "ci_remediation"
    assert infer_lane(["devin-fix"]) == "code_health"


def test_session_details_update_task_and_metrics(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    task = store.create_task(
        {
            "issue_number": 42,
            "issue_title": "Fix deterministic issue",
            "issue_body": "body",
            "issue_url": "https://github.com/rickyviank/superset/issues/42",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "medium",
            "status": "implementing",
            "phase": "edit",
            "trigger_type": "github_issue_opened",
            "labels": ["devin-fix", "code-health"],
            "devin_mode": "live",
            "devin_session_id": "devin-abc",
        }
    )
    details = SessionDetails(
        session_id="devin-abc",
        session_url="https://app.devin.ai/sessions/devin-abc",
        status="exit",
        status_detail="finished",
        structured_output={
            "status": "completed",
            "phase": "done",
            "summary": "PR opened with validation evidence.",
            "files_touched": ["superset/example.py"],
            "commands_run": ["python -m compileall superset"],
            "validation": [{"command": "python -m compileall superset", "result": "pass"}],
            "blockers": [],
            "risk_level": "low",
        },
        pull_requests=[{"pr_url": "https://github.com/rickyviank/superset/pull/1", "pr_state": "open"}],
        acus_consumed=12.5,
        updated_at="1770000000",
    )

    updated = apply_session_details(store, task, details)
    metrics = store.metrics()

    assert updated.status == "completed"
    assert updated.pr_url == "https://github.com/rickyviank/superset/pull/1"
    assert updated.acus_consumed == 12.5
    assert metrics["operations"]["completed_with_pr"] == 1
    assert metrics["operations"]["total_acus_consumed"] == 12.5
    assert metrics["operations"]["open_prs"] == 1
    assert metrics["operations"]["merged_prs"] == 0
    assert metrics["throughput"]["median_minutes_to_pr"] >= 0
    assert metrics["throughput"]["change_failure_rate"] == 0.0


def test_sync_pull_request_marks_merge_and_metrics(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    task = store.create_task(
        {
            "issue_number": 7,
            "issue_title": "Bump pyarrow",
            "issue_body": "body",
            "issue_url": "https://github.com/rickyviank/superset/issues/7",
            "repo_full_name": "rickyviank/superset",
            "lane": "dependency",
            "severity": "low",
            "status": "completed",
            "phase": "done",
            "trigger_type": "github_issue_opened",
            "labels": ["devin-fix", "dependency"],
            "devin_mode": "live",
            "devin_session_id": "devin-merge",
            "pr_url": "https://github.com/rickyviank/superset/pull/9",
            "pr_state": "open",
            "pr_detected_at": "2026-05-09T12:00:00+00:00",
        }
    )

    captured: dict[str, object] = {}

    class FakeGitHub(GitHubClient):
        def __init__(self) -> None:  # type: ignore[no-untyped-def]
            self.config = type(
                "C",
                (),
                {"owner": "rickyviank", "repo": "superset", "token": "tok", "api_base_url": "https://api.github.com"},
            )()

        @property
        def mode(self) -> str:  # type: ignore[override]
            return "authenticated"

        def get_pull_request(self, owner: str, repo: str, number: int) -> dict[str, object]:  # type: ignore[override]
            captured["call"] = (owner, repo, number)
            return {
                "number": number,
                "state": "closed",
                "merged": True,
                "merged_at": "2026-05-09T13:00:00Z",
                "closed_at": "2026-05-09T13:00:00Z",
                "merged_by": "octocat",
                "additions": 5,
                "deletions": 1,
                "changed_files": 1,
            }

    fake_github = FakeGitHub()
    updated = sync_pull_request_state(store, fake_github, task)

    assert captured["call"] == ("rickyviank", "superset", 9)
    assert updated.pr_state == "merged"
    assert updated.pr_merged_at == "2026-05-09T13:00:00+00:00"
    assert updated.pr_merged_by == "octocat"

    metrics = store.metrics()
    assert metrics["operations"]["merged_prs"] == 1
    assert metrics["operations"]["closed_unmerged_prs"] == 0
    assert metrics["throughput"]["change_failure_rate"] == 0.0
    assert metrics["throughput"]["median_minutes_pr_to_merge"] == 60.0
    assert metrics["by_lane"]["dependency"]["merged"] == 1


def test_apply_session_details_updates_lane_from_structured_output(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    task = store.create_task(
        {
            "issue_number": 0,
            "issue_title": "Scheduled maintenance sweep",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "low",
            "status": "investigating",
            "phase": "analyze",
            "trigger_type": "schedule_run_now",
            "labels": ["scheduled", "run-now"],
            "devin_mode": "live",
            "devin_session_id": "devin-sweep",
        }
    )
    details = SessionDetails(
        session_id="devin-sweep",
        session_url="https://app.devin.ai/sessions/devin-sweep",
        status="running",
        status_detail=None,
        structured_output={
            "lane": "dependency",
            "status": "implementing",
            "phase": "edit",
            "summary": "Bumping pyarrow",
            "files_touched": ["requirements/base.txt"],
            "commands_run": [],
            "validation": [],
            "blockers": [],
            "risk_level": "low",
        },
        pull_requests=[],
        acus_consumed=0.4,
        updated_at="1770000100",
    )

    updated = apply_session_details(store, task, details)
    assert updated.lane == "dependency"


def test_github_overview_supports_per_repo_query(tmp_path, monkeypatch) -> None:
    """Per-tab fetches must scope to the requested owner/repo without mutating
    the global active-repo client."""
    from fastapi.testclient import TestClient

    from backend.app import main as main_module
    from backend.app.github_client import GitHubClient

    isolated_store = DemoStore(tmp_path / "demo.db")
    isolated_store.init_db()
    monkeypatch.setattr(main_module, "store", isolated_store)

    captured: dict[str, object] = {}

    def fake_list_issues(self, state="open", limit=8):  # type: ignore[no-untyped-def]
        captured.setdefault("repos", []).append(self.repo_full_name)
        return [{
            "number": 1,
            "title": f"issue-from-{self.repo_full_name}",
            "body": "",
            "state": "open",
            "html_url": f"https://github.com/{self.repo_full_name}/issues/1",
            "labels": [],
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
        }]

    def fake_list_pulls(self, state="open", limit=8):  # type: ignore[no-untyped-def]
        return []

    monkeypatch.setattr(GitHubClient, "list_issues", fake_list_issues)
    monkeypatch.setattr(GitHubClient, "list_pulls", fake_list_pulls)

    client = TestClient(main_module.app)
    response = client.get("/api/github?owner=apache&repo=superset")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["repo_full_name"] == "apache/superset"
    assert payload["issues"][0]["title"] == "issue-from-apache/superset"

    other_active = main_module.github_client.repo_full_name
    assert other_active != "apache/superset", "active client should not have been mutated"


def test_run_now_endpoint_creates_synthetic_task(tmp_path, monkeypatch) -> None:
    """The Devin schedule API does not expose run-now, so we simulate it by
    creating a one-off Devin session with the schedule's prompt."""
    from fastapi.testclient import TestClient

    from backend.app import main as main_module
    from backend.app.devin_client import SessionHandle

    isolated_store = DemoStore(tmp_path / "demo.db")
    isolated_store.init_db()
    monkeypatch.setattr(main_module, "store", isolated_store)

    captured: dict[str, object] = {}

    def fake_freeform(title: str, prompt: str, repo_url: str, tags: list[str]) -> SessionHandle:
        captured["title"] = title
        captured["prompt_head"] = prompt.splitlines()[0]
        captured["repo_url"] = repo_url
        captured["tags"] = tags
        return SessionHandle(session_id="devin-runnow-1", session_url="https://app.devin.ai/x", mode="live")

    monkeypatch.setattr(main_module.devin_client, "create_freeform_session", fake_freeform)

    client = TestClient(main_module.app)
    response = client.post("/api/devin/schedules/superset-maintenance/run-now")
    assert response.status_code == 200, response.text
    payload = response.json()

    assert payload["trigger_type"] == "schedule_run_now"
    assert payload["devin_session_id"] == "devin-runnow-1"
    assert payload["issue_number"] == 0
    assert payload["status"] == "investigating"
    assert "trigger:run_now" in captured["tags"]
    assert "source:cognition-demo" in captured["tags"]


def test_sync_pull_request_skips_when_unauthenticated(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    task = store.create_task(
        {
            "issue_number": 8,
            "issue_title": "x",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "low",
            "status": "implementing",
            "phase": "edit",
            "trigger_type": "github_sync",
            "labels": [],
            "devin_mode": "live",
            "pr_url": "https://github.com/rickyviank/superset/pull/3",
            "pr_state": "open",
        }
    )

    class UnauthGitHub(GitHubClient):
        def __init__(self) -> None:  # type: ignore[no-untyped-def]
            self.config = type(
                "C",
                (),
                {"owner": "x", "repo": "y", "token": None, "api_base_url": "https://api.github.com"},
            )()

        @property
        def mode(self) -> str:  # type: ignore[override]
            return "unauthenticated"

        def get_pull_request(self, owner: str, repo: str, number: int) -> dict[str, object]:  # type: ignore[override]
            raise AssertionError("Should not be called when GitHub is not authenticated.")

    result = sync_pull_request_state(store, UnauthGitHub(), task)
    assert result.pr_state == "open"


def test_webhook_signature_verification(monkeypatch) -> None:
    raw_body = b'{"action":"opened"}'
    secret = "shared-secret"
    signature = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    monkeypatch.setattr("backend.app.main.github_webhook_secret", secret)
    verify_github_signature(raw_body, signature)

    with pytest.raises(HTTPException):
        verify_github_signature(raw_body, "sha256=bad")


def test_webhook_delivery_is_idempotent(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()

    assert store.record_webhook_delivery("delivery-1", "issues", "rickyviank/superset", 1) is True
    assert store.record_webhook_delivery("delivery-1", "issues", "rickyviank/superset", 1) is False


def test_superset_schedule_prompt_is_scoped() -> None:
    prompt = build_superset_schedule_prompt("https://github.com/rickyviank/superset.git", "rickyviank/superset")

    assert "rickyviank/superset" in prompt
    assert "Select at most one bounded task" in prompt
    assert "dependency" in prompt
    assert "code_health" in prompt
    assert "ci_remediation" in prompt
    assert "pr_url" in prompt


def test_superset_playbook_prompt_is_per_repo() -> None:
    """The slim per-repo prompt sent alongside a playbook must carry the
    repository identifiers so Devin knows which fork to operate on."""

    prompt = build_superset_playbook_prompt(
        "https://github.com/rickyviank/superset.git",
        "rickyviank/superset",
    )
    assert "rickyviank/superset" in prompt
    assert "https://github.com/rickyviank/superset.git" in prompt
    assert "playbook" in prompt.lower()
    # Slim prompt must NOT carry the durable lane policy — that lives in the
    # playbook body — to keep the schedule prompt small.
    assert "Operating policy" not in prompt
    assert "Structured output requirements" not in prompt


def test_superset_playbook_body_is_repo_agnostic() -> None:
    """The playbook body is reusable across forks, so it must NOT mention
    any specific repo identifier or clone URL."""

    body = build_superset_playbook_body()
    assert "rickyviank/superset" not in body
    assert "https://github.com" not in body
    # But it should still fully describe the policy so Devin can act on it
    # without needing the slim prompt to repeat lane and structured-output rules.
    assert "Select at most one bounded task" in body
    assert "dependency" in body
    assert "code_health" in body
    assert "ci_remediation" in body
    assert "pr_url" in body


def test_parse_devin_error_detail_extracts_quota_code() -> None:
    raw = '{"detail":"Your organization has a billing error. Error: out_of_quota"}'
    message, error_code = _parse_devin_error_detail(raw)
    assert "out_of_quota" in message
    assert error_code == "out_of_quota"


def test_parse_devin_error_detail_handles_dict_detail() -> None:
    raw = '{"detail": {"code": "rate_limited", "message": "Too many sessions"}}'
    message, error_code = _parse_devin_error_detail(raw)
    assert message == "Too many sessions"
    assert error_code == "rate_limited"


def test_parse_devin_error_detail_handles_plain_text() -> None:
    raw = "Service Unavailable"
    message, error_code = _parse_devin_error_detail(raw)
    assert message == "Service Unavailable"
    assert error_code is None


def test_http_exception_from_devin_error_formats_quota_hint() -> None:
    exc = DevinApiError(
        status_code=403,
        message="Your organization has a billing error. Error: out_of_quota",
        error_code="out_of_quota",
    )
    http_exc = http_exception_from_devin_error(exc)
    assert http_exc.status_code == 502
    assert isinstance(http_exc.detail, dict)
    assert http_exc.detail["error"] == "devin_api_error"
    assert http_exc.detail["devin_status"] == 403
    assert http_exc.detail["error_code"] == "out_of_quota"
    assert "quota" in http_exc.detail["hint"].lower()


def test_hint_for_devin_error_invalid_key() -> None:
    exc = DevinApiError(status_code=401, message="Unauthorized")
    hint = _hint_for_devin_error(exc)
    assert hint and "DEVIN_API_KEY" in hint


def test_is_retryable_failed_task_only_for_create_failed(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    create_failed = store.create_task(
        {
            "issue_number": 1,
            "issue_title": "x",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "dependency",
            "severity": "low",
            "status": "failed",
            "phase": "analyze",
            "trigger_type": "github_sync",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_status": "create_failed",
        }
    )
    assert _is_retryable_failed_task(create_failed) is True

    other_failed = store.create_task(
        {
            "issue_number": 2,
            "issue_title": "x",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "low",
            "status": "failed",
            "phase": "validate",
            "trigger_type": "github_sync",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_status": "exit",
        }
    )
    assert _is_retryable_failed_task(other_failed) is False

    in_flight = store.create_task(
        {
            "issue_number": 3,
            "issue_title": "x",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "low",
            "status": "investigating",
            "phase": "analyze",
            "trigger_type": "github_sync",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_status": "running",
        }
    )
    assert _is_retryable_failed_task(in_flight) is False


def test_sync_reports_skip_reasons_and_retries(tmp_path, monkeypatch) -> None:
    """sync_github_issues should attribute every skipped issue with a reason
    and retry tasks whose previous Devin session creation failed."""
    from backend.app import main as main_module
    from backend.app.devin_client import SessionHandle

    isolated_store = DemoStore(tmp_path / "demo.db")
    isolated_store.init_db()
    monkeypatch.setattr(main_module, "store", isolated_store)
    monkeypatch.setattr(main_module, "require_trigger_label", True)

    isolated_store.create_task(
        {
            "issue_number": 11,
            "issue_title": "Already tracked",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "dependency",
            "severity": "low",
            "status": "investigating",
            "phase": "analyze",
            "trigger_type": "github_sync",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_status": "running",
        }
    )
    retryable = isolated_store.create_task(
        {
            "issue_number": 12,
            "issue_title": "Quota retry",
            "issue_body": "x",
            "repo_full_name": "rickyviank/superset",
            "lane": "dependency",
            "severity": "low",
            "status": "failed",
            "phase": "analyze",
            "trigger_type": "github_sync",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_status": "create_failed",
            "devin_status_detail": "Your organization has a billing error. Error: out_of_quota",
        }
    )

    issues_payload = [
        {  # fresh import
            "number": 10,
            "title": "Fresh issue",
            "body": "body",
            "html_url": "https://github.com/rickyviank/superset/issues/10",
            "labels": ["devin-fix", "dependency"],
            "state": "open",
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
        },
        {  # already tracked → skipped with task context
            "number": 11,
            "title": "Already tracked",
            "body": "body",
            "html_url": "https://github.com/rickyviank/superset/issues/11",
            "labels": ["devin-fix"],
            "state": "open",
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
        },
        {  # retry path (was create_failed)
            "number": 12,
            "title": "Quota retry",
            "body": "body",
            "html_url": "https://github.com/rickyviank/superset/issues/12",
            "labels": ["devin-fix"],
            "state": "open",
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
        },
        {  # missing trigger label → skipped
            "number": 13,
            "title": "Missing label",
            "body": "body",
            "html_url": "https://github.com/rickyviank/superset/issues/13",
            "labels": [],
            "state": "open",
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
        },
    ]
    monkeypatch.setattr(
        main_module.github_client,
        "list_issues",
        lambda limit=25: issues_payload,
    )
    monkeypatch.setattr(main_module.github_client, "set_repo", lambda owner, repo: None)
    main_module.github_client.config = type(
        "C",
        (),
        {"owner": "rickyviank", "repo": "superset", "token": None, "api_base_url": "https://api.github.com"},
    )()
    monkeypatch.setattr(
        type(main_module.github_client),
        "mode",
        property(lambda self: "unauthenticated"),
    )

    counter = {"n": 0}

    def fake_create_session(task, prompt, repo_url):
        counter["n"] += 1
        return SessionHandle(
            session_id=f"devin-{counter['n']}",
            session_url=f"https://app.devin.ai/sessions/devin-{counter['n']}",
            mode="live",
        )

    monkeypatch.setattr(main_module.devin_client, "create_session", fake_create_session)

    response = main_module.sync_github_issues()

    assert response["imported"] == 1
    assert response["retried"] == 1
    assert response["skipped"] == 2
    assert response["failed"] == 0
    reasons = {item["reason"] for item in response["skipped_items"]}
    assert reasons == {"already_tracked", "missing_trigger_label"}

    refreshed = isolated_store.get_task(retryable.id)
    assert refreshed is not None
    assert refreshed.status == "investigating"
    assert refreshed.devin_session_id is not None
    assert refreshed.devin_status == "created"


def test_create_schedule_payload_and_response(monkeypatch) -> None:
    captured = {}
    client = DevinClient()
    client.api_key = "cog-test"
    client.org_id = "org-test"

    def fake_request_json(path, method, payload=None, timeout=25):
        captured["path"] = path
        captured["method"] = method
        captured["payload"] = payload
        captured["timeout"] = timeout
        return {
            "scheduled_session_id": "sched-123",
            "name": payload["name"],
            "enabled": True,
            "frequency": payload["frequency"],
            "schedule_type": payload["schedule_type"],
            "tags": payload["tags"],
            "last_executed_at": None,
            "last_error_message": None,
            "agent": payload["agent"],
        }

    monkeypatch.setattr(client, "_request_json", fake_request_json)

    handle = client.create_schedule(
        name="Superset nightly remediation sweep",
        prompt="Inspect repo",
        frequency="0 9 * * 1-5",
        tags=["repo:superset", "trigger:scheduled"],
    )

    assert captured["path"] == "/v3/organizations/org-test/schedules"
    assert captured["method"] == "POST"
    assert captured["payload"]["schedule_type"] == "recurring"
    assert captured["payload"]["agent"] == "devin"
    assert captured["payload"]["notify_on"] == "failure"
    assert captured["payload"]["bypass_approval"] is False
    assert handle.scheduled_session_id == "sched-123"
    assert handle.enabled is True


def test_create_schedule_forwards_playbook_id(monkeypatch) -> None:
    captured = {}
    client = DevinClient()
    client.api_key = "cog-test"
    client.org_id = "org-test"

    def fake_request_json(path, method, payload=None, timeout=25):
        captured["payload"] = payload
        return {
            "scheduled_session_id": "sched-pb",
            "name": payload["name"],
            "enabled": True,
            "frequency": payload["frequency"],
            "schedule_type": payload["schedule_type"],
            "tags": payload["tags"],
            "last_executed_at": None,
            "last_error_message": None,
            "agent": payload["agent"],
            "playbook": {"playbook_id": payload["playbook_id"], "title": "X"},
        }

    monkeypatch.setattr(client, "_request_json", fake_request_json)

    handle = client.create_schedule(
        name="With playbook",
        prompt="slim",
        frequency="0 9 * * 1-5",
        playbook_id="pb-123",
    )

    assert captured["payload"]["playbook_id"] == "pb-123"
    assert handle.playbook_id == "pb-123"
    assert handle.playbook_title == "X"


def test_create_schedule_omits_playbook_id_when_none(monkeypatch) -> None:
    captured = {}
    client = DevinClient()
    client.api_key = "cog-test"
    client.org_id = "org-test"

    def fake_request_json(path, method, payload=None, timeout=25):
        captured["payload"] = payload
        return {
            "scheduled_session_id": "sched-nopb",
            "name": payload["name"],
            "enabled": True,
            "frequency": payload["frequency"],
            "schedule_type": payload["schedule_type"],
            "tags": payload["tags"],
            "last_executed_at": None,
            "last_error_message": None,
            "agent": payload["agent"],
        }

    monkeypatch.setattr(client, "_request_json", fake_request_json)
    client.create_schedule(name="No playbook", prompt="x", frequency="0 9 * * 1-5")
    assert "playbook_id" not in captured["payload"]


# --- Fake Devin v3 backend for end-to-end playbook tests --------------------


class FakeDevinV3:
    """Minimal in-memory simulation of the Devin v3 org-level surface.

    Routes _request_json calls based on path + method so DevinClient can be
    exercised without touching the network. The fake supports playbook CRUD,
    schedule create, and freeform session create.
    """

    def __init__(self, org_id: str = "org-test") -> None:
        self.org_id = org_id
        self.playbooks: dict[str, dict] = {}
        # ``schedules`` is the canonical store of v3 schedules the fake
        # exposes via list/get; ``created_schedules`` keeps the raw create
        # payloads so tests can assert on what the client sent.
        self.schedules: dict[str, dict] = {}
        self._counter = 0
        self.created_schedules: list[dict] = []
        self.created_sessions: list[dict] = []

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def add_schedule(
        self,
        *,
        name: str,
        frequency: str = "0 9 * * 1-5",
        enabled: bool = True,
        playbook_id: str | None = None,
        tags: list | None = None,
    ) -> dict:
        """Test helper: pre-populate a Devin-side schedule (e.g. created
        out-of-band) so the sync flow can rediscover it."""

        sid = self._next_id("sched")
        playbook_block = None
        if playbook_id and playbook_id in self.playbooks:
            pb = self.playbooks[playbook_id]
            playbook_block = {"playbook_id": pb["playbook_id"], "title": pb["title"]}
        record = {
            "scheduled_session_id": sid,
            "name": name,
            "enabled": enabled,
            "frequency": frequency,
            "schedule_type": "recurring",
            "tags": list(tags or []),
            "last_executed_at": None,
            "last_error_message": None,
            "agent": "devin",
            "playbook": playbook_block,
        }
        self.schedules[sid] = record
        return record

    def handle(self, path: str, method: str, payload=None, timeout: int = 25) -> dict:
        prefix = f"/v3/organizations/{self.org_id}"
        if path.startswith(f"{prefix}/playbooks"):
            return self._playbooks(path, method, payload, prefix)
        if path.startswith(f"{prefix}/schedules"):
            return self._schedules(path, method, payload, prefix)
        if path.startswith(f"{prefix}/sessions") and method == "POST":
            return self._create_session(payload)
        raise AssertionError(f"FakeDevinV3 has no route for {method} {path}")

    def _schedules(self, path: str, method: str, payload, prefix: str) -> dict:
        rest = path[len(f"{prefix}/schedules") :]
        if rest.startswith("?") or rest == "":
            if method == "GET":
                items = list(self.schedules.values())
                return {"items": items, "total": len(items), "has_next_page": False}
            if method == "POST":
                created = self._create_schedule(payload)
                self.schedules[created["scheduled_session_id"]] = created
                return created
        schedule_id = rest.lstrip("/")
        if schedule_id not in self.schedules:
            raise DevinApiError(status_code=404, message="Schedule not found")
        if method == "GET":
            return dict(self.schedules[schedule_id])
        if method == "DELETE":
            self.schedules.pop(schedule_id)
            return {}
        raise AssertionError(f"Unsupported schedule method {method}")

    def _playbooks(self, path: str, method: str, payload, prefix: str) -> dict:
        rest = path[len(f"{prefix}/playbooks") :]
        if rest.startswith("?") or rest == "":
            if method == "GET":
                items = list(self.playbooks.values())
                return {"items": items, "total": len(items), "has_next_page": False}
            if method == "POST":
                pid = self._next_id("pb")
                record = {
                    "playbook_id": pid,
                    "title": payload["title"],
                    "body": payload["body"],
                    "macro": payload.get("macro"),
                    "access_type": "org",
                    "org_id": self.org_id,
                    "created_by": "tester",
                    "updated_by": "tester",
                    "created_at": 1700000000,
                    "updated_at": 1700000000,
                }
                self.playbooks[pid] = record
                return record
        # /playbooks/{id} routes
        playbook_id = rest.lstrip("/")
        if playbook_id not in self.playbooks:
            raise DevinApiError(status_code=404, message="Playbook not found")
        if method == "GET":
            return dict(self.playbooks[playbook_id])
        if method == "PUT":
            record = self.playbooks[playbook_id]
            record["title"] = payload["title"]
            record["body"] = payload["body"]
            record["macro"] = payload.get("macro")
            record["updated_at"] = record["updated_at"] + 1
            return dict(record)
        if method == "DELETE":
            self.playbooks.pop(playbook_id)
            return {}
        raise AssertionError(f"Unsupported playbook method {method}")

    def _create_schedule(self, payload) -> dict:
        sid = self._next_id("sched")
        self.created_schedules.append(payload)
        playbook_block = None
        if payload.get("playbook_id") and payload["playbook_id"] in self.playbooks:
            pb = self.playbooks[payload["playbook_id"]]
            playbook_block = {"playbook_id": pb["playbook_id"], "title": pb["title"]}
        return {
            "scheduled_session_id": sid,
            "name": payload["name"],
            "enabled": True,
            "frequency": payload["frequency"],
            "schedule_type": payload["schedule_type"],
            "tags": payload["tags"],
            "last_executed_at": None,
            "last_error_message": None,
            "agent": payload["agent"],
            "playbook": playbook_block,
        }

    def _create_session(self, payload) -> dict:
        sid = self._next_id("devin-runnow")
        self.created_sessions.append(payload)
        return {"session_id": sid, "url": f"https://app.devin.ai/sessions/{sid}"}


def _switch_to_live_devin(monkeypatch, fake: FakeDevinV3, main_module) -> None:
    monkeypatch.setattr(main_module.devin_client, "api_key", "cog-test")
    monkeypatch.setattr(main_module.devin_client, "org_id", fake.org_id)
    monkeypatch.setattr(main_module.devin_client, "_request_json", fake.handle)


def _isolated_main_module(monkeypatch, tmp_path):
    from backend.app import main as main_module

    isolated_store = DemoStore(tmp_path / "demo.db")
    isolated_store.init_db()
    monkeypatch.setattr(main_module, "store", isolated_store)
    return main_module, isolated_store


def test_playbook_crud_endpoints_roundtrip(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)

    # Create
    create_resp = client.post(
        "/api/devin/playbooks",
        json={"title": "Original", "body": "Body v1", "macro": "!my_macro"},
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    pid = created["playbook_id"]
    assert created["title"] == "Original"
    assert created["macro"] == "!my_macro"
    assert created["used_by_trigger_slugs"] == []

    # Get
    get_resp = client.get(f"/api/devin/playbooks/{pid}")
    assert get_resp.status_code == 200
    assert get_resp.json()["body"] == "Body v1"

    # List
    list_resp = client.get("/api/devin/playbooks")
    assert list_resp.status_code == 200
    assert any(p["playbook_id"] == pid for p in list_resp.json())

    # Partial update — only body, title must be preserved by the client merge
    put_resp = client.put(f"/api/devin/playbooks/{pid}", json={"body": "Body v2"})
    assert put_resp.status_code == 200, put_resp.text
    updated = put_resp.json()
    assert updated["body"] == "Body v2"
    assert updated["title"] == "Original"
    assert updated["macro"] == "!my_macro"

    # Explicit macro clear via null
    clear_resp = client.put(f"/api/devin/playbooks/{pid}", json={"macro": None})
    assert clear_resp.status_code == 200
    assert clear_resp.json()["macro"] is None

    # Delete
    del_resp = client.delete(f"/api/devin/playbooks/{pid}")
    assert del_resp.status_code == 204
    assert pid not in fake.playbooks


def test_playbook_used_by_trigger_slugs_reported(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, store_inst = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)

    created = client.post(
        "/api/devin/playbooks", json={"title": "Shared", "body": "Body"}
    ).json()
    pid = created["playbook_id"]

    # Bind both built-in and a custom trigger
    patch1 = client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"playbook_id": pid},
    )
    assert patch1.status_code == 200, patch1.text
    assert patch1.json()["playbook_id"] == pid

    custom = store_inst.create_trigger(
        slug="custom-schedule",
        name="Custom",
        type="schedule",
        spec="cron 0 * * * *",
        kind="custom",
    )
    bind2 = client.patch(f"/api/triggers/{custom.slug}", json={"playbook_id": pid})
    assert bind2.status_code == 200

    listed = client.get("/api/devin/playbooks").json()
    entry = next(p for p in listed if p["playbook_id"] == pid)
    assert sorted(entry["used_by_trigger_slugs"]) == sorted(
        ["custom-schedule", "scheduled-superset-maintenance"]
    )

    # Unbind via explicit null
    unbind = client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"playbook_id": None},
    )
    assert unbind.status_code == 200
    assert unbind.json()["playbook_id"] is None


def test_playbook_delete_protection_and_force(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)

    pid = client.post(
        "/api/devin/playbooks", json={"title": "Locked", "body": "x"}
    ).json()["playbook_id"]
    client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"playbook_id": pid},
    ).raise_for_status()

    # Delete without force → 409
    refused = client.delete(f"/api/devin/playbooks/{pid}")
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert "scheduled-superset-maintenance" in detail["trigger_slugs"]
    assert pid in fake.playbooks  # still present in Devin

    # Force delete unbinds and removes from Devin
    forced = client.delete(f"/api/devin/playbooks/{pid}?force=true")
    assert forced.status_code == 204
    assert pid not in fake.playbooks
    refreshed = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert refreshed["playbook_id"] is None


def test_superset_schedule_auto_creates_default_playbook(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)
    response = client.post("/api/devin/schedules/superset-maintenance")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["playbook"] is not None
    pid = payload["playbook"]["playbook_id"]
    assert pid in fake.playbooks

    # Schedule payload Devin received should carry playbook_id and the slim prompt.
    sent = fake.created_schedules[-1]
    assert sent["playbook_id"] == pid
    assert "Operating policy" not in sent["prompt"]
    assert any(tag.startswith("playbook:") for tag in sent["tags"])

    # Trigger row is now bound to the new playbook.
    trigger = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert trigger["playbook_id"] == pid


def test_superset_schedule_reuses_bound_playbook(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)
    pre = client.post(
        "/api/devin/playbooks", json={"title": "Pre-existing", "body": "b"}
    ).json()
    pid = pre["playbook_id"]
    client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"playbook_id": pid},
    ).raise_for_status()

    pre_count = len(fake.playbooks)
    response = client.post("/api/devin/schedules/superset-maintenance")
    assert response.status_code == 200
    assert response.json()["playbook"]["playbook_id"] == pid
    # No new playbook should have been created.
    assert len(fake.playbooks) == pre_count
    assert fake.created_schedules[-1]["playbook_id"] == pid


def test_run_now_combines_playbook_body_and_repo_context(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)

    client = TestClient(main_module.app)
    custom_pid = client.post(
        "/api/devin/playbooks",
        json={"title": "Run-now", "body": "PLAYBOOK_BODY_MARKER"},
    ).json()["playbook_id"]
    client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"playbook_id": custom_pid},
    ).raise_for_status()

    response = client.post("/api/devin/schedules/superset-maintenance/run-now")
    assert response.status_code == 200, response.text
    assert fake.created_sessions, "Devin session should have been created"
    sent = fake.created_sessions[-1]
    assert "PLAYBOOK_BODY_MARKER" in sent["prompt"]
    # The slim per-repo context should also appear.
    assert "Run-now context" in sent["prompt"]
    assert any(tag.startswith("playbook:") for tag in sent["tags"])


def test_trigger_prompt_override_flows_into_runs(monkeypatch, tmp_path) -> None:
    """Setting trigger.prompt should layer onto Run-now and schedule pushes.

    Validates the "trigger binding to prompt" contract: an operator can stash
    additional instructions on the trigger row that get appended to the
    playbook body when the trigger fires, and clearing the field removes it.
    """

    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    pid = client.post(
        "/api/devin/playbooks",
        json={"title": "Bound", "body": "PLAYBOOK_BODY_X"},
    ).json()["playbook_id"]
    bound = client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={
            "playbook_id": pid,
            "prompt": "OVERRIDE_MARKER_42: only act on dependency findings.",
        },
    )
    assert bound.status_code == 200, bound.text
    assert "OVERRIDE_MARKER_42" in bound.json()["prompt"]

    run_resp = client.post("/api/devin/schedules/superset-maintenance/run-now")
    assert run_resp.status_code == 200, run_resp.text
    session = fake.created_sessions[-1]
    assert "PLAYBOOK_BODY_X" in session["prompt"]
    assert "Run-now context" in session["prompt"]
    assert "OVERRIDE_MARKER_42" in session["prompt"]
    assert "trigger:override" in session["tags"]
    # Override must land AFTER the playbook body so it has final say.
    assert session["prompt"].index("PLAYBOOK_BODY_X") < session["prompt"].index(
        "OVERRIDE_MARKER_42"
    )

    schedule_resp = client.post("/api/devin/schedules/superset-maintenance")
    assert schedule_resp.status_code == 200, schedule_resp.text
    sent_schedule = fake.created_schedules[-1]
    assert sent_schedule["playbook_id"] == pid
    assert "OVERRIDE_MARKER_42" in sent_schedule["prompt"]
    assert "trigger:override" in sent_schedule["tags"]

    cleared = client.patch(
        "/api/triggers/scheduled-superset-maintenance",
        json={"prompt": ""},
    )
    assert cleared.status_code == 200
    assert cleared.json()["prompt"] == ""

    run_resp2 = client.post("/api/devin/schedules/superset-maintenance/run-now")
    assert run_resp2.status_code == 200
    session2 = fake.created_sessions[-1]
    assert "OVERRIDE_MARKER_42" not in session2["prompt"]
    assert "trigger:override" not in session2["tags"]


def test_custom_trigger_accepts_prompt_and_playbook_for_any_type(
    monkeypatch, tmp_path
) -> None:
    """All trigger types accept playbook_id + prompt via the API."""

    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    pid = client.post(
        "/api/devin/playbooks", json={"title": "Reused", "body": "B"}
    ).json()["playbook_id"]

    for ttype in ("manual", "webhook", "other"):
        slug = f"custom-{ttype}"
        created = client.post(
            "/api/triggers",
            json={
                "slug": slug,
                "name": f"Custom {ttype}",
                "type": ttype,
                "spec": "",
                "kind": "custom",
                "playbook_id": pid,
                "prompt": f"PROMPT_FOR_{ttype.upper()}",
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["playbook_id"] == pid
        assert body["prompt"] == f"PROMPT_FOR_{ttype.upper()}"

    listed = client.get("/api/devin/playbooks").json()
    entry = next(p for p in listed if p["playbook_id"] == pid)
    assert sorted(entry["used_by_trigger_slugs"]) == sorted(
        ["custom-manual", "custom-webhook", "custom-other"]
    )


def test_list_schedules_parses_v3_response(monkeypatch) -> None:
    """DevinClient.list_schedules paginates and parses v3 ScheduleHandle fields,
    including the nested playbook block."""

    captured: list[str] = []
    pages = [
        {
            "items": [
                {
                    "scheduled_session_id": "sched-aaa",
                    "name": "Superset nightly remediation sweep",
                    "enabled": True,
                    "frequency": "0 9 * * 1-5",
                    "schedule_type": "recurring",
                    "tags": ["repo:superset"],
                    "last_executed_at": "2026-05-10T09:00:00Z",
                    "last_error_message": None,
                    "agent": "devin",
                    "playbook": {"playbook_id": "pb-1", "title": "Default"},
                }
            ],
            "has_next_page": True,
            "end_cursor": "cursor-1",
        },
        {
            "items": [
                {
                    "scheduled_session_id": "sched-bbb",
                    "name": "Other",
                    "enabled": False,
                    "frequency": "0 12 * * *",
                    "schedule_type": "recurring",
                    "tags": [],
                    "last_executed_at": None,
                    "last_error_message": None,
                    "agent": "devin",
                }
            ],
            "has_next_page": False,
        },
    ]

    client = DevinClient()
    client.api_key = "cog-test"
    client.org_id = "org-test"

    def fake_request_json(path, method, payload=None, timeout=25):
        captured.append(path)
        return pages[len(captured) - 1]

    monkeypatch.setattr(client, "_request_json", fake_request_json)

    handles = client.list_schedules()

    assert len(handles) == 2
    assert handles[0].scheduled_session_id == "sched-aaa"
    assert handles[0].enabled is True
    assert handles[0].playbook_id == "pb-1"
    assert handles[0].playbook_title == "Default"
    assert handles[1].playbook_id is None
    # Cursor should have been carried over for the second page.
    assert "after=cursor-1" in captured[1]


def test_create_superset_schedule_persists_scheduled_session_id(
    monkeypatch, tmp_path
) -> None:
    """Creating the superset schedule should bind the new live id back onto
    the trigger row so the UI can render real state next refresh."""

    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    response = client.post("/api/devin/schedules/superset-maintenance")
    assert response.status_code == 200, response.text
    sid = response.json()["scheduled_session_id"]
    assert sid in fake.schedules

    trigger = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert trigger["scheduled_session_id"] == sid


def test_get_devin_schedules_lists_devin_state(monkeypatch, tmp_path) -> None:
    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    fake.add_schedule(name="Superset nightly remediation sweep")
    fake.add_schedule(name="Other team", frequency="0 0 * * *", enabled=False)
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    response = client.get("/api/devin/schedules")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload) == 2
    names = {item["name"] for item in payload}
    assert "Superset nightly remediation sweep" in names
    assert "Other team" in names


def test_sync_binds_unbound_trigger_by_name(monkeypatch, tmp_path) -> None:
    """Sync should rediscover an existing Devin schedule for the built-in
    superset trigger by name when no id is bound yet."""

    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    pre_existing = fake.add_schedule(name="Superset nightly remediation sweep")
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    # Sanity: trigger row starts with no scheduled_session_id.
    before = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert before["scheduled_session_id"] is None

    sync = client.post("/api/devin/schedules/sync")
    assert sync.status_code == 200, sync.text
    summary = sync.json()
    assert summary["devin_schedules"] == 1
    assert {entry["trigger_slug"] for entry in summary["bound"]} == {
        "scheduled-superset-maintenance"
    }
    assert summary["bound"][0]["scheduled_session_id"] == pre_existing[
        "scheduled_session_id"
    ]

    after = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert after["scheduled_session_id"] == pre_existing["scheduled_session_id"]


def test_sync_binds_custom_trigger_by_playbook_id(monkeypatch, tmp_path) -> None:
    """For non-built-in triggers, sync rebinds via shared playbook_id."""

    from fastapi.testclient import TestClient

    main_module, store_inst = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    # Create the playbook + schedule on Devin first (out-of-band) and bind a
    # custom trigger to the playbook only — its scheduled_session_id is empty.
    pid = client.post(
        "/api/devin/playbooks", json={"title": "Shared", "body": "B"}
    ).json()["playbook_id"]
    pre = fake.add_schedule(name="Custom team sweep", playbook_id=pid)

    custom = store_inst.create_trigger(
        slug="custom-sched",
        name="Custom team",
        type="schedule",
        spec="cron 0 9 * * *",
        kind="custom",
        playbook_id=pid,
    )
    assert custom.scheduled_session_id is None

    sync = client.post("/api/devin/schedules/sync")
    assert sync.status_code == 200, sync.text
    summary = sync.json()
    bound_for_custom = [
        e for e in summary["bound"] if e["trigger_slug"] == "custom-sched"
    ]
    assert bound_for_custom and bound_for_custom[0][
        "scheduled_session_id"
    ] == pre["scheduled_session_id"]

    after = client.get("/api/triggers/custom-sched").json()
    assert after["scheduled_session_id"] == pre["scheduled_session_id"]


def test_sync_clears_stale_scheduled_session_id(monkeypatch, tmp_path) -> None:
    """When a trigger references a schedule that no longer exists on Devin,
    sync should clear the binding and report it under ``cleared``."""

    from fastapi.testclient import TestClient

    main_module, store_inst = _isolated_main_module(monkeypatch, tmp_path)
    fake = FakeDevinV3()
    _switch_to_live_devin(monkeypatch, fake, main_module)
    client = TestClient(main_module.app)

    store_inst.update_trigger(
        "scheduled-superset-maintenance",
        {"scheduled_session_id": "sched-zombie"},
    )
    before = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert before["scheduled_session_id"] == "sched-zombie"

    sync = client.post("/api/devin/schedules/sync")
    assert sync.status_code == 200, sync.text
    summary = sync.json()
    assert summary["devin_schedules"] == 0
    cleared_slugs = {entry["trigger_slug"] for entry in summary["cleared"]}
    assert "scheduled-superset-maintenance" in cleared_slugs

    after = client.get("/api/triggers/scheduled-superset-maintenance").json()
    assert after["scheduled_session_id"] is None


def test_list_devin_schedules_requires_live_mode(monkeypatch, tmp_path) -> None:
    """In mock mode the schedules listing endpoint surfaces a 400 so the
    frontend can render its degraded ``sync unavailable`` row state."""

    from fastapi.testclient import TestClient

    main_module, _store = _isolated_main_module(monkeypatch, tmp_path)
    monkeypatch.setattr(main_module.devin_client, "api_key", None)
    monkeypatch.setattr(main_module.devin_client, "org_id", None)
    client = TestClient(main_module.app)

    response = client.get("/api/devin/schedules")
    assert response.status_code == 400
    assert "DEVIN_API_KEY" in response.json()["detail"]
