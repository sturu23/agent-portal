# Agent Portal

A personal AI software agency that runs on your own machine. A team of AI agents plans,
builds, tests and ships your projects. You supervise everything from a local dashboard.
Single user, Windows, everything bound to `127.0.0.1`.

> **Status: Phase 2 (Engine).** You can create tasks, assign an agent and run them: the worker
> runs the Claude Code CLI in a git worktree per task, records the trace, tokens and cost, and
> streams activity live. CTO planning, checks, review and merge come in Phase 3.
> See [Build phases](#build-phases). Full spec: [docs/AGENT_PORTAL_SPEC.md](docs/AGENT_PORTAL_SPEC.md).

---

## Prerequisites

| Tool | Version | Why |
|---|---|---|
| **Windows** | 10 / 11 | Target platform (scripts are PowerShell 5.1+) |
| **Docker Desktop** | 4.x with Compose v2 (WSL 2 backend) | Runs Postgres 16 + pgvector and Redis 7 |
| **Python** | 3.12.x | API + worker |
| **Node.js** | 20.9 or newer (LTS recommended; tested on 24) | Next.js 16 frontend |
| **Git** | 2.40 or newer | Project repos, worktrees (Phase 3) |
| **Claude Code CLI** | 2.1.x or newer (tested with 2.1.332), **logged in** | Default agent provider (Phase 2+) |

The Claude Code CLI must be the standalone install, on `PATH` as `claude`. The copy bundled
with the VS Code extension isn't on `PATH`. You can point `CLAUDE_BIN` in `.env` at it, but its
path changes with every extension update. Install the standalone CLI using the official
instructions, then log in once:

```powershell
claude auth login
claude auth status --text   # should say you are logged in
```

## PowerShell execution policy

By default Windows blocks local `.ps1` scripts, and you'll see *"running scripts is disabled
on this system"*. Allow scripts you write locally for your user account (one time, no admin
needed):

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

If a script you downloaded is still blocked, unblock the repo's scripts:

```powershell
Get-ChildItem .\scripts\*.ps1 | Unblock-File
```

Or, without changing the policy, run a script once with a bypass:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\portal.ps1 start
```

## Setup (once)

```powershell
git clone <this repo> agent-portal
cd agent-portal
.\scripts\dev-setup.ps1
```

`dev-setup.ps1` does the following:

1. Checks the prerequisites.
2. Creates `.env` from `.env.example`. Review `POSTGRES_PASSWORD` and the ports.
3. Creates `backend\.venv` and installs the backend.
4. Runs `npm ci` in `frontend`.

It's safe to re-run.

## Run

```powershell
.\scripts\portal.ps1 start     # Docker infra, migrations, seed, API, worker, frontend
.\scripts\portal.ps1 status    # processes, containers, /health
.\scripts\portal.ps1 logs api  # last 50 lines (api | worker | frontend); add -Follow to stream
.\scripts\portal.ps1 stop      # stops app processes and containers (data is kept)
```

| | URL |
|---|---|
| Dashboard | http://127.0.0.1:3000 |
| API docs (Swagger) | http://127.0.0.1:8000/docs |
| Health | http://127.0.0.1:8000/health |

Options:
- `stop -KeepInfra` stops only the app processes and leaves Postgres and Redis running.
- `start -NoInfra` skips Docker, for when Postgres and Redis run somewhere else (hosts and ports come from `.env`).
- `restart` runs stop, then start.

Logs and PID files are in `RUN_DIR` (default `.run\`). Stopping is always safe. All state is
in Postgres, and from Phase 2 the worker picks up unfinished tasks after a restart.

### Running each part by hand

```powershell
# Infra
docker compose --env-file .env -f infra/docker-compose.yml up -d --wait

# Backend (from .\backend)
.\.venv\Scripts\python -m alembic upgrade head
.\.venv\Scripts\python -m app.seed                       # idempotent
.\.venv\Scripts\python -m uvicorn app.api.main:app --host 127.0.0.1 --port 8000 --reload
.\.venv\Scripts\python -m app.worker.main

# Frontend (from .\frontend)
npm run dev                                              # http://127.0.0.1:3000
```

## Configuration

Everything configurable lives in the repo-root **`.env`**: hosts, ports, paths, secrets and
default budgets. Nothing is hardcoded. The frontend reads the same file through
`next.config.ts`. `.env` is gitignored and `.env.example` documents every key.

| Key | Default | Notes |
|---|---|---|
| `POSTGRES_PORT` / `REDIS_PORT` | `5433` / `6380` | Non-standard ports, so they don't clash with local services |
| `API_PORT` / `FRONTEND_PORT` | `8000` / `3000` | |
| `WORKTREE_ROOT` | *(empty → `%LOCALAPPDATA%\AgentPortal\worktrees`)* | Where task worktrees go. Must **not** be inside a folder with a `CLAUDE.md`/`AGENTS.md` (such as this repo): Claude Code loads those from parent folders. The worker refuses such a location. |
| `CLAUDE_BIN` | *(empty → PATH)* | Absolute path to the CLI if it isn't on PATH |
| `CLAUDE_MAX_PARALLEL_RUNS` | `1` | Upper bound for `workers.max_parallel_runs` |
| `DAILY_TOKEN_BUDGET` | `150000` | All tokens of all runs per local day (input incl. cache + output). The worker pauses until midnight when reached. Override in Settings → `budgets`. |
| `DAILY_OPUS_TOKEN_BUDGET` | `300000` | Used by the model router (Phase 3) |
| `ANTHROPIC_API_KEY` | *(empty)* | Optional API provider (Phase 5) |

Runtime settings (pipeline limits, approval gates, router rules, budgets) are stored in the
database and edited on the **Settings** page. Phase 2 adds:

| Setting | Default | What it does |
|---|---|---|
| `usage_limits` | 5-hour 90%, 7-day 85% | Auto-pause the worker when your Claude Pro usage (reported by the CLI on every run) reaches these percentages; it resumes after the window resets. Never overrides a pause you set yourself. |
| `provider.system_prompt_mode` | `replace` | `replace` = only the agent's short prompt (~38% fewer input tokens in the smoke test); `append` = after Claude Code's own system prompt |
| `workers` | not paused, 1 parallel run | The kill switch writes here; `paused_until` is set for automatic pauses |

## Running tasks (Phase 2)

1. **Tasks → New task**: pick a project and an agent, write acceptance criteria, optionally
   depend on other tasks. "Run as soon as dependencies are done" schedules it.
2. The worker takes ready tasks by priority, creates a git worktree on branch
   `task/<id>-<slug>` (main is never touched) and runs `claude -p` there with the agent's
   prompt, tools and limits.
3. On success it commits the agent's changes **to the task branch** and marks the task
   `done`; the branch stays for you to inspect (merging arrives in Phase 3). Tasks that depend
   on it become ready.
4. The task page shows every run: tokens, equivalent cost, turns, the step-by-step trace, the
   structured result (incl. `knowledge_notes` for the Phase 4 wiki) and the diff.

| Outcome | Task becomes |
|---|---|
| Agent finished (`done`) | `done` |
| Agent says it needs a decision (`blocked`) | `blocked` |
| Agent `failed`/`partial`, max turns, max tool calls, cost budget, timeout | `failed` |
| CLI/provider error | `ready` again with backoff (10s, 60s, 300s), then `blocked` |
| Claude usage limit | `ready` again; worker paused until the reset time |
| You stop the run | `blocked` (or `cancelled` with **Cancel task**) |

**Kill switch:** Pause/Resume in the sidebar stops new runs (`POST /api/worker/pause` with
`cancel_running: true` also stops runs in progress). Pause one project by setting its status
to `paused`. Stop one run from the task page.

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    UI[Next.js dashboard<br/>127.0.0.1:3000]
  end
  subgraph Host["Windows host (venv + npm)"]
    API[FastAPI API<br/>127.0.0.1:8000]
    W[Worker process]
    subgraph Core["backend/app/core (shared)"]
      ENG[Engine: DAG, statuses, gates]
      RT[Model router]
      CP[Context packs]
      CHK[Checks runner]
      GIT[Git / worktrees]
      PROV[Provider interface]
    end
    CC[ClaudeCodeProvider<br/>claude -p]
    APIP[ApiProvider<br/>Phase 5]
    REPOS[(Project repos<br/>+ worktrees)]
  end
  subgraph Docker["Docker Compose (127.0.0.1)"]
    PG[(Postgres 16 + pgvector)]
    RD[(Redis)]
  end
  UI -- REST --> API
  API -- SSE --> UI
  API --> PG
  API --> RD
  RD -- pub/sub --> API
  W --> Core
  API --> Core
  W --> RD
  W --> PG
  PROV --> CC
  PROV --> APIP
  CC --> REPOS
  GIT --> REPOS
  CHK --> REPOS
```

- **Postgres holds all state.** Redis only dispatches work and carries messages, and can be
  rebuilt from Postgres at any time.
- **Events.** Every state change writes an `events` row in the same transaction. After the
  commit it's published to Redis (`portal:events`), which feeds the live activity feed.
- **Auth seam.** Every `/api` route depends on `get_current_user()`, which returns a fixed
  local user today. Adding login means replacing that one dependency.
- **API and worker share `app/core`.** Only the entry points differ.

### Repository layout

```
backend/   FastAPI app (app/api), worker (app/worker), shared core (app/core),
           models + migrations (app/db, alembic), seed data (app/seed), tests
frontend/  Next.js App Router dashboard (src/app), typed API client (src/lib)
infra/     docker-compose.yml (Postgres + Redis only)
scripts/   portal.ps1 (start/stop/status/logs), dev-setup.ps1
```

## Development

```powershell
# Backend (from .\backend)
.\.venv\Scripts\python -m pytest            # uses POSTGRES_TEST_DB; infra must be running
.\.venv\Scripts\ruff check . ; .\.venv\Scripts\ruff format .
.\.venv\Scripts\alembic revision --autogenerate -m "describe change"   # then review it

# Frontend (from .\frontend)
npm run gen:api      # regenerate src/lib/api-types.ts after API changes (no server needed)
npm run lint ; npm run typecheck ; npm run build
```

Conventions are in [CLAUDE.md](CLAUDE.md).

## Build phases

1. **Foundation (done).** Infra, schema and migrations, API skeleton, dashboard shell,
   projects and agents CRUD with seed data, Accounts page with the CLI check.
2. **Engine (done).** Tasks and DAG, Redis queue, worker, ClaudeCodeProvider, run traces,
   SSE live feed, kill switch, minimal worktrees, daily token cap, Claude usage auto-pause.
3. **Team workflow.** CTO planning and approval, worktrees, automated checks, review
   pipeline, approval gates, kanban, task detail, diff viewer, model router.
4. **Memory and tools.** Knowledge base with local embeddings, decision log, agent lessons,
   repo map, context packs, MCP servers.
5. **Analytics and API.** Efficiency analytics, router stats, budgets, ApiProvider, DAG
   view, Overview.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `running scripts is disabled on this system` | See [PowerShell execution policy](#powershell-execution-policy) |
| `Port 5433 is already in use` | Change `POSTGRES_PORT` (or the port in the message) in `.env` |
| `Docker is installed but not running` | Start Docker Desktop and wait until it's ready |
| Accounts page: *Not installed* | Install the Claude Code CLI or set `CLAUDE_BIN` |
| Accounts page: *Not logged in* | Run `claude auth login`, then click **Re-check** |
| Dashboard shows *API not reachable* | `.\scripts\portal.ps1 logs api` |
| Tasks stay `ready` | Check the sidebar: worker paused (reason shown), daily token cap, project paused, or a provider retry is scheduled. `.\scripts\portal.ps1 logs worker` |
| Task blocked: *WORKTREE_ROOT … is inside a folder with CLAUDE.md* | Set `WORKTREE_ROOT` in `.env` to a folder outside any project, or leave it empty |
| Changed `POSTGRES_PASSWORD` after first start | The DB volume keeps the old password. Run `docker compose --env-file .env -f infra/docker-compose.yml down -v` (**deletes data**) or change it back |
