"""Quick mode (per project): one instruction → one developer run → checks → review → merge.

No CTO planning and no classifier: the task is created ready, the developer runs on Sonnet
in a fresh worktree, the usual checks run, one Haiku reviewer reads the diff, and the merge
needs no approval. Quick tasks jump the queue and have their own worker slot
(`workers.quick_slots`). Failures block the task for me (no CTO triage).

If the developer says the change is too big (`cause: too_big`), the task is cancelled and
its instruction becomes a normal goal (a CTO plan).
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import git_ops, planning, router
from app.core import tasks as task_core
from app.core.errors import Invalid
from app.core.events import emit
from app.core.providers.base import CACHE_READ_DIVISOR
from app.db.enums import ProjectStatus, RunStatus, StepType, TaskStatus
from app.db.models import Agent, Event, Plan, Project, Run, RunStep, Task

S = TaskStatus
DEFAULT_AGENT = "backend_dev"
MODEL = router.SONNET
COMPLEXITY = 2  # budget table row + Haiku review; also skips the classifier
TITLE_MAX = 80
TOO_BIG = "too_big"
CONVERTED_EVENT = "quick.converted"

PROMPT_NOTE = (
    "\nQuick change: make it directly and keep it small; add or update a test only where "
    "the project already tests that area. If it clearly needs more than ~10 rounds, many "
    "files or a design decision, change nothing: finish at once with status blocked, cause "
    "too_big and a one-line summary of why."
)


def title_from(instruction: str) -> str:
    """First line of the instruction, cut at a word boundary."""
    line = re.sub(r"\s+", " ", instruction.strip().splitlines()[0]).strip()
    if len(line) <= TITLE_MAX:
        return line
    cut = line[: TITLE_MAX - 1].rsplit(" ", 1)[0]
    return f"{cut or line[: TITLE_MAX - 1]}…"


async def agent_for(session: AsyncSession, project: Project) -> Agent:
    key = str((project.config or {}).get("quick_agent") or DEFAULT_AGENT)
    agent = await session.scalar(select(Agent).where(Agent.key == key))
    if agent is None or not agent.enabled:
        raise Invalid(f"quick mode needs the '{key}' agent (missing or disabled)")
    return agent


async def create(
    session: AsyncSession, project: Project, instruction: str, *, actor: str = "user"
) -> Task:
    instruction = instruction.strip()
    if not instruction:
        raise Invalid("the instruction is empty")
    if project.deleted_at is not None or project.status != ProjectStatus.ACTIVE:
        raise Invalid("the project is not active")
    agent = await agent_for(session, project)
    task = await task_core.create_task(
        session,
        project_id=project.id,
        title=title_from(instruction),
        description=instruction,
        assigned_agent_id=agent.id,
        priority=1,
        complexity=COMPLEXITY,
        risk="low",
        complexity_reason="quick mode",
        allow_duplicate=True,
        actor=actor,
    )
    task.quick = True
    await task_core.schedule_task(session, task, actor=actor)
    emit(
        session,
        "quick.created",
        actor=actor,
        project_id=project.id,
        task_id=task.id,
        message=f"Quick change #{task.id} for {project.name}: {task.title}",
    )
    return task


def wants_goal(task: Task, result: dict[str, Any] | None) -> bool:
    """The developer said this quick change is too big for one run."""
    return bool(task.quick and result and result.get("cause") == TOO_BIG)


async def convert_to_goal(session: AsyncSession, task: Task, why: str) -> Plan:
    """Too big for quick mode: cancel the task, queue its instruction as a CTO goal."""
    project = await session.get(Project, task.project_id)
    assert project is not None
    plan = await planning.create_plan(session, project, task.description or task.title)
    task.scheduled = False
    task_core.change_status(
        session,
        task,
        S.CANCELLED,
        actor="system",
        reason=f"too big for quick mode → goal (plan #{plan.id})",
    )
    if task.worktree_path:
        await git_ops.remove_worktree(
            project.repo_path, Path(task.worktree_path), delete_branch=task.branch
        )
        task.worktree_path = None
    emit(
        session,
        CONVERTED_EVENT,
        actor="system",
        project_id=project.id,
        task_id=task.id,
        message=f"Quick change #{task.id} is too big ({why[:200]}): planning it as a goal "
        f"(plan #{plan.id})",
        data={"plan_id": plan.id, "why": why},
    )
    return plan


# --- progress ---------------------------------------------------------------------------------

STAGES = {
    S.BACKLOG: "queued",
    S.READY: "queued",
    S.IN_PROGRESS: "developing",
    S.CHECKS: "checks",
    S.REVIEW: "review",
    S.AWAITING_APPROVAL: "merging",
    S.DONE: "merged",
    S.BLOCKED: "blocked",
    S.FAILED: "failed",
    S.CANCELLED: "cancelled",
}
FINISHED = frozenset({S.DONE, S.BLOCKED, S.FAILED, S.CANCELLED})


def _step_text(step: RunStep) -> str:
    if step.type == StepType.TOOL_USE:
        return f"{step.tool_name or 'tool'}: {(step.input_excerpt or '').strip()}"[:160]
    return (step.output_excerpt or step.input_excerpt or "").strip()[:160]


async def progress(session: AsyncSession, task: Task) -> dict[str, Any]:
    """Where a (quick) task stands: stage, time, tokens, runs and the agent's last step."""
    runs = list(
        (await session.scalars(select(Run).where(Run.task_id == task.id).order_by(Run.id))).all()
    )
    status = S(task.status)
    stage = STAGES.get(status, status.value)
    if status == S.REVIEW and any(r.status == RunStatus.RUNNING for r in runs):
        stage = "reviewing"
    converted = await session.scalar(
        select(Event.data)
        .where(Event.task_id == task.id, Event.type == CONVERTED_EVENT)
        .order_by(Event.id.desc())
        .limit(1)
    )
    plan_id = (converted or {}).get("plan_id")
    if plan_id:
        stage = "converted"
    running = next((r for r in reversed(runs) if r.status == RunStatus.RUNNING), None)
    last_step = None
    if running is not None:
        step = await session.scalar(
            select(RunStep)
            .where(
                RunStep.run_id == running.id,
                RunStep.type.in_([StepType.TEXT, StepType.TOOL_USE]),
            )
            .order_by(RunStep.seq.desc())
            .limit(1)
        )
        last_step = _step_text(step) if step is not None else None
    last_event = await session.scalar(
        select(Event.message).where(Event.task_id == task.id).order_by(Event.id.desc()).limit(1)
    )
    started = min((r.started_at for r in runs if r.started_at), default=None)
    end = task.completed_at if status in FINISHED else None
    if status in FINISHED and end is None:
        end = await session.scalar(select(func.max(Event.ts)).where(Event.task_id == task.id))
    now = datetime.now(UTC)
    tokens = sum(
        r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens for r in runs
    )
    effective = sum(
        r.input_tokens + r.output_tokens + r.cache_write_tokens
        + r.cache_read_tokens // CACHE_READ_DIVISOR
        for r in runs
    )  # fmt: skip
    return {
        "id": task.id,
        "project_id": task.project_id,
        "title": task.title,
        "instruction": task.description,
        "quick": task.quick,
        "status": status,
        "stage": stage,
        "finished": status in FINISHED,
        "created_at": task.created_at,
        "started_at": started,
        "finished_at": end,
        "elapsed_s": round(((end or now) - task.created_at).total_seconds(), 1),
        "tokens": tokens,
        "effective_tokens": effective,
        "running_run_id": running.id if running else None,
        "last_step": last_step,
        "last_event": last_event,
        "blocked_reason": task.blocked_reason if status == S.BLOCKED else None,
        "merged_sha": task.merged_sha,
        "plan_id": plan_id,
        "runs": [
            {
                "id": r.id,
                "kind": r.kind,
                "model": r.model,
                "status": r.status,
                "tokens": r.input_tokens
                + r.output_tokens
                + r.cache_read_tokens
                + r.cache_write_tokens,
                "duration_ms": r.duration_ms,
                "num_turns": r.num_turns,
            }
            for r in runs
        ],
    }


async def recent(
    session: AsyncSession, project_id: int | None = None, limit: int = 20
) -> list[Task]:
    q = select(Task).where(Task.quick.is_(True))
    if project_id is not None:
        q = q.where(Task.project_id == project_id)
    return list((await session.scalars(q.order_by(Task.id.desc()).limit(limit))).all())
