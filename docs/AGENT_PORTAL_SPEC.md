# Agent Portal — Project Spec

Build me a personal "Agent Portal": an AI software agency running on my machine.
A team of AI agents plans, builds, tests and ships my startup projects, hands
tasks to each other, and I supervise everything from a dashboard.
Single user (me). Runs locally on Windows.

**This is a large system.** First design the full architecture, then build it in
phases. Stop after each phase for my review. Do not start the next phase without
my approval.

**Token efficiency is a core design goal** (see section 9). Every component must
be designed to spend as few tokens as possible per completed task.

---

## 1. Stack

- Backend API: Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic migrations
- Worker: separate async Python process
- Database: PostgreSQL 16 with pgvector (Docker image `pgvector/pgvector`)
- Queue + event bus: Redis (Docker)
- Embeddings: local model via sentence-transformers (e.g. `all-MiniLM-L6-v2`),
  no paid embeddings API
- Frontend: Next.js (App Router, TypeScript, Tailwind, shadcn/ui), dark theme
- Live updates: Server-Sent Events from the API, fed by Redis pub/sub
- Monorepo: `/backend` (api + worker share code), `/frontend`, `/infra`

### Where things run
- Docker Compose runs ONLY Postgres and Redis.
- API, worker and frontend run directly on my machine (Python venv + npm),
  because the worker must call my locally logged-in Claude Code CLI.
- Everything binds to 127.0.0.1 only. No login needed (single local user).
- I start it only when I need it, so it must start and stop cleanly
  (one command to start everything, one to stop; the worker resumes
  unfinished tasks after a restart).
- Later I will move it to a server. Keep that easy: all hosts, ports, paths
  and secrets in `.env` (no hardcoded paths), and keep a place for an auth
  layer so login can be added later without restructuring.

---

## 2. Core concepts

- **Project**: name, description, goals, repo path (a git repo on my disk),
  budget, status, health score
- **Milestone**: a group of tasks with a target date
- **Task**: title, description, acceptance criteria, assigned agent, priority,
  depends_on (DAG), status, branch, review_round, parent_task_id, labels
- **Run**: one agent execution of a task (provider, account, model, input/output/
  cached tokens, cost, duration, trace of tool calls, files changed, diff,
  structured result, status)
- **Event**: every action in the system (task created, handoff, check failed,
  review, approval, failure). The single source for the activity feed and analytics.

Task statuses: `backlog → ready → in_progress → checks → review → awaiting_approval → done`,
plus `blocked`, `failed`, `cancelled`.

---

## 3. Agent team

Seed data, fully editable in the UI. I can create new agents.
Each agent has: name, role, system prompt, default model, allowed models, allowed
tools / MCP servers, max turns per run, max output tokens, max cost per task,
can_delegate_to (list of agents), enabled flag.

Write a short, strict system prompt for each (be brief, return structured JSON,
no restating the task).

| # | Agent | Job | Default model | Enabled by default |
|---|---|---|---|---|
| 1 | CTO / Orchestrator | Turns my goals into milestones and tasks, assigns agents, tracks progress, writes a daily standup report on the dashboard | Sonnet | yes |
| 2 | Backend Developer | Backend code in the task worktree | Sonnet | yes |
| 3 | Frontend Developer | Frontend code in the task worktree | Sonnet | yes |
| 4 | Code Reviewer | Reviews diffs against acceptance criteria | Sonnet | yes |
| 5 | QA Tester | Writes missing tests, Playwright e2e when needed | Sonnet | yes |
| 6 | Architect | Structure, data models, API contracts before coding | Sonnet | no |
| 7 | DevOps | Docker, CI, deploy configs | Sonnet | no |
| 8 | Security Reviewer | Auth, secrets, injection checks on PRs labeled `sensitive` | Sonnet | no |
| 9 | Researcher | Market, libraries, competitors | Haiku | no |
| 10 | Docs Writer | README, API docs, changelogs | Haiku | no |
| 11 | Data Analyst | SQL, reports | Sonnet | no |
| 12 | Data Scientist | Modeling, forecasts | Sonnet | no |

Models: `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`.
The default model in this table is only a fallback — the model router
(section 4) chooses the model for each task.

---

## 4. Providers and accounts

One `Provider` interface, chosen per agent or per task. The sidebar shows which
account is active.

### ClaudeCodeProvider (default, uses my Claude Pro subscription — personal use)
- Runs the Claude Code CLI in headless mode (`claude -p`) inside the task's git
  worktree.
- Pass system prompt, model, max turns, allowed tools and MCP config via CLI
  flags; read the streamed JSON output to build the run trace and token counts.
  **Check the current Claude Code CLI docs for the exact flags** — do not guess.
- Record tokens. Show cost as "equivalent API cost" (informational only).
- Detect usage-limit errors: pause the worker and resume after the reset time.
- Max parallel CLI runs: 1 by default (configurable).

### ApiProvider (optional, Phase 5)
- Anthropic Python SDK with `ANTHROPIC_API_KEY` from `.env`.
- Tool use, prompt caching with cache breakpoints on the stable prefix.
- Real cost tracking from token usage.

### Model router (smart model choice per task)
The model is chosen per task, not per agent. The agent's default model is only
a fallback.

Priority: my manual override > router decision > agent default.

How the router decides (cheapest method first):
1. **At planning time (no extra cost):** the CTO gives every task a
   `complexity` (1–5) and `risk` (low / medium / high) in the plan JSON,
   with a one-line reason.
2. **Tasks created outside planning:** a Haiku classifier reads only the task
   title + description and returns complexity + risk (one short call).
3. **Rules map the score to a model:**
   - complexity 1–2, low risk → Haiku (small edits, renames, docs, config,
     simple tests)
   - complexity 3–4 or medium risk → Sonnet (normal features, reviews, tests)
   - complexity 5 or high risk → Opus (architecture, data model design,
     hard bugs, security-sensitive code, large refactors, CTO planning of a
     new project)
4. **Escalation:** if a run fails twice on Haiku → retry on Sonnet;
   fails twice on Sonnet → retry on Opus (if Opus budget allows), else `blocked`.
5. **Opus budget:** daily Opus token limit in `.env`. When reached, Opus tasks
   wait for my approval or drop to Sonnet (configurable).
6. **Learning from data:** the router keeps stats of success rate, review
   rounds and tokens per (task type × model). The Analytics page shows them and
   suggests rule changes (e.g. "Sonnet succeeds 95% on frontend tasks with
   complexity 4 — Opus not needed"). Rules are editable in Settings; I apply
   suggestions manually.

Every run logs: chosen model, why (score + rule or escalation), and outcome.
The task card shows the model badge and the reason.

---

## 5. Orchestration engine

- **Planning**: I give the CTO a goal → CTO returns a plan as structured JSON
  (milestones, tasks with acceptance criteria, assigned agents, depends_on).
  The plan waits for my approval before any task runs.
- **DAG**: a task becomes `ready` when all its dependencies are `done`.
- **Worker**: pulls ready tasks from Redis by priority. Parallel runs limited
  by config.
- **Git**: each coding task gets its own git worktree + branch
  (`task/<id>-<slug>`). Agents never touch `main` directly.
- **Pipeline per coding task**:
  1. Developer run
  2. Automated checks as plain shell commands (lint, type check, affected tests)
     — no LLM. On failure, send only the trimmed error output back to the developer.
  3. Code Reviewer (only after checks pass) — gets the diff + acceptance criteria
  4. Security Reviewer only if labeled `sensitive`
  5. My approval gate → merge to `main`, remove worktree
- Rejections go back to the developer with short notes. Max 2 review rounds,
  then `blocked` for me to decide.
- Agents may create subtasks only for agents in their `can_delegate_to` list.
- Retries with backoff for provider errors (not for agent mistakes).
- Approval gates (configurable per project): approve plan, approve merge,
  approve any run above a cost threshold.
- Kill switch: pause all workers / pause one project / cancel one run.

---

## 6. Memory

- **Knowledge base**: documents, specs and decisions per project, chunked and
  embedded locally into pgvector. Agents get only the top 3–5 relevant chunks.
- **Decision log**: decision, reason, who decided, date.
- **Agent lessons**: after a rejected or failed run, a short lesson (max 2
  sentences, written by Haiku) is stored and added to that agent's future prompts
  for that project. Keep max 10 lessons per agent per project; drop the oldest.
- **Repo map**: cached file tree + one-line summary per file, regenerated only
  for changed files.

### 6.1 Knowledge Wiki (written by the agents, for me)
A living wiki per project that the agents keep up to date while they work, so I
always understand what was built, how and why — without reading all the code.

Pages per project (Markdown, stored in the DB, versioned, editable by me):
- **Overview**: what the project does, current status, main components
- **Architecture**: components, data flow, data model, API contracts
  (with Mermaid diagrams)
- **Decisions (ADR)**: one page per important decision — context, options
  considered, decision, consequences
- **How it works**: plain-language explanations of key features and
  modules, written so I can learn from them and explain them in an interview
- **Lessons & gotchas**: bugs that happened, root cause, fix, how to avoid
  them next time
- **Runbook**: how to run, test, deploy and debug the project
- **Changelog**: what changed per completed task / milestone
- **Glossary**: project terms and tech terms explained simply

Global wiki (across all projects):
- **Patterns & snippets**: reusable solutions that worked (e.g. auth setup,
  Docker configs), so agents and I reuse them in new projects
- **My stack notes**: what I learned about each technology

How it is written (token-efficient):
- No extra agent runs per task. When a task is done, the agent's structured
  result already includes a short `knowledge_notes` field (max 100 words:
  what was built, why, any gotcha).
- A Haiku "Librarian" step merges these notes into the right wiki pages
  in batches (e.g. after each milestone or once a day), not after every task.
- Architecture and ADR pages: written by the agent that made the decision,
  only when a task is labeled `decision` or changes architecture.
- I can press "Explain this to me" on any page, task or file → a Sonnet
  explanation in simple language is generated once and saved to the wiki
  (never regenerated unless I ask).
- Wiki language setting: Georgian or English (default Georgian for
  "How it works" and "Glossary", English for technical pages).

The wiki is also the agents' memory: wiki pages are chunked into pgvector and
used in context packs (section 9.2), so agents learn from the same source I read.

UI: Knowledge section with search, page tree per project, global pages,
version history per page, "last updated by agent X from task #N" links.

---

## 7. Tools via MCP (Phase 4)

GitHub (issues, PRs), Postgres (read-only role), web fetch/search, Playwright,
filesystem limited to the task worktree. Per-agent allowlist.

---

## 8. Dashboard

Sidebar: Overview, Projects, Agents, Tasks, Activity, Approvals, Analytics,
Knowledge, Accounts, Settings. Bottom of sidebar: active account + budget left today.

- **Overview**: all projects' health, agents working right now, pending approvals,
  today's tokens and cost
- **Project page**: milestones timeline, progress (% tasks done), kanban,
  DAG graph of tasks, recent activity, CTO's latest standup report
- **Agents**: org chart (who delegates to whom); each card shows status
  (idle / working on X), enabled toggle, success rate, avg review rounds,
  tokens per task
- **Task detail**: description, acceptance criteria, handoff notes between
  agents, run traces step by step, diff viewer, check results,
  approve / reject / reassign / cancel buttons
- **Activity**: live feed ("CTO → Backend: Build booking API",
  "Reviewer rejected task #12: missing tests")
- **Approvals**: queue of everything waiting for me
- **Analytics**: see section 9.10, plus tasks done per day, time per task,
  usage by model and account
- **Knowledge**: the Knowledge Wiki (section 6.1) — search, page tree per
  project, global pages, version history, "Explain this to me" button
- **Accounts**: Claude Code CLI status (installed? logged in? usage limit hit?),
  API key status, credits used, limits
- **Settings**: budgets, parallel runs, review rounds, thresholds

---

## 9. Token efficiency (critical)

### 9.1 Cheap checks before any LLM call
- Lint, type check and tests run as shell commands after every developer run.
- On failure: only the relevant error lines go back to the developer.
  Reviewer and QA are not called.
- Run only tests affected by changed files when possible.

### 9.2 Minimal context packs
- Each run gets a context pack built by code, not by an LLM: task brief,
  relevant file paths, top 3–5 knowledge chunks, last handoff summary,
  agent lessons. Never the full repo, full history, or other tasks' outputs.
- Agents read files on demand using the repo map.
- Reviewer gets only the diff + acceptance criteria.
- Token cap per context pack per agent (configurable). Log the size of each part.

### 9.3 Prompt caching and stable prefixes
- Fixed order: agent system prompt → project rules → repo map → task content.
  Stable parts first so they hit the cache.
- Keep system prompts and each project's CLAUDE.md short and stable; no dynamic
  data in them.

### 9.4 Model tiering
- The model router (section 4) picks Haiku / Sonnet / Opus per task.
- Internal helper calls always use Haiku: task classification, handoff
  summaries (max 150 words), lessons.
- Opus is used where it pays off (complexity 5 / high risk / escalation),
  within the daily Opus budget. I can also force it with "Deep planning" or
  "Hard bug" on any task.

### 9.5 Output limits
- max output tokens per agent.
- Agents return structured JSON (`status`, `summary`, `files_changed`,
  `next_steps`, `knowledge_notes`) plus diffs. Never full files, never long explanations.

### 9.6 Loop and waste guards
- Per run: max turns, max tool calls, timeout (per agent, configurable).
- Same error twice in a row → stop, mark `blocked`, ask me.
- Fresh session per run; no growing conversation history.
- Before creating a task, check for a similar open or done task (dedupe).
- Cache research results and fetched docs per project and reuse them.

### 9.7 Human gates
- CTO plan needs my approval before execution.
- Show estimated tokens before each run; runs above a threshold wait for approval.

### 9.8 Default team size
- Only 5 agents enabled by default (see section 3). Max 1 parallel run.

### 9.9 Budgets
- Daily and per-project token budgets (and cost budgets for API).
  When exceeded, workers pause and the dashboard shows why.

### 9.10 Measure waste — Analytics "Efficiency" section
- Tokens per completed task (main KPI), by agent and model
- Cache hit rate
- Tokens spent on failed / blocked runs ("waste")
- Average context pack size per agent
- Review rounds per task
- Top 10 most expensive tasks with a breakdown of where tokens went

---

## 10. Safety

- Agents work only inside their task worktree; merge only through my approval.
- Read-only DB role for data agents.
- Secrets only in `.env` (`.env.example` provided, `.env` in `.gitignore`).
- Full audit log in the events table.
- All services bound to 127.0.0.1.

---

## 11. Build phases (stop after each one for my review)

1. **Foundation** — Docker Compose (Postgres + Redis), DB schema + Alembic
   migrations, FastAPI skeleton, Next.js shell with sidebar, projects CRUD,
   agents CRUD with seed data, Accounts page checking the Claude Code CLI.
   No LLM calls yet.
2. **Engine** — tasks + DAG, Redis queue, worker, ClaudeCodeProvider, run
   traces, events + live activity feed via SSE, kill switch. Test with one
   agent and manually created tasks.
3. **Team workflow** — CTO planning + plan approval, git worktrees, automated
   checks, review pipeline, approval gates, kanban, task detail, diff viewer,
   model router (complexity scores, rules, escalation, Opus budget).
4. **Memory + tools** — knowledge base with local embeddings, decision log,
   agent lessons, repo map, context packs, Knowledge Wiki (Librarian,
   knowledge_notes, "Explain this to me"), MCP servers.
5. **Analytics + API** — Efficiency analytics, router stats + rule suggestions,
   budgets, ApiProvider, DAG graph view, Overview page.

---

## 12. Deliverables

- `README.md`: setup on Windows, how to run each part, architecture diagram (Mermaid)
- `CLAUDE.md`: project conventions (short)
- pytest tests: DAG readiness, status transitions, review loop limits,
  no-progress detection, model router rules and escalation, budgets, context pack size limits, cost calculation

---

## Start now

Read this whole spec. Then show me:
1. The full architecture: components diagram (Mermaid), DB schema, folder structure
2. The event flow for one task from my goal to merge
3. Anything in this spec that is unclear, risky or contradictory — ask me
4. A detailed plan for **Phase 1 only**

Wait for my approval before writing any code.
