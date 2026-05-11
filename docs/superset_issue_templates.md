# Superset Issue Set For Devin Automation

These five issues are designed to prove that Devin is a default execution path for recurring engineering work, not just an optional coding assistant. They map to three lanes:

- dependency and security remediation
- deterministic code-health remediation
- CI remediation

The operating rule is simple: every issue should be specific enough that a human reviewer can tell whether Devin succeeded without reading the entire diff.

## Why These Matter To A VP Engineering

- They target recurring engineering toil rather than one-off product bugs.
- They are measurable from trigger to PR to merge.
- They preserve human control at review time while removing repetitive execution work from the critical path.
- They produce metrics that leadership can track weekly: throughput, success rate, blocked rate, and median time to PR.

## Issue 1

**Title**

`Remediate backend dependency finding: <python_package>`

**Labels**

`automation-candidate`, `devin-fix`, `dependency`, `python`, `safe-autofix`

**Body**

```md
## Problem

A dependency scan on this fork reported a backend finding for `<python_package>`.

## Why This Matters

This is a recurring security remediation task that should move from finding to PR with minimal engineer interrupt load.

## In Scope

- Update only the required backend Python manifests and lockfiles.
- Make the smallest compatibility fixes required by the version bump.

## Out Of Scope

- Broad dependency refreshes.
- Unrelated refactors.

## Repo Scope

- `pyproject.toml`
- `requirements/**`
- only directly impacted backend files and tests

## Reproduction

- Run the same scanner that produced the finding.
- Confirm the package is still in the affected range.

## Acceptance Criteria

- The finding for `<python_package>` is gone.
- Backend install succeeds.
- Targeted backend validation passes.
- The PR includes compatibility notes and rollback plan.

## Validation Commands

- `<scanner command>`
- `<backend install command>`
- `<targeted backend test command>`

## Expected PR Notes

- Package upgraded, old version, new version
- Why the change is safe
- Validation evidence
```

## Issue 2

**Title**

`Remediate frontend dependency finding: <npm_package>`

**Labels**

`automation-candidate`, `devin-fix`, `dependency`, `frontend`, `safe-autofix`

**Body**

```md
## Problem

A frontend dependency finding exists in `superset-frontend` for `<npm_package>`.

## Why This Matters

Frontend supply-chain issues are frequent and should be handled as a standard automation lane.

## In Scope

- Update `superset-frontend/package.json` and the lockfile.
- Make the smallest compatibility adjustments required by the upgrade.

## Out Of Scope

- Broad frontend cleanup.
- Unrelated visual or behavioral changes.

## Acceptance Criteria

- The finding for `<npm_package>` is removed.
- Path-scoped frontend validation passes.
- The PR includes compatibility notes.

## Validation Commands

- `<frontend scanner command>`
- `<frontend lint command>`
- `<frontend type/test command>`

## Expected PR Notes

- Package upgraded, old version, new version
- Compatibility changes required by the bump
- Validation evidence
```

## Issue 3

**Title**

`Fix Python repo-health failure in <module_or_path>`

**Labels**

`automation-candidate`, `devin-fix`, `code-health`, `python`

**Body**

```md
## Problem

A deterministic Python repo-health failure exists in `<module_or_path>`.

## Why This Matters

This is repeatable maintenance work that blocks future changes in the same area and should be automated away from senior engineers.

## In Scope

- Restrict edits to `<module_or_path>`.
- Remove only the specified lint, type, or static-analysis failures.

## Out Of Scope

- Behavior changes unless required by tests.
- Broad formatting churn.

## Acceptance Criteria

- The specified `ruff`, `mypy`, or `pylint` failure is removed.
- Existing tests for the touched path pass.
- The PR states whether the change is behavior-preserving.

## Validation Commands

- `<repo-health command>`
- `<targeted backend test command>`

## Expected PR Notes

- Exact failure removed
- Files touched
- Evidence that behavior was preserved
```

## Issue 4

**Title**

`Fix frontend repo-health failure in <frontend_path>`

**Labels**

`automation-candidate`, `devin-fix`, `code-health`, `frontend`

**Body**

```md
## Problem

A deterministic frontend repo-health failure exists in `<frontend_path>`.

## Why This Matters

This should be a default autonomous remediation lane because it is repetitive, bounded, and easy to validate.

## In Scope

- Restrict edits to `<frontend_path>`.
- Remove only the specified frontend lint or type failures.

## Out Of Scope

- Visual redesign.
- Unrelated cleanup.

## Acceptance Criteria

- The named frontend failure is removed.
- Path-scoped validation passes.
- The PR states whether behavior changed.

## Validation Commands

- `<frontend repo-health command>`
- `<frontend targeted test command>`

## Expected PR Notes

- Exact failure removed
- Files touched
- Whether the change is behavior-preserving
```

## Issue 5

**Title**

`Repair reproducible CI failure in <workflow_or_job_name>`

**Labels**

`automation-candidate`, `devin-fix`, `ci-remediation`

**Body**

```md
## Problem

A CI lane is failing reproducibly or a flaky test has crossed the action threshold.

## Why This Matters

This directly affects merge throughput and trust in the main branch.

## In Scope

- Reproduce the failing command.
- Isolate root cause.
- Make the smallest safe repair or explicitly mark the task blocked.

## Out Of Scope

- Disabling broad coverage.
- Unrelated refactors.

## Acceptance Criteria

- Failure mode is reproduced.
- A minimal fix PR is opened or the task is marked blocked with evidence.
- The affected lane passes on rerun, or the blocker is explicit.

## Validation Commands

- `<failing workflow command>`
- `<rerun validation command>`

## Expected PR Notes

- Root cause
- Minimal fix summary
- Validation evidence or blocker details
```

## Recommended Operating Policy

- Only issues with a full executable contract should receive the `devin-fix` label.
- Every Devin run must produce machine-readable status, commands run, files touched, blockers, and PR URL.
- Success is not “session completed.” Success is “useful PR opened or blocker clearly escalated.”
