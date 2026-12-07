"""CTO planning (spec 5): goal -> plan JSON -> my approval -> milestones + tasks.

The CTO run itself happens in the worker (app.worker.planner). This module holds what
both sides share: the plan schema, the prompt (built by code), validation and applying
an approved plan. Callers commit.
"""

import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import approvals, dag
from app.core import tasks as task_core
from app.core.errors import Invalid
from app.core.events import emit
from app.db.enums import ApprovalKind, PlanStatus, TaskStatus
from app.db.models import Agent, AgentDelegation, Approval, Milestone, Plan, Project, Task

MAX_TASKS = 30
# Tasks that only run tests, lint or the app: the checks (after every run) and the smoke
# check (after a goal) already do that without tokens. Matched on the task title.
CHECK_ONLY_RE = re.compile(
    r"^\s*(?:(?:re-?)?run|execute|verify|validate|check|confirm|ensure)\b.{0,60}?\b"
    r"(?:tests?|test suite|pytest|jest|vitest|lint(?:er|ing)?|ruff|mypy|eslint|"
    r"type ?checks?|the build|smoke)\b"
    r"|^\s*(?!(?:add|write|create|implement|build|automate)\b)(?:[\w/-]+\s+){0,3}smoke[- ]tests?\b"
    r"|^\s*(?:manual(?:ly)?\s+)?(?:test|try|start|launch)\s+the\s+(?:app|server|ui)\b",
    re.I,
)
CHECK_ONLY_RULE = (
    "Never plan tasks that only run tests, lint or the app: the portal's checks run them "
    "after every task and its smoke check starts the app after the goal."
)


# Web research needs WebSearch/WebFetch: only agents that have them (the researcher) get it.
WEB_TOOLS = frozenset({"WebSearch", "WebFetch"})
WEB_TITLE_RE = re.compile(
    r"\b(?:research|look(?:ing)? up|web search|search the web|find out online)\b", re.I
)
WEB_TEXT_RE = re.compile(
    r"\b(?:search the web|web search|browse the web|look (?:it |this |them )?up online"
    r"|check (?:the )?(?:website|web page|model page|hugging ?face page))\b",
    re.I,
)
TEAM_RULES = (
    "Tasks that need the web (research, look-ups online) go only to the researcher; if it "
    "is not listed, do not plan them: ask me instead. Prefer small tasks: one clear result "
    "each, doable in under ~10 agent rounds; split anything bigger. Tasks run in parallel: "
    "split by files where you can and use depends_on only when a task needs another's code."
)


def is_check_only(task: dict[str, Any]) -> bool:
    return bool(CHECK_ONLY_RE.search(str(task.get("title") or "")))


def needs_web(task: dict[str, Any]) -> bool:
    return bool(
        WEB_TITLE_RE.search(str(task.get("title") or ""))
        or WEB_TEXT_RE.search(str(task.get("description") or ""))
    )


def web_agent_keys(agents: list[Agent]) -> list[str]:
    """Agents with web tools, the researcher first."""
    keys = [a.key for a in agents if WEB_TOOLS & set(a.allowed_tools or [])]
    return sorted(keys, key=lambda k: k != "researcher")


def route_web_tasks(plan: dict[str, Any], web_keys: list[str]) -> list[str]:
    """Web tasks go to a web agent (in place). Without one they are dropped (dependents
    rewired) and their titles returned: the CTO asks me instead of giving them to a
    developer, who has no web access."""
    if web_keys:
        for t in plan.get("tasks") or []:
            if isinstance(t, dict) and needs_web(t) and t.get("agent") not in web_keys:
                t["agent"] = web_keys[0]
        return []
    return _drop(plan, needs_web)


def drop_check_only(plan: dict[str, Any]) -> list[str]:
    """Remove check-only tasks from `plan` (in place); their dependents inherit their
    dependencies. Returns the dropped titles."""
    return _drop(plan, is_check_only)


def _drop(plan: dict[str, Any], pred: Callable[[dict[str, Any]], bool]) -> list[str]:
    tasks = [t for t in plan.get("tasks") or [] if isinstance(t, dict)]
    dropped = {t.get("key"): t for t in tasks if pred(t)}
    if not dropped:
        return []

    def resolve(keys: list[Any], seen: frozenset[Any] = frozenset()) -> list[Any]:
        out: list[Any] = []
        for k in keys:
            if k in dropped and k not in seen:
                out += resolve(list(dropped[k].get("depends_on") or []), seen | {k})
            elif k not in dropped:
                out.append(k)
        return list(dict.fromkeys(out))

    kept = []
    for t in tasks:
        if t.get("key") in dropped:
            continue
        kept.append({**t, "depends_on": resolve(list(t.get("depends_on") or []))})
    plan["tasks"] = kept
    return [str(t.get("title") or "") for t in dropped.values()]


# Agents the pipeline calls by itself: the CTO never assigns tasks to them.
PIPELINE_AGENTS = frozenset({"cto", "reviewer", "security"})
TREE_SKIP = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".run"}
)
TREE_MAX_ENTRIES = 120

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["planned", "blocked"]},
        "summary": {"type": "string"},
        "milestones": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["key", "title"],
            },
        },
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                    "agent": {"type": "string"},
                    "milestone": {"type": ["string", "null"]},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                    "complexity": {"type": "integer", "minimum": 1, "maximum": 5},
                    "risk": {"type": "string", "enum": ["low", "medium", "high"]},
                    "reason": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "key",
                    "title",
                    "description",
                    "acceptance_criteria",
                    "agent",
                    "depends_on",
                    "complexity",
                    "risk",
                    "reason",
                ],
            },
        },
    },
    "required": ["status", "summary", "milestones", "tasks"],
}


# --- Creating plans ------------------------------------------------------------------------


async def create_plan(
    session: AsyncSession,
    project: Project,
    goal: str,
    *,
    previous: Plan | None = None,
    feedback: str | None = None,
) -> Plan:
    goal = goal.strip()
    if not goal:
        raise Invalid("the goal is empty")
    plan = Plan(
        project_id=project.id,
        goal=goal,
        status=PlanStatus.QUEUED,
        revision=(previous.revision + 1) if previous else 1,
        previous_id=previous.id if previous else None,
        feedback=feedback,
    )
    session.add(plan)
    await session.flush()
    emit(
        session,
        "plan.queued",
        actor="user",
        project_id=project.id,
        message=f"Plan #{plan.id} queued for goal: {goal[:120]}"
        + (f" (revision {plan.revision})" if previous else ""),
        data={"plan_id": plan.id},
    )
    return plan


def team_text(team: list[Agent]) -> str:
    """The agents a CTO prompt may assign, one per line."""
    lines = "\n".join(f"- {a.key}: {a.role[:80]}" for a in team)
    return f"Agents you can assign (key: role):\n{lines}\n{TEAM_RULES}"


def follow_up_data(tasks: Any, limit: int, web_keys: list[str] | None = None) -> dict[str, Any]:
    """Follow-up tasks (goal round, demo feedback, triage split) as plan data. They join no
    milestone: a milestone key the CTO made up would only fail validation. Web tasks go to
    a web agent; without one they land in `needs_web` (ask me)."""
    items = [t for t in (tasks or []) if isinstance(t, dict)]
    data: dict[str, Any] = {"milestones": [], "tasks": [{**t, "milestone": None} for t in items]}
    data["dropped"] = drop_check_only(data)
    data["needs_web"] = route_web_tasks(data, web_keys or [])
    data["tasks"] = data["tasks"][:limit]
    return data


async def ask_for_web(
    session: AsyncSession,
    titles: list[str],
    *,
    project_id: int,
    plan_id: int | None = None,
    task_id: int | None = None,
) -> None:
    """Web research was planned but no agent may use the web: ask me (no developer gets it)."""
    if not titles:
        return
    names = "; ".join(titles)[:300]
    await approvals.request(
        session,
        ApprovalKind.BLOCKED,
        project_id=project_id,
        plan_id=plan_id,
        task_id=task_id,
        message=f"The CTO wants web research ({names}) but the researcher is disabled. "
        "Enable it and ask again, or do the research yourself.",
        payload={"needs_web": titles},
    )


async def assignable_agents(session: AsyncSession) -> list[Agent]:
    """Enabled agents the CTO may delegate to (minus the pipeline's own reviewers)."""
    cto = await session.scalar(select(Agent).where(Agent.key == "cto"))
    if cto is None:
        return []
    q = (
        select(Agent)
        .join(AgentDelegation, AgentDelegation.delegate_id == Agent.id)
        .where(AgentDelegation.agent_id == cto.id, Agent.enabled.is_(True))
        .order_by(Agent.id)
    )
    return [a for a in (await session.scalars(q)).all() if a.key not in PIPELINE_AGENTS]


def repo_tree(root: Path, depth: int = 2) -> str:
    """A short file tree built by code (no LLM): top `depth` levels, junk folders skipped."""
    lines: list[str] = []

    def walk(d: Path, level: int) -> None:
        try:
            entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError:
            return
        for e in entries:
            if len(lines) >= TREE_MAX_ENTRIES:
                return
            if e.name in TREE_SKIP or (e.name.startswith(".") and e.name not in {".github"}):
                continue
            is_dir = e.is_dir()
            lines.append("  " * level + e.name + ("/" if is_dir else ""))
            if is_dir and level + 1 < depth:
                walk(Path(e.path), level + 1)

    walk(root, 0)
    if len(lines) >= TREE_MAX_ENTRIES:
        lines.append("… (more)")
    return "\n".join(lines) or "(empty repository)"


def build_prompt(
    *,
    project: Project,
    goal: str,
    agents: list[Agent],
    tree: str,
    open_tasks: list[tuple[int, str]],
    previous: Plan | None,
    feedback: str | None,
) -> str:
    """Task content only; the stable CTO system prompt is sent separately (prompt cache)."""
    parts = [
        f"Goal:\n{goal}",
        f"Project: {project.name}" + (f" — {project.description}" if project.description else ""),
        "Agents you can assign (key: role):\n"
        + "\n".join(f"- {a.key}: {a.role}" for a in agents)
        + f"\n{TEAM_RULES}",
    ]
    if open_tasks:
        parts.append(
            "Existing tasks (do not duplicate):\n"
            + "\n".join(f"- #{i} {t}" for i, t in open_tasks[:40])
        )
    parts.append(f"Repository (top levels):\n{tree}")
    if previous is not None and previous.plan:
        titles = [t.get("title", "") for t in previous.plan.get("tasks", [])]
        parts.append(
            "Your previous plan was rejected. Its tasks:\n"
            + "\n".join(f"- {t}" for t in titles)
            + f"\nMy note: {feedback or '(none)'}"
        )
    parts.append(
        "Return the plan. Tasks: one agent run each, `key` unique (t1, t2…), `depends_on` "
        "lists task keys, `milestone` a milestone key or null. Label tasks touching auth, "
        "secrets, payments or user data `sensitive`. Code review and merging are automatic: "
        f"no review or merge tasks. {CHECK_ONLY_RULE} Read files only when needed. "
        "If the goal is unclear, "
        "return status `blocked` with your question as the summary."
    )
    return "\n\n".join(parts)


# --- Validation and applying ---------------------------------------------------------------


def validate(
    plan: dict[str, Any], agent_keys: set[str], web_keys: set[str] | None = None
) -> list[str]:
    """Problems with a plan (empty list = valid). `web_keys`: agents with web tools; a web
    task given to anyone else is a problem."""
    problems: list[str] = []
    tasks = plan.get("tasks") or []
    if not tasks:
        problems.append("the plan has no tasks")
    if len(tasks) > MAX_TASKS:
        problems.append(f"too many tasks ({len(tasks)} > {MAX_TASKS})")
    milestones = {m.get("key") for m in plan.get("milestones") or []}
    keys = [t.get("key") for t in tasks]
    if len(set(keys)) != len(keys):
        problems.append("task keys are not unique")
    index = {k: i for i, k in enumerate(keys)}
    edges: dict[int, list[int]] = {}
    for i, t in enumerate(tasks):
        label = f"task {t.get('key')!r}"
        if not str(t.get("title") or "").strip():
            problems.append(f"{label} has no title")
        if t.get("agent") not in agent_keys:
            problems.append(f"{label}: agent {t.get('agent')!r} is not available")
        if is_check_only(t):
            problems.append(f"{label} only runs tests, lint or the app (the checks do that)")
        if web_keys is not None and needs_web(t) and t.get("agent") not in web_keys:
            problems.append(f"{label} needs the web: only the researcher may do it")
        if t.get("milestone") and t["milestone"] not in milestones:
            problems.append(f"{label}: unknown milestone {t['milestone']!r}")
        for d in t.get("depends_on") or []:
            if d not in index:
                problems.append(f"{label}: unknown dependency {d!r}")
            elif d == t.get("key"):
                problems.append(f"{label} depends on itself")
        edges[i] = [index[d] for d in t.get("depends_on") or [] if d in index and d != t["key"]]
    cycle = dag.find_cycle(edges)
    if cycle:
        problems.append("dependency cycle: " + " -> ".join(str(keys[i]) for i in cycle))
    return problems


async def apply(session: AsyncSession, plan: Plan) -> list[int]:
    """Create the approved plan's milestones and tasks and schedule them. Returns task ids.

    A task whose title matches an existing open or done task is not created again: its
    dependents depend on the existing task instead.
    """
    data = plan.plan or {}
    agents = {a.key: a.id for a in await assignable_agents(session)}
    problems = validate(data, set(agents))
    if problems:
        raise Invalid("; ".join(problems))
    return await create_tasks(session, data, agents, project_id=plan.project_id, plan_id=plan.id)


async def create_tasks(
    session: AsyncSession,
    data: dict[str, Any],
    agents: dict[str, int],
    *,
    project_id: int,
    plan_id: int | None,
    actor: str = "cto",
) -> list[int]:
    """Create (validated) milestones + tasks of `data` and schedule them.

    Used for the approved plan, the CTO's follow-up tasks (goal loop) and the pieces of a
    split task (triage; `plan_id` may be None for tasks outside a plan).
    """
    ms_ids: dict[str, int] = {}
    base = await session.scalar(
        select(Milestone.position)
        .where(Milestone.project_id == project_id)
        .order_by(Milestone.position.desc())
    )
    for n, m in enumerate(data.get("milestones") or []):
        ms = Milestone(
            project_id=project_id,
            title=str(m["title"])[:300],
            description=str(m.get("description") or ""),
            position=(base or 0) + n + 1,
        )
        session.add(ms)
        await session.flush()
        ms_ids[m["key"]] = ms.id

    # Create in dependency order so depends_on can reference real ids.
    tasks = {t["key"]: t for t in data["tasks"]}
    ids: dict[str, int] = {}
    created: list[int] = []
    pending = list(tasks)
    while pending:
        ready = [k for k in pending if all(d in ids for d in tasks[k].get("depends_on") or [])]
        for k in ready:
            t = tasks[k]
            dup = await task_core.find_duplicate(session, project_id, t["title"])
            if dup is not None:
                ids[k] = dup
                emit(
                    session,
                    "plan.task_reused",
                    actor="cto",
                    project_id=project_id,
                    task_id=dup,
                    message=f"Plan #{plan_id}: '{t['title']}' already exists as task #{dup}",
                )
            else:
                task = await task_core.create_task(
                    session,
                    project_id=project_id,
                    title=str(t["title"])[:300],
                    description=str(t.get("description") or ""),
                    acceptance_criteria=[str(c) for c in t.get("acceptance_criteria") or []],
                    assigned_agent_id=agents[t["agent"]],
                    priority=int(t.get("priority") or 3),
                    labels=[str(lb)[:64] for lb in t.get("labels") or []],
                    complexity=int(t["complexity"]),
                    risk=t["risk"],
                    complexity_reason=str(t.get("reason") or "")[:500],
                    plan_id=plan_id,
                    milestone_id=ms_ids.get(t.get("milestone") or ""),
                    depends_on=[ids[d] for d in t.get("depends_on") or []],
                    allow_duplicate=True,
                    actor=actor,
                )
                ids[k] = task.id
                created.append(task.id)
            pending.remove(k)

    for tid in created:
        task = await task_core.get_task(session, tid)
        await task_core.schedule_task(session, task, actor=actor)
    return created


async def submit(session: AsyncSession, plan: Plan, project: Project) -> None:
    """A valid plan from the CTO: wait for my approval, or apply it if the gate is off."""
    if await approvals.gate_enabled(session, project, "approve_plan"):
        plan.status = PlanStatus.PENDING_APPROVAL
        n = len((plan.plan or {}).get("tasks", []))
        await approvals.request(
            session,
            ApprovalKind.PLAN,
            project_id=project.id,
            plan_id=plan.id,
            run_id=plan.run_id,
            message=f"Plan #{plan.id} for '{plan.goal[:80]}': {n} tasks",
        )
        return
    await _approve(session, plan, actor="system")


async def _approve(session: AsyncSession, plan: Plan, *, actor: str) -> None:
    created = await apply(session, plan)
    plan.status, plan.decided_at = PlanStatus.APPROVED, datetime.now(UTC)
    emit(
        session,
        "plan.approved",
        actor=actor,
        project_id=plan.project_id,
        message=f"Plan #{plan.id} approved: {len(created)} tasks created",
        data={"plan_id": plan.id, "task_ids": created},
    )


async def on_decision(
    session: AsyncSession, ap: Approval, *, approve: bool, note: str | None
) -> None:
    plan = await session.get(Plan, ap.plan_id, with_for_update=True) if ap.plan_id else None
    if plan is None or plan.status != PlanStatus.PENDING_APPROVAL:
        raise Invalid("this plan is no longer waiting for approval")
    if approve:
        await _approve(session, plan, actor="user")
        return
    plan.status, plan.decided_at, plan.feedback = PlanStatus.REJECTED, datetime.now(UTC), note
    emit(
        session,
        "plan.rejected",
        actor="user",
        project_id=plan.project_id,
        message=f"Plan #{plan.id} rejected" + (f": {note}" if note else ""),
        data={"plan_id": plan.id},
    )
    if note:  # a note means "try again with this in mind"
        project = await session.get(Project, plan.project_id)
        assert project is not None
        await create_plan(session, project, plan.goal, previous=plan, feedback=note)


async def open_task_titles(session: AsyncSession, project_id: int) -> list[tuple[int, str]]:
    q = (
        select(Task.id, Task.title)
        .where(Task.project_id == project_id, Task.status != TaskStatus.CANCELLED)
        .order_by(Task.id.desc())
        .limit(40)
    )
    return [(i, t) for i, t in (await session.execute(q)).all()]
