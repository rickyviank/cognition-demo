# Cognition Demo

Minimal demo for event-driven Devin automation on a Superset fork.

## What It Includes

- FastAPI backend for webhook ingestion, task control, session tracking, and metrics
- static frontend for observability and demo actions
- GitHub API integration for reading Superset issues and PRs and syncing GitHub issues into the control plane
- SQLite persistence for tasks and task events
- mock Devin mode by default, with optional live Devin session creation and polling through organization-scoped APIs
- Devin-native recurring schedule creation for periodic Superset maintenance sweeps
- detailed Superset issue templates in `docs/superset_issue_templates.md`
- concrete Superset demo issue seeds and runbook in `docs/demo_runbook.md`

## Folder Layout

- `backend/app/main.py` FastAPI entrypoint
- `backend/app/store.py` SQLite persistence and metrics
- `backend/app/devin_client.py` mock or live Devin session creation
- `backend/app/github_client.py` GitHub API integration for issues and pull requests
- `backend/app/session_worker.py` live Devin session reconciliation and GitHub write-back
- `demo/` demo-only scaffolding (deterministic baseline seed, Superset issue catalog, demo HTTP routes)
- `frontend/` static dashboard assets
- `docs/superset_issue_templates.md` five issue templates for your fork
- `docs/demo_runbook.md` reproducible challenge demo steps
- `docs/workflow_architecture.md` architecture diagram for the end-to-end workflow
- `docs/deployment_architecture.md` technical deployment diagram with boundaries and runtime flow

## Run with Docker

The supported way to run this project is via Docker, using the included [`Dockerfile`](Dockerfile) and [`docker-compose.yml`](docker-compose.yml). The container exposes the FastAPI app on port `8000` and persists SQLite state in the `cognition-demo-data` named volume so tasks, events, and settings survive restarts.

**Prerequisites:** Docker Desktop (or Docker Engine + Compose plugin).

1. Clone the repo and enter the project directory:

```bash
git clone <this-repo-url> cognition_demo
cd cognition_demo
```

2. Create your environment file from the template:

```bash
cp .env.example .env
```

The defaults in `.env.example` are enough to run the demo end-to-end in **mock mode** (no GitHub or Devin credentials required). To exercise the real GitHub and live Devin paths, fill in the optional variables described in [Environment Variables](#environment-variables) below.

3. Build and start the container:

```bash
docker compose up --build
```

To run detached, add `-d`. The service is ready when the logs show `Uvicorn running on http://0.0.0.0:8000`.

4. Open the dashboard:

```text
http://127.0.0.1:8000
```

5. Stop the stack (state is preserved in the `cognition-demo-data` volume):

```bash
docker compose down
```

To wipe persisted demo state, also remove the volume:

```bash
docker compose down -v
```

### Environment Variables

All variables are optional for the simulated workflow and can be left blank to run in mock mode.

| Variable          | Purpose                                                                 | Required for                      |
| ----------------- | ----------------------------------------------------------------------- | --------------------------------- |
| `DEVIN_API_KEY`   | Authenticates against the Devin organization-scoped APIs.               | Live Devin sessions and playbooks |
| `DEVIN_ORG_ID`    | Devin organization the API key belongs to.                              | Live Devin sessions and playbooks |
| `GITHUB_REPO_URL` | Initial clone URL used to seed the active repo on a **fresh** database. | Real GitHub issue/PR integration  |
| `GITHUB_TOKEN`    | GitHub PAT used by the repo picker, issue sync, and demo issue seeder.  | Real GitHub issue/PR integration  |

Leaving `DEVIN_API_KEY` and `DEVIN_ORG_ID` unset puts the controller in **mock mode**, which is what the simulation guide below uses.

### Local Python (optional fallback)

If you cannot use Docker, you can run the same app directly with Python 3.10+:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn backend.app.main:app --reload --app-dir .
```

## Simulate the Workflow

This guide walks through the full event-driven remediation loop end-to-end against the running Docker container at `http://127.0.0.1:8000`. It assumes mock mode (no Devin credentials) so it works on any machine; notes call out where live Devin or real GitHub change behavior.

### Step 1 — Confirm the app is up

```bash
curl http://127.0.0.1:8000/api/reports/summary
```

You should get a JSON summary back. Then open `http://127.0.0.1:8000` in a browser to see the Observability dashboard. On a fresh database the demo package auto-seeds a baseline so the dashboard is not empty.

### Step 2 — Reset to a clean baseline (optional)

If you want to start from a known state:

- Click **Reset demo** in the dashboard, **or**
- `curl -X POST http://127.0.0.1:8000/api/actions/reset`

### Step 3 — Choose your simulation path

You have two ways to drive the workflow:

- **Path A — Pure mock (no GitHub):** use the dashboard's built-in mock tasks. Best for a quick walkthrough with no external setup.
- **Path B — Real GitHub issues (recommended):** point the app at a GitHub repo and let real issues flow in. Requires `GITHUB_TOKEN` and `GITHUB_REPO_URL` set in `.env`, then `docker compose up --build` again so the container picks them up.

If you are on Path A, skip to **Step 6**.

### Step 4 — Configure the active GitHub repository (Path B)

In the dashboard's **Repository** panel:

1. Click **Load my repos** (or search by name) to list repos your `GITHUB_TOKEN` can access.
2. Pick the target repo (the Superset fork for the challenge demo).
3. Click **Save**. This persists the active repo into SQLite and is the source of truth from now on (env vars no longer override it — see [Active repository and precedence](#active-repository-and-precedence)).

### Step 5 — Seed demo GitHub issues (Path B)

Create the curated set of Superset challenge issues from [`demo/superset_issue_catalog.py`](demo/superset_issue_catalog.py):

```bash
curl -X POST http://127.0.0.1:8000/api/github/demo-issues
```

This creates the labels and issues directly in the active GitHub repo. The response reports how many `autofix` vs `noise` issues were created and which titles were skipped because they already exist.

### Step 6 — Sync issues into the control plane

Pull GitHub issues into the local task store:

- Click **Sync GitHub issues** in the dashboard, **or**
- `curl -X POST http://127.0.0.1:8000/api/github/sync`

For Path A (no GitHub), the dashboard's seeded mock tasks already populate the control plane and show up under **Tasks**. You can also fire a fake `issues.opened` webhook at `/api/webhooks/github` to exercise the ingestion path.

### Step 7 — Watch tasks appear

In the dashboard, switch to the **Tasks** tab. Each ingested issue becomes a remediation task in the `queued` state, scoped to a lane (`dependency`, `code_health`, `ci_remediation`, etc.).

### Step 8 — Advance tasks through the lifecycle (mock mode)

For each task, click **Advance** in the dashboard (or `POST /api/tasks/{task_id}/advance`) to step it through the canonical lifecycle:

```text
queued -> investigating -> implementing -> waiting (CI lanes only) -> completed
```

Each click updates the task's status, phase, summary, commands run, files touched, validation results, and (on `implementing`) attaches a mock PR URL.

In **live Devin mode** you do not click Advance — the background poller reconciles real Devin sessions and writes back PR links, blockers, validation, and metrics automatically. Trigger a one-off reconcile with `POST /api/devin/reconcile`.

### Step 9 — Inspect the observability surfaces

- **Tasks tab** — per-task event timeline, PR link, validation results, blockers.
- **Metrics / Reports** — `GET /api/reports/summary` returns throughput, PRs opened, blockers, failures, and ACU usage. The dashboard renders the same data.
- **GitHub** — `GET /api/github/issues` and `GET /api/github/pulls` show the active repo's open work.

### Step 10 — Exercise the periodic trigger and playbooks

1. Click **Create Devin schedule** in the dashboard, or `curl -X POST http://127.0.0.1:8000/api/devin/schedules/superset-maintenance`. On a fresh database this auto-creates the default Devin Playbook and binds it to the trigger.
2. Open the **Playbooks** tab to view, edit, or author additional reusable playbooks.
3. From any scheduled trigger's **Edit** dialog, swap in a different `playbook_id`. A single playbook can back many triggers.
4. Click **Run now** on a trigger to fire it immediately and watch a new task land in the control plane.

In mock mode this is a local simulation. In live Devin mode the schedule and playbook are created via `POST /v3/organizations/{org_id}/schedules` and `POST /v3/organizations/{org_id}/playbooks`.

### Step 11 — Tear down

`docker compose down` stops the container while preserving SQLite state. `docker compose down -v` also removes the demo data volume for a fully clean slate next run.

## Active repository and precedence

- On the **first** SQLite bootstrap, the active repo row is seeded from `GITHUB_REPO_URL`; owner/repo are inferred from the URL and the URL is stored as the Devin clone URL override.
- After that, **`GET /api/settings/repo` / `PUT /api/settings/repo`** and the dashboard repo panel own the active repo. Changing env vars alone does not rewrite an existing database row unless you reset or edit `data/cognition_demo.db`.
- **Live Devin sessions** use `resolved_devin_repo_url`: SSH/HTTPS **override** from settings when set for the active repo, otherwise `https://github.com/{owner}/{repo}.git`.
- The GitHub repo picker lists repos your **`GITHUB_TOKEN`** can access; that does **not** guarantee Devin has that repo connected—operators should choose a repo Devin can clone.

## Live Devin Mode

If `DEVIN_API_KEY` and `DEVIN_ORG_ID` are set, the controller attempts real session creation.

Environment variables:

- `DEVIN_API_KEY`
- `DEVIN_ORG_ID`

The app still stores all task state locally so the observability dashboard works the same way in mock and live modes. Live mode uses organization-scoped Devin APIs:

- `POST /v3/organizations/{org_id}/sessions`
- `GET /v3/organizations/{org_id}/sessions/{devin_id}`
- Optional `GET /v3/organizations/{org_id}/sessions/{devin_id}/insights`
- `POST /v3/organizations/{org_id}/schedules` (now also passes `playbook_id` when the trigger is bound to a playbook)
- `GET|POST /v3/organizations/{org_id}/playbooks` and `GET|PUT|DELETE /v3/organizations/{org_id}/playbooks/{id}` for the **Playbooks** tab CRUD

Playbooks reuse the same `DEVIN_API_KEY`; no extra env var is required. The Service User behind that key must hold the **`ManageAccountPlaybooks`** permission on the org — without it, Devin returns HTTP 403 and the dashboard surfaces the error verbatim.

## GitHub Integration

The dashboard reads open issues and pull requests from the **active** GitHub repository (SQLite settings) and syncs issues into the remediation control plane.

Environment variables:

- `GITHUB_REPO_URL` — initial clone URL for a fresh database only; thereafter use the dashboard or `PUT /api/settings/repo` to change overrides
- `GITHUB_TOKEN` — strongly recommended for the repo picker (`GET /api/github/repo-picker`), validation on save, and higher rate limits

Other GitHub and Devin service defaults are embedded in the app (`https://api.github.com`, `https://api.devin.ai`, label-gated intake, strict active-repo webhooks, poll interval, and schedule cron).

Token scopes: classic PATs typically need **`repo`** for private repositories; fine-grained PATs need appropriate repository permissions on the repos you pick.

Useful endpoints:

- `GET /api/settings/repo` — current active repo and resolved Devin clone URL
- `PUT /api/settings/repo` — update active repo (validates with GitHub when `GITHUB_TOKEN` is set)
- `GET /api/github/repo-picker` — `mode=search|mine|org` plus optional `q`, `page`, `per_page`, `org`
- `GET /api/devin/git-permissions` — optional Enterprise Devin API proxy (`repo_path` hints); often returns an error for organization-only tenants—safe to ignore in that case
- `GET /api/github`
- `GET /api/github/issues`
- `GET /api/github/pulls`
- `POST /api/github/sync`
- `POST /api/github/demo-issues` — create concrete challenge issues in the active repo
- `POST /api/github/issues/{issue_number}/import`
- `POST /api/devin/reconcile` — manually reconcile active live Devin sessions
- `POST /api/devin/schedules/superset-maintenance` — create the default recurring Devin schedule (auto-creates and binds the default playbook on first call)
- `POST /api/devin/schedules` — create a custom recurring Devin schedule (accepts an optional `playbook_id`)
- `GET /api/devin/playbooks` — list Devin org playbooks (each row reports `used_by_trigger_slugs`)
- `POST /api/devin/playbooks` / `GET|PUT|DELETE /api/devin/playbooks/{id}` — CRUD against the v3 org-level playbooks API. Delete returns 409 if any trigger references the playbook; pass `?force=true` to unbind referencing triggers and delete in one call.
- `PATCH /api/triggers/{slug}` — accepts `playbook_id` (string to bind, `null` to clear)
- `GET /api/reports/summary` — leadership summary of throughput, PRs, blockers, failures, and ACU usage
