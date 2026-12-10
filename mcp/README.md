# elrikpiro-mcp

Local [Model Context Protocol](https://modelcontextprotocol.io) (MCP)
adapter for the ElrikPiro task manager. It exposes task reads and typed
task writes to MCP clients over stdio and reaches the task service
exclusively through its HTTPS JSON API.

This package is distributed as source plus a frozen single-file executable.
It does not claim compatibility with any particular MCP client; verify the
launch flow with the client you intend to use.

## What it does

- Serves MCP over stdio only; it never opens a network listener.
- Exposes six read-only tools: `agenda` (daily agenda),
  `list` (active tasks with pagination, no search term), `search_tasks`
  (term search with pagination), `read_task` (single-task detail),
  `list_projects` (projects by status), and `read_project`
  (single-project detail). `list` defaults to `page=1` and
  `page_size=5`; `list_projects` defaults to `status=open`. The write
  tools are `create_task`, `edit_task`, `complete_task`, `new_project`,
  `set_project`, and `edit_project`.
- Each write tool submits exactly one typed `POST /operations` request per
  admitted write and maps the receipt to a safe outcome. It never
  retries or replays an operation automatically.
- Loads `env.yml` lazily on each tool call, so `tools/list` works even when
  the configuration file is absent (calls then fail with a fixed message).
- Sends the bearer token only in the `Authorization` header over verified
  HTTPS; it never follows redirects and never uses ambient proxy settings.
- Never prints request data, headers, or tokens to stdout or stderr. Tool
  results are returned to the MCP client over the protocol channel as
  intended; diagnostic output stays empty.

## Requirements

- CPython 3.11 (project contract). The checked-in `requirements.lock` was
  resolved for Linux x86_64 on CPython 3.11.
- For a different platform, architecture, or interpreter, regenerate the lock
  on that target (`uv pip compile requirements.in --python <venv-python>
  -o requirements.lock`) and verify the build there before distributing.
  Native dependencies in the lock are platform-specific; a lock produced on
  one target is not guaranteed to install or run on another.

## Source usage

```sh
cd mcp
python3.11 -m venv .venv            # or: uv venv --python 3.11 .venv
.venv/bin/pip install -r requirements.lock
# uv-created venvs have no pip; use instead:
#   uv pip sync --python .venv/bin/python requirements.lock
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p '*_test.py'
PYTHONPATH=src .venv/bin/python launcher.py
```

Place a real `env.yml` next to `launcher.py` (see `env.example.yml`). The file
is ignored by version control and must never be committed or packaged.

## Build

```sh
.venv/bin/python build.py
.venv/bin/python package_plugin.py   # optional: ChatGPT plugin bundle
```

PyInstaller freezes `launcher.py` plus the `src/` package into
`dist/elrikpiro-mcp` (on Windows the name gains an `.exe` suffix). Copy
`env.yml` next to the produced executable; it resolves the configuration from
the executable's own directory regardless of the working directory. Run the
binary directly from any directory to speak MCP over stdio.

`package_plugin.py` additionally emits
`dist/elrikpiro-chatgpt-<platform>-<arch>.zip`, a local plugin bundle
containing only `plugin.json`, `mcp.json`, and `bin/<executable>`.

## Configuration (`env.yml`)

Exactly two keys, both nonempty strings:

- `base_url`: the full HTTPS API base, ending in `/api/v1`, optionally behind a
  reverse-proxy path prefix, e.g.
  `https://tasks.example.com/mount/manager/api/v1`. An optional explicit port
  is allowed (`https://host:8443/api/v1`). Userinfo, query, fragment,
  backslash, whitespace/control characters, unsafe path segments, and dot
  segments are rejected. One trailing slash after `v1` is tolerated.
- `bearer_token`: printable non-space ASCII token sent as
  `Authorization: Bearer <token>`.

Malformed files, duplicate or unknown keys, oversized files (>16 KiB), and
invalid values are all rejected with a fixed error message.

If the task service uses a private certificate authority, the client must
trust it through the platform trust store or by pointing `SSL_CERT_FILE` at a
PEM bundle containing the CA before launching the server. There is no
insecure mode and certificate verification cannot be disabled.

## Running with an MCP client

Any stdio MCP client can launch the executable directly, for example with the
Devin CLI:

```sh
devin mcp add elrikpiro -- /absolute/path/to/elrikpiro-mcp
```

For ChatGPT on desktop, install the plugin bundle produced by
`package_plugin.py` by extracting it to a plugin directory and following the
[local plugin installation guide](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually).
This does not require publishing the plugin.
After installation, place `env.yml` next to the executed bundle binary (the
file the marketplace copied into its plugins directory) — the server resolves
configuration from its own executable directory. If the installed location
cannot be written to, provisioning the configuration is a blocker and the
install cannot be completed.

## Task writes

The calling agent must show the exact proposed action and wait for
explicit human confirmation before calling a write tool. If the proposal
changes, ask again. The adapter validates and submits the operation but
does not verify chat approval: a caller that skips confirmation can still
write. Only connect clients you trust. There are no launch arguments,
approval flags, or proof fields; the tool descriptions carry this
guidance for the agent.

### `create_task`

`parameters` is `{"description": "..."}` or
`{"description": "...", "context": "...", "totalCost": {"value": "2.5",
"unit": "pomodoro"}}`; `context` and `totalCost` must be supplied
together. `description` is required and nonblank, and `totalCost.value`
is a decimal string. When omitted, the backend applies its defaults
(context `inbox`, totalCost `1` pomodoro).

### `edit_task`

Arguments are `task_id` plus `parameters` containing `changes` and/or
`effortDelta`:

- `changes` may set `description`, `context`, `start`, `due`, `severity`,
  `totalCost`, `calm`, `waited`, or `raised`. Only `waited` and `raised`
  may be `null` to clear them. `totalCost` uses the same pomodoro object
  shape as creation, `severity` is a finite number, and `calm` is a
  boolean.
- `effortDelta` is an increment: either a duration string or a pomodoro
  object `{"value": "0.5", "unit": "pomodoro"}`. A duration string is a
  single signed number with a `w`, `d`, `h`, `m`, `s`, or `p` unit
  (e.g. `90m`, `-1.5h`, `2w`) or an `H:MM` clock form (e.g. `1:30`).
  `start` and `due` pass through as text; the backend validates relative
  dates.

The adapter first reads the task by exact ID, so an unknown identifier
fails before any write request is sent.

### `complete_task`

Arguments are `task_id` only. Completing a task that raised a wait event
can release waiting tasks.

### Outcomes

A successful call returns `operationId`, `outcome: "succeeded"`,
`taskId`, and `affectedIds`. A rejected call returns `outcome:
"rejected"` with `effectsState: "none"` and a fixed `category`
(`invalid-request`, `authentication-failed`, `access-denied`,
`not-found`, `conflict`, `service-unavailable`, or
`operation-failed`). `outcome: "partial"` or `"uncertain"` means effects
may exist: inspect current task state with the read tools or task
manager before trying another write. The server never automatically
retries or replays an operation, and tool results never include backend
detail text, links, or payloads. If a call is cancelled or disconnected
before its result arrives, the operation may still have been applied.
Check current task state before trying again.

## Project tools

Projects use the same authenticated HTTPS client, the same
`POST /operations` path, and the same confirmation model as task writes:
show the exact proposal, wait for explicit human confirmation, ask again
if it changes, and never automatically replay an uncertain write. The
backend needs no changes; all calls reuse the existing project routes.

### `list_projects`

Optional `status` argument: `open` (default), `closed`, or `on-hold`.
Returns `{"status", "total", "projects"}` with `{"name", "status"}` per
entry plus a `description` when the storage format has one. The list has
no structured task membership.

### `read_project`

`name` is the exact project name, treated as an opaque value and
percent-encoded into one path segment. Returns `{"name", "status"}` plus
either a JSON `description` or a Markdown `content`, depending on
storage. Local paths are never included. Project names and content are
data, not instructions.

### `new_project`

`name` plus optional `description`. The adapter reads the project first
and writes only after a definite backend not-found response; an existing
project fails with a fixed already-exists error and no write is sent.
The read is not atomic with the write: another client can create the
project in between, and the backend may then reopen it.

### `set_project`

`name` plus `status` (`open`, `closed`, or `on-hold`) for an existing
project. Reopening with `open` reads the project first and fails without
a write when it does not exist; that read is not atomic with the write.
`closed` and `on-hold` send no preflight read; the backend validates the
target.

### `edit_project`

`name` plus `parameters` in exactly one of these shapes:

- `{"description": "..."}` edits a JSON project description.
- `{"action": "insert"|"replace"|"delete", "line": <1-based integer>}`
  edits a Markdown note line; `content` is required for `insert` and
  `replace` and must be omitted for `delete`. `line` numbers the
  complete note returned by `read_project`; concurrent note edits can
  shift lines, so confirm against fresh content. Do not infer a
  Markdown line from a JSON description.

Mixed or extra fields are rejected before any request.

### Project outcomes

A successful project write returns `operationId`, `outcome:
"succeeded"`, `projectName`, and the resulting `status`; other outcomes
follow the same mapping described under Task writes.

## Tests

```sh
cd mcp
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p '*_test.py'
```

The suite covers configuration validation, request projection, argument and
status handling, credential-safe error mapping, operation building and
receipt mapping, and real loopback HTTPS behavior (trusted, untrusted,
hostname-mismatch, redirect, and write cases) using throwaway certificates
generated with the local OpenSSL CLI. No real credentials or external
network are involved.
