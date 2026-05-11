from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from statistics import median
from pathlib import Path
from typing import Any, Iterator

from .config import github_repo_from_env, github_repo_url_from_env
from .models import TaskEvent, TaskRecord, TriggerRecord


# Built-in triggers seeded on first DB init. They mirror the three rows the
# frontend used to hardcode, so existing demos keep the same defaults.
BUILTIN_TRIGGERS: list[dict[str, str]] = [
    {
        "slug": "scheduled-superset-maintenance",
        "name": "Devin nightly maintenance sweep",
        "type": "schedule",
        "spec": "cron 0 9 * * 1-5 (default) · backed by Devin Playbook",
        "kind": "superset_schedule",
    },
    {
        "slug": "github-issues-webhook",
        "name": "GitHub issues webhook",
        "type": "webhook",
        "spec": "issues.opened, issues.reopened, issues.labeled",
        "kind": "github_webhook",
    },
    {
        "slug": "github-sync",
        "name": "GitHub manual sync",
        "type": "manual",
        "spec": "manual import for active repository",
        "kind": "github_sync",
    },
]


_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$|^[a-z0-9]$")


def validate_trigger_slug(slug: str) -> str:
    slug = (slug or "").strip().lower()
    if not _SLUG_PATTERN.match(slug):
        raise ValueError(
            "slug must be lowercase letters, digits, or hyphens (1-64 chars, "
            "cannot start or end with a hyphen)."
        )
    return slug


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class DemoStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def init_db(self) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    issue_number INTEGER NOT NULL,
                    issue_title TEXT NOT NULL,
                    issue_body TEXT NOT NULL,
                    issue_url TEXT,
                    repo_full_name TEXT NOT NULL,
                    lane TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    labels_json TEXT NOT NULL,
                    devin_mode TEXT NOT NULL,
                    devin_session_id TEXT,
                    devin_session_url TEXT,
                    devin_status TEXT,
                    devin_status_detail TEXT,
                    devin_updated_at TEXT,
                    last_polled_at TEXT,
                    poll_attempts INTEGER NOT NULL DEFAULT 0,
                    poll_failures INTEGER NOT NULL DEFAULT 0,
                    acus_consumed REAL NOT NULL DEFAULT 0,
                    pr_url TEXT,
                    pr_state TEXT,
                    pr_detected_at TEXT,
                    summary TEXT NOT NULL,
                    finding TEXT NOT NULL,
                    root_cause TEXT NOT NULL,
                    blockers_json TEXT NOT NULL,
                    validation_json TEXT NOT NULL,
                    commands_json TEXT NOT NULL,
                    files_json TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    next_action TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
            self._ensure_task_columns(connection)
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(task_id) REFERENCES tasks(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS webhook_deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    repo_full_name TEXT,
                    issue_number INTEGER,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS repo_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    github_owner TEXT NOT NULL,
                    github_repo TEXT NOT NULL,
                    devin_repo_url TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            row = connection.execute("SELECT id FROM repo_settings WHERE id = 1").fetchone()
            if not row:
                owner, repo = github_repo_from_env()
                devin_override = github_repo_url_from_env()
                ts = now_iso()
                connection.execute(
                    """
                    INSERT INTO repo_settings (id, github_owner, github_repo, devin_repo_url, updated_at)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (owner, repo, devin_override, ts),
                )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS triggers (
                    slug TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    spec TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'custom',
                    builtin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._ensure_trigger_columns(connection)
            self._seed_builtin_triggers(connection)

    def _seed_builtin_triggers(self, connection: sqlite3.Connection) -> None:
        ts = now_iso()
        for spec in BUILTIN_TRIGGERS:
            existing = connection.execute(
                "SELECT slug FROM triggers WHERE slug = ?",
                (spec["slug"],),
            ).fetchone()
            if existing:
                continue
            connection.execute(
                """
                INSERT INTO triggers (slug, name, type, spec, kind, builtin, playbook_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, NULL, ?, ?)
                """,
                (
                    spec["slug"],
                    spec["name"],
                    spec["type"],
                    spec.get("spec", ""),
                    spec.get("kind", "custom"),
                    ts,
                    ts,
                ),
            )

    def _ensure_trigger_columns(self, connection: sqlite3.Connection) -> None:
        existing = {row["name"] for row in connection.execute("PRAGMA table_info(triggers)").fetchall()}
        additions = {
            "playbook_id": "TEXT",
            # ``prompt`` is an operator-supplied override that layers onto the
            # bound playbook body when the trigger fires. Empty string means
            # "no override"; we never store NULL so downstream callers can
            # treat it as a plain string.
            "prompt": "TEXT NOT NULL DEFAULT ''",
            # The id of the live Devin schedule this trigger is bound to. Lets
            # the control plane render the *real* schedule state (enabled,
            # frequency, last_executed_at) instead of guessing from local-only
            # data, and powers the schedule reconciliation flow.
            "scheduled_session_id": "TEXT",
        }
        for column, definition in additions.items():
            if column not in existing:
                connection.execute(f"ALTER TABLE triggers ADD COLUMN {column} {definition}")

    def _ensure_task_columns(self, connection: sqlite3.Connection) -> None:
        existing = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)").fetchall()}
        additions = {
            "devin_status": "TEXT",
            "devin_status_detail": "TEXT",
            "devin_updated_at": "TEXT",
            "last_polled_at": "TEXT",
            "poll_attempts": "INTEGER NOT NULL DEFAULT 0",
            "poll_failures": "INTEGER NOT NULL DEFAULT 0",
            "acus_consumed": "REAL NOT NULL DEFAULT 0",
            "pr_state": "TEXT",
            "pr_detected_at": "TEXT",
            "pr_merged_at": "TEXT",
            "pr_closed_at": "TEXT",
            "pr_merged_by": "TEXT",
        }
        for column, definition in additions.items():
            if column not in existing:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} {definition}")

    def reset(self) -> None:
        with self.connect() as connection:
            connection.execute("DELETE FROM task_events")
            connection.execute("DELETE FROM tasks")
            connection.execute("DELETE FROM webhook_deliveries")

    def get_repo_settings_row(self) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM repo_settings WHERE id = 1").fetchone()
        if not row:
            raise RuntimeError("repo_settings row missing; database may need migration.")
        return {"github_owner": row["github_owner"], "github_repo": row["github_repo"], "devin_repo_url": row["devin_repo_url"]}

    def reset_repo_settings_to_env_defaults(self) -> dict[str, Any]:
        """Restore active repo row to the same values used on first-time DB bootstrap."""
        owner, repo = github_repo_from_env()
        devin_override = github_repo_url_from_env()
        ts = now_iso()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE repo_settings SET
                    github_owner = ?,
                    github_repo = ?,
                    devin_repo_url = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (owner, repo, devin_override, ts),
            )
        return self.get_repo_settings_row()

    def set_repo_settings(self, github_owner: str, github_repo: str, devin_repo_url: str | None) -> dict[str, Any]:
        github_owner = github_owner.strip()
        github_repo = github_repo.strip()
        if not github_owner or not github_repo:
            raise ValueError("github_owner and github_repo are required.")
        if "/" in github_owner or "/" in github_repo or " " in github_owner or " " in github_repo:
            raise ValueError("Invalid owner or repo name.")
        ts = now_iso()
        devin_val = devin_repo_url.strip() if devin_repo_url else None
        with self.connect() as connection:
            existing = connection.execute("SELECT id FROM repo_settings WHERE id = 1").fetchone()
            if existing:
                connection.execute(
                    """
                    UPDATE repo_settings SET
                        github_owner = ?,
                        github_repo = ?,
                        devin_repo_url = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (github_owner, github_repo, devin_val, ts),
                )
            else:
                connection.execute(
                    """
                    INSERT INTO repo_settings (id, github_owner, github_repo, devin_repo_url, updated_at)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (github_owner, github_repo, devin_val, ts),
                )
        return self.get_repo_settings_row()

    def create_task(self, payload: dict[str, Any]) -> TaskRecord:
        timestamp = now_iso()
        data = {
            "issue_number": payload["issue_number"],
            "issue_title": payload["issue_title"],
            "issue_body": payload["issue_body"],
            "issue_url": payload.get("issue_url"),
            "repo_full_name": payload["repo_full_name"],
            "lane": payload["lane"],
            "severity": payload.get("severity", "medium"),
            "status": payload.get("status", "queued"),
            "phase": payload.get("phase", "reproduce"),
            "trigger_type": payload.get("trigger_type", "github_sync"),
            "labels_json": json.dumps(payload.get("labels", [])),
            "devin_mode": payload.get("devin_mode", "mock"),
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
            "created_at": timestamp,
            "updated_at": timestamp,
            "completed_at": payload.get("completed_at"),
        }
        with self.connect() as connection:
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
        task = self.get_task(task_id)
        assert task is not None
        return task

    def update_task(self, task_id: int, changes: dict[str, Any]) -> TaskRecord:
        serialized: dict[str, Any] = {}
        for key, value in changes.items():
            if key in {"labels", "blockers", "validation", "commands_run", "files_touched"}:
                mapped_key = {
                    "labels": "labels_json",
                    "blockers": "blockers_json",
                    "validation": "validation_json",
                    "commands_run": "commands_json",
                    "files_touched": "files_json",
                }[key]
                serialized[mapped_key] = json.dumps(value)
            else:
                serialized[key] = value
        serialized["updated_at"] = now_iso()
        if serialized.get("pr_url") and "pr_detected_at" not in serialized:
            serialized["pr_detected_at"] = serialized["updated_at"]
        if serialized.get("status") in {"completed", "blocked", "failed"} and "completed_at" not in serialized:
            serialized["completed_at"] = serialized["updated_at"]
        assignments = ", ".join(f"{column} = :{column}" for column in serialized)
        serialized["task_id"] = task_id
        with self.connect() as connection:
            connection.execute(f"UPDATE tasks SET {assignments} WHERE id = :task_id", serialized)
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: int) -> TaskRecord | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self) -> list[TaskRecord]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM tasks ORDER BY updated_at DESC, id DESC").fetchall()
        return [self._row_to_task(row) for row in rows]

    def list_active_live_tasks(self) -> list[TaskRecord]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tasks
                WHERE devin_mode = 'live'
                  AND devin_session_id IS NOT NULL
                  AND status NOT IN ('completed', 'blocked', 'failed')
                ORDER BY updated_at ASC, id ASC
                """
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def find_open_task_for_issue(self, repo_full_name: str, issue_number: int) -> TaskRecord | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM tasks
                WHERE repo_full_name = ? AND issue_number = ? AND status NOT IN ('completed', 'blocked', 'failed')
                ORDER BY id DESC
                LIMIT 1
                """,
                (repo_full_name, issue_number),
            ).fetchone()
        return self._row_to_task(row) if row else None

    def find_latest_task_for_issue(self, repo_full_name: str, issue_number: int) -> TaskRecord | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM tasks
                WHERE repo_full_name = ? AND issue_number = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (repo_full_name, issue_number),
            ).fetchone()
        return self._row_to_task(row) if row else None

    def add_event(self, task_id: int, event_type: str, payload: dict[str, Any]) -> TaskEvent:
        timestamp = now_iso()
        with self.connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO task_events (task_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (task_id, event_type, json.dumps(payload), timestamp),
            )
            event_id = int(cursor.lastrowid)
        return TaskEvent(id=event_id, task_id=task_id, event_type=event_type, payload=payload, created_at=timestamp)

    def has_event(self, task_id: int, event_type: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM task_events WHERE task_id = ? AND event_type = ? LIMIT 1",
                (task_id, event_type),
            ).fetchone()
        return row is not None

    def record_webhook_delivery(
        self,
        delivery_id: str,
        event_type: str,
        repo_full_name: str | None,
        issue_number: int | None,
    ) -> bool:
        timestamp = now_iso()
        with self.connect() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO webhook_deliveries (delivery_id, event_type, repo_full_name, issue_number, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (delivery_id, event_type, repo_full_name, issue_number, timestamp),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def list_recent_events(
        self, limit: int = 15, task_ids: list[int] | None = None
    ) -> list[TaskEvent]:
        with self.connect() as connection:
            if task_ids is None:
                rows = connection.execute(
                    "SELECT * FROM task_events ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                if not task_ids:
                    return []
                placeholders = ",".join("?" for _ in task_ids)
                rows = connection.execute(
                    f"SELECT * FROM task_events WHERE task_id IN ({placeholders}) "
                    f"ORDER BY created_at DESC, id DESC LIMIT ?",
                    (*task_ids, limit),
                ).fetchall()
        return [
            TaskEvent(
                id=row["id"],
                task_id=row["task_id"],
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def metrics(self, repo_full_name: str | None = None) -> dict[str, Any]:
        all_tasks = self.list_tasks()
        if repo_full_name:
            tasks = [task for task in all_tasks if task.repo_full_name == repo_full_name]
        else:
            tasks = all_tasks
        totals = {
            "active": sum(1 for task in tasks if task.status not in {"completed", "blocked", "failed"}),
            "completed": sum(1 for task in tasks if task.status == "completed"),
            "blocked": sum(1 for task in tasks if task.status == "blocked"),
            "failed": sum(1 for task in tasks if task.status == "failed"),
            "total": len(tasks),
        }
        completed_durations: list[float] = []
        pr_durations: list[float] = []
        merge_durations: list[float] = []
        blocked_reasons: dict[str, int] = {}
        merged_count = 0
        closed_unmerged_count = 0
        prs_with_terminal_state = 0
        prs_open_for_review = 0
        for task in tasks:
            if task.status == "blocked":
                reason = task.blockers[0] if task.blockers else "Unspecified blocker"
                blocked_reasons[reason] = blocked_reasons.get(reason, 0) + 1
            if task.pr_detected_at:
                started = datetime.fromisoformat(task.created_at)
                pr_detected = datetime.fromisoformat(task.pr_detected_at)
                pr_durations.append((pr_detected - started).total_seconds() / 60)
            if task.pr_merged_at:
                merged_count += 1
                prs_with_terminal_state += 1
                pr_open = task.pr_detected_at or task.created_at
                merge_started = datetime.fromisoformat(pr_open)
                merge_ended = datetime.fromisoformat(task.pr_merged_at)
                merge_durations.append((merge_ended - merge_started).total_seconds() / 60)
            elif task.pr_closed_at:
                closed_unmerged_count += 1
                prs_with_terminal_state += 1
            elif task.pr_url:
                prs_open_for_review += 1
            if not task.completed_at:
                continue
            started = datetime.fromisoformat(task.created_at)
            ended = datetime.fromisoformat(task.completed_at)
            completed_durations.append((ended - started).total_seconds() / 60)
        change_failure_rate = (
            round((closed_unmerged_count / prs_with_terminal_state) * 100, 2)
            if prs_with_terminal_state
            else 0.0
        )
        throughput = {
            "success_rate": round((totals["completed"] / totals["total"]) * 100, 2) if totals["total"] else 0.0,
            "blocked_rate": round((totals["blocked"] / totals["total"]) * 100, 2) if totals["total"] else 0.0,
            "avg_minutes_to_terminal": round(sum(completed_durations) / len(completed_durations), 2)
            if completed_durations
            else 0.0,
            "median_minutes_to_pr": round(median(pr_durations), 2) if pr_durations else 0.0,
            "median_minutes_pr_to_merge": round(median(merge_durations), 2) if merge_durations else 0.0,
            "change_failure_rate": change_failure_rate,
        }
        by_lane: dict[str, dict[str, int]] = {}
        for task in tasks:
            lane_metrics = by_lane.setdefault(
                task.lane,
                {
                    "total": 0,
                    "completed": 0,
                    "blocked": 0,
                    "active": 0,
                    "prs_opened": 0,
                    "merged": 0,
                    "closed_unmerged": 0,
                },
            )
            lane_metrics["total"] += 1
            if task.status == "completed":
                lane_metrics["completed"] += 1
            elif task.status == "blocked":
                lane_metrics["blocked"] += 1
            elif task.status not in {"failed"}:
                lane_metrics["active"] += 1
            if task.pr_url:
                lane_metrics["prs_opened"] += 1
            if task.pr_merged_at:
                lane_metrics["merged"] += 1
            elif task.pr_closed_at:
                lane_metrics["closed_unmerged"] += 1
        scoped_event_task_ids = [task.id for task in tasks] if repo_full_name else None
        return {
            "totals": totals,
            "throughput": throughput,
            "by_lane": by_lane,
            "recent_events": self.list_recent_events(task_ids=scoped_event_task_ids),
            "blocked_reasons": blocked_reasons,
            "operations": {
                "completed_with_pr": sum(1 for task in tasks if task.status == "completed" and task.pr_url),
                "active_live_sessions": sum(
                    1
                    for task in tasks
                    if task.devin_mode == "live" and task.status not in {"completed", "blocked", "failed"}
                ),
                "total_acus_consumed": round(sum(task.acus_consumed for task in tasks), 2),
                "poll_attempts": sum(task.poll_attempts for task in tasks),
                "poll_failures": sum(task.poll_failures for task in tasks),
                "merged_prs": merged_count,
                "closed_unmerged_prs": closed_unmerged_count,
                "open_prs": prs_open_for_review,
            },
        }

    # ------------------------------------------------------------------
    # Trigger registry
    # ------------------------------------------------------------------

    def list_triggers(self) -> list[TriggerRecord]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM triggers ORDER BY builtin DESC, created_at ASC, slug ASC"
            ).fetchall()
        return [self._row_to_trigger(row) for row in rows]

    def get_trigger(self, slug: str) -> TriggerRecord | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM triggers WHERE slug = ?", (slug,)
            ).fetchone()
        return self._row_to_trigger(row) if row else None

    def create_trigger(
        self,
        *,
        slug: str,
        name: str,
        type: str,
        spec: str = "",
        kind: str = "custom",
        playbook_id: str | None = None,
        prompt: str = "",
        scheduled_session_id: str | None = None,
    ) -> TriggerRecord:
        slug = validate_trigger_slug(slug)
        name = (name or "").strip()
        if not name:
            raise ValueError("name is required.")
        if type not in {"schedule", "webhook", "manual", "other"}:
            raise ValueError("type must be schedule, webhook, manual, or other.")
        if kind not in {"superset_schedule", "github_webhook", "github_sync", "custom"}:
            raise ValueError("kind is not recognized.")
        ts = now_iso()
        with self.connect() as connection:
            existing = connection.execute(
                "SELECT slug FROM triggers WHERE slug = ?", (slug,)
            ).fetchone()
            if existing:
                raise ValueError(f"A trigger with slug '{slug}' already exists.")
            connection.execute(
                """
                INSERT INTO triggers (slug, name, type, spec, kind, builtin, playbook_id, prompt, scheduled_session_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    slug,
                    name,
                    type,
                    spec or "",
                    kind,
                    playbook_id,
                    prompt or "",
                    scheduled_session_id,
                    ts,
                    ts,
                ),
            )
        record = self.get_trigger(slug)
        assert record is not None
        return record

    def update_trigger(self, slug: str, changes: dict[str, Any]) -> TriggerRecord:
        existing = self.get_trigger(slug)
        if existing is None:
            raise KeyError(slug)
        new_slug = existing.slug
        if "slug" in changes and changes["slug"] is not None and changes["slug"] != existing.slug:
            new_slug = validate_trigger_slug(changes["slug"])
            with self.connect() as connection:
                clash = connection.execute(
                    "SELECT slug FROM triggers WHERE slug = ?", (new_slug,)
                ).fetchone()
            if clash:
                raise ValueError(f"A trigger with slug '{new_slug}' already exists.")
        new_name = existing.name
        if "name" in changes and changes["name"] is not None:
            candidate = changes["name"].strip()
            if not candidate:
                raise ValueError("name cannot be blank.")
            new_name = candidate
        new_type = existing.type
        if "type" in changes and changes["type"] is not None:
            if changes["type"] not in {"schedule", "webhook", "manual", "other"}:
                raise ValueError("type must be schedule, webhook, manual, or other.")
            new_type = changes["type"]
        new_spec = existing.spec
        if "spec" in changes and changes["spec"] is not None:
            new_spec = changes["spec"]
        # playbook_id can be explicitly set or cleared. Use a sentinel so an
        # absent key means "leave unchanged" and an explicit None means "clear".
        new_playbook_id = existing.playbook_id
        if "playbook_id" in changes:
            value = changes["playbook_id"]
            if value is None:
                new_playbook_id = None
            else:
                candidate = str(value).strip()
                new_playbook_id = candidate or None
        # prompt is a string column; an absent key means "leave unchanged",
        # while an explicit None or empty string clears the override.
        new_prompt = existing.prompt
        if "prompt" in changes:
            value = changes["prompt"]
            new_prompt = "" if value is None else str(value)
        # scheduled_session_id binds the trigger to a live Devin schedule. Same
        # absent-vs-explicit-null semantics as playbook_id.
        new_scheduled_session_id = existing.scheduled_session_id
        if "scheduled_session_id" in changes:
            value = changes["scheduled_session_id"]
            if value is None:
                new_scheduled_session_id = None
            else:
                candidate = str(value).strip()
                new_scheduled_session_id = candidate or None
        ts = now_iso()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE triggers
                   SET slug = ?, name = ?, type = ?, spec = ?, playbook_id = ?, prompt = ?, scheduled_session_id = ?, updated_at = ?
                 WHERE slug = ?
                """,
                (
                    new_slug,
                    new_name,
                    new_type,
                    new_spec,
                    new_playbook_id,
                    new_prompt,
                    new_scheduled_session_id,
                    ts,
                    slug,
                ),
            )
        record = self.get_trigger(new_slug)
        assert record is not None
        return record

    def list_triggers_using_schedule(self, scheduled_session_id: str) -> list[TriggerRecord]:
        if not scheduled_session_id:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM triggers WHERE scheduled_session_id = ? ORDER BY slug ASC",
                (scheduled_session_id,),
            ).fetchall()
        return [self._row_to_trigger(row) for row in rows]

    def delete_trigger(self, slug: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM triggers WHERE slug = ?", (slug,))
            return cursor.rowcount > 0

    def list_triggers_using_playbook(self, playbook_id: str) -> list[TriggerRecord]:
        if not playbook_id:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM triggers WHERE playbook_id = ? ORDER BY slug ASC",
                (playbook_id,),
            ).fetchall()
        return [self._row_to_trigger(row) for row in rows]

    def count_triggers_using_playbook(self, playbook_id: str) -> int:
        return len(self.list_triggers_using_playbook(playbook_id))

    def clear_triggers_using_playbook(self, playbook_id: str) -> list[str]:
        """Unbind every trigger pointing at the given playbook_id; returns affected slugs."""

        slugs = [t.slug for t in self.list_triggers_using_playbook(playbook_id)]
        if not slugs:
            return []
        ts = now_iso()
        with self.connect() as connection:
            connection.execute(
                "UPDATE triggers SET playbook_id = NULL, updated_at = ? WHERE playbook_id = ?",
                (ts, playbook_id),
            )
        return slugs

    def _row_to_trigger(self, row: sqlite3.Row) -> TriggerRecord:
        keys = row.keys()
        return TriggerRecord(
            slug=row["slug"],
            name=row["name"],
            type=row["type"],
            spec=row["spec"] or "",
            kind=row["kind"] or "custom",
            builtin=bool(row["builtin"]),
            playbook_id=row["playbook_id"] if "playbook_id" in keys else None,
            prompt=(row["prompt"] or "") if "prompt" in keys else "",
            scheduled_session_id=(
                row["scheduled_session_id"] if "scheduled_session_id" in keys else None
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_task(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            issue_number=row["issue_number"],
            issue_title=row["issue_title"],
            issue_body=row["issue_body"],
            issue_url=row["issue_url"],
            repo_full_name=row["repo_full_name"],
            lane=row["lane"],
            severity=row["severity"],
            status=row["status"],
            phase=row["phase"],
            trigger_type=row["trigger_type"],
            labels=json.loads(row["labels_json"]),
            devin_mode=row["devin_mode"],
            devin_session_id=row["devin_session_id"],
            devin_session_url=row["devin_session_url"],
            devin_status=row["devin_status"],
            devin_status_detail=row["devin_status_detail"],
            devin_updated_at=row["devin_updated_at"],
            last_polled_at=row["last_polled_at"],
            poll_attempts=row["poll_attempts"],
            poll_failures=row["poll_failures"],
            acus_consumed=row["acus_consumed"],
            pr_url=row["pr_url"],
            pr_state=row["pr_state"],
            pr_detected_at=row["pr_detected_at"],
            pr_merged_at=row["pr_merged_at"],
            pr_closed_at=row["pr_closed_at"],
            pr_merged_by=row["pr_merged_by"],
            summary=row["summary"],
            finding=row["finding"],
            root_cause=row["root_cause"],
            blockers=json.loads(row["blockers_json"]),
            validation=json.loads(row["validation_json"]),
            commands_run=json.loads(row["commands_json"]),
            files_touched=json.loads(row["files_json"]),
            risk_level=row["risk_level"],
            next_action=row["next_action"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )
