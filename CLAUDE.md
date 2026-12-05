# Agent Portal — conventions

Local single-user "AI software agency". See README.md for architecture and setup.
Full product spec (requirements, phases): `docs/AGENT_PORTAL_SPEC.md`. Build phase by phase; stop for review after each.

## Layout
- `backend/app/core` — shared logic (api + worker). No FastAPI imports here.
- `backend/app/api` — HTTP only: routers call core/db, no business rules inline.
- `backend/app/worker` — background process.
- `frontend/` — Next.js App Router, TS, Tailwind, shadcn/ui, dark theme.
- `infra/` — Docker Compose (Postgres + Redis only).

## Rules
- All config via `.env` → `app.config.Settings`. No hardcoded hosts, ports, paths, secrets.
- Bind everything to 127.0.0.1.
- Every state change writes an `events` row via `app.core.events.emit`.
- Task status changes only via `app.core.statuses` transition table.
- DB schema changes only via Alembic migrations (`alembic revision --autogenerate`, then review).
- Routes depend on `get_current_user` (auth seam), even though it is a stub.
- Python: async SQLAlchemy 2 style, type hints, ruff. Tests: pytest + pytest-asyncio.
- Frontend: API types generated from OpenAPI (`npm run gen:api`); don't hand-write API types.
- Keep agent system prompts short and stable (prompt caching).

## Commands
- Start / stop: `.\scripts\portal.ps1 start|stop|status`
- Backend tests: `cd backend; .\.venv\Scripts\python -m pytest`
- Lint: `cd backend; .\.venv\Scripts\ruff check .`

## Gotchas
- Next.js 16: read `frontend/node_modules/next/dist/docs/` before using unfamiliar APIs.
  `cacheComponents` is on: client hooks like `useParams`/`usePathname` must sit under `<Suspense>`.
- shadcn/ui here uses Base UI (not Radix): use `render={<Link/>}` + `nativeButton={false}`, not `asChild`.
- Shell out via `app.core.proc.run_cmd` / `StreamProc` (thread-based); asyncio subprocesses fail on some Windows loops.
- Claude Code CLI flags are verified in `app/core/providers/claude_code.py` (docstring). Never use `--bare` (skips the
  subscription login). Tokens come from `result.modelUsage`, not `usage`.
- Task worktrees must live outside any folder with a `CLAUDE.md`/`AGENTS.md` (the CLI loads parent-folder files).
- Tests never spend tokens: replay `tests/fixtures/claude_cli/*.jsonl`, `tests/fixtures/fake_claude.py`, or
  `tests/fakes.FakeProvider` (answers dev, classifier and review requests).
- Pipeline is status-driven: the worker picks the next stage from the task status (`core/queue.py` →
  `worker/pipeline.execute`). A task is `done` only after its merge; dependents wait for that.
- Developer Bash = `--tools Bash` + only `Bash(cmd *)` rules in `--allowedTools` (`app.core.dev_tools`).
  Never put bare `Bash` in `--allowedTools` (allows every command).
- Goal loop (worker tick, status-driven): all plan tasks closed → plan `smoke` (`core/smoke.py`, no tokens)
  → `verifying` (tool-less CTO run, `worker/cto_job.py`) → `completed` | follow-up tasks | `needs_input`.
  Blocked tasks that failed for real use `task_core.block_for_triage` (one CTO triage max); plain
  `change_status(BLOCKED)` is for config/env/approval waits.
- Worktree `node_modules` are links into `ENV_ROOT`: unlink them (`envs.remove_links`), never rmtree through them.
  Check byproducts never get committed (`git_ops.NEVER_COMMIT`).
- Pacing (`core/pacing.py`): the worker's daily limit is today's allowance from the weekly usage (nights weighted),
  capped by `daily_token_budget`. API fallback runs (`ClaudeCodeProvider(api_key=…)`) are stored with `provider=api`.
- Demos (`core/demos.py`, `worker/demo_job.py`, `worker/previewer.py`): status-driven like the goal loop. Goal demos
  are created where a plan becomes `completed`; screenshots come from the smoke run (`smoke.Capture`, Playwright
  sync API in a thread). Live previews run in the worker, even while it is paused.
