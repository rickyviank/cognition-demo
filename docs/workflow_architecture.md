# Cognition Demo Workflow Architecture

This diagram shows how one event-driven control plane handles the three remediation lanes:

- dependency and security remediation
- deterministic code-health remediation
- CI remediation

## System Diagram

```mermaid
flowchart LR
    subgraph Sources["Issue Sources"]
        GH["GitHub issue opened or label-gated"]
        SCH["Scheduled GitHub sync"]
    end

    subgraph Control["Cognition Demo Control Plane"]
        WEB["Webhook/API receiver
        FastAPI"]
        CLASSIFY["Lane classification
        dependency | code_health | ci_remediation"]
        TASKS["Task + event store
        SQLite"]
        PROMPT["Prompt and policy assembly
        issue contract + acceptance criteria"]
        DEVIN["Devin session manager
        mock or live API"]
        POLL["Session poller
        org API status | blockers | PR URL"]
        METRICS["Observability service
        throughput | active tasks | success rate"]
    end

    subgraph Execution["Execution Layer"]
        SESSION["Devin session"]
        FORK["Superset fork"]
        PR["Pull request or blocker report"]
    end

    subgraph Audience["Technical Consumers"]
        DASH["Frontend dashboard"]
        ENG["Engineers and reviewers"]
        VP["VP Engineering view"]
    end

    GH --> WEB
    SCH --> WEB

    WEB --> CLASSIFY
    CLASSIFY --> TASKS
    CLASSIFY --> PROMPT
    PROMPT --> DEVIN
    DEVIN --> SESSION
    SESSION --> FORK
    FORK --> PR
    SESSION --> POLL
    POLL --> TASKS
    TASKS --> METRICS
    POLL --> METRICS
    TASKS --> DASH
    METRICS --> DASH
    DASH --> ENG
    DASH --> VP
    PR --> ENG
```

## End-To-End Flow

```mermaid
sequenceDiagram
    participant GitHub as GitHub
    participant API as FastAPI controller
    participant Store as SQLite store
    participant Devin as Devin session manager
    participant Session as Devin
    participant Repo as Superset fork
    participant UI as Observability UI

    GitHub->>API: issues.opened, issues.reopened, or label-gated issues.labeled
    API->>API: classify lane
    API->>Store: create task record
    API->>Devin: create session with issue contract
    Devin->>Session: start remediation work
    API->>Store: save session id and status
    API->>GitHub: comment with session link and running label
    Session->>Repo: make changes and open PR or report blocker
    API->>Session: poll org-scoped session API
    API->>Store: update status, commands, validation, PR URL, ACU usage
    API->>GitHub: comment with PR, blocker, or terminal status
    Store->>UI: expose metrics and task state
    UI->>User: show active queue, outcomes, and throughput
```

## How To Present It

Use this framing when you walk through the diagram:

1. All three issue types enter through the same event-driven controller.
2. The controller enforces policy by requiring an executable issue contract.
3. Devin is the execution engine for a specific class of repetitive engineering work.
4. Every run produces observable state: task status, blockers, validation evidence, and PR output.
5. Leadership can judge effectiveness from useful PRs opened, time to PR, blocked reasons, ACU usage, throughput, and success metrics rather than anecdotes.

## Why This Matters

The diagram makes one point clear: Devin is not shown as a side assistant attached to an engineer. It sits inside the remediation control plane as the execution layer for recurring engineering tasks.
