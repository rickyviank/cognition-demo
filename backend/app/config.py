from __future__ import annotations

import os
import urllib.parse


DEVIN_BASE_URL = "https://api.devin.ai"
GITHUB_API_BASE_URL = "https://api.github.com"

DEFAULT_GITHUB_REPO_URL = "https://github.com/rickyviank/superset.git"

GITHUB_TRIGGER_LABEL = "devin-fix"
GITHUB_REQUIRE_TRIGGER_LABEL = True
GITHUB_WEBHOOK_STRICT_REPO = True
GITHUB_PICKER_ORG = ""
GITHUB_WEBHOOK_SECRET = ""
DEMO_ALLOWED_REPOS: tuple[str, ...] = ()

DEVIN_POLLER_ENABLED = True
DEVIN_POLL_INTERVAL_SECONDS = 20
DEVIN_MAX_POLL_FAILURES = 5
DEVIN_SUPERSET_SCHEDULE_CRON = "0 9 * * 1-5"


def github_repo_url_from_env() -> str:
    return (os.getenv("GITHUB_REPO_URL") or "").strip() or DEFAULT_GITHUB_REPO_URL


def parse_github_repo_url(repo_url: str) -> tuple[str, str]:
    raw = repo_url.strip()
    path = raw
    if "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        path = parsed.path
    elif ":" in raw and not raw.startswith("/"):
        _host, path = raw.split(":", 1)

    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        raise ValueError(f"Invalid GITHUB_REPO_URL: {repo_url}")
    return parts[-2], parts[-1]


def github_repo_from_env() -> tuple[str, str]:
    return parse_github_repo_url(github_repo_url_from_env())
