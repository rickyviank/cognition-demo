"""Seed-only persistence helpers used to install the deterministic baseline.

These functions live in the demo package because they are only needed by
demo scaffolding: ``create_task`` always stamps ``now_iso()`` for live
tasks, but seeded baseline rows must trust caller-supplied timestamps so
the dashboard medians read realistically.
"""

from __future__ import annotations

import json
from typing import Any

from backend.app.models import TaskEvent, TaskRecord
from backend.app.store import DemoStore

from .constants import DEMO_SEED_TRIGGER_TYPE


def seed_task(store: DemoStore, payload: dict[str, Any]) -> TaskRecord:
    """Insert a task row using caller-supplied timestamps.

    Mirrors ``DemoStore.create_task`` but trusts ``created_at`` /
    ``updated_at`` from the payload so backdated baseline rows produce
    realistic MTTR / lead-time medians.
    """
    created_at = payload.get("created_at")
    updated_at = payload.get("updated_at", created_at)
    if not created_at or not updated_at:
        raise ValueError("seed_task requires explicit created_at and updated_at")
    data = {
        "issue_number": payload["issue_number"],
        "issue_title": payload["issue_title"],
        "issue_body": payload.get("issue_body", ""),
        "issue_url": payload.get("issue_url"),
        "repo_full_name": payload["repo_full_name"],
        "lane": payload["lane"],
        "severity": payload.get("severity", "medium"),
        "status": payload.get("status", "completed"),
        "phase": payload.get("phase", "done"),
        "trigger_type": payload.get("trigger_type", DEMO_SEED_TRIGGER_TYPE),
        "labels_json": json.dumps(payload.get("labels", [])),
        "devin_mode": payload.get("devin_mode", "live"),
        "devin_session_id": payload.get("devin_session_id"),
        "devin_session_url": payload.get("devin_session_url"),
        "devin_status": payload.get("devin_status"),
        "devin_status_detail": payload.get("devin_status_detail"),
        "devin_updated_at": payload.get("devin_updated_at"),
        "last_polled_at": payload.get("last_polled_at"),
        "poll_attempts": payload.get("poll_attempts", 0),
        "poll_failures": payload.get("poll_failures", 0),
        "acus_consumed": payload.get("acus_consumed", 0.0),
        "pr_url": payload.get("pr_url"),
        "pr_state": payload.get("pr_state"),
        "pr_detected_at": payload.get("pr_detected_at"),
        "pr_merged_at": payload.get("pr_merged_at"),
        "pr_closed_at": payload.get("pr_closed_at"),
        "pr_merged_by": payload.get("pr_merged_by"),
        "summary": payload.get("summary", ""),
        "finding": payload.get("finding", ""),
        "root_cause": payload.get("root_cause", ""),
        "blockers_json": json.dumps(payload.get("blockers", [])),
        "validation_json": json.dumps(payload.get("validation", [])),
        "commands_json": json.dumps(payload.get("commands_run", [])),
        "files_json": json.dumps(payload.get("files_touched", [])),
        "risk_level": payload.get("risk_level", "low"),
        "next_action": payload.get("next_action", ""),
        "created_at": created_at,
        "updated_at": updated_at,
        "completed_at": payload.get("completed_at"),
    }
    with store.connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO tasks (
                issue_number, issue_title, issue_body, issue_url, repo_full_name, lane,
                severity, status, phase, trigger_type, labels_json, devin_mode,
                devin_session_id, devin_session_url, devin_status, devin_status_detail,
                devin_updated_at, last_polled_at, poll_attempts, poll_failures,
                acus_consumed, pr_url, pr_state, pr_detected_at, pr_merged_at, pr_closed_at,
                pr_merged_by, summary, finding, root_cause,
                blockers_json, validation_json, commands_json, files_json, risk_level,
                next_action, created_at, updated_at, completed_at
            ) VALUES (
                :issue_number, :issue_title, :issue_body, :issue_url, :repo_full_name, :lane,
                :severity, :status, :phase, :trigger_type, :labels_json, :devin_mode,
                :devin_session_id, :devin_session_url, :devin_status, :devin_status_detail,
                :devin_updated_at, :last_polled_at, :poll_attempts, :poll_failures,
                :acus_consumed, :pr_url, :pr_state, :pr_detected_at, :pr_merged_at, :pr_closed_at,
                :pr_merged_by, :summary, :finding, :root_cause,
                :blockers_json, :validation_json, :commands_json, :files_json, :risk_level,
                :next_action, :created_at, :updated_at, :completed_at
            )
            """,
            data,
        )
        task_id = int(cursor.lastrowid)
    task = store.get_task(task_id)
    assert task is not None
    return task


def seed_event(
    store: DemoStore,
    task_id: int,
    event_type: str,
    payload: dict[str, Any],
    created_at: str,
) -> TaskEvent:
    """Insert a task event row with a caller-supplied ``created_at``."""
    with store.connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO task_events (task_id, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (task_id, event_type, json.dumps(payload), created_at),
        )
        event_id = int(cursor.lastrowid)
    return TaskEvent(
        id=event_id,
        task_id=task_id,
        event_type=event_type,
        payload=payload,
        created_at=created_at,
    )


def has_demo_seed_tasks(store: DemoStore) -> bool:
    """Return True if any baseline-seeded task row exists in the store."""
    with store.connect() as connection:
        row = connection.execute(
            "SELECT 1 FROM tasks WHERE trigger_type = ? LIMIT 1",
            (DEMO_SEED_TRIGGER_TYPE,),
        ).fetchone()
    return row is not None
