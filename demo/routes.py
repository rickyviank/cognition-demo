"""Demo-only HTTP routes registered into the FastAPI app.

These endpoints power the dashboard's demo controls and the Superset
challenge-issue creation flow. They are kept out of ``backend/app/main``
so the runtime controller stays focused on real GitHub / Devin behavior.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from backend.app.github_client import GitHubClient
from backend.app.models import TaskRecord
from backend.app.store import DemoStore

from .superset_issue_catalog import SUPERSET_ISSUE_SEEDS


# Color/description palette for the labels that the Superset demo issues
# use. Falls back to a neutral grey when an unknown label sneaks in.
LABEL_PALETTE: dict[str, tuple[str, str]] = {
    "automation-candidate": ("0f766e", "Candidate for event-driven Devin remediation"),
    "devin-fix": ("5319e7", "Trigger label for Devin automation"),
    "dependency": ("d93f0b", "Dependency or security remediation"),
    "python": ("3572A5", "Python surface"),
    "frontend": ("f1e05a", "Frontend surface"),
    "safe-autofix": ("c2e0c6", "Bounded low-risk automation candidate"),
    "code-health": ("1d76db", "Deterministic code health remediation"),
    "ci-remediation": ("b60205", "CI or flaky test remediation"),
    "devin-running": ("fbca04", "Devin session in progress"),
    "devin-pr-opened": ("0e8a16", "Devin opened a remediation PR"),
    "devin-merged": ("2da44e", "Devin remediation PR merged"),
    "devin-completed": ("0e8a16", "Devin remediation completed"),
    "devin-blocked": ("d4c5f9", "Devin remediation blocked"),
    "devin-failed": ("b60205", "Devin remediation failed"),
    "enhancement": ("a2eeef", "Feature request or enhancement"),
    "bug": ("d73a4a", "Defect report"),
    "needs-triage": ("fbca04", "Awaiting human triage"),
    "chart": ("0e8a16", "Chart or visualization surface"),
}


def advance_mock_task(store: DemoStore, task: TaskRecord) -> TaskRecord:
    """Step a mock-mode task through the next stage of its lifecycle.

    Lives in the demo package because the path only fires when the Devin
    client is in mock mode (no live API key). Live tasks are advanced by
    the polling loop instead.
    """
    if task.devin_mode != "mock":
        raise HTTPException(status_code=400, detail="Advance action is only available in mock mode.")
    if task.status in {"completed", "blocked", "failed"}:
        return task

    next_steps = {
        "queued": {
            "status": "investigating",
            "phase": "analyze",
            "summary": "Reproducing the issue and collecting evidence.",
            "commands_run": ["parse issue contract", "classify lane"],
            "next_action": "Inspect repo context and acceptance criteria.",
        },
        "investigating": {
            "status": "implementing",
            "phase": "edit",
            "summary": "Applying the smallest bounded remediation.",
            "commands_run": task.commands_run + ["update manifests or fix scoped files"],
            "files_touched": ["scoped/path/example.py" if task.lane != "dependency" else "requirements/example.txt"],
            "next_action": "Run targeted validation.",
        },
        "implementing": {
            "status": "waiting" if task.lane == "ci_remediation" else "completed",
            "phase": "validate" if task.lane == "ci_remediation" else "done",
            "summary": "Validation is running." if task.lane == "ci_remediation" else "PR opened with validation evidence.",
            "validation": [{"command": "targeted validation", "result": "pass", "notes": "Mock validation succeeded."}],
            "pr_url": None
            if task.lane == "ci_remediation"
            else f"https://github.com/{task.repo_full_name}/pull/{100 + task.id}",
            "next_action": "Await rerun evidence." if task.lane == "ci_remediation" else "Ready for human review.",
        },
        "waiting": {
            "status": "completed",
            "phase": "done",
            "summary": "CI rerun succeeded and the PR is ready for review.",
            "validation": task.validation + [{"command": "rerun affected CI lane", "result": "pass", "notes": "Mock rerun succeeded."}],
            "pr_url": task.pr_url or f"https://github.com/{task.repo_full_name}/pull/{100 + task.id}",
            "next_action": "Ready for human review.",
        },
    }
    if task.status not in next_steps:
        raise HTTPException(status_code=400, detail=f"Unsupported task status: {task.status}")
    task = store.update_task(task.id, next_steps[task.status])
    store.add_event(task.id, "task_advanced", {"status": task.status, "phase": task.phase, "summary": task.summary})
    return task


def register_demo_routes(
    app: FastAPI,
    *,
    store: DemoStore,
    github_client: GitHubClient,
) -> None:
    """Attach demo-only HTTP routes to an existing FastAPI app.

    Endpoint paths match the legacy locations in ``backend/app/main`` so
    the dashboard and runbook keep working unchanged.
    """

    @app.post("/api/tasks/{task_id}/advance", response_model=TaskRecord)
    def advance_task(task_id: int) -> TaskRecord:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        return advance_mock_task(store, task)

    @app.post("/api/actions/reset")
    def reset_demo() -> dict[str, str]:
        store.reset()
        return {"status": "reset"}

    @app.post("/api/github/demo-issues")
    def create_demo_issues() -> dict:
        if github_client.mode != "authenticated":
            raise HTTPException(status_code=400, detail="GITHUB_TOKEN is required to create demo issues.")
        existing_titles = {issue["title"] for issue in github_client.list_issues(limit=100)}
        created: list[dict[str, Any]] = []
        skipped: list[str] = []
        all_labels = sorted({label for seed in SUPERSET_ISSUE_SEEDS for label in seed.labels})
        for label in all_labels:
            color, description = LABEL_PALETTE.get(label, ("ededed", "Cognition demo label"))
            try:
                github_client.create_label(label, color=color, description=description)
            except RuntimeError as exc:
                if "already_exists" not in str(exc) and "already exists" not in str(exc).lower():
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
        for seed in SUPERSET_ISSUE_SEEDS:
            if seed.title in existing_titles:
                skipped.append(seed.title)
                continue
            try:
                issue = github_client.create_issue(seed.title, seed.body, seed.labels)
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            issue["noise"] = seed.noise
            created.append(issue)
        autofix_seeds = [seed for seed in SUPERSET_ISSUE_SEEDS if not seed.noise]
        noise_seeds = [seed for seed in SUPERSET_ISSUE_SEEDS if seed.noise]
        return {
            "repo_full_name": github_client.repo_full_name,
            "created": created,
            "created_autofix": sum(1 for issue in created if not issue.get("noise")),
            "created_noise": sum(1 for issue in created if issue.get("noise")),
            "skipped_titles": skipped,
            "seed_counts": {
                "autofix": len(autofix_seeds),
                "noise": len(noise_seeds),
            },
        }
