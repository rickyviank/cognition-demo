from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.github_client import GitHubClient
from backend.app.store import DemoStore


def _make_task(store: DemoStore, *, issue_number: int, repo: str, status: str = "implementing", **overrides: Any) -> Any:
    payload: dict[str, Any] = {
        "issue_number": issue_number,
        "issue_title": f"Issue {issue_number}",
        "issue_body": "body",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": "code_health",
        "severity": "medium",
        "status": status,
        "phase": "edit",
        "trigger_type": "github_issue_opened",
        "labels": ["devin-fix"],
        "devin_mode": "live",
    }
    payload.update(overrides)
    return store.create_task(payload)


def test_store_metrics_filters_by_repo(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()

    _make_task(store, issue_number=1, repo="rickyviank/superset", status="completed")
    _make_task(store, issue_number=2, repo="rickyviank/superset", status="implementing")
    _make_task(store, issue_number=3, repo="other/repo", status="completed")
    _make_task(store, issue_number=4, repo="other/repo", status="blocked")

    global_metrics = store.metrics()
    assert global_metrics["totals"]["total"] == 4
    assert global_metrics["totals"]["completed"] == 2

    superset_metrics = store.metrics(repo_full_name="rickyviank/superset")
    assert superset_metrics["totals"]["total"] == 2
    assert superset_metrics["totals"]["completed"] == 1
    assert superset_metrics["totals"]["active"] == 1

    other_metrics = store.metrics(repo_full_name="other/repo")
    assert other_metrics["totals"]["total"] == 2
    assert other_metrics["totals"]["completed"] == 1
    assert other_metrics["totals"]["blocked"] == 1


def test_store_metrics_recent_events_scoped_to_repo(tmp_path) -> None:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()

    task_a = _make_task(store, issue_number=1, repo="rickyviank/superset")
    task_b = _make_task(store, issue_number=2, repo="other/repo")
    store.add_event(task_a.id, "task_created", {"repo": "rickyviank/superset"})
    store.add_event(task_b.id, "task_created", {"repo": "other/repo"})

    scoped = store.metrics(repo_full_name="rickyviank/superset")
    event_task_ids = {event.task_id for event in scoped["recent_events"]}
    assert event_task_ids == {task_a.id}

    global_events = store.metrics()
    global_task_ids = {event.task_id for event in global_events["recent_events"]}
    assert {task_a.id, task_b.id} <= global_task_ids


def test_metrics_endpoint_defaults_to_active_repo(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)

    _make_task(isolated, issue_number=1, repo="rickyviank/superset", status="completed")
    _make_task(isolated, issue_number=2, repo="other/repo", status="completed")
    _make_task(isolated, issue_number=3, repo="other/repo", status="blocked")

    client = TestClient(main_module.app)

    default_resp = client.get("/api/metrics")
    assert default_resp.status_code == 200
    assert default_resp.json()["totals"]["total"] == 1

    scoped_resp = client.get("/api/metrics?repo=other/repo")
    assert scoped_resp.status_code == 200
    assert scoped_resp.json()["totals"]["total"] == 2

    all_resp = client.get("/api/metrics?repo=all")
    assert all_resp.status_code == 200
    assert all_resp.json()["totals"]["total"] == 3


def test_reports_summary_includes_repo_full_name(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)

    _make_task(isolated, issue_number=1, repo="rickyviank/superset", status="completed")
    client = TestClient(main_module.app)
    resp = client.get("/api/reports/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["repo_full_name"] == "rickyviank/superset"
    assert body["answer"]["completed_tasks"] == 1


def test_github_reconcile_closes_externally_closed_issue(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    task = _make_task(
        isolated,
        issue_number=42,
        repo="rickyviank/superset",
        status="implementing",
    )

    fake_issues: dict[int, dict[str, Any]] = {
        42: {
            "number": 42,
            "title": "Issue 42",
            "body": "",
            "state": "closed",
            "state_reason": "completed",
            "closed_at": "2026-05-10T12:00:00Z",
            "html_url": "https://github.com/rickyviank/superset/issues/42",
            "labels": [],
            "created_at": None,
            "updated_at": None,
            "user": "octocat",
            "pull_request_url": "https://github.com/rickyviank/superset/pull/99",
        },
    }

    def fake_get_issue(self, issue_number: int) -> dict[str, Any]:
        return fake_issues[issue_number]

    def fake_sync_pr(store_arg, gh_arg, t_arg):
        return t_arg

    monkeypatch.setattr(GitHubClient, "get_issue", fake_get_issue)
    monkeypatch.setattr(main_module, "sync_pull_request_state", fake_sync_pr)

    client = TestClient(main_module.app)
    resp = client.post("/api/github/reconcile")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["closed_tasks"] == 1
    assert body["discovered_prs"] == 1
    assert body["repo_full_name"] == "rickyviank/superset"
    assert body["errors"] == []

    refreshed = isolated.get_task(task.id)
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert refreshed.pr_url == "https://github.com/rickyviank/superset/pull/99"

    events = [e.event_type for e in isolated.list_recent_events(limit=20)]
    assert "github_issue_closed_external" in events


def test_github_reconcile_skips_terminal_tasks_and_other_repos(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    _make_task(isolated, issue_number=10, repo="rickyviank/superset", status="completed")
    _make_task(isolated, issue_number=11, repo="other/repo", status="implementing")

    calls: list[int] = []

    def fake_get_issue(self, issue_number: int) -> dict[str, Any]:
        calls.append(issue_number)
        return {
            "number": issue_number,
            "title": "x",
            "body": "",
            "state": "open",
            "state_reason": None,
            "closed_at": None,
            "html_url": "",
            "labels": [],
            "created_at": None,
            "updated_at": None,
            "user": None,
            "pull_request_url": None,
        }

    monkeypatch.setattr(GitHubClient, "get_issue", fake_get_issue)
    monkeypatch.setattr(
        main_module,
        "sync_pull_request_state",
        lambda store_arg, gh_arg, t_arg: t_arg,
    )

    client = TestClient(main_module.app)
    resp = client.post("/api/github/reconcile")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["closed_tasks"] == 0
    # The completed task in the active repo and the active task in other/repo
    # must both be skipped: terminal tasks short-circuit before fetching, and
    # other-repo tasks are filtered before iteration.
    assert calls == []


def test_github_reconcile_records_fetch_errors_without_crashing(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    _make_task(isolated, issue_number=7, repo="rickyviank/superset", status="implementing")

    def boom(self, issue_number: int) -> dict[str, Any]:
        raise RuntimeError("GitHub API request failed: 503")

    monkeypatch.setattr(GitHubClient, "get_issue", boom)
    monkeypatch.setattr(
        main_module,
        "sync_pull_request_state",
        lambda store_arg, gh_arg, t_arg: t_arg,
    )

    client = TestClient(main_module.app)
    resp = client.post("/api/github/reconcile")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["closed_tasks"] == 0
    assert len(body["errors"]) == 1
    assert body["errors"][0]["issue_number"] == 7


@pytest.fixture(autouse=True)
def _clear_repo_state_cache(monkeypatch) -> None:
    """The /api/github/repo-state cache is module-level. Reset between tests so
    one test's payload doesn't leak into another. Also strip any instance
    attributes that earlier tests in the suite (notably
    ``test_sync_reports_skip_reasons_and_retries`` in test_lifecycle.py) may
    have left on ``main_module.github_client`` so class-level monkeypatches in
    these tests aren't shadowed."""
    from backend.app import main as main_module

    main_module._repo_state_cache.clear()
    for name in ("list_issues", "list_pulls", "get_issue", "get_pull_request", "set_repo"):
        if name in main_module.github_client.__dict__:
            delattr(main_module.github_client, name)
    yield
    main_module._repo_state_cache.clear()


def test_repo_state_endpoint_caches_within_ttl(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    issue_calls: list[str] = []
    pull_calls: list[str] = []

    def fake_list_issues(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        issue_calls.append(state)
        if state == "open":
            return [{"number": 1, "title": "x", "body": "", "state": "open"}]
        return [
            {"number": 2, "title": "y", "body": "", "state": "closed"},
            {"number": 3, "title": "z", "body": "", "state": "closed"},
        ]

    def fake_list_pulls(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        pull_calls.append(state)
        if state == "open":
            return [{"number": 11, "title": "open-pr", "state": "open"}]
        return [
            {"number": 12, "title": "merged-pr", "state": "closed", "merged_at": "2026-05-10T12:00:00Z", "closed_at": "2026-05-10T12:00:00Z"},
            {"number": 13, "title": "closed-unmerged", "state": "closed", "merged_at": None, "closed_at": "2026-05-10T11:00:00Z"},
        ]

    monkeypatch.setattr(GitHubClient, "list_issues", fake_list_issues)
    monkeypatch.setattr(GitHubClient, "list_pulls", fake_list_pulls)

    client = TestClient(main_module.app)

    first = client.get("/api/github/repo-state")
    assert first.status_code == 200
    body = first.json()
    assert body["open_issues"] == 1
    assert body["closed_issues_recent"] == 2
    assert body["open_pulls"] == 1
    assert body["merged_pulls_recent"] == 1
    assert body["closed_unmerged_pulls_recent"] == 1
    assert body["cached"] is False
    assert body["repo_full_name"] == "rickyviank/superset"

    issue_call_count_after_first = len(issue_calls)
    pull_call_count_after_first = len(pull_calls)

    second = client.get("/api/github/repo-state")
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert len(issue_calls) == issue_call_count_after_first
    assert len(pull_calls) == pull_call_count_after_first

    third = client.get("/api/github/repo-state?fresh=true")
    assert third.status_code == 200
    assert third.json()["cached"] is False
    assert len(issue_calls) > issue_call_count_after_first
    assert len(pull_calls) > pull_call_count_after_first


def test_repo_state_endpoint_returns_error_payload_on_github_failure(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    def boom(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError("rate limited")

    monkeypatch.setattr(GitHubClient, "list_issues", boom)
    monkeypatch.setattr(GitHubClient, "list_pulls", boom)

    client = TestClient(main_module.app)
    resp = client.get("/api/github/repo-state")
    assert resp.status_code == 200
    body = resp.json()
    assert "error" in body
    assert "rate limited" in body["error"]
    assert "hint" in body
    # Failures must NOT be cached, otherwise the panel would stay broken for
    # 30s after a transient blip.
    assert "rickyviank/superset" not in main_module._repo_state_cache


def test_repo_state_endpoint_truncated_flag(tmp_path, monkeypatch) -> None:
    from backend.app import main as main_module

    isolated = DemoStore(tmp_path / "demo.db")
    isolated.init_db()
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()

    def list_issues_full(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        return [{"number": i, "title": "x", "body": "", "state": state} for i in range(100)]

    def list_pulls_empty(self, state: str = "open", limit: int = 8) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(GitHubClient, "list_issues", list_issues_full)
    monkeypatch.setattr(GitHubClient, "list_pulls", list_pulls_empty)

    client = TestClient(main_module.app)
    resp = client.get("/api/github/repo-state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["truncated"] is True
    assert body["open_issues"] == 100
