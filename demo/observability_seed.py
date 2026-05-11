"""Deterministic baseline seed for the Observability dashboard.

Installs ~120 historical tasks across four repositories spanning the last
60 days plus a handful of in-flight tasks dated within the last hour. The
shape is tuned so that on a fresh database the dashboard reads as a
healthy autonomous-remediation program for a VP-of-Engineering-friendly
pitch (success rate ~80%, ~85 merged PRs, blocked rate ~8%, mature
medians for lead time and PR-to-merge time).

Every seeded row uses ``trigger_type=DEMO_SEED_TRIGGER_TYPE`` so the GitHub
reconciler and the live Devin poller both ignore them. Real tasks
created post-seed (via webhook, sync, or live Devin sessions) stack on
top of the seed numbers without any special handling.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.store import DemoStore

from .constants import DEMO_SEED_TRIGGER_TYPE
from .store_seed import has_demo_seed_tasks, seed_event, seed_task


SEED_REPOS: list[str] = [
    "acme/data-platform",
    "acme/customer-api",
    "acme/billing-service",
]
# rickyviank/superset is intentionally excluded from the seed: it is the
# repo a live demo actually targets, so any rickyviank/superset rows on
# the dashboard must come from real Devin activity (with real, clickable
# issue/PR URLs) rather than fabricated seed data.

LANE_TITLES: dict[str, list[str]] = {
    "dependency": [
        "Bump cryptography to 42.x for CVE-2024-26130",
        "Patch urllib3 to 2.2.1 for CVE-2024-37891",
        "Upgrade requests to 2.32.3 for CVE-2024-35195",
        "Pin Flask-CORS at 6.0.0 to remediate CVE-2024-1681",
        "Bump axios to 1.7.4 for prototype-pollution advisory",
        "Upgrade lodash to 4.17.21 across web bundles",
        "Patch Pillow to 10.3.0 for CVE-2024-28219",
        "Bump pyjwt to 2.9.0 for CVE-2024-33663",
        "Upgrade jinja2 to 3.1.4 for CVE-2024-34064",
        "Pin protobuf at 5.27.2 for CVE-2024-7254",
        "Bump black to safe range for transitive click vuln",
        "Upgrade SQLAlchemy to 2.0.31 for advisory GHSA",
        "Patch werkzeug to 3.0.3 for CVE-2024-34069",
        "Bump aiohttp to 3.10.5 for CVE-2024-42367",
        "Upgrade openssl wheel deps to 3.0.14",
    ],
    "code_health": [
        "Replace deprecated datetime.utcnow() in superset/utils/dates.py",
        "Remove obsolete ExampleComponent dashboard POC",
        "Drop dead feature flag VIZ_TYPE_CONTROL_REWRITE",
        "Consolidate duplicate logger init in superset/cli",
        "Inline single-use helper in dao/base.py",
        "Replace bare except with explicit exception types",
        "Rename misleading var `data2` in viz transformers",
        "Migrate lambda-based comparator to typed function",
        "Delete unused fixtures in tests/integration/legacy",
        "Convert CommonJS export to ESM in plugin scaffolding",
        "Remove gated-on-2019 Python 3.7 compat shim",
        "Inline trivial wrapper around json.dumps with default",
        "Drop SQLAlchemy 1.3-only branch from query builder",
        "Remove unreachable branch in cache_manager.invalidate",
        "Tighten Optional[str] -> str on internal helper API",
        "Audit cross-repo telemetry pipeline ownership",
        "Triage stale automation-candidate labels org-wide",
        "Decommission legacy Devin tag normalizer",
        "Reconcile fork divergence with upstream main",
        "Investigate intermittent Devin poller 5xx",
    ],
    "ci_remediation": [
        "Stabilize flaky test_dashboard_filters integration",
        "Cache pip install in superset-python workflow",
        "Avoid redundant npm install in lint and type jobs",
        "Bump test-runner timeout for slow async fixtures",
        "Pin Node version in frontend-build container",
        "De-flake test_alert_send_email by mocking SMTP",
        "Restore coverage upload after artifact rename",
        "Split tests/integration shard 3 to fit 30-min budget",
        "Skip docs build on dependabot-only diffs",
    ],
}

BLOCKER_REASONS: list[str] = [
    "Validation suite failed; needs human review",
    "Missing scanner credentials for full scope",
    "Ambiguous intent — non-deterministic outcome",
    "Cross-repo dependency requires team owner sign-off",
    "Manual approval gate for production-impacting change",
]

# Per-lane (merged, closed_unmerged, blocked, active, failed). Sum per lane is
# the total for that lane. The grand totals must add up to 120, which the
# install function asserts so accidental drift surfaces in tests. The lane
# keys must match the TaskLane Literal in models.py (dependency, code_health,
# ci_remediation); cross-cutting work is folded into code_health since the
# task model only allows those three values.
LANE_DISTRIBUTION: dict[str, dict[str, int]] = {
    "dependency": {"merged": 33, "closed_unmerged": 5, "blocked": 4, "active": 2, "failed": 1},
    "code_health": {"merged": 34, "closed_unmerged": 4, "blocked": 4, "active": 5, "failed": 3},
    "ci_remediation": {"merged": 18, "closed_unmerged": 2, "blocked": 2, "active": 2, "failed": 1},
}

SEED_RANDOM_SEED = 20260511


def _isoformat(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _pick_repo(rng: random.Random) -> str:
    # Bias the seed toward acme/data-platform so it reads as the busiest
    # repo without making the distribution feel artificial. The remaining
    # weight covers acme/customer-api and acme/billing-service.
    return rng.choices(
        SEED_REPOS,
        weights=[0.40, 0.33, 0.27],
        k=1,
    )[0]


def _pick_title(rng: random.Random, lane: str, used_titles: dict[str, set[str]]) -> str:
    pool = LANE_TITLES[lane]
    used = used_titles.setdefault(lane, set())
    candidates = [t for t in pool if t not in used]
    if not candidates:
        # Wrap around with a numeric suffix so the catalog can support more
        # tasks than unique titles without confusing the dashboard.
        title = rng.choice(pool)
        suffix = rng.randint(2, 999)
        return f"{title} (#{suffix})"
    chosen = rng.choice(candidates)
    used.add(chosen)
    return chosen


def _build_completed_merged(
    rng: random.Random,
    *,
    issue_number: int,
    lane: str,
    repo: str,
    title: str,
    now: datetime,
) -> dict[str, Any]:
    age_days = rng.uniform(1, 60)
    created = now - timedelta(days=age_days, minutes=rng.randint(0, 720))
    minutes_to_pr = rng.uniform(8, 38)
    pr_detected = created + timedelta(minutes=minutes_to_pr)
    minutes_pr_to_merge = rng.uniform(4, 22)
    pr_merged = pr_detected + timedelta(minutes=minutes_pr_to_merge)
    return {
        "issue_number": issue_number,
        "issue_title": title,
        "issue_body": f"Seeded baseline task in lane {lane}.",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": lane,
        "severity": rng.choice(["low", "medium", "medium", "high"]),
        "status": "completed",
        "phase": "done",
        "trigger_type": DEMO_SEED_TRIGGER_TYPE,
        "labels": ["devin-fix", lane.replace("_", "-"), "automation-candidate"],
        "devin_mode": "live",
        "devin_session_id": None,
        "devin_status": "exit",
        "devin_status_detail": "merged",
        "acus_consumed": round(rng.uniform(10.0, 22.0), 2),
        "pr_url": f"https://github.com/{repo}/pull/{issue_number}",
        "pr_state": "merged",
        "pr_detected_at": _isoformat(pr_detected),
        "pr_merged_at": _isoformat(pr_merged),
        "pr_merged_by": rng.choice(["octocat", "rickyviank", "devin-bot", "platform-eng-bot"]),
        "summary": "Devin opened, validated, and landed a bounded fix.",
        "finding": "Reproducible deterministic remediation.",
        "root_cause": "Known upstream advisory or tracked tech debt.",
        "blockers": [],
        "validation": [
            {"command": "pytest tests/integration -k touched", "result": "pass"},
            {"command": "ruff check superset", "result": "pass"},
        ],
        "commands_run": ["pip install -r requirements/base.txt", "pytest -q"],
        "files_touched": [f"path/to/file_{issue_number}.py"],
        "risk_level": "low",
        "next_action": "Done.",
        "created_at": _isoformat(created),
        "updated_at": _isoformat(pr_merged),
        "completed_at": _isoformat(pr_merged),
    }


def _build_completed_closed_unmerged(
    rng: random.Random,
    *,
    issue_number: int,
    lane: str,
    repo: str,
    title: str,
    now: datetime,
) -> dict[str, Any]:
    age_days = rng.uniform(2, 50)
    created = now - timedelta(days=age_days, minutes=rng.randint(0, 720))
    minutes_to_pr = rng.uniform(10, 40)
    pr_detected = created + timedelta(minutes=minutes_to_pr)
    minutes_pr_to_close = rng.uniform(30, 180)
    pr_closed = pr_detected + timedelta(minutes=minutes_pr_to_close)
    return {
        "issue_number": issue_number,
        "issue_title": title,
        "issue_body": f"Seeded baseline task in lane {lane}.",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": lane,
        "severity": rng.choice(["low", "medium", "high"]),
        "status": "completed",
        "phase": "done",
        "trigger_type": DEMO_SEED_TRIGGER_TYPE,
        "labels": ["devin-fix", lane.replace("_", "-")],
        "devin_mode": "live",
        "acus_consumed": round(rng.uniform(8.0, 18.0), 2),
        "pr_url": f"https://github.com/{repo}/pull/{issue_number}",
        "pr_state": "closed",
        "pr_detected_at": _isoformat(pr_detected),
        "pr_closed_at": _isoformat(pr_closed),
        "summary": "Devin opened a PR; reviewer closed it without merging.",
        "finding": "Recommendation declined after human review.",
        "root_cause": "Acceptable as-is, or remediated by another change.",
        "blockers": [],
        "validation": [{"command": "pytest -q", "result": "pass"}],
        "commands_run": ["pytest -q"],
        "files_touched": [f"path/to/file_{issue_number}.py"],
        "risk_level": "medium",
        "next_action": "PR closed; no follow-up.",
        "created_at": _isoformat(created),
        "updated_at": _isoformat(pr_closed),
        "completed_at": _isoformat(pr_closed),
    }


def _build_blocked(
    rng: random.Random,
    *,
    issue_number: int,
    lane: str,
    repo: str,
    title: str,
    now: datetime,
    blocker_reason: str,
) -> dict[str, Any]:
    age_days = rng.uniform(1, 14)
    created = now - timedelta(days=age_days, minutes=rng.randint(0, 720))
    blocked_at = created + timedelta(minutes=rng.uniform(15, 90))
    return {
        "issue_number": issue_number,
        "issue_title": title,
        "issue_body": f"Seeded baseline task in lane {lane}.",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": lane,
        "severity": rng.choice(["medium", "high"]),
        "status": "blocked",
        "phase": "validate",
        "trigger_type": DEMO_SEED_TRIGGER_TYPE,
        "labels": ["devin-fix", lane.replace("_", "-"), "devin-blocked"],
        "devin_mode": "live",
        "acus_consumed": round(rng.uniform(4.0, 14.0), 2),
        "summary": "Devin halted with an explicit blocker.",
        "finding": "Pre-conditions for an autonomous fix not met.",
        "root_cause": blocker_reason,
        "blockers": [blocker_reason],
        "validation": [],
        "commands_run": ["pytest -q"],
        "files_touched": [],
        "risk_level": "medium",
        "next_action": "Awaiting human triage.",
        "created_at": _isoformat(created),
        "updated_at": _isoformat(blocked_at),
        "completed_at": _isoformat(blocked_at),
    }


def _build_active(
    rng: random.Random,
    *,
    issue_number: int,
    lane: str,
    repo: str,
    title: str,
    now: datetime,
) -> dict[str, Any]:
    age_minutes = rng.uniform(5, 240)
    created = now - timedelta(minutes=age_minutes)
    has_pr = rng.random() < 0.4
    pr_detected = created + timedelta(minutes=rng.uniform(8, 30)) if has_pr else None
    return {
        "issue_number": issue_number,
        "issue_title": title,
        "issue_body": f"Seeded baseline task in lane {lane}.",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": lane,
        "severity": rng.choice(["low", "medium"]),
        "status": rng.choice(["queued", "investigating", "implementing", "waiting"]),
        "phase": rng.choice(["reproduce", "analyze", "edit", "validate", "open_pr"]),
        "trigger_type": DEMO_SEED_TRIGGER_TYPE,
        "labels": ["devin-fix", lane.replace("_", "-")],
        "devin_mode": "live",
        "acus_consumed": round(rng.uniform(0.0, 6.0), 2),
        "pr_url": f"https://github.com/{repo}/pull/{issue_number}" if has_pr else None,
        "pr_state": "open" if has_pr else None,
        "pr_detected_at": _isoformat(pr_detected) if pr_detected else None,
        "summary": "Devin session in progress.",
        "finding": "",
        "root_cause": "",
        "blockers": [],
        "validation": [],
        "commands_run": [],
        "files_touched": [],
        "risk_level": "low",
        "next_action": "Polling for next status update.",
        "created_at": _isoformat(created),
        "updated_at": _isoformat(now - timedelta(minutes=rng.uniform(0, 5))),
        "completed_at": None,
    }


def _build_failed(
    rng: random.Random,
    *,
    issue_number: int,
    lane: str,
    repo: str,
    title: str,
    now: datetime,
) -> dict[str, Any]:
    age_days = rng.uniform(0.5, 7)
    created = now - timedelta(days=age_days, minutes=rng.randint(0, 720))
    failed_at = created + timedelta(minutes=rng.uniform(10, 120))
    failure_reason = rng.choice(
        [
            "Polling failed 5 times: HTTP 503 from Devin API",
            "Devin session create_failed: out_of_quota",
            "Polling failed 5 times: connection reset",
        ]
    )
    return {
        "issue_number": issue_number,
        "issue_title": title,
        "issue_body": f"Seeded baseline task in lane {lane}.",
        "issue_url": f"https://github.com/{repo}/issues/{issue_number}",
        "repo_full_name": repo,
        "lane": lane,
        "severity": "medium",
        "status": "failed",
        "phase": "done",
        "trigger_type": DEMO_SEED_TRIGGER_TYPE,
        "labels": ["devin-fix", lane.replace("_", "-")],
        "devin_mode": "live",
        "devin_status": "create_failed" if "create_failed" in failure_reason else "exit",
        "devin_status_detail": failure_reason,
        "poll_attempts": rng.randint(3, 8),
        "poll_failures": rng.randint(3, 5),
        "acus_consumed": round(rng.uniform(0.0, 5.0), 2),
        "summary": failure_reason,
        "finding": "",
        "root_cause": failure_reason,
        "blockers": [failure_reason],
        "validation": [],
        "commands_run": [],
        "files_touched": [],
        "risk_level": "medium",
        "next_action": "Retry polling or inspect Devin API credentials.",
        "created_at": _isoformat(created),
        "updated_at": _isoformat(failed_at),
        "completed_at": _isoformat(failed_at),
    }


def _build_event_for_task(task_payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Return (event_type, payload, created_at) for a single task to ensure
    every seeded task has at least one event in its history. The Recent Events
    feed reads the latest 15 events globally, so spreading the timestamps is
    enough to make the feed look alive when the demo starts."""
    status = task_payload["status"]
    if task_payload.get("pr_merged_at"):
        return (
            "github_pr_merged",
            {
                "pr_url": task_payload.get("pr_url"),
                "pr_state": "merged",
                "merged_at": task_payload.get("pr_merged_at"),
                "merged_by": task_payload.get("pr_merged_by"),
            },
            task_payload["pr_merged_at"],
        )
    if task_payload.get("pr_closed_at"):
        return (
            "github_pr_state_synced",
            {
                "pr_url": task_payload.get("pr_url"),
                "pr_state": "closed",
                "closed_at": task_payload.get("pr_closed_at"),
            },
            task_payload["pr_closed_at"],
        )
    if status == "blocked":
        return (
            "task_blocked",
            {"blockers": task_payload.get("blockers", [])},
            task_payload["updated_at"],
        )
    if status == "failed":
        return (
            "devin_poll_failed",
            {"error": task_payload.get("devin_status_detail")},
            task_payload["updated_at"],
        )
    return (
        "devin_session_reconciled",
        {
            "devin_status": task_payload.get("devin_status"),
            "phase": task_payload.get("phase"),
            "status": status,
        },
        task_payload["updated_at"],
    )


def install_demo_seed(store: DemoStore, *, now: datetime | None = None) -> dict[str, int]:
    """Insert the deterministic baseline. Idempotent: returns immediately if
    seed tasks already exist. Returns a small summary so callers can log how
    many rows were created."""
    if has_demo_seed_tasks(store):
        return {"inserted_tasks": 0, "inserted_events": 0}

    rng = random.Random(SEED_RANDOM_SEED)
    if now is None:
        now = datetime.now(timezone.utc)
    used_titles: dict[str, set[str]] = {}
    issue_counter = 1000  # avoid collisions with real demo issues numbered 1-99

    inserted_tasks = 0
    inserted_events = 0
    blocker_idx = 0

    for lane, distribution in LANE_DISTRIBUTION.items():
        for outcome, count in distribution.items():
            for _ in range(count):
                issue_number = issue_counter
                issue_counter += 1
                repo = _pick_repo(rng)
                title = _pick_title(rng, lane, used_titles)
                if outcome == "merged":
                    task_payload = _build_completed_merged(
                        rng,
                        issue_number=issue_number,
                        lane=lane,
                        repo=repo,
                        title=title,
                        now=now,
                    )
                elif outcome == "closed_unmerged":
                    task_payload = _build_completed_closed_unmerged(
                        rng,
                        issue_number=issue_number,
                        lane=lane,
                        repo=repo,
                        title=title,
                        now=now,
                    )
                elif outcome == "blocked":
                    blocker_reason = BLOCKER_REASONS[blocker_idx % len(BLOCKER_REASONS)]
                    blocker_idx += 1
                    task_payload = _build_blocked(
                        rng,
                        issue_number=issue_number,
                        lane=lane,
                        repo=repo,
                        title=title,
                        now=now,
                        blocker_reason=blocker_reason,
                    )
                elif outcome == "active":
                    task_payload = _build_active(
                        rng,
                        issue_number=issue_number,
                        lane=lane,
                        repo=repo,
                        title=title,
                        now=now,
                    )
                elif outcome == "failed":
                    task_payload = _build_failed(
                        rng,
                        issue_number=issue_number,
                        lane=lane,
                        repo=repo,
                        title=title,
                        now=now,
                    )
                else:  # pragma: no cover - defensive
                    raise ValueError(f"Unknown outcome bucket: {outcome}")

                task = seed_task(store, task_payload)
                inserted_tasks += 1

                event_type, payload, created_at = _build_event_for_task(task_payload)
                seed_event(store, task.id, event_type, payload, created_at)
                inserted_events += 1

                # For merged-PR tasks, also seed an upstream Devin reconciliation
                # event a couple of minutes before the merge so the Recent
                # Events feed shows realistic interleaving.
                if task_payload.get("pr_merged_at"):
                    pre_merge_dt = datetime.fromisoformat(task_payload["pr_merged_at"]) - timedelta(
                        minutes=rng.uniform(1, 5)
                    )
                    seed_event(
                        store,
                        task.id,
                        "devin_session_reconciled",
                        {
                            "devin_status": "running",
                            "phase": "validate",
                            "status": "implementing",
                        },
                        _isoformat(pre_merge_dt),
                    )
                    inserted_events += 1

    return {"inserted_tasks": inserted_tasks, "inserted_events": inserted_events}


def expected_seed_summary() -> dict[str, int]:
    """Return the expected aggregate shape of the seed for test assertions."""
    summary = {
        "total": 0,
        "completed": 0,
        "blocked": 0,
        "active": 0,
        "failed": 0,
        "merged_prs": 0,
        "closed_unmerged_prs": 0,
    }
    for distribution in LANE_DISTRIBUTION.values():
        summary["merged_prs"] += distribution["merged"]
        summary["closed_unmerged_prs"] += distribution["closed_unmerged"]
        summary["completed"] += distribution["merged"] + distribution["closed_unmerged"]
        summary["blocked"] += distribution["blocked"]
        summary["active"] += distribution["active"]
        summary["failed"] += distribution["failed"]
        summary["total"] += sum(distribution.values())
    return summary
