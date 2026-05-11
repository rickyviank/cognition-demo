from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SupersetIssueSeed:
    title: str
    labels: list[str]
    body: str
    noise: bool = False


SUPERSET_ISSUE_SEEDS = [
    SupersetIssueSeed(
        title="Remediate backend dependency finding: verify Flask-CORS 6.x pin and lockfile alignment",
        labels=["automation-candidate", "devin-fix", "dependency", "python", "safe-autofix"],
        body="""## Problem

A backend dependency scan should verify that the Flask-CORS 6.x remediation is consistently represented across Superset dependency manifests and compiled requirements.

## Why This Matters

Dependency findings are recurring security toil. The useful automation outcome is a bounded PR that either updates the affected dependency surface or records why the fork is already safe.

## In Scope

- Inspect `pyproject.toml`, `requirements/base.in`, `requirements/base.txt`, and related constraint files.
- If the dependency is below the safe range, update only the required backend manifests and compiled requirement output.
- If the fork is already safe, open a documentation-only PR with scanner evidence and no dependency churn.

## Out Of Scope

- Broad Python dependency refreshes.
- Runtime behavior changes.
- Unrelated formatting or lockfile rewrites.

## Reproduction

- Run `python -m pip install pip-audit`
- Run `pip-audit -r requirements/base.txt`
- Confirm whether `flask-cors` is reported and whether compiled requirements match the manifest policy.

## Acceptance Criteria

- The Flask-CORS finding is either removed or explicitly documented as already remediated.
- Backend dependency files remain internally consistent.
- Targeted validation completes or the blocker is explicit.

## Validation Commands

- `pip-audit -r requirements/base.txt`
- `python -m compileall superset`

## Expected PR Notes

- Current package version and target/safe range.
- Files changed.
- Scanner output or blocker evidence.
""",
    ),
    SupersetIssueSeed(
        title="Fix frontend repo-health debt: remove obsolete ExampleComponent dashboard POC",
        labels=["automation-candidate", "devin-fix", "code-health", "frontend"],
        body="""## Problem

`superset-frontend/src/visualizations/dashboardComponents/ExampleComponent/` is marked as a POC-only component that can be removed after approval.

## Why This Matters

This is deterministic frontend code-health debt: a bounded removal with clear ownership and low product ambiguity.

## In Scope

- Inspect references to `ExampleComponent`.
- Remove the component only if it is not used by production dashboard code.
- If references remain, produce a minimal PR that documents the blocking references and adds a safe follow-up path.

## Out Of Scope

- Visual redesign.
- Dashboard behavior changes.
- Broad frontend cleanup.

## Reproduction

- Search for `ExampleComponent` under `superset-frontend/src`.
- Run the relevant frontend lint/type checks for the touched path.

## Acceptance Criteria

- Obsolete POC code is removed, or a precise blocker report is produced.
- No production dashboard component references are broken.
- Frontend validation for the touched path passes.

## Validation Commands

- `cd superset-frontend && npm run lint -- src/visualizations/dashboardComponents/ExampleComponent`
- `cd superset-frontend && npm run type`

## Expected PR Notes

- Exact references removed or preserved.
- Files touched.
- Whether the change is behavior-preserving.
""",
    ),
    SupersetIssueSeed(
        title="Repair frontend CI inefficiency: avoid redundant npm install in lint and type jobs",
        labels=["automation-candidate", "devin-fix", "ci-remediation"],
        body="""## Problem

The frontend CI workflow builds a Docker image with frontend dependencies, then the `lint-frontend` job runs `npm i` before lint and the `tsc` step runs `npm i` again before type checking.

## Why This Matters

Repeated package installs increase CI duration and add avoidable network failure points in a merge-critical lane.

## In Scope

- Inspect `.github/workflows/superset-frontend.yml`.
- Determine whether the Docker image already contains the required dependency state for lint and type validation.
- Remove redundant install steps only if validation still runs in the intended environment.

## Out Of Scope

- Rewriting the full frontend CI workflow.
- Changing test sharding.
- Disabling lint, type, or coverage checks.

## Reproduction

- Inspect the `frontend-build` image target and the `lint-frontend` job.
- Compare command behavior with and without redundant `npm i` calls.

## Acceptance Criteria

- The lint/type CI lane avoids redundant installs or documents why they are required.
- Lint and type validation commands remain present.
- The PR includes CI impact and rollback notes.

## Validation Commands

- `docker buildx build --target superset-node-ci .`
- `docker run --rm <tag> bash -c "npm run lint && npm run plugins:build && npm run type"`

## Expected PR Notes

- Root cause of redundant work.
- CI commands changed.
- Validation evidence or blocker details.
""",
    ),
    SupersetIssueSeed(
        title="Remediate frontend dependency finding: bump axios to safe range and audit lockfile",
        labels=["automation-candidate", "devin-fix", "dependency", "frontend", "safe-autofix"],
        body="""## Problem

A frontend supply-chain scan should verify that `axios` in `superset-frontend` is on the safe range and that the lockfile is consistent with the manifest. The intent is a bounded PR that either bumps `axios` (and adjusts trivial usages if needed) or documents that the fork is already safe.

## Why This Matters

Frontend dependency findings are recurring security toil. The useful automation outcome is a small, reviewable PR with scanner evidence, not a broad refresh.

## In Scope

- Inspect `superset-frontend/package.json` and `superset-frontend/package-lock.json` (or `yarn.lock` if used).
- If `axios` is below the safe range, perform the smallest version bump that clears the finding.
- If a transitive copy is the offender, prefer a parent-package upgrade; only use `overrides`/`resolutions` when a parent upgrade is not viable, and document why.
- Adjust call sites only if the bump introduces a breaking change touched by Superset code.

## Out Of Scope

- Broad frontend dependency refresh.
- Behavior or visual changes.
- Refactors unrelated to the bump.

## Reproduction

- `cd superset-frontend && npm ci`
- `cd superset-frontend && npm audit --omit=dev`
- Confirm whether `axios` is reported and whether the lockfile pins match the manifest.

## Acceptance Criteria

- The `axios` finding is removed, or the PR documents that the fork is already safe with scanner evidence.
- `superset-frontend/package-lock.json` is internally consistent with `package.json`.
- Lint and type validation pass for files touched by the bump.
- The PR includes a clear rollback note.

## Validation Commands

- `cd superset-frontend && npm ci`
- `cd superset-frontend && npm audit --omit=dev`
- `cd superset-frontend && npm run lint`
- `cd superset-frontend && npm run type`

## Expected PR Notes

- Old version → new version of `axios` and any transitive parent that was bumped.
- Whether an `overrides`/`resolutions` block was needed and why.
- Validation evidence (scanner output before/after, lint/type results).
- Rollback plan.
""",
    ),
    SupersetIssueSeed(
        title="Fix Python repo-health: replace deprecated datetime.utcnow() in superset/utils/dates.py",
        labels=["automation-candidate", "devin-fix", "code-health", "python"],
        body="""## Problem

`datetime.utcnow()` is deprecated in Python 3.12+ and emits a `DeprecationWarning`. Direct usages inside `superset/utils/dates.py` (and any thin internal helpers it owns) should be migrated to `datetime.now(timezone.utc)` so the file is forward-compatible and lint-clean.

## Why This Matters

Deterministic code-health debt: bounded, easy to validate, blocks future Python upgrades. Exactly the kind of repetitive maintenance work that should be automated away from senior engineers.

## In Scope

- Restrict edits to `superset/utils/dates.py` and any **strictly local** helper imports it owns.
- Replace `datetime.utcnow()` with `datetime.now(timezone.utc)`.
- Update internal type hints / imports as required (`from datetime import timezone`).
- If a callable returns a *naive* datetime today and tests rely on naive datetimes, preserve naivety with `.replace(tzinfo=None)` and call this out in the PR.

## Out Of Scope

- Refactoring callers in other modules.
- Broad timezone-correctness audit across the project.
- Renaming public functions or changing their signatures.

## Reproduction

- `rg "datetime\\.utcnow\\(" superset/utils/dates.py`
- `python -W error::DeprecationWarning -m pytest tests/unit_tests/utils/test_dates.py -q`

## Acceptance Criteria

- No `datetime.utcnow()` calls remain in `superset/utils/dates.py`.
- Existing unit tests for the touched path pass.
- The PR explicitly states whether the change is behavior-preserving.
- No public function signatures changed.

## Validation Commands

- `rg "datetime\\.utcnow\\(" superset/utils/dates.py`
- `python -m pytest tests/unit_tests/utils/test_dates.py -q`
- `ruff check superset/utils/dates.py`
- `mypy superset/utils/dates.py`

## Expected PR Notes

- Exact lines changed.
- Whether any caller-visible behavior changed (expected: none).
- Validation evidence (test output, lint output).
- Note on naive-vs-aware datetime handling.
""",
    ),
    SupersetIssueSeed(
        title="Repair backend CI inefficiency: enable pip cache in superset-python workflow",
        labels=["automation-candidate", "devin-fix", "ci-remediation"],
        body="""## Problem

The Python CI lane re-installs Python dependencies from scratch on every run because `actions/setup-python` is configured without `cache: pip` (or an equivalent `actions/cache` step keyed on the requirements files). This adds avoidable minutes and network failure points to a merge-critical lane.

## Why This Matters

Repeated cold installs increase CI duration and contribute to flaky network failures. A small, bounded change to the workflow file removes the toil with low risk.

## In Scope

- Inspect `.github/workflows/superset-python.yml` (or whichever workflow runs backend lint/test).
- Add `cache: 'pip'` and `cache-dependency-path` (pointing at `requirements/*.txt` and/or `pyproject.toml`) to the existing `actions/setup-python` step.
- If the workflow uses a matrix, ensure caching works per-matrix-entry (Python version in the cache key).
- Do not change Python versions, dependency pins, or job topology.

## Out Of Scope

- Rewriting the Python CI workflow.
- Changing test sharding, coverage configuration, or required checks.
- Switching package managers (pip → uv/poetry/etc.).

## Reproduction

- Inspect the relevant workflow file and confirm no pip caching is configured.
- Compare two recent CI runs: time spent in the "Install dependencies" step.

## Acceptance Criteria

- Pip caching is enabled in the targeted workflow with a stable cache key derived from the lock/requirements files.
- Lint, type, and unit-test steps remain present and unchanged in their commands.
- CI still passes; the "Install dependencies" step shows a cache hit on the second run.
- The PR includes before/after timing evidence and a rollback note.

## Validation Commands

- `cat .github/workflows/superset-python.yml`
- A second push to the PR branch to confirm the install step reports `cache hit`.

## Expected PR Notes

- Workflow file changed and the exact diff lines.
- Cache key strategy and dependency-path configuration.
- Timing evidence (e.g., install step went from N minutes → M minutes on cache hit).
- Rollback note (revert the YAML diff).
""",
    ),
    SupersetIssueSeed(
        title="Fix Python test code health: replace deprecated datetime.utcnow() in report execute_test",
        labels=["automation-candidate", "devin-fix", "code-health", "python"],
        body="""## Problem

`tests/unit_tests/commands/report/execute_test.py` still constructs report state with `datetime.utcnow()` in many places. `datetime.utcnow()` is deprecated in Python 3.12+ and emits a `DeprecationWarning`. Test code is the lowest-risk surface to migrate first.

## Why This Matters

Deterministic test-only code-health debt: bounded edits, easy to validate, blocks future Python upgrades. Exactly the kind of repetitive maintenance work that should not be on a senior engineer's plate.

## In Scope

- Restrict edits to `tests/unit_tests/commands/report/execute_test.py`.
- Replace `datetime.utcnow()` call sites with `datetime.now(timezone.utc)`.
- Add `from datetime import timezone` if it is not already imported in the file.
- If a call site needs a *naive* datetime to keep an existing assertion stable, preserve naivety with `.replace(tzinfo=None)` and call this out in the PR.

## Out Of Scope

- Production code under `superset/`.
- Any other test file.
- Behavior changes inside report state machines.

## Reproduction

- `rg "datetime\\.utcnow\\(" tests/unit_tests/commands/report/execute_test.py`
- `python -W error::DeprecationWarning -m pytest tests/unit_tests/commands/report/execute_test.py -q`

## Acceptance Criteria

- No `datetime.utcnow()` calls remain in `tests/unit_tests/commands/report/execute_test.py`.
- The targeted test module passes locally without raising `DeprecationWarning`.
- The PR explicitly states whether any naive-vs-aware datetime decision was made.
- No other files are touched.

## Validation Commands

- `rg "datetime\\.utcnow\\(" tests/unit_tests/commands/report/execute_test.py`
- `python -m pytest tests/unit_tests/commands/report/execute_test.py -q`
- `ruff check tests/unit_tests/commands/report/execute_test.py`

## Expected PR Notes

- Number of call sites migrated.
- Any call sites where naivety was preserved and why.
- Validation evidence (pytest output, ruff output).
""",
    ),
    SupersetIssueSeed(
        title="Fix Python test debt: unblock theme API DELETE tests in tests/integration_tests/themes/api_tests.py",
        labels=["automation-candidate", "devin-fix", "code-health", "python"],
        body="""## Problem

`tests/integration_tests/themes/api_tests.py` skips two tests with the reason "DELETE endpoint not properly registered due to route method exclusion":

- `test_delete_theme`
- `test_delete_theme_not_found`

Either the route registration should be repaired so the tests pass, or the bare `pytest.mark.skip` should be replaced with a precise blocker report so this debt stops being silent.

## Why This Matters

Long-lived `pytest.mark.skip` decorators erode trust in the test suite. The bounded automation outcome is either a small PR that re-enables the tests, or a documented blocker that names the exact route registration line that prevents it.

## In Scope

- Inspect `superset/themes/api.py` (or wherever the Theme REST API view is defined) for `method_excluded` / `exclude_route_methods` / `class_permission_name` configuration that drops `DELETE`.
- If `DELETE` can be safely re-enabled without behavior change, remove the exclusion and unskip both tests.
- If the exclusion is intentional (security or design), do not change the route. Instead, replace the bare skip with `pytest.mark.skip(reason=<precise reason with file:line>)` that names the exclusion line, and open the PR as a documentation-only change.
- Run only the touched test module.

## Out Of Scope

- Any other endpoint method exclusion.
- Bulk theme delete behavior (already covered by `test_delete_bulk_themes`).
- Refactoring the Theme model.

## Reproduction

- `rg "exclude_route_methods|method_permission_name|class_permission_name" superset/themes`
- `pytest tests/integration_tests/themes/api_tests.py::TestThemeApi::test_delete_theme -q`

## Acceptance Criteria

- Either both DELETE tests pass and the `pytest.mark.skip` is removed, OR the skip reason names the exact route exclusion line that prevents it.
- No other test in `api_tests.py` is touched.
- The PR clearly states which path was taken (fix vs documented blocker).

## Validation Commands

- `pytest tests/integration_tests/themes/api_tests.py -q`
- `ruff check tests/integration_tests/themes/api_tests.py`

## Expected PR Notes

- Path taken: enable route or document blocker.
- Files touched.
- Validation evidence.
""",
    ),
    SupersetIssueSeed(
        title="Remediate backend dependency finding: confirm Werkzeug upper bound matches Flask 3 compatibility",
        labels=["automation-candidate", "devin-fix", "dependency", "python", "safe-autofix"],
        body="""## Problem

Flask 3.x requires a Werkzeug version inside a known-compatible band. Superset's compiled `requirements/base.txt` and `pyproject.toml` need to consistently express that bound so that pip resolution and security scanners agree.

## Why This Matters

Dependency-pin drift between manifest and lockfile is a recurring source of false-positive scanner noise and surprise upgrades. The useful automation outcome is a bounded PR that either tightens the pin or records that the fork is already aligned.

## In Scope

- Inspect `pyproject.toml`, `requirements/base.in`, and `requirements/base.txt`.
- If the Werkzeug pin is missing, broader than Flask supports, or out of sync with the compiled lockfile, perform the smallest change that aligns them.
- If the fork is already aligned, open a documentation-only PR with scanner evidence and no dependency churn.

## Out Of Scope

- Broad Python dependency refresh.
- Flask major version bump.
- Runtime behavior changes in WSGI handlers.

## Reproduction

- `python -m pip install pip-audit`
- `pip-audit -r requirements/base.txt`
- `python -c "import flask, werkzeug; print(flask.__version__, werkzeug.__version__)"`

## Acceptance Criteria

- The Werkzeug pin in `pyproject.toml` and the compiled `requirements/base.txt` agree on a single supported range.
- `pip-audit` reports no Werkzeug finding, or the PR documents that the fork is already safe.
- `python -m compileall superset` succeeds.
- Backend dependency files remain internally consistent.

## Validation Commands

- `pip-audit -r requirements/base.txt`
- `python -m compileall superset`

## Expected PR Notes

- Current Werkzeug pin and target range.
- Files changed.
- Scanner evidence (before / after).
- Rollback plan.
""",
    ),
    SupersetIssueSeed(
        title="Remediate frontend dependency finding: bump node-fetch to safe range and audit lockfile",
        labels=["automation-candidate", "devin-fix", "dependency", "frontend", "safe-autofix"],
        body="""## Problem

A frontend supply-chain scan should verify that `node-fetch` resolved transitively under `superset-frontend` is on the safe range and that the lockfile is consistent with the manifest. Older `node-fetch` 2.x copies have been a recurring source of npm audit findings.

## Why This Matters

Frontend dependency findings recur and should be cleared with bounded, reviewable PRs rather than ad-hoc developer interrupts.

## In Scope

- Inspect `superset-frontend/package.json` and `superset-frontend/package-lock.json` for `node-fetch` direct or transitive copies.
- If `node-fetch` is below the safe range, prefer bumping the parent package that owns the transitive dependency.
- Only use `overrides` in `package.json` when no parent upgrade is viable, and document why.
- Adjust call sites only if the bump introduces a breaking change touched by Superset code.

## Out Of Scope

- Broad frontend dependency refresh.
- Behavior or visual changes.
- Refactors unrelated to the bump.

## Reproduction

- `cd superset-frontend && npm ci`
- `cd superset-frontend && npm audit --omit=dev`
- Confirm whether `node-fetch` is reported and whether the lockfile pins match the manifest.

## Acceptance Criteria

- The `node-fetch` finding is removed, or the PR documents that the fork is already safe with scanner evidence.
- `superset-frontend/package-lock.json` is internally consistent with `package.json`.
- Lint and type validation pass for files touched by the bump.
- The PR includes a rollback note.

## Validation Commands

- `cd superset-frontend && npm ci`
- `cd superset-frontend && npm audit --omit=dev`
- `cd superset-frontend && npm run lint`
- `cd superset-frontend && npm run type`

## Expected PR Notes

- Old → new version of `node-fetch` and any transitive parent that was bumped.
- Whether an `overrides` block was used and why.
- Validation evidence (scanner output before / after).
- Rollback plan.
""",
    ),
    SupersetIssueSeed(
        title="Fix frontend code health: tighten React.FC<Record<string, any>> casts in DashboardList test helpers",
        labels=["automation-candidate", "devin-fix", "code-health", "frontend"],
        body="""## Problem

`superset-frontend/src/pages/DashboardList/DashboardList.testHelpers.tsx` and the immediate import site in `DashboardList.permissions.test.tsx` cast the dashboard list component as `React.FC<Record<string, any>>` to silence prop-type errors in tests. This hides real type drift and is exactly the kind of maintenance debt that should be paid down deterministically.

## Why This Matters

Loose `Record<string, any>` casts in test helpers undermine the type signal that the rest of the frontend depends on. The bounded automation outcome is a small PR that replaces the cast with the actual component prop type, or a precise blocker explaining why the real type cannot be used in tests today.

## In Scope

- Restrict edits to `superset-frontend/src/pages/DashboardList/DashboardList.testHelpers.tsx` and the immediate import site in `DashboardList.permissions.test.tsx`.
- Replace `as unknown as React.FC<Record<string, any>>` with a typed wrapper that uses the real component prop type, or with `Partial<ComponentProps<typeof DashboardListComponent>>` if the tests intentionally pass a subset of props.
- If a real prop type cannot be reused without behavior change, open a documentation-only PR that names the exact prop that blocks the migration.

## Out Of Scope

- Other list pages (`DatasetList`, `AlertReportList`, `AnnotationLayerList`, `CssTemplateList`, etc.).
- Behavior changes in the dashboard list view.
- Visual or routing changes.

## Reproduction

- `rg "as unknown as React\\.FC<Record<string, any>>" superset-frontend/src/pages/DashboardList`
- `cd superset-frontend && npm run type`

## Acceptance Criteria

- The targeted casts are removed, or a precise blocker is reported.
- Path-scoped lint and type checks pass.
- The PR explicitly states whether any production behavior could be affected (expected: none).

## Validation Commands

- `cd superset-frontend && npm run lint -- src/pages/DashboardList`
- `cd superset-frontend && npm run type`
- `cd superset-frontend && npm test -- src/pages/DashboardList`

## Expected PR Notes

- Exact casts removed or kept.
- Files touched.
- Whether the change is behavior-preserving.
""",
    ),
    SupersetIssueSeed(
        title="Repair CI inefficiency: enable yarn cache in superset-docs-verify workflow",
        labels=["automation-candidate", "devin-fix", "ci-remediation"],
        body="""## Problem

`.github/workflows/superset-docs-verify.yml` sets up Node with `actions/setup-node` for both the `build-on-pr` and `build-after-tests` jobs, then runs `yarn install --check-cache` cold every time. The `setup-node` step does not pass `cache: 'yarn'` (or a `cache-dependency-path` keyed on `docs/yarn.lock`), so each run re-downloads the dependency tree.

## Why This Matters

Docs verify runs on every PR that touches `docs/**` or `superset/db_engine_specs/**`. Cold yarn installs add avoidable minutes and contribute to flaky network failures on a merge-relevant lane.

## In Scope

- Inspect `.github/workflows/superset-docs-verify.yml`.
- Add `cache: 'yarn'` and `cache-dependency-path: docs/yarn.lock` to both `actions/setup-node` invocations.
- Do not change the Node version, the install command, or the typecheck/build steps.

## Out Of Scope

- Other workflows (`superset-frontend.yml`, `superset-playwright.yml`, etc.).
- Switching package managers.
- Changing artifact download or diagnostics behavior.

## Reproduction

- Read `.github/workflows/superset-docs-verify.yml` and confirm the `actions/setup-node` step has no `cache:` key.
- Compare two recent CI runs and observe that the `yarn install` step runs with no cache hit.

## Acceptance Criteria

- Both `setup-node` steps in the workflow declare `cache: 'yarn'` with `cache-dependency-path: docs/yarn.lock`.
- Existing `yarn typecheck` and `yarn build` steps remain unchanged.
- The PR includes before / after timing evidence and a rollback note.

## Validation Commands

- `cat .github/workflows/superset-docs-verify.yml`
- A second push to the PR branch to confirm the install step reports `cache hit`.

## Expected PR Notes

- Workflow file changed and the exact diff lines.
- Cache key strategy.
- Timing evidence.
- Rollback plan.
""",
    ),
    # Noise issues below intentionally lack the `devin-fix` label so the
    # control plane shows them as `skipped_items` with reason
    # `missing_trigger_label`. They demonstrate that the gating policy keeps
    # ambiguous human work out of the autonomous lane.
    SupersetIssueSeed(
        title="Add stacked-bar-with-totals option to bar chart visualization",
        labels=["enhancement", "frontend", "chart"],
        noise=True,
        body="""## Description

Several internal users have asked for a "stacked bar with totals" mode on the Superset bar chart, where each stack shows the per-segment value and an explicit total label above the bar.

## Open Questions

- Should totals be a control toggle or a new chart variant?
- What is the desired behavior when a value is negative?
- Should totals respect the active number formatter, or be raw?
- What does the design team prefer in the legend?

## Acceptance Criteria

TBD — design and product still need to weigh in. This is more of an RFC than a contract, so it intentionally omits the `devin-fix` trigger label.
""",
    ),
    SupersetIssueSeed(
        title="Investigate intermittent 'column not found' error on dashboards using cross-filters",
        labels=["bug", "needs-triage"],
        noise=True,
        body="""## Symptom

A few users report an intermittent `KeyError: 'column not found'` toast on dashboards that use cross-filters across two datasets. Reproduction is unreliable — sometimes happens on first load, sometimes only after applying a filter.

## What We Know

- Seems to correlate with dashboards that have >10 charts and at least one chart driven by a virtual dataset.
- No deterministic repro yet.
- No clean stack trace; the toast surfaces from the frontend, but the backend logs do not show a 500.

## Next Steps

Triage and assign. Probably needs:

- a minimal repro dashboard,
- backend tracing across the cross-filter request path,
- maybe an Apache Superset Slack thread.

This issue intentionally omits the `devin-fix` label because it is non-deterministic and requires human investigation before automation is appropriate.
""",
    ),
    SupersetIssueSeed(
        title="Add per-row threshold highlighting controls to table chart visualization",
        labels=["enhancement", "frontend", "chart"],
        noise=True,
        body="""## Description

A few internal users have asked whether the Superset table chart could highlight rows whose metric values cross a configurable threshold (for example, "highlight rows where revenue is below forecast in red"). Today this is only achievable with conditional formatting on a single column.

## Open Questions

- Should thresholds be defined per-column or via a per-row formula?
- How should this interact with the existing conditional formatting controls?
- Color-blind safe palette or fully user-defined?
- Does this overlap with the alerting/reports surface, and is that overlap desirable?
- Should saved chart definitions migrate automatically, or require an opt-in?

## Acceptance Criteria

TBD - design and product still need to weigh in. This is more of an RFC than a contract, so it intentionally omits the `devin-fix` trigger label.
""",
    ),
    SupersetIssueSeed(
        title="Investigate intermittent SQL Lab query queue stall under heavy parallel use",
        labels=["bug", "needs-triage"],
        noise=True,
        body="""## Symptom

A few users on internal stress tests have reported that SQL Lab queries occasionally get stuck in the queued state when many concurrent users run long-ish queries against the same database engine. Reproduction is unreliable - sometimes the queue drains on its own after a few minutes, sometimes the user has to refresh.

## What We Know

- Seems to correlate with deployments where Celery worker concurrency is set high but Redis is on a small instance.
- No deterministic repro yet.
- No clean stack trace; the frontend just shows the query as queued.
- The async query manager logs do not show a 500.

## Next Steps

Triage and assign. Probably needs:

- a reproducible load harness,
- backend tracing of the async query manager and Celery routing,
- a confirmation of Redis memory and connection pressure.

This issue intentionally omits the `devin-fix` label because it is non-deterministic and requires human investigation before automation is appropriate.
""",
    ),
]
