"""Task lifecycle shared by the API and the worker.

Every status change goes through `change_status` (transition table + event). Callers commit.
"""

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import control, dag
from app.core.errors import Conflict, Invalid, NotFound
from app.core.events import emit
from app.core.statuses import ACTIVE, assert_transition
from app.db.enums import MODELS, ApprovalStatus, RunStatus, TaskStatus
from app.db.models import Agent, Approval, Project, Run, Task

S = TaskStatus
# Statuses the user may set directly (others are reached through run/cancel or the worker).
USER_TARGETS = frozenset({S.BACKLOG, S.CANCELLED})
# Blocked stage -> status a resumed task goes back to ("dev" and unknown: run again).
RESUME = {"checks": S.CHECKS, "review": S.REVIEW, "merge": S.AWAITING_APPROVAL}


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _label(task: Task) -> str:
    return f"Task #{task.id} '{task.title}'"


def change_status(
    session: AsyncSession,
    task: Task,
    target: TaskStatus,
    *,
    actor: str,
    reason: str | None = None,
    data: dict[str, Any] | None = None,
    stage: str | None = None,
) -> None:
    """`stage` (for BLOCKED): where "Run" resumes — dev | checks | review | merge."""
    current = TaskStatus(task.status)
    if current == target:
        return
    assert_transition(current, target)
    now = datetime.now(UTC)
    task.status = target
    if target == S.IN_PROGRESS and task.started_at is None:
        task.started_at = now
    if target in (S.DONE, S.FAILED, S.CANCELLED):
        task.completed_at = now
    if target != S.BLOCKED:
        task.needs_triage = False
    task.blocked_reason = reason if target in (S.BLOCKED, S.FAILED) else None
    task.blocked_stage = (stage or "dev") if target == S.BLOCKED else None
    emit(
        session,
        "task.status",
        actor=actor,
        project_id=task.project_id,
        task_id=task.id,
        message=f"{_label(task)}: {current} → {target}" + (f" ({reason})" if reason else ""),
        data={"from": current.value, "to": target.value, "reason": reason, **(data or {})},
    )


def block_for_triage(
    session: AsyncSession, task: Task, *, actor: str, reason: str, stage: str = "dev"
) -> None:
    """Block a task after a real failure (agent stuck, repeated check/review/merge failure).

    The CTO looks at it once (`needs_triage`); config, environment and approval waits use
    plain `change_status(BLOCKED)` and are never triaged.
    """
    change_status(session, task, S.BLOCKED, actor=actor, reason=reason, stage=stage)
    if task.triage_count == 0 and not task.quick:  # quick changes: no CTO, I decide
        task.needs_triage = True


async def get_task(session: AsyncSession, task_id: int, *, lock: bool = False) -> Task:
    q = (
        select(Task)
        .join(Project, Project.id == Task.project_id)
        .where(Task.id == task_id, Project.deleted_at.is_(None))
    )
    if lock:
        q = q.with_for_update(of=Task)
    task = await session.scalar(q)
    if task is None:
        raise NotFound("task")
    return task


async def _check_agent_and_model(
    session: AsyncSession, agent_id: int | None, model_override: str | None
) -> Agent | None:
    agent = None
    if agent_id is not None:
        agent = await session.get(Agent, agent_id)
        if agent is None:
            raise NotFound("agent")
        if not agent.enabled:
            raise Invalid(f"agent '{agent.name}' is disabled")
    if model_override is not None:
        if model_override not in MODELS:
            raise Invalid(f"unknown model '{model_override}'")
        if agent is not None and model_override not in agent.allowed_models:
            raise Invalid(f"model '{model_override}' is not allowed for agent '{agent.name}'")
    return agent


async def find_duplicate(
    session: AsyncSession, project_id: int, title: str, exclude_id: int | None = None
) -> int | None:
    """Spec 9.6: an open or done task with the same normalized title (cancelled ignored)."""
    rows = await session.execute(
        select(Task.id, Task.title).where(Task.project_id == project_id, Task.status != S.CANCELLED)
    )
    key = normalize_title(title)
    for tid, t in rows.all():
        if tid != exclude_id and normalize_title(t) == key:
            return tid
    return None


async def create_task(
    session: AsyncSession,
    *,
    project_id: int,
    title: str,
    description: str = "",
    acceptance_criteria: Iterable[str] = (),
    assigned_agent_id: int | None = None,
    priority: int = 3,
    labels: Iterable[str] = (),
    model_override: str | None = None,
    complexity: int | None = None,
    risk: str | None = None,
    complexity_reason: str | None = None,
    plan_id: int | None = None,
    milestone_id: int | None = None,
    depends_on: Iterable[int] = (),
    run: bool = False,
    allow_duplicate: bool = False,
    actor: str = "user",
) -> Task:
    project = await session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise NotFound("project")
    await _check_agent_and_model(session, assigned_agent_id, model_override)
    if not allow_duplicate:
        dup = await find_duplicate(session, project_id, title)
        if dup is not None:
            raise Conflict(f"a similar task already exists (#{dup})", existing_id=dup)

    task = Task(
        project_id=project_id,
        title=title,
        description=description,
        acceptance_criteria=list(acceptance_criteria),
        assigned_agent_id=assigned_agent_id,
        priority=priority,
        labels=list(labels),
        model_override=model_override,
        complexity=complexity,
        risk=risk,
        complexity_reason=complexity_reason
        or ("set by user" if complexity is not None and actor == "user" else None),
        plan_id=plan_id,
        milestone_id=milestone_id,
        status=S.BACKLOG,
        created_by=actor,
    )
    session.add(task)
    await session.flush()
    deps = await dag.set_dependencies(session, task, depends_on)
    emit(
        session,
        "task.created",
        actor=actor,
        project_id=project_id,
        task_id=task.id,
        message=f"{_label(task)} created",
        data={"depends_on": deps, "assigned_agent_id": assigned_agent_id},
    )
    if run:
        await schedule_task(session, task, actor=actor)
    return task


EDITABLE = (
    "title",
    "description",
    "acceptance_criteria",
    "assigned_agent_id",
    "priority",
    "labels",
    "model_override",
    "complexity",
    "risk",
)


async def update_task(
    session: AsyncSession, task: Task, data: dict[str, Any], *, actor: str = "user"
) -> list[str]:
    """Edit a task that is not running. Returns the changed field names."""
    if TaskStatus(task.status) in ACTIVE:
        raise Invalid("cannot edit a task while it is running")
    if "assigned_agent_id" in data or "model_override" in data:
        await _check_agent_and_model(
            session,
            data.get("assigned_agent_id", task.assigned_agent_id),
            data.get("model_override", task.model_override),
        )
    if "title" in data and data["title"] != task.title:
        dup = await find_duplicate(session, task.project_id, data["title"], exclude_id=task.id)
        if dup is not None:
            raise Conflict(f"a similar task already exists (#{dup})", existing_id=dup)

    changed = []
    for field in EDITABLE:
        if field in data and getattr(task, field) != data[field]:
            setattr(task, field, data[field])
            changed.append(field)
    if "depends_on" in data:
        before = await dag.dependency_ids(session, task.id)
        after = await dag.set_dependencies(session, task, data["depends_on"])
        if before != after:
            changed.append("depends_on")
    if changed:
        emit(
            session,
            "task.updated",
            actor=actor,
            project_id=task.project_id,
            task_id=task.id,
            message=f"{_label(task)} updated: {', '.join(changed)}",
            data={"fields": changed},
        )
    return changed


async def schedule_task(session: AsyncSession, task: Task, *, actor: str = "user") -> None:
    """'Run': mark the task to start as soon as its dependencies are done.

    Also re-opens failed/blocked tasks: a blocked task resumes at the stage where it stopped
    (checks, review, merge); otherwise the developer runs again with fresh retry counters.
    """
    if task.assigned_agent_id is None:
        raise Invalid("assign an agent before running the task")
    await _check_agent_and_model(session, task.assigned_agent_id, task.model_override)
    status = TaskStatus(task.status)
    if status not in (S.BACKLOG, S.READY, S.FAILED, S.BLOCKED):
        raise Invalid(f"a task in status '{status}' cannot be run")

    task.scheduled = True
    task.retry_at = None
    if status in (S.FAILED, S.BLOCKED):
        task.provider_retries = 0
        resume = RESUME.get(task.blocked_stage or "") if status == S.BLOCKED else None
        if resume is not None:
            change_status(session, task, resume, actor=actor, reason="resumed")
            return
        # A fresh attempt: the limits that stopped it start again (feedback is kept).
        task.review_round, task.check_attempts, task.dev_runs = 0, 0, 0
        task.fail_count_by_model, task.last_error_hash = {}, None
    if status == S.READY:
        return
    if await dag.dependencies_done(session, task.id):
        change_status(session, task, S.READY, actor=actor)
    else:
        if status != S.BACKLOG:
            change_status(session, task, S.BACKLOG, actor=actor)
        emit(
            session,
            "task.scheduled",
            actor=actor,
            project_id=task.project_id,
            task_id=task.id,
            message=f"{_label(task)} will run when its dependencies are done",
        )


async def user_transition(
    session: AsyncSession, task: Task, target: TaskStatus, *, idle: bool = False
) -> None:
    """Direct status changes allowed from the UI: back to backlog, or cancel.

    Not while an agent run is in progress (`idle=True`: the caller checked that no run is
    running, e.g. a task queued between pipeline stages).
    """
    if target not in USER_TARGETS:
        raise Invalid(f"status '{target}' can't be set directly; use run or cancel")
    if TaskStatus(task.status) in ACTIVE and not idle:
        raise Invalid("the task is running; cancel its run first")
    task.scheduled = False
    task.retry_at = None
    task.merge_approved_at = None
    change_status(session, task, target, actor="user")
    # Gates waiting on this task no longer apply.
    await session.execute(
        update(Approval)
        .where(Approval.task_id == task.id, Approval.status == ApprovalStatus.PENDING)
        .values(status=ApprovalStatus.REJECTED, note=f"task {target}", decided_at=func.now())
    )


async def promote_dependents(session: AsyncSession, task_id: int) -> list[Task]:
    """After `task_id` is done: scheduled dependents whose deps are all done become ready."""
    promoted = []
    for t in await dag.dependents(session, task_id):
        if (
            t.scheduled
            and TaskStatus(t.status) == S.BACKLOG
            and await dag.dependencies_done(session, t.id)
        ):
            change_status(session, t, S.READY, actor="system", reason=f"dependency #{task_id} done")
            promoted.append(t)
    return promoted


NOTE_KIND = "note"
# Statuses "Stop and retry with my note" sends straight back to the developer.
RETRY_NOW = frozenset({S.CHECKS, S.REVIEW, S.AWAITING_APPROVAL, S.BLOCKED, S.FAILED, S.READY})


def note_feedback(note: str) -> str:
    return (
        f"{note.strip()}\n(Any earlier work is committed on this branch: keep or undo it "
        "as this note says.)"
    )


async def retry_with_note(
    session: AsyncSession, task: Task, note: str, *, actor: str = "user"
) -> str:
    """'Stop and retry with my note': the developer runs again with my note as feedback.

    A running run is stopped first (the worker keeps its work and requeues the task:
    runner.finalize / pipeline.finalize_review). Returns "stopping" or "requeued".
    """
    note = note.strip()
    if not note:
        raise Invalid("write a note for the retry")
    status = TaskStatus(task.status)
    if status in ACTIVE:
        run_id = await session.scalar(
            select(Run.id)
            .where(Run.task_id == task.id, Run.status == RunStatus.RUNNING)
            .order_by(Run.id.desc())
            .limit(1)
        )
        if run_id is not None:
            await control.set_retry_note(run_id, note)
            await control.request_cancel(session, run_id, then="retry_task", actor=actor)
            return "stopping"
    if status not in RETRY_NOW and status not in ACTIVE:
        raise Invalid(f"a task in status '{status}' can't be retried")
    if task.assigned_agent_id is None:
        raise Invalid("assign an agent before running the task")
    task.feedback, task.feedback_kind = note_feedback(note), NOTE_KIND
    task.merge_approved_at = None
    task.scheduled, task.retry_at, task.needs_triage = True, None, False
    task.provider_retries = 0
    task.review_round, task.check_attempts, task.dev_runs = 0, 0, 0
    task.last_error_hash = None
    await session.execute(
        update(Approval)
        .where(Approval.task_id == task.id, Approval.status == ApprovalStatus.PENDING)
        .values(status=ApprovalStatus.REJECTED, note="retried with a note", decided_at=func.now())
    )
    if status != S.READY:
        change_status(session, task, S.READY, actor=actor, reason="retry with my note")
    emit(
        session,
        "task.retry_note",
        actor=actor,
        project_id=task.project_id,
        task_id=task.id,
        message=f"{_label(task)}: retry with note: {note[:200]}",
    )
    return "requeued"
