from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from backend.app.github_client import GitHubClient
from backend.app.store import DemoStore
from demo import (
    DEMO_SEED_TRIGGER_TYPE,
    LANE_DISTRIBUTION,
    SEED_REPOS,
    expected_seed_summary,
    has_demo_seed_tasks,
    install_demo_seed,
)


def _fresh_store(tmp_path) -> DemoStore:
    store = DemoStore(tmp_path / "demo.db")
    store.init_db()
    return store


def test_seed_is_idempotent_on_empty_db(tmp_path) -> None:
    store = _fresh_store(tmp_path)

    first = install_demo_seed(store)
    second = install_demo_seed(store)

    assert first["inserted_tasks"] > 0
    assert first["inserted_events"] > 0
    assert second["inserted_tasks"] == 0
    assert second["inserted_events"] == 0
    assert has_demo_seed_tasks(store) is True


def test_seed_produces_expected_aggregate_shape(tmp_path) -> None:
    store = _fresh_store(tmp_path)
    install_demo_seed(store)

    metrics = store.metrics()
    expected = expected_seed_summary()

    assert metrics["totals"]["total"] == expected["total"]
    assert metrics["totals"]["completed"] == expected["completed"]
    assert metrics["totals"]["blocked"] == expected["blocked"]
    assert metrics["totals"]["active"] == expected["active"]
    assert metrics["totals"]["failed"] == expected["failed"]
    assert metrics["operations"]["merged_prs"] == expected["merged_prs"]
    assert metrics["operations"]["closed_unmerged_prs"] == expected["closed_unmerged_prs"]
    # Sanity check the headline framing for the VP-of-Engineering pitch.
    assert metrics["throughput"]["success_rate"] >= 75.0
    assert metrics["throughput"]["change_failure_rate"] <= 20.0


def test_seed_spans_all_configured_repos(tmp_path) -> None:
    store = _fresh_store(tmp_path)
    install_demo_seed(store)
    repos_present = {task.repo_full_name for task in store.list_tasks()}
    # The deterministic seed should hit every configured repo at least once
    # so cross-repo aggregation is visibly meaningful in the dashboard.
    assert repos_present == set(SEED_REPOS)


def test_seed_never_targets_rickyviank_superset(tmp_path) -> None:
    """rickyviank/superset is the live demo repo. Any rows on it must come
    from real Devin activity with real, clickable issue/PR URLs — never from
    fabricated seed numbers (which 404 when an exec clicks through)."""
    store = _fresh_store(tmp_path)
    install_demo_seed(store)
    superset_seed_rows = [
        task for task in store.list_tasks()
        if task.repo_full_name == "rickyviank/superset" and task.trigger_type == DEMO_SEED_TRIGGER_TYPE
    ]
    assert superset_seed_rows == [], (
        f"seed leaked {len(superset_seed_rows)} rows onto rickyviank/superset "
        "with fake issue numbers; those links 404 in the demo."
    )
    assert "rickyviank/superset" not in SEED_REPOS


def test_seed_metrics_filter_to_one_repo(tmp_path) -> None:
    store = _fresh_store(tmp_path)
    install_demo_seed(store)

    per_repo_totals = sum(
        store.metrics(repo_full_name=repo)["totals"]["total"] for repo in SEED_REPOS
    )
    assert per_repo_totals == store.metrics()["totals"]["total"]


def test_seed_distribution_matches_lane_table(tmp_path) -> None:
    store = _fresh_store(tmp_path)
    install_demo_seed(store)
    by_lane = store.metrics()["by_lane"]
    for lane, distribution in LANE_DISTRIBUTION.items():
        assert by_lane[lane]["total"] == sum(distribution.values()), lane
        assert by_lane[lane]["merged"] == distribution["merged"], lane


def test_reconcile_skips_demo_seed_tasks(tmp_path, monkeypatch) -> None:
    """The GitHub reconciler must never call out for seed rows: their issue
    numbers don't exist on real GitHub and 404s would pollute the events feed.
    """
    from backend.app import main as main_module

    isolated = _fresh_store(tmp_path)
    isolated.set_repo_settings("rickyviank", "superset", None)
    monkeypatch.setattr(main_module, "store", isolated)
    main_module.apply_repo_settings_to_github_client()
    install_demo_seed(isolated)

    issue_calls: list[int] = []
    pr_calls: list[Any] = []

    def boom_get_issue(self, issue_number: int) -> dict[str, Any]:
        issue_calls.append(issue_number)
        raise AssertionError(f"reconciler called GitHub for seed issue {issue_number}")

    def boom_sync(store_arg, gh_arg, t_arg):
        pr_calls.append(t_arg.id)
        raise AssertionError(f"reconciler synced PR for seed task {t_arg.id}")

    monkeypatch.setattr(GitHubClient, "get_issue", boom_get_issue)
    monkeypatch.setattr(main_module, "sync_pull_request_state", boom_sync)

    client = TestClient(main_module.app)
    resp = client.post("/api/github/reconcile")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["closed_tasks"] == 0
    assert body["refreshed_prs"] == 0
    assert body["discovered_prs"] == 0
    assert body["errors"] == []
    assert issue_calls == []
    assert pr_calls == []


def test_live_task_stacks_on_seed_metrics(tmp_path) -> None:
    """The seed sets a baseline; new live tasks add to the headline numbers
    rather than replacing them. This is the demo's whole point: the dashboard
    only ever moves up as Devin completes more work."""
    store = _fresh_store(tmp_path)
    install_demo_seed(store)
    baseline = store.metrics()
    baseline_merged = baseline["operations"]["merged_prs"]
    baseline_completed = baseline["totals"]["completed"]

    # Insert a real (non-seed) task that completes with a merged PR.
    task = store.create_task(
        {
            "issue_number": 99001,
            "issue_title": "Live demo task",
            "issue_body": "live",
            "repo_full_name": "rickyviank/superset",
            "lane": "code_health",
            "severity": "medium",
            "status": "implementing",
            "phase": "edit",
            "trigger_type": "github_issue_opened",
            "labels": ["devin-fix"],
            "devin_mode": "live",
            "devin_session_id": "devin-live-1",
        }
    )
    store.update_task(
        task.id,
        {
            "status": "completed",
            "phase": "done",
            "pr_url": "https://github.com/rickyviank/superset/pull/99001",
            "pr_state": "merged",
            "pr_merged_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "pr_merged_by": "rickyviank",
        },
    )

    after = store.metrics()
    assert after["operations"]["merged_prs"] == baseline_merged + 1
    assert after["totals"]["completed"] == baseline_completed + 1


def test_seeded_active_tasks_not_polled_by_devin_loop(tmp_path) -> None:
    """The Devin polling loop only operates on tasks with a non-null
    devin_session_id. Seeded active tasks intentionally leave that null so the
    background poller never tries to GET fake Devin sessions."""
    store = _fresh_store(tmp_path)
    install_demo_seed(store)
    seed_active = [
        task for task in store.list_tasks()
        if task.trigger_type == DEMO_SEED_TRIGGER_TYPE and task.status not in {"completed", "blocked", "failed"}
    ]
    assert seed_active, "expected at least one active seeded task"
    for task in seed_active:
        assert task.devin_session_id is None, (
            f"seed task {task.id} has devin_session_id={task.devin_session_id!r}; "
            "live poller would call Devin API for it."
        )
