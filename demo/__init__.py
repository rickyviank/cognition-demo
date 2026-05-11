"""Demo-only scaffolding: deterministic baseline seed, Superset issue catalog,
demo HTTP routes, and seed-only persistence helpers.

The runtime FastAPI app in ``backend/app`` only imports the small surface
re-exported below, so the rest of the demo package can change shape without
touching the controller code.
"""

from .constants import DEMO_SEED_TRIGGER_TYPE
from .observability_seed import (
    LANE_DISTRIBUTION,
    SEED_REPOS,
    expected_seed_summary,
    install_demo_seed,
)
from .routes import register_demo_routes
from .store_seed import has_demo_seed_tasks, seed_event, seed_task
from .superset_issue_catalog import SUPERSET_ISSUE_SEEDS, SupersetIssueSeed


__all__ = [
    "DEMO_SEED_TRIGGER_TYPE",
    "LANE_DISTRIBUTION",
    "SEED_REPOS",
    "SUPERSET_ISSUE_SEEDS",
    "SupersetIssueSeed",
    "expected_seed_summary",
    "has_demo_seed_tasks",
    "install_demo_seed",
    "register_demo_routes",
    "seed_event",
    "seed_task",
]
