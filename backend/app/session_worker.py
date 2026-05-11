from __future__ import annotations

import re
import time
from typing import Any

from .config import DEVIN_MAX_POLL_FAILURES, DEVIN_POLL_INTERVAL_SECONDS
from .devin_client import DevinClient, SessionDetails
from .github_client import GitHubClient
from .models import TaskRecord
from .store import DemoStore, now_iso


VALID_STATUSES = {"queued", "investigating", "implementing", "waiting", "completed", "blocked", "failed"}
VALID_PHASES = {"reproduce", "analyze", "edit", "validate", "open_pr", "done"}
TERMINAL_STATUSES = {"completed", "blocked", "failed"}
PR_URL_PATTERN = re.compile(
    r"^https?://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/pull/(?P<number>\d+)",
    re.IGNORECASE,
)


def reconcile_active_sessions(
    store: DemoStore,
    devin_client: DevinClient,
    github_client: GitHubClient,
    max_failures: int = 5,
) -> int:
    reconciled = 0
    for task in store.list_active_live_tasks():
        reconcile_task(store, devin_client, github_client, task, max_failures=max_failures)
        reconciled += 1
    return reconciled


def reconcile_task(
    store: DemoStore,
    devin_client: DevinClient,
    github_client: GitHubClient,
    task: TaskRecord,
    max_failures: int = 5,
) -> TaskRecord:
    if not task.devin_session_id:
        return task

    polled_task = store.update_task(
        task.id,
        {
            "last_polled_at": now_iso(),
            "poll_attempts": task.poll_attempts + 1,
        },
    )
    try:
        details = devin_client.get_session(task.devin_session_id)
    except RuntimeError as exc:
        failures = polled_task.poll_failures + 1
        changes: dict[str, Any] = {
            "poll_failures": failures,
            "summary": f"Unable to poll Devin session: {exc}",
            "next_action": "Retry polling or inspect Devin API credentials.",
        }
        if failures >= max_failures:
            changes.update(
                {
                    "status": "failed",
                    "phase": "done",
                    "blockers": polled_task.blockers + [f"Polling failed {failures} times: {exc}"],
                }
            )
        updated = store.update_task(polled_task.id, changes)
        store.add_event(updated.id, "devin_poll_failed", {"error": str(exc), "poll_failures": failures})
        maybe_write_github_outcome(store, github_client, updated)
        return updated

    updated = apply_session_details(store, polled_task, details)
    updated = sync_pull_request_state(store, github_client, updated)
    maybe_write_github_outcome(store, github_client, updated)
    return updated


def apply_session_details(store: DemoStore, task: TaskRecord, details: SessionDetails) -> TaskRecord:
    output = details.structured_output
    changes: dict[str, Any] = {
        "devin_status": details.status,
        "devin_status_detail": details.status_detail,
        "devin_updated_at": details.updated_at,
        "acus_consumed": details.acus_consumed,
    }

    pr_url, pr_state = _extract_pr(details, output)
    if pr_url:
        changes["pr_url"] = pr_url
        changes["pr_state"] = pr_state

    for field in ("summary", "finding", "root_cause", "risk_level", "next_action"):
        value = output.get(field)
        if isinstance(value, str):
            changes[field] = value

    for field in ("files_touched", "commands_run", "blockers", "validation"):
        value = output.get(field)
        if isinstance(value, list):
            changes[field] = value

    output_status = output.get("status")
    output_phase = output.get("phase")
    output_lane = output.get("lane")
    if isinstance(output_status, str) and output_status in VALID_STATUSES:
        changes["status"] = output_status
    if isinstance(output_phase, str) and output_phase in VALID_PHASES:
        changes["phase"] = output_phase
    if isinstance(output_lane, str) and output_lane in {"dependency", "code_health", "ci_remediation"}:
        if task.lane != output_lane:
            changes["lane"] = output_lane

    changes.update(_status_from_session(details, output, pr_url, fallback_status=task.status))
    if changes.get("status") in TERMINAL_STATUSES:
        changes.setdefault("phase", "done")
    elif pr_url:
        changes.setdefault("phase", "open_pr")

    updated = store.update_task(task.id, changes)
    event_payload = {
        "devin_status": details.status,
        "devin_status_detail": details.status_detail,
        "devin_updated_at": details.updated_at,
        "status": updated.status,
        "phase": updated.phase,
        "pr_url": updated.pr_url,
        "pr_state": updated.pr_state,
        "acus_consumed": updated.acus_consumed,
        "lane": updated.lane,
        "blockers_count": len(updated.blockers),
        "validation_count": len(updated.validation),
        "files_touched_count": len(updated.files_touched),
    }
    store.add_event(updated.id, "devin_session_reconciled", event_payload)
    return updated


def sync_pull_request_state(
    store: DemoStore,
    github_client: GitHubClient,
    task: TaskRecord,
) -> TaskRecord:
    """If the task has a Devin-opened PR, fetch its real state from GitHub."""
    if not task.pr_url:
        return task
    if github_client.mode != "authenticated":
        return task
    parsed = _parse_pr_url(task.pr_url)
    if not parsed:
        return task
    owner, repo, number = parsed
    try:
        pr = github_client.get_pull_request(owner, repo, number)
    except RuntimeError as exc:
        store.add_event(task.id, "github_pr_state_fetch_failed", {"error": str(exc), "pr_url": task.pr_url})
        return task

    derived_state = "merged" if pr.get("merged") else pr.get("state") or task.pr_state
    merged_at = _normalize_iso(pr.get("merged_at"))
    closed_at = _normalize_iso(pr.get("closed_at"))
    changes: dict[str, Any] = {}
    if derived_state and derived_state != task.pr_state:
        changes["pr_state"] = derived_state
    if merged_at and merged_at != task.pr_merged_at:
        changes["pr_merged_at"] = merged_at
    if closed_at and closed_at != task.pr_closed_at:
        changes["pr_closed_at"] = closed_at
    if pr.get("merged_by") and pr.get("merged_by") != task.pr_merged_by:
        changes["pr_merged_by"] = pr["merged_by"]

    if not changes:
        return task

    updated = store.update_task(task.id, changes)
    event_type = "github_pr_merged" if updated.pr_state == "merged" else "github_pr_state_synced"
    store.add_event(
        updated.id,
        event_type,
        {
            "pr_url": updated.pr_url,
            "pr_state": updated.pr_state,
            "merged_at": updated.pr_merged_at,
            "closed_at": updated.pr_closed_at,
            "merged_by": updated.pr_merged_by,
            "additions": pr.get("additions"),
            "deletions": pr.get("deletions"),
            "changed_files": pr.get("changed_files"),
        },
    )
    return updated


def _parse_pr_url(url: str) -> tuple[str, str, int] | None:
    match = PR_URL_PATTERN.match(url.strip())
    if not match:
        return None
    return match.group("owner"), match.group("repo"), int(match.group("number"))


def _normalize_iso(value: Any) -> str | None:
    """Convert GitHub's `Z`-suffixed timestamps to a fromisoformat-compatible string."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    return candidate


def maybe_write_github_outcome(store: DemoStore, github_client: GitHubClient, task: TaskRecord) -> None:
    if github_client.mode != "authenticated":
        return
    if task.issue_number <= 0:
        return

    if task.pr_url and not store.has_event(task.id, "github_pr_comment_posted"):
        if _post_issue_comment(
            store,
            github_client,
            task,
            (
                "Devin opened a remediation PR.\n\n"
                f"- Session: {task.devin_session_url or task.devin_session_id}\n"
                f"- PR: {task.pr_url}\n"
                f"- Status: `{task.status}` / `{task.phase}`\n"
                f"- Validation: {_format_validation(task.validation)}"
            ),
            labels=["devin-pr-opened"],
        ):
            store.add_event(task.id, "github_pr_comment_posted", {"pr_url": task.pr_url})

    if (
        task.pr_state == "merged"
        and task.pr_merged_at
        and not store.has_event(task.id, "github_merge_comment_posted")
    ):
        merged_by = task.pr_merged_by or "a reviewer"
        if _post_issue_comment(
            store,
            github_client,
            task,
            (
                "Devin's remediation PR has been merged.\n\n"
                f"- PR: {task.pr_url}\n"
                f"- Merged at: {task.pr_merged_at}\n"
                f"- Merged by: {merged_by}\n"
                f"- Lane: `{task.lane}`"
            ),
            labels=["devin-merged"],
        ):
            store.add_event(
                task.id,
                "github_merge_comment_posted",
                {"pr_url": task.pr_url, "merged_at": task.pr_merged_at, "merged_by": task.pr_merged_by},
            )

    if task.status in TERMINAL_STATUSES and not store.has_event(task.id, "github_terminal_comment_posted"):
        if _post_issue_comment(
            store,
            github_client,
            task,
            (
                "Devin remediation task reached a terminal state.\n\n"
                f"- Status: `{task.status}`\n"
                f"- Phase: `{task.phase}`\n"
                f"- Summary: {task.summary or 'No summary provided.'}\n"
                f"- Blockers: {_format_blockers(task.blockers)}\n"
                f"- PR: {task.pr_url or 'No PR detected'}"
            ),
            labels=[f"devin-{task.status}"],
        ):
            store.add_event(task.id, "github_terminal_comment_posted", {"status": task.status, "pr_url": task.pr_url})


def _post_issue_comment(
    store: DemoStore,
    github_client: GitHubClient,
    task: TaskRecord,
    body: str,
    labels: list[str],
) -> bool:
    owner, repo = task.repo_full_name.split("/", 1)
    previous_owner, previous_repo = github_client.config.owner, github_client.config.repo
    try:
        github_client.set_repo(owner, repo)
        github_client.create_issue_comment(task.issue_number, body)
        try:
            github_client.add_issue_labels(task.issue_number, labels)
        except RuntimeError as exc:
            store.add_event(task.id, "github_label_update_failed", {"labels": labels, "error": str(exc)})
        return True
    except RuntimeError as exc:
        store.add_event(task.id, "github_comment_failed", {"error": str(exc), "labels": labels})
        return False
    finally:
        github_client.set_repo(previous_owner, previous_repo)


def _extract_pr(details: SessionDetails, output: dict[str, Any]) -> tuple[str | None, str | None]:
    output_pr = output.get("pr_url")
    if isinstance(output_pr, str) and output_pr.strip():
        return output_pr.strip(), None
    for pull in details.pull_requests:
        pr_url = pull.get("pr_url")
        if isinstance(pr_url, str) and pr_url.strip():
            state = pull.get("pr_state")
            return pr_url.strip(), str(state) if state is not None else None
    return None, None


def _status_from_session(
    details: SessionDetails,
    output: dict[str, Any],
    pr_url: str | None,
    fallback_status: str,
) -> dict[str, Any]:
    if output.get("status") in TERMINAL_STATUSES:
        return {"status": output["status"], "phase": "done"}
    if details.status == "error":
        return {"status": "failed", "phase": "done"}
    if details.status == "suspended":
        return {"status": "blocked", "phase": "done"}
    if details.status_detail in {"waiting_for_user", "waiting_for_approval"}:
        return {"status": "waiting", "phase": output.get("phase") if output.get("phase") in VALID_PHASES else "validate"}
    if details.status_detail == "finished" or details.status == "exit":
        return {"status": "completed" if pr_url else "blocked", "phase": "done"}
    if details.status in {"new", "claimed"}:
        return {"status": "investigating", "phase": "analyze"}
    if details.status == "running":
        if fallback_status in {"queued", "investigating"}:
            return {"status": "implementing" if output.get("files_touched") else "investigating"}
        return {"status": fallback_status}
    return {}


def _format_validation(validation: list[dict[str, Any]]) -> str:
    if not validation:
        return "No validation reported yet"
    return "; ".join(
        f"{item.get('command', 'validation')}: {item.get('result', 'unknown')}" for item in validation[:3]
    )


def _format_blockers(blockers: list[str]) -> str:
    if not blockers:
        return "None reported"
    return "; ".join(blockers[:3])


def polling_loop(store: DemoStore, devin_client: DevinClient, github_client: GitHubClient) -> None:
    interval = max(DEVIN_POLL_INTERVAL_SECONDS, 10)
    max_failures = max(DEVIN_MAX_POLL_FAILURES, 1)
    while True:
        if devin_client.mode == "live":
            reconcile_active_sessions(store, devin_client, github_client, max_failures=max_failures)
        time.sleep(interval)
