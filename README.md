# Agent Portal

A personal AI software agency that runs on your own machine. A team of AI agents plans,
builds, tests and ships your projects. You supervise everything from a local dashboard.
Single user, Windows, everything bound to `127.0.0.1`.

> **Status: Phases 1–5 built, some parts simpler than the spec.** Write a goal; the CTO plans
> tasks; you approve the plan once. Developers work in a git worktree per task, automated checks
> and a code reviewer gate every change, and each approved branch is merged into `main`
> automatically. The team keeps lessons and a wiki, and the dashboard shows what it costs.
> See [Build phases](#build-phases). Full spec: [docs/AGENT_PORTAL_SPEC.md](docs/AGENT_PORTAL_SPEC.md).

---

## Prerequisites

| Tool | Version | Why |
|---|---|---|
| **Windows** | 10 / 11 | Target platform (scripts are PowerShell 5.1+) |
| **Docker Desktop** | 4.x with Compose v2 (WSL 2 backend) | Runs Postgres 16 + pgvector and Redis 7 |
| **Python** | 3.12.x | API + worker |
| **Node.js** | 20.9 or newer (LTS recommended; tested on 24) | Next.js 16 frontend |
| **Git** | 2.40 or newer | Project repos, task worktrees, rebase and merge |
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
| `DAILY_TOKEN_BUDGET` | `500000` | Safety cap: all tokens of all runs per local day (input incl. cache + output). The worker pauses until midnight when reached. Override in Settings → `budgets`. |
| `DAILY_OPUS_TOKEN_BUDGET` | `300000` | Opus tokens per day; above it Opus tasks wait for approval (or drop to Sonnet: Settings → `router.opus_over_budget_action`) |
| `ENV_ROOT` | *(empty → `%LOCALAPPDATA%\AgentPortal\envs`)* | Per-project dependency environments for the checks (Python venv, `node_modules`), outside every repo |
| `ANTHROPIC_API_KEY` | *(empty)* | Optional: used only by the API fallback (Settings → `api_fallback`, off by default) |

Runtime settings (pipeline limits, approval gates, router rules, budgets) are stored in the
database and edited on the **Settings** page:

| Setting | Default | What it does |
|---|---|---|
| `usage_limits` | 5-hour 90%, 7-day 85% | Auto-pause the worker when your Claude Pro usage (reported by the CLI on every run) reaches these percentages; it resumes after the window resets. Never overrides a pause you set yourself. |
| `pacing` | on, nights 22–07 count ×2 | Today's allowance = the tokens left up to the 7-day pause % (estimated from this week's tokens per 1% usage), spread over the hours until the weekly reset, nights weighted. The worker pauses until midnight when today's allowance is used. `DAILY_TOKEN_BUDGET` stays the upper limit; without usage data the cap applies. |
| `api_fallback` | off, $5/day | While Claude Pro usage pauses the worker, keep working through the same CLI billed to `ANTHROPIC_API_KEY`, up to `daily_usd_cap`. Never after a pause you set yourself. |
| `provider.system_prompt_mode` | `replace` | `replace` = only the agent's short prompt (~38% fewer input tokens in the smoke test); `append` = after Claude Code's own system prompt |
| `workers` | not paused, 1 parallel run | The kill switch writes here; `paused_until` is set for automatic pauses |
| `approvals` | plan on, merge on, cost threshold 150k tokens | Global gates. Per project: **Project → Settings → Pipeline** |
| `pipeline` | 2 review rounds, 3 check attempts, 900 s per check; token budget per task 150k (complexity 1–2), 200k (3), 350k (4), 500k (5) | Loop limits before a task is blocked for you. `task_token_budget` counts *effective* tokens of all of a task's runs: uncached input, cache writes and output in full, cache reads at 10% (what they cost); a run that would go over is stopped |
| `router` | Haiku ≤ 2 & low risk, Sonnet ≤ 4, Opus 5 / high risk; escalate after 2 code-quality failures (checks, review) | Model choice per task (see below) |

## Team workflow (Phase 3)

```
goal ─► CTO plan ─► you approve once ─► per task, in dependency order:
   developer run ─► checks (shell, no AI) ─► reviewer (+ security if `sensitive`)
   ─► awaiting your merge approval ─► rebase + fast-forward main ─► dependents start
```

1. **Project → Goals & plans**: write a goal and press **Plan it**. The CTO reads the repo in a
   throwaway read-only checkout and returns tasks with acceptance criteria, agent,
   dependencies, complexity (1–5), risk and a reason. The first plan of a project uses Opus.
   Tasks stay small (one clear result, under ~10 agent rounds). Web research (titles like
   "Research …", or "search the web" in the description) goes only to the researcher, by
   code; with the researcher disabled such tasks are dropped and the CTO asks you instead.
2. Approve the plan, or reject it with a note to get a new revision. Approval creates the
   milestones and tasks and schedules them all.
3. Each task runs in its own worktree on `task/<id>-<slug>`. A task starts only after the tasks
   it depends on are **merged**, so it always builds on approved code.
4. **Checks** run after every developer run: ruff and pytest for Python folders, the `lint`,
   `typecheck` and `test` scripts of each `package.json`, or your own commands
   (Project → Settings → Pipeline). "Nothing to run" (no tests yet, no lint config) passes.
   Failures send only the trimmed output back to the developer.
   Developers (backend, frontend, QA, DevOps) run only the tests for their change before
   they finish: Bash limited to `portal-test <file or file::test>` (pytest, or `npm test`
   for `*.test.*` / `*.spec.*` files; never a directory or the whole suite; only the last 40
   lines are shown) and `npm run build`, in the project's environment, editable in Settings →
   `dev_commands`. No installs, no lint: the checks run everything after the run. Anything
   else is denied without a prompt. A developer who needs a new package adds it to
   `requirements.txt` / `package.json`; `portal-test` first brings the project environment up
   to date (`core/env_sync.py`, the same install as the checks), then runs the tests.
   Every developer run starts with a **repo map** built by code (`core/repo_map.py`): the
   project description or README's first paragraph and the tracked files with line counts,
   plus the rule to read only the files and sections it needs.
5. **Dependencies** are installed into the project's environment under `ENV_ROOT` (one venv;
   `npm ci` per package folder, linked into the worktree), only when `requirements*.txt`,
   `pyproject.toml`, `package.json` or the lock file changed. An install failure blocks the
   task as an *environment error* for you; it is never sent to the agent. Fix it, then press
   **Resume checks**.
6. **Review**: the reviewer sees the diff, the acceptance criteria and the list of changed files
   (its only tool is Read, for those files). Tasks with complexity ≤ 2
   (`pipeline.cheap_review_max_complexity`) are reviewed by Haiku. Minor issues are approved with
   notes; only bugs, unmet criteria, missing tests or security problems are rejected and go back to
   the developer; after 2 rounds the task is blocked for your decision.
7. **Smoke check** (no tokens): when every task of a plan is merged, QA starts the finished
   app in a throwaway checkout of `main` (FastAPI via uvicorn, Next.js / Vite via `npm run dev`,
   on free 127.0.0.1 ports), hits every GET route without parameters / every static page and
   stops it again. Failures become fix tasks (one per failing app, counted as a goal round) and
   the report goes to the CTO's goal check. Settings → `smoke`; per project
   `config.smoke = {"enabled": false}` or `{"apps": [{"name", "cmd" with {port}, "cwd", "kind",
   "ready_path", "probes", "env"}]}` for other stacks.
8. **Goal check**: when every task of a plan is done, the CTO gets a short summary (task
   results, diff sizes, no code, no tools) and either completes the goal or creates follow-up
   tasks (scheduled automatically, at most `goals.max_goal_rounds` times); after that, or if it
   needs a human decision, you get an approval (approve = accept the goal, reject with a note =
   one more check). Settings → `goals`.
9. **Blocked tasks**: a task blocked by a real failure (agent stuck, same check error twice,
   review rejected in every round, merge conflicts again, no model left) gets one CTO triage
   run on a summary of what happened: rewrite the brief, reassign it, split it, or escalate to
   you (an approval with the CTO's question; your note goes to the developer). At most one
   triage per task. Settings → `goals.triage`.
10. **Demos**: when a milestone is done (while the rest of the goal is still being built) or the
   whole goal is completed, you get a demo (sidebar **Demos** with a badge for new ones, a card
   on the project's Goals tab, a *Demo ready* event in Activity, and a browser notification if
   you allow it on the Demos page). A demo shows a short summary in Georgian (one Haiku run on
   the task results and knowledge notes, no repo reading; **Regenerate summary** writes it
   again, **Retake screenshots** also restarts the app first), screenshots of the main pages
   (Playwright, taken from the smoke-check app instance, no tokens: frontend pages, and every
   backend GET route without parameters that answers with HTML, `/` first), the API
   endpoints with one example response each, and the check, test and smoke results. **Open
   live preview** starts the app from a temporary checkout of `main` on free 127.0.0.1 ports
   and opens its main page (`/` or the first HTML page) in a new tab, with an *API docs* link
   for FastAPI; **Stop preview**, or it stops after `demos.preview_minutes` (30). Your
   **feedback** on a demo goes to the CTO, who turns it into follow-up tasks (one goal round,
   counted against `goals.max_goal_rounds`); **Looks good, continue** sends none. Per project
   (Settings → Pipeline): *Pause after demo until I give feedback* (off by default).
   Settings → `demos`.
11. **Approvals** (sidebar shows the count): approve merges one by one (with the diff) or
   **Approve all merges**. Rejecting a merge with a note sends the note to the developer.
12. **Merge**: the worker rebases the branch onto the latest `main`; if `main` moved, checks run
   again first. Then `main` is fast-forwarded (linear history) and the worktree and branch
   are removed. Your checkout of `main` is updated only if it has no uncommitted changes;
   otherwise the task blocks until you commit or stash, then **Resume merge**. A conflict goes
   back to the developer once (conflict markers are never committed), then blocks.

**Model router.** Your manual model override wins; otherwise complexity × risk picks Haiku,
Sonnet or Opus (rules in Settings → `router`). Tasks created by hand without a score get one
short Haiku call to rate them. A run that fails twice on a model retries on the next one;
after Opus the task is blocked. Every run records the chosen model and why. No retry helps a
run that failed because the CLI refused a tool or command (or that says so, `cause`
`missing_permission` / `missing_tool`): it goes straight to CTO triage. "Nothing to fix"
(`cause: nothing_to_fix`) counts as success. The CTO never plans tasks that only run tests, lint or the
app (the checks and the smoke check do that); such tasks are dropped from plans and
follow-ups (`planning.drop_check_only`), their dependents keep the rest of the order.

**Claude Pro usage.** The sidebar shows two bars, *5 საათი* and *კვირა* (green < 60%, yellow
60–85%, red > 85%, with the reset time and the pause threshold), today's allowance and how
fresh the values are; the Overview has a bigger card with the week's 7-day % chart and an
estimate of how much came from portal agents vs. your own Claude Code / claude.ai use
(`GET /api/usage`). The CLI reports usage only at the start of a run that spends tokens and
has no token-free usage check, so the portal shows the last reported value with its time
(each one is kept in `usage_snapshots`).

**Output limits.** Every CLI run gets `CLAUDE_CODE_MAX_OUTPUT_TOKENS` from the agent's *max
output tokens* (Agents page; defaults: CTO and developers 8000, reviewer 3000) or, for Haiku
helpers (scoring, demo summaries), `router.helper_max_output_tokens` (2000; demo summaries
get at least 4000). A run that still hits the limit is retried once with double the limit
(at most 16000) before it counts as failed.

**Autopilot (default).** Settings → **Autopilot** is on out of the box: no plan, merge, cost
or Opus approvals (Opus over its daily budget drops to Sonnet), and the CTO's goal decisions
are final (a question it would have asked is noted on the goal). Only two things still ask
you: a CTO triage that **escalates** a blocked task, and a goal that reached
`goals.max_goal_rounds`. New projects start with their plan, merge and cost approvals off and
show an **Autopilot** badge; a gate you switch on in Project → Settings → Pipeline still
applies (and removes the badge).

**Own initiative (off by default).** Settings → **Own initiative**: when the whole team is idle,
the CTO may start the next goal of a project by itself. Code decides first, without tokens: the
project has goals and no unfinished work, main changed since the last answer, you are not sitting
on unread demos, and weekly Claude usage is below `initiative.max_weekly_pct` (50). Then one
tool-less CTO run answers "nothing" or a goal with at most `max_tasks` tasks, at most
`max_per_day` times a day. The CTO also looks at the last demo's screenshots, only when the
interface changed; it starts design work only for what is plainly broken, and after one design
goal it does not look again until you say something. These goals get checks, review and the smoke check, but no CTO
verification rounds. Project approval gates still apply.

**Keep working** (`initiative.always`, off by default) drops the daily limit and the unread-demo
wait, makes the CTO always propose the next step that develops the product (bugs and unmet
goals first, then quality, then fitting new features), and asks about unchanged code again after
two hours. It stops at `max_weekly_pct`. A blocked task waits for you
without stopping the rest (until five are stuck), and the design rules above still hold.

**Gates** (autopilot off, or switched on per project). Plan and merge approval (per project),
runs estimated above the cost threshold, and Opus beyond its daily budget all wait in
**Approvals**.

| Outcome | Task becomes |
|---|---|
| Developer finished with changes | `checks` → `review` → `awaiting_approval` → (merge) `done` |
| Developer finished without changes | `done` (nothing to merge) |
| Checks failed | `ready` with the errors as feedback; same error twice or 3 attempts → `blocked` |
| Review rejected | `ready` with the notes; 2 rounds → `blocked` |
| Agent failed / timeout | retried on the **same** model (never escalated), within the 3 runs per task |
| Max turns (developers and QA 12, reviewers 5, CTO 3) or tool calls | `blocked` → CTO triage (usually a split) |
| Checks failed or review rejected (code quality) | counts toward the next model: 2 such failures on Sonnet → the next run uses Opus |
| Agent needs a decision, environment error, dirty `main` | `blocked` (**Run** resumes at that stage) |
| CLI/provider error | retried with backoff (10s, 60s, 300s), then `blocked` |
| 3 developer runs used (`pipeline.max_runs_per_task`; reviews, provider errors and cancels don't count) | `blocked` → one CTO triage (the changed task gets 3 runs again); the next time → `blocked` for you |
| Run stopped mid-work (budget, max turns, timeout) | its work is committed on the task branch as *work in progress*; the next run (or the first piece of a triage split, which continues on that branch) gets a note with what is done, so it doesn't start over |
| Token budget used up (before or during a run) | `blocked` → CTO triage: split (preferred), raise the budget once by 50% if the work clearly progresses, or ask you |
| Claude usage limit | stays queued; worker paused until the reset time |

**Kill switch:** Pause/Resume in the sidebar stops new work (`POST /api/worker/pause` with
`cancel_running: true` also stops runs in progress). Pause one project by setting its status
to `paused`. Stop one run or cancel a task from the task page.

**Stop and retry with my note** (task page, and on each running quick change): the run stops,
its work is committed on the task branch, and the developer runs again with your note as the
first thing to fix (`POST /api/tasks/{id}/retry {"note": …}`; that run doesn't count toward
the 3-run limit). On a task that is waiting (checks, review, blocked, failed) it requeues
the developer at once.

### Quick mode (small daily changes)

```
instruction ─► developer (Sonnet, fresh worktree) ─► checks ─► Haiku review of the diff ─► auto-merge
```

**Project → Quick change** (or `POST /api/projects/{id}/quick {"instruction": …}`): no CTO
plan, no classifier, no merge approval. Quick tasks jump the queue and use their own worker slot
(`workers.quick_slots`, default 1), so they never wait behind plan work. The panel shows each
change live: stage, wall time, effective tokens and the agent's latest step
(`GET /api/quick?project_id=…`). Budget: the complexity-2 row of `pipeline.task_token_budget`.

- If the developer finds it too big (more than ~10 rounds, many files, a design decision), it
  changes nothing and answers `cause: too_big`: the task is cancelled and the instruction becomes
  a normal goal (CTO plan, approval as usual).
- Failures block the task for you (no CTO triage): retry with a note, or cancel it.
- The developer agent is `backend_dev`; set `quick_agent` in the project config to use another.

**`portal` CLI** (Windows terminal; `bin\portal.cmd`, add `bin` to your user PATH once):

```powershell
cd E:\code\my-app                   # any folder inside a project's repo
portal "Rename the Save button to Save draft"   # quick change, followed live until merged
portal status                       # worker, running runs, recent quick changes
portal log 42                       # task #42: runs (tokens, rounds, time), events, last steps
```

`-p <id|slug>` picks the project explicitly, `--no-wait` only queues the change, Ctrl+C
detaches (the change keeps running). The CLI talks to the API from `.env` (`API_HOST`,
`API_PORT`; `PORTAL_API_URL` overrides).

## Memory, knowledge and analytics

- **Lessons.** A rejected review or a failed check or run becomes a short rule for that developer
  on that project (at most `context.max_lessons_per_agent_project`). The next prompt carries the
  lessons and the latest notes from finished tasks (`context.memory_notes`). No model calls.
- **Knowledge page.** Wiki pages with revisions and search, lessons, the decision log and the
  changelog. With setting `wiki.enabled`, the Librarian updates a project's notes at most once a
  day while the team is idle (Haiku), and "Explain" describes a finished task (Sonnet), in
  `wiki.language`.
- **Analytics and Overview.** Tokens per finished task, wasted tokens, cache hit rate, success
  by agent, complexity and model with router suggestions, a daily standup and project health.
  Computed from stored runs: no model calls. Each project also has a dependency **Graph** tab.

Not built from the spec: local embeddings (search is plain text, and agents get notes and
lessons, not wiki pages), MCP servers, a separate SDK `ApiProvider` (the API fallback goes
through the CLI) and Mermaid rendering.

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
3. **Team workflow (done).** CTO planning and approval, automated checks with per-project
   dependency environments, review pipeline, approval gates, automatic merge (rebase +
   fast-forward), kanban, task detail, diff viewer, model router.
4. **Memory and tools (done, without embeddings and MCP).** Knowledge wiki, decision log,
   agent lessons, context packs.
5. **Analytics (done).** Efficiency analytics, router statistics, budgets, API fallback,
   dependency graph, Overview.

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

## License

[MIT](LICENSE)
