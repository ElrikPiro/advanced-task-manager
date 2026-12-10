# Architecture Documentation

## Overview

A Python-based task management application with Telegram, command-line and resource-oriented HTTP interfaces for managing, scheduling and tracking tasks.

### Local MCP adapter

The standalone [MCP adapter](mcp/README.md) runs as a separate process. Chat
clients discover and invoke its six read-only tools and six typed write
tools (`create_task`, `edit_task`, `complete_task`, `new_project`,
`set_project`, `edit_project`) over stdio. Each admitted write submits one
`POST /operations` request; confirmation is the
calling agent's responsibility and the adapter does not verify it. The
adapter uses authenticated HTTPS requests to the resource API; it does not
import backend code, access task storage, or expose a network listener. Its
build and dependencies are separate from those of the backend.

The read-only `list` tool uses one `GET /tasks` request with pagination and no
search or explicit filters, preserving the backend's default active-task view.

The project tools (`list_projects`, `read_project`, `new_project`,
`set_project`, `edit_project`) reuse the same HTTPS client and the existing
project REST routes (`GET /projects`, `GET /projects/{name}`,
`POST /operations`); the backend requires no changes. Creation and reopening
run a project read as a non-atomic existence preflight, and content edits
support both the JSON description and the Markdown note-line contracts.

### Architecture Overview

```mermaid
graph TB
    subgraph "User Interfaces"
        A[Telegram Bot]
        B[Command Line Shell]
        C[HTTP resource API]
        M[React Web Frontend]
    end

    subgraph "Communication and application services"
        D[TelegramReportingService]
        E[TaskApplicationService]
        F[TelegramTaskListManager channel view]
        G[HeuristicScheduling]
        H[StatisticsService]
        P[Atomic file store]
        R[NotificationHistoryStore]
        S[Vault refresh coordinator]
    end

    subgraph "Data Providers"
        I[TaskProvider]
        J[TaskJsonProvider]
        K[ObsidianTaskProvider]
        L[ObsidianVaultTaskJsonProvider]
    end

    subgraph "Storage"
        N[JSON Files]
        Q[notifications.json]
        O[Markdown Vault<br/>Obsidian/Logseq]
    end

    A --> D
    B --> D
    C --> D
    M --> C
    D --> E
    D --> F
    E --> F
    E --> G
    E --> H
    E --> I
    E --> K
    C --> R
    D --> R
    I --> J
    J --> N
    K --> L
    L --> O
    S --> L
    J --> P
    L --> P
    H --> P
    R --> P
    P --> Q
```

## Key Features

| Feature | Description |
|---------|-------------|
| **Multiple Storage Modes** | JSON file storage or Markdown vault (Obsidian/Logseq compatible) |
| **Multiple Interfaces** | Telegram bot, command-line shell, or resource-oriented HTTP API |
| **Task Scheduling** | Heuristic-based task prioritization with automatic splitting |
| **Categories/Contexts** | Organize tasks by context (indoor, outdoor, workstation, etc.) |
| **Statistics Tracking** | Track work done and productivity metrics |
| **Event System** | Tasks can wait for and raise events for dependency management |
| **Notification History** | Authenticated API reads a complete, persistent history without consuming entries |

## Effective context projection

`EffectiveContextResolver` is a pure, query-scoped projection over the complete task snapshot and the ordered categories. It classifies pending receivers by their original context and indexes the two best distinct receivers per exact event. Keeping two candidates allows constant-time self-exclusion for each emitter. Building the index costs O(N × C), with O(N) additional resolution and storage; no recursive traversal or cache survives a query. Detached detail or operation models are matched against candidate identities when object identity differs.

`TaskModel.getContext()` and `setContext()` retain their original persistence semantics. Providers, scheduling copies, and stored work properties continue to use the declared context. `TelegramTaskListManager` passes the resolver explicitly to built-in context filters and GTD category selection and uses it when building `TaskEntry` values. Models retain their concrete types and object identities, preserving built-in filter batching and heuristic score reuse. Custom strategy calls keep their existing signatures. Search and nested agenda views retain the complete population for resolution, even when their visible candidates are a subset.

The application service supplies full populations for detail projections. API task lists and agenda resources reuse the effective context already computed by the corresponding view. Detail reads capture a complete projection snapshot and retain indexed identity validation; task-bearing operation responses share one fresh snapshot across their nested resources. No read saves task files. `MessageContent.effectiveContext` carries the displayed context to shell and Telegram list-change notifications without wrapping or changing the task model.

All task read resources expose effective `context` and declared `originalContext`. Only `context` is writable, and it writes the declared value; clients must use `originalContext` to populate editors. Inheritance examines pending direct receivers, excludes the emitter itself, and uses the first matching configured prefix and stable provider-order ties. Completed emitters use their declared context. Dates, wait eligibility, calmness, and urgency rules remain independent of context resolution.

## Notification history

The HTTP resource API and internal notification sender use one `NotificationHistoryStore`. It writes sanitized notification text to `notifications.json` through the same atomic persistence path and shared mutation queue used by task changes. The write completes before the sender returns, so a successful send is visible to later reads.

The API exposes the entire retained history in ascending sequence order. It does not provide acknowledgement, cursor-based deletion, or a background consumer. At most 1,024 entries are retained; the snapshot records the next sequence and the highest discarded sequence. Startup initializes a new history only when the file is absent. Reads are non-mutating, and invalid files remain available for operator recovery while startup fails closed.

## Technology Stack

- **Language**: Python 3.11
- **Frontend**: React + TypeScript + Vite
- **Dependencies**:
  - `python-telegram-bot` - Telegram bot integration
  - `dependency-injector` - Dependency injection container
  - `aiohttp` - HTTP server for REST API
- **Deployment**: Docker support with compose.yaml

## Python dependency locks

`requirements.txt` contains the direct runtime package names. `requirements.lock` pins the runtime dependency closure. `requirements-test.lock` includes that closure and the pinned tools used by linting, type checking, unit tests and coverage. `make install-runtime`, `make install-test` and `make test` install these files into `.venv`; they do not upgrade the package installer or resolve unpinned dependencies. Updating dependency versions should keep direct declarations, the applicable lock, CI and the documented runtime in agreement. The separate Windows executable job is a legacy maintenance flow and is not treated as a reproducible delivery candidate.

`tools/build_linux_source.py` assembles a deterministic Linux source archive from an explicit allowlist and creates a separate test-source archive. It normalizes timestamps, ownership and modes, excludes local configuration and generated data, and checks that repeated builds match by SHA-256. The Dockerfile uses the moving `python:3.11` image tag; the source archive is reproducible, while a container image built later is not guaranteed to have identical base-image bytes.

## Project Structure

```
advanced-task-manager/
├── frontend/
│   ├── src/
│   │   ├── api/                # HTTP client and request wrappers
│   │   ├── components/         # Reusable UI components
│   │   ├── hooks/              # Local storage and polling hooks
│   │   ├── types/              # API response type definitions
│   │   └── utils/              # Formatting and helper utilities
│   └── package.json
├── backend/
│   ├── backend.py              # Main entry point
│   ├── src/
│   │   ├── containers/         # DI container configuration
│   │   ├── taskmodels/         # Task model classes
│   │   ├── taskproviders/      # Data providers for tasks
│   │   ├── taskjsonproviders/  # JSON/Obsidian parsing
│   │   ├── heuristics/         # Task prioritization algorithms
│   │   ├── filters/            # Task filtering logic
│   │   ├── algorithms/         # GTD, EDF, Shortest Job algorithms
│   │   ├── wrappers/           # External service adapters
│   │   └── Interfaces/         # Abstract interfaces (ILogger, ITaskModel, IFilter, etc.)
│   └── tests/                  # Test suite
├── config.json                 # User configuration
├── tasks.json                  # Task data storage
├── statistics.json             # Work statistics
├── Dockerfile
└── compose.yaml
```

## Command-line and Telegram Commands

| Command | Description |
|---------|-------------|
| `/list` | List tasks in current view |
| `/next` / `/previous` | Navigate task pages |
| `/task_[N]` | Select a specific task |
| `/info` | Show detailed task information |
| `/new [desc]` | Create a new task |
| `/done` | Mark selected task complete |
| `/set [param] [value]` | Modify task properties |
| `/schedule` | Reschedule task with effort distribution |
| `/work [time]` | Log work done on task |
| `/snooze [time]` | Delay task start time |
| `/stats` | View work statistics |
| `/agenda` | Show today's tasks |
| `/search [terms]` | Search for tasks |
| `/heuristic` / `/filter` | Select sorting/filtering strategy |
| `/algorithm` | Select task sorting algorithm |

## Task Model Properties

Each task contains:
- **description** - Task title
- **context** - Category prefix (alert, billable, indoor, outdoor, etc.)
- **start** - When task becomes available
- **due** - Deadline
- **severity** - Priority weight
- **totalCost** - Estimated effort (in pomodoros)
- **investedEffort** - Work already done
- **status** - Completion status
- **calm** - Flag for low-urgency tasks
- **waited/raised** - Event dependency system

## Operating Modes

| Mode | Storage | Interface | APP_MODE |
|------|---------|-----------|----------|
| Obsidian (cmd) | Markdown vault | Command line | 1 |
| JSON file (cmd) | JSON file | Command line | 2 |
| JSON file (telegram) | JSON file | Telegram bot | 3 |
| Obsidian (telegram) | Markdown vault | Telegram bot | 4 |
| JSON file (API) | JSON file | Resource HTTP API | 5 |
| Obsidian (API) | Markdown vault | Resource HTTP API | 6 |

Modes 5/6 expose the versioned resource API. `HTTP_API_PREFIX` configures its base path and defaults to `/api/v1`; a value such as `/manager/api/v1` mounts it below a path prefix. HTTP task queries supply their filter, sort and page inputs per request, so clients do not share a mutable task-list selection.

## Heuristics for Task Prioritization

The application uses several heuristics to prioritize tasks:
- **Remaining Effort** - Prioritizes by remaining work
- **Days to Threshold** - Time-based urgency
- **Slack Heuristic** - Balance between available time and work
- **CFD Heuristic** - Critical path analysis
- **Start Time Heuristic** - Prioritize by availability
- **Workload Heuristic** - Prioritizes by calculating remaining cost divided by remaining days (remaining_cost / remaining_days)

## Core Components

### TaskApplicationService

`TaskApplicationService` provides task reads and queries from the configured data providers. Query methods accept explicit task-view inputs and use a temporary manager with copies of the filter, heuristic and algorithm settings, leaving the configured manager's page, selection and view unchanged. HTTP queries therefore do not modify or depend on a shared channel selection; Telegram and command-line channels retain their configured manager behavior. A query uses one provider generation; task pages and agendas resolve only their returned task IDs through that generation's index. Statistics and task count share the same algorithm-selected population.

Task IDs are opaque values stored with their tasks: JSON uses the `id` field, and Markdown uses `[id:: value]` on the task line. For older tasks without a declared ID, JSON derives an MD5 fallback from the description, configured file path and zero-based position in the full task array; Markdown derives it from the description, file path and line number. Reads calculate the fallback without writing it. The first actual write stores that value, which then remains stable across edits and moves. Resolution includes completed and open tasks. A duplicate ID is ambiguous and cannot be edited safely; invalid or conflicting IDs are reported as invalid task data. MD5 can collide, so the fallback is not guaranteed to be unique. Cross-file external changes are detected on a later successful refresh, so a duplicate introduced elsewhere may not be visible immediately.

Markdown reads use the latest complete, immutable in-memory generation. Warm `getJson()` and `getTaskList()` reads do not inventory, stat, or read vault files. A background refresh builds the next generation and publishes it atomically; successful local Markdown commits patch the generation and identity index before the write response completes. Refresh begins after the listener is initialized, repeats ten seconds after the preceding refresh finishes, and also runs at local-day rollover because default task dates depend on the current day. External edits, moves, and deletions appear on the next successful refresh; ten seconds is not a strict freshness guarantee because scans can take longer or fail. A failed refresh keeps the last complete generation, and its age can grow without a fixed limit.

The HTTP root and `GET /status` remain available while the first generation loads. Task-dependent reads return `503` with `Retry-After` until the first generation exists. A read whose task index entry was invalidated by an uncertain local write returns a retryable `503` with the `snapshot-refresh-required` code. A mutation with a missing, stale, ambiguous, or parse-fault target returns a `409` refresh-required conflict before changing task data. After every successful full refresh, maintenance checks open projects and creates a deterministic `Define next action` task when needed. The refresh-completion signal starts one maintenance worker; signals received during a pass coalesce into one pending pass, and confirmed local note patches do not trigger discovery. Maintenance prepares from one generation and commits one target note at a time, allowing other queued writes to proceed between notes. A stale plan is retried after the next successful full refresh. Task updates preserve fields outside the requested change. If JSON task or statistics files are missing, reads use in-memory defaults until a write creates those files.

### File persistence

The shared file store writes a complete candidate into an exclusive temporary file beside its destination, flushes and synchronizes it, preserves applicable permissions, then replaces the destination atomically. The store checks for external changes before replacement and retries from fresh file contents where it can; editors that do not cooperate can still race after that check. Memory snapshots are published only after the replacement is confirmed. In Markdown mode, a confirmed local file commit patches the published task generation and ID index before the mutation response completes. If a multi-file operation partially commits, the confirmed subset is reflected; uncertain commits invalidate affected index entries and request a refresh. A failure before replacement has no effect on that file; a failure after replacement can leave durability uncertain. Each file is atomic independently. Operations spanning task, statistics, project, or several task files stop at the first failure, keep earlier confirmed writes, and report known and uncertain effects for manual review without rollback or automatic retry.

### Mutation coordination

One in-memory FIFO coordinator serializes writes initiated by the running process. Task commands, project changes, imports, Markdown discovery, statistics updates, and writes made directly through the shared file broker enter this same queue. A business operation holds its turn across all of its file changes, while each individual file keeps its own atomic replacement boundary. Lower-level writes called from the active turn run inline, so a task operation can save task data and statistics without waiting behind itself. Channel responses and other asynchronous I/O happen after the mutation callback returns. A disconnected caller or expired wait does not cancel an admitted mutation.

Internal callers can identify an operation with a UUID, separate from a channel request ID. Reusing that UUID with the same intent waits for the existing operation or returns its recorded outcome; using it for a different intent is a conflict. Results are retained in memory for up to 1024 completed operations, while in-progress operations are not evicted. A lookup never replays an operation, and a missing result does not establish that no effects occurred. All queue state and receipts disappear when the process restarts.

### TelegramReportingService

The main service that handles user interactions through the configured interface. It processes commands, manages task lists, and coordinates between different components.

### HttpUserCommService and the HTTP resource API

`HttpUserCommService` hosts the versioned API under the configured prefix (default `/api/v1`). It exposes HAL JSON resources for the root, task collections and details, agenda, statistics, events, strategies, projects and notification history. Task changes use `PATCH /tasks/{id}` with `application/merge-patch+json` or typed `POST /operations` actions; project changes use the supported typed project operations. Responses use `application/hal+json`, errors use `application/problem+json`, and all responses are `no-store`. Errors carry a generated request ID in both `X-Request-ID` and `requestId`. Query parameters and request bodies are validated strictly, including unknown fields and non-finite numbers.

Task-list defaults are page 1, page size 5, the `All active task filter`, the `GTD Algorithm` and `Remaining Effort(1)`. `filters` and `search` are repeatable query parameters. Every `POST /operations` request requires a client-generated UUID in `id`, assigned before the first send; the other required members are `type`, `target` and `parameters`. Creating a task targets the `tasks` collection.

| Resource path | Methods | Purpose |
| --- | --- | --- |
| `/api/v1/` | GET | API version, time zone and collection links. |
| `/api/v1/status` | GET | Readiness, published generation, snapshot age and refresh status. |
| `/api/v1/tasks` | GET | Task page from the latest published generation, with per-request filters, search and ordering. |
| `/api/v1/tasks/{id}` | GET, PATCH | Task detail or a validated partial task update. |
| `/api/v1/agenda` | GET | Tasks grouped for a requested civil day. |
| `/api/v1/statistics` | GET | Current workload and recorded work. |
| `/api/v1/events`, `/api/v1/strategies` | GET | Event summary and available query strategies. |
| `/api/v1/projects`, `/api/v1/projects/{name}` | GET | Project summaries and stored project content. |
| `/api/v1/operations` | POST | Submit a task or project action with its required client-generated UUID and typed target. Creating a task uses target kind `tasks`. |
| `/api/v1/operations/{id}` | GET | Read an available in-process operation receipt without replaying it. |
| `/api/v1/notifications` | GET | Read the complete retained notification history without consuming entries. |

Task and project links include the configured mount prefix and encode opaque identifiers as path segments. Task instants use ISO 8601 values with a UTC offset, and effort values use finite decimal text with the `pomodoro` unit. Project details expose a JSON description or Markdown content according to the configured storage mode.

In Markdown mode the listener initializes before the first full vault refresh. Until the first complete generation is published, task reads return `503 service-not-ready`; the root and status resources remain available. Warm task reads use the latest complete generation without vault inventory or Markdown I/O. Refreshes run in the background ten seconds after the preceding refresh completes, with an additional refresh at local-day rollover. External edits, moves and deletions appear on a later successful refresh, so freshness depends on scan duration and scheduler delay. Failed refreshes retain the last good generation and expose its age and a sanitized error in status; repeated failures can leave that generation stale without a fixed bound. Responses remain `no-store`.

Every request requires a Bearer token. Authenticated successes and errors use `Cache-Control: no-store`; errors use `application/problem+json` and carry a generated request ID in both the body and `X-Request-ID`. Mutating command-style GET paths are retired with an explicit `legacy-route-retired` response. Notification history is returned in ascending sequence order with its `historyId`, `nextSequence`, retained sequence bounds and `discardedThrough` marker. The API has no acknowledgement, cursor-based deletion or history consumer.

Operation UUIDs make retries with the same intent return the original in-process outcome; using an existing UUID with different intent is a conflict. Receipts are held in memory and are lost on restart. An absent receipt is reported without replaying the operation and does not establish whether previous effects occurred.

### React Frontend

The current `frontend/` client still uses the earlier command-style GET interface. It has not been adapted to HAL resources, typed operations or the current problem response format. Since task-changing GET paths have been retired, task mutations in this frontend are not compatible with the backend API described above. A compatible resource client is future work.

### TaskListManager

Manages the filtered and sorted view of tasks. Handles pagination, task selection, and applies heuristics/filters/algorithms.

### HeuristicScheduling

Implements the scheduling algorithm that can automatically split tasks when the required effort per day would result in severity < 1.

`HeuristicScheduling.preview_configuration()` exposes the calculation version and daily dedication without modifying tasks. `TaskApplicationService.scheduling_preview_configuration()` provides this optional metadata to `ApiResources`, which publishes it as `preview` on the `schedule-task` action. Clients must only calculate previews for versions they recognize. Automatic scheduling preserves the deadline and changes severity; scheduling with daily effort can change the deadline and split tasks. The extension mirrors `heuristic-v1` locally for unsaved-field previews and requires task edits to be saved before submitting scheduling. The server recalculates when executing the operation, so a preview is not a reservation against concurrent changes.

### StatisticsService

Tracks work done on tasks, calculates productivity metrics, and provides statistics for the agenda view.

### Dependency Injection

The application uses `dependency-injector` to manage component lifecycle and dependencies. See `backend/src/containers/TelegramReportingServiceContainer.py` for the full container configuration.

## Transport and notifications

The API listener requires `HTTP_TLS_CERT_CHAIN_PATH` and `HTTP_TLS_PRIVATE_KEY_PATH` in `config.json`. The first path identifies a PEM server certificate chain (leaf followed by intermediates); the second identifies its matching, unencrypted PEM private key. Startup does not prompt for a passphrase. Both files are loaded before the listener binds. Missing or invalid material prevents startup, with no authenticated HTTP fallback. The listener uses Python's `ssl` server profile, TLS 1.2 minimum and TLS 1.3 when available in the installed Python/OpenSSL runtime. It does not maintain a custom cipher list; see the [Python `ssl` documentation](https://docs.python.org/3.13/library/ssl.html).

Restrict the private key to the service account, keep it out of source control and shared artifacts, and never put certificate paths or credentials in diagnostic output. Operators obtain and renew certificates separately, check that the certificate and key match, and restart the service in a controlled window to activate replacements. The service has no automatic enrollment or hot reload. Clients must trust the presented chain independently of the Bearer token. Distribute private trust anchors and fingerprints through an authenticated channel, install them in the effective trust store, and verify the certificate's validity and SAN for the exact endpoint hostname or IP. Firefox uses its certificate manager and Authorities list; Chromium uses its certificate manager or the effective system store, depending on platform. After removing an anchor, restart affected client connections and verify rejection; an alternate trusted chain can still validate the endpoint. Clients follow their native revocation policy; the listener does not implement OCSP or CRL checks of its own, and behavior when revocation data is unavailable can vary. Browser trust behavior has not been verified here. The API does not enable CORS for external web pages.

The notification history is stored in `notifications.json` beneath `JSON_PATH`. Startup creates a fresh empty history only when the file is absent; a read never creates it. The file retains the latest 1,024 entries, and its sequence metadata records discarded entries. Invalid history is preserved and prevents the HTTPS listener from starting. Restoring an intact snapshot preserves its IDs. After restoring an older snapshot that might reuse IDs, stop the service and use `NotificationHistoryStore.renew_history_id()` from a local maintenance process before restarting; this preserves the snapshot while assigning a new history ID and new entry IDs. Removing the file while the service is stopped causes startup to create a fresh empty history.

Mutating legacy GET paths are retired, so HTTP GET requests do not perform task or project actions.
